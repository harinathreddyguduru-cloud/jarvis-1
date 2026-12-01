"""Lightweight CPU Voice Activity Detection (Silero VAD ONNX + adaptive DSP fallback)."""

from __future__ import annotations

import logging
from collections import deque
from pathlib import Path

import numpy as np

from config.settings import PROJECT_ROOT

logger = logging.getLogger("jarvis.vad")

SILERO_MODEL_PATH = PROJECT_ROOT / "data" / "models" / "voice" / "silero_vad.onnx"


def compute_waveform_bars(audio: np.ndarray, num_bars: int = 16) -> list[float]:
    """Compute normalized frequency/activity bar heights (0.0..1.0) for the live UI waveform."""
    if audio.size < 32:
        return [0.0] * num_bars
    x = audio.astype(np.float32, copy=False)
    rms = float(np.sqrt(np.mean(np.square(x))))
    if rms < 1e-5:
        return [0.0] * num_bars

    win = np.hanning(x.size).astype(np.float32)
    spec = np.abs(np.fft.rfft(x * win))
    # Focus on human voice frequencies ~120 Hz to ~4500 Hz
    start_bin = max(1, int(spec.size * 0.02))
    end_bin = max(start_bin + num_bars, int(spec.size * 0.58))
    band = spec[start_bin:end_bin]
    if band.size < num_bars:
        return [min(1.0, rms * 12.0)] * num_bars

    edges = np.linspace(0, band.size, num_bars + 1, dtype=int)
    bars: list[float] = []
    scale = max(0.015, rms * 10.0)
    for i in range(num_bars):
        seg = band[edges[i] : edges[i + 1]]
        mag = float(np.mean(seg)) if seg.size else 0.0
        val = min(1.0, (mag / (band.size * 0.35 + 1e-6)) * min(1.5, scale * 1.6))
        bars.append(round(max(0.02 if rms > 0.01 else 0.0, val), 3))
    return bars


class VoiceActivityDetector:
    """
    Runs Silero VAD (ONNX CPU) when available with an adaptive spectral+RMS fallback
    so silence, fans, and micro-clicks are ignored reliably on CPU (<1% load).
    """

    def __init__(
        self,
        sample_rate: int = 16000,
        speech_threshold: float = 0.45,
        energy_threshold: float = 0.012,
        model_path: Path | None = None,
    ) -> None:
        self.sample_rate = sample_rate
        self.speech_threshold = speech_threshold
        self.energy_threshold = energy_threshold
        self.model_path = model_path or SILERO_MODEL_PATH
        self._sess = None
        self._state = np.zeros((2, 1, 128), dtype=np.float32)
        self._context = np.zeros(64, dtype=np.float32)
        self._sr_arr = np.array(sample_rate, dtype=np.int64)
        self.noise_floor = max(0.002, energy_threshold * 0.45)
        self.backend = "dsp_fallback"
        self._load_silero()

    def _load_silero(self) -> None:
        if not self.model_path.exists():
            return
        try:
            import onnxruntime as ort

            opts = ort.SessionOptions()
            opts.intra_op_num_threads = 1
            opts.inter_op_num_threads = 1
            self._sess = ort.InferenceSession(
                str(self.model_path),
                sess_options=opts,
                providers=["CPUExecutionProvider"],
            )
            self.backend = "silero_onnx"
            logger.info("Silero VAD ONNX initialized cleanly on CPU (%s).", self.model_path.name)
        except Exception as exc:
            logger.warning("Silero VAD ONNX unavailable (%s); using DSP VAD fallback.", exc)
            self._sess = None
            self.backend = "dsp_fallback"

    def reset_state(self) -> None:
        self._state = np.zeros((2, 1, 128), dtype=np.float32)
        self._context = np.zeros(64, dtype=np.float32)

    def _dsp_probability(self, frame: np.ndarray, rms: float) -> float:
        snr = rms / max(self.noise_floor, 0.002)
        if rms < max(self.energy_threshold * 0.6, self.noise_floor * 1.4):
            return 0.05
        # Speech vocal-band energy ratio (~250 Hz .. 3500 Hz)
        spec = np.abs(np.fft.rfft(frame))
        freqs = np.fft.rfftfreq(frame.size, 1.0 / self.sample_rate)
        voice_mask = (freqs >= 220.0) & (freqs <= 3600.0)
        total_e = float(np.sum(spec) + 1e-6)
        voice_ratio = float(np.sum(spec[voice_mask])) / total_e
        score = min(1.0, (snr - 1.2) * 0.25) * (0.5 + min(0.5, voice_ratio))
        return max(0.0, min(1.0, score))

    def process_frame(self, frame_512: np.ndarray) -> tuple[bool, float, float]:
        """Evaluate a 512-sample float32 mono frame. Returns (is_speech, speech_prob, rms)."""
        arr = frame_512.astype(np.float32, copy=False).reshape(-1)
        rms = float(np.sqrt(np.mean(np.square(arr)))) if arr.size else 0.0

        prob = 0.0
        if self._sess is not None and arr.size == 512:
            try:
                blk = np.concatenate([self._context, arr])[None, :]
                self._context = arr[-64:].copy()
                out, self._state = self._sess.run(
                    None,
                    {"input": blk, "state": self._state, "sr": self._sr_arr},
                )
                prob = float(out[0][0])
            except Exception as exc:
                logger.debug("Silero frame error: %s", exc)
                prob = self._dsp_probability(arr, rms)
        else:
            prob = self._dsp_probability(arr, rms)

        # Require both voice probability AND minimal acoustic floor above ambient hum
        min_rms = max(0.0035, min(self.energy_threshold * 0.75, self.noise_floor * 1.5))
        if prob < 0.25 and rms < 0.05:
            # Update slow adaptive ambient noise floor during clear silence/room noise
            self.noise_floor = 0.96 * self.noise_floor + 0.04 * max(0.0015, rms)

        is_speech = (prob >= self.speech_threshold and rms >= min_rms) or (
            self._sess is None and rms >= max(self.energy_threshold, self.noise_floor * 2.4)
        )
        return is_speech, prob, rms


class UtteranceAccumulator:
    """Segments a full natural spoken command using VAD with pre-roll and pause hangover."""

    def __init__(
        self,
        sample_rate: int = 16000,
        frame_samples: int = 512,
        pre_roll_sec: float = 0.42,
        silence_duration_sec: float = 1.25,
        min_speech_sec: float = 0.24,
        no_speech_timeout_sec: float = 5.5,
        max_duration_sec: float = 18.0,
    ) -> None:
        self.frame_sec = frame_samples / float(sample_rate)
        pre_frames = max(2, int(round(pre_roll_sec / self.frame_sec)))
        self._pre_roll: deque[np.ndarray] = deque(maxlen=pre_frames)
        self._captured: list[np.ndarray] = []
        self.silence_duration_sec = silence_duration_sec
        self.min_speech_sec = min_speech_sec
        self.no_speech_timeout_sec = no_speech_timeout_sec
        self.max_duration_sec = max_duration_sec

        self.started = False
        self.speech_sec = 0.0
        self.silence_sec = 0.0
        self.elapsed_sec = 0.0
        self.done = False
        self.timed_out_silent = False

    def seed_preroll(self, frames: list[np.ndarray], already_speaking: bool = False) -> None:
        for f in frames[-self._pre_roll.maxlen :]:
            self._pre_roll.append(f.copy())
        if already_speaking and frames:
            self.started = True
            self._captured.extend(f.copy() for f in self._pre_roll)
            self.speech_sec = len(frames) * self.frame_sec

    def feed(self, frame: np.ndarray, is_speech: bool) -> bool:
        """Feed one frame. Returns True once utterance capture finishes or times out."""
        if self.done:
            return True
        self.elapsed_sec += self.frame_sec

        if not self.started:
            self._pre_roll.append(frame.copy())
            if is_speech:
                self.started = True
                self._captured.extend(f.copy() for f in self._pre_roll)
                self.speech_sec += self.frame_sec
                self.silence_sec = 0.0
            elif self.elapsed_sec >= self.no_speech_timeout_sec:
                self.done = True
                self.timed_out_silent = True
                return True
            return False

        self._captured.append(frame.copy())
        if is_speech:
            self.speech_sec += self.frame_sec
            self.silence_sec = 0.0
        else:
            self.silence_sec += self.frame_sec
            # Require min voiced speech; ignore tiny single cough/click (<0.24s)
            if self.speech_sec < self.min_speech_sec and self.silence_sec >= 0.45:
                # Reset back to pre-speech waiting unless almost timed out
                self.started = False
                self._captured.clear()
                self.speech_sec = 0.0
                self.silence_sec = 0.0
                return False
            if self.silence_sec >= self.silence_duration_sec and self.speech_sec >= self.min_speech_sec:
                self.done = True
                return True

        if self.elapsed_sec >= self.max_duration_sec:
            self.done = True
            return True
        return False

    def audio(self) -> np.ndarray:
        if not self._captured or self.speech_sec < self.min_speech_sec:
            return np.array([], dtype=np.float32)
        return np.concatenate(self._captured).astype(np.float32)
