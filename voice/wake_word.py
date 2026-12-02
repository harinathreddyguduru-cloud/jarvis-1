"""Lightweight CPU wake-word engine supporting 'Hey JARVIS' (OpenWakeWord ONNX) and bare 'JARVIS'."""

from __future__ import annotations

import inspect
import logging
import re
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import numpy as np
import sounddevice as sd

from config.settings import PROJECT_ROOT, SettingsManager
from voice.speech_recognition import SpeechRecognizer
from voice.vad import VoiceActivityDetector

logger = logging.getLogger("jarvis.wakeword")

VOICE_MODELS_DIR = PROJECT_ROOT / "data" / "models" / "voice"
WAKE_PHRASE_RE = re.compile(r"\b(?:hey|ok|hi|hello)?\s*jarvis\b|\bwake\s+up\b", re.I)
STRIP_WAKE_RE = re.compile(
    r"^\s*(?:(?:hey|ok|hi|hello)\s+)?jarvis\b[,.:;\-\s]*|^\s*wake\s+up\b[,.:;\-\s]*",
    re.I,
)


@dataclass
class WakeHit:
    wake_type: str  # "hey_jarvis" | "bare_jarvis"
    score: float
    inline_command: str = ""


class OpenWakeWordOnnx:
    """Streaming pure-ONNX 'Hey JARVIS' wake-word detector running cleanly on CPU (~1-2% load)."""

    def __init__(self, models_dir: Path | None = None) -> None:
        self.models_dir = models_dir or VOICE_MODELS_DIR
        self._mel_sess = None
        self._emb_sess = None
        self._ww_sess = None
        self.available = False
        self._lock = threading.Lock()

        self._raw_buf = np.zeros(0, dtype=np.float32)
        self._mel_ring: deque[np.ndarray] = deque(maxlen=160)
        self._emb_ring: deque[np.ndarray] = deque(maxlen=24)
        self._mel_remainder = np.zeros((0, 32), dtype=np.float32)
        self._load()

    def _load(self) -> None:
        mel_p = self.models_dir / "melspectrogram.onnx"
        emb_p = self.models_dir / "embedding_model.onnx"
        ww_p = self.models_dir / "hey_jarvis_v0.1.onnx"
        if not (mel_p.exists() and emb_p.exists() and ww_p.exists()):
            return
        try:
            import onnxruntime as ort

            opts = ort.SessionOptions()
            opts.intra_op_num_threads = 1
            opts.inter_op_num_threads = 1
            self._mel_sess = ort.InferenceSession(str(mel_p), sess_options=opts, providers=["CPUExecutionProvider"])
            self._emb_sess = ort.InferenceSession(str(emb_p), sess_options=opts, providers=["CPUExecutionProvider"])
            self._ww_sess = ort.InferenceSession(str(ww_p), sess_options=opts, providers=["CPUExecutionProvider"])
            self.available = True
            logger.info("OpenWakeWord ONNX ('hey_jarvis_v0.1') loaded cleanly on CPU.")
        except Exception as exc:
            logger.warning("OpenWakeWord ONNX unavailable (%s).", exc)
            self.available = False

    def reset(self) -> None:
        with self._lock:
            self._raw_buf = np.zeros(0, dtype=np.float32)
            self._mel_ring.clear()
            self._emb_ring.clear()
            self._mel_remainder = np.zeros((0, 32), dtype=np.float32)

    def feed_audio(self, chunk_f32: np.ndarray) -> float:
        """Feed arbitrary float32 mono audio; returns latest Hey JARVIS probability (0..1)."""
        if not self.available or chunk_f32.size == 0:
            return 0.0

        with self._lock:
            self._raw_buf = np.concatenate([self._raw_buf, chunk_f32.astype(np.float32, copy=False)])
            # Process in 1280-sample (80ms) steps aligned with openWakeWord framing
            step = 1280
            max_score = 0.0
            while self._raw_buf.size >= step + 480:
                block = self._raw_buf[: step + 480]
                self._raw_buf = self._raw_buf[step:]
                int16_scaled = np.clip(block * 32767.0, -32768.0, 32767.0).astype(np.float32)
                mel_out = self._mel_sess.run(None, {"input": int16_scaled[None, :]})[0].squeeze()
                mel_norm = (mel_out / 10.0) + 2.0
                if mel_norm.ndim == 1:
                    mel_norm = mel_norm[None, :]
                # Append first 8 mel frames (~80ms) cleanly
                for row in mel_norm[:8]:
                    self._mel_ring.append(row)

                if len(self._mel_ring) >= 76:
                    mel_arr = np.stack(list(self._mel_ring), axis=0)
                    win = mel_arr[-76:][None, :, :, None].astype(np.float32)
                    emb = self._emb_sess.run(None, {"input_1": win})[0].squeeze()
                    self._emb_ring.append(emb)
                    if len(self._emb_ring) >= 16:
                        feat = np.stack(list(self._emb_ring)[-16:], axis=0)[None, :, :].astype(np.float32)
                        sc = float(self._ww_sess.run(None, {"x.1": feat})[0][0][0])
                        if sc > max_score:
                            max_score = sc
            return max_score


class WakeWordListener:
    """
    Hybrid lightweight CPU wake-word detector:
      1. OpenWakeWord ONNX ('Hey JARVIS') running continuously with minimal CPU.
      2. VAD-gated isolated short-burst check with CPU Whisper tiny for bare 'JARVIS' / 'Wake up'
         so continuous background conversations & TV chatter do not cause false activations.
    """

    def __init__(
        self,
        settings: SettingsManager,
        recognizer: SpeechRecognizer,
        on_wake: Callable[..., None],
    ) -> None:
        self.settings = settings
        self.recognizer = recognizer
        self.on_wake = on_wake
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.paused = False

        self.vad = VoiceActivityDetector(
            sample_rate=16000,
            energy_threshold=float(settings.get("voice.silence_threshold", 0.015)),
        )
        self.oww = OpenWakeWordOnnx()

        # Lazy lightweight CPU Whisper tiny verifier ONLY for isolated short bursts (never evicts GPU small)
        self._tiny_model: Any = None
        self._tiny_lock = threading.Lock()
        self._burst_executor: ThreadPoolExecutor | None = None
        self._burst_inflight = threading.Lock()

        self._ring: deque[np.ndarray] = deque(maxlen=60)  # ~1.92s of 32ms frames
        self._burst_frames: list[np.ndarray] = []
        self._in_speech = False
        self._silence_run_sec = 1.0
        self._speech_run_sec = 0.0
        self._last_wake_ts = 0.0
        self._burst_checked = False

    def reset_buffers(self) -> None:
        self._ring.clear()
        self._burst_frames.clear()
        self._in_speech = False
        self._silence_run_sec = 1.0
        self._speech_run_sec = 0.0
        self._burst_checked = False
        self.oww.reset()
        self.vad.reset_state()

    def _transcribe_short_burst_cpu(self, clip: np.ndarray) -> str:
        """Run isolated-burst verification strictly on CPU tiny (or fake/stub recognizer in tests)."""
        if not isinstance(self.recognizer, SpeechRecognizer):
            res = self.recognizer.transcribe(clip, sample_rate=16000)
            return res.text.strip() if res.ok else ""

        try:
            from faster_whisper import WhisperModel

            with self._tiny_lock:
                if self._tiny_model is None:
                    self._tiny_model = WhisperModel("tiny", device="cpu", compute_type="int8")
                segments, _ = self._tiny_model.transcribe(
                    clip,
                    language="en",
                    vad_filter=False,
                    beam_size=1,
                    initial_prompt="Hey Jarvis. Jarvis. Wake up.",
                )
                return " ".join(s.text.strip() for s in segments).strip()
        except Exception as exc:
            logger.debug("Wake burst CPU tiny error (%s); skipping.", exc)
            return ""

    @staticmethod
    def matches_wake_phrase(text: str, custom_wake: str = "jarvis") -> tuple[bool, str]:
        cleaned = (text or "").strip()
        if not cleaned:
            return False, ""
        low = cleaned.lower()
        custom = (custom_wake or "jarvis").strip().lower()
        matched = bool(WAKE_PHRASE_RE.search(low)) or (custom != "jarvis" and custom in low)
        if not matched:
            return False, ""
        trailing = STRIP_WAKE_RE.sub("", cleaned).strip(" ,.!?")
        if custom != "jarvis" and custom in low and not trailing:
            trailing = re.sub(rf"^\s*{re.escape(custom)}\b[,.:;\-\s]*", "", cleaned, flags=re.I).strip(" ,.!?")
        return True, trailing

    def _dispatch_wake(self, hit: WakeHit) -> None:
        if self.paused or self._stop.is_set():
            return
        try:
            sig = inspect.signature(self.on_wake)
            accepts_arg = any(
                p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD, p.VAR_POSITIONAL)
                for p in sig.parameters.values()
            )
        except Exception:
            accepts_arg = True
        if accepts_arg:
            self.on_wake(hit)
        else:
            self.on_wake()

    def _verify_burst_async(self, clip: np.ndarray, custom_wake: str) -> None:
        if not self._burst_inflight.acquire(blocking=False):
            return
        try:
            transcript = self._transcribe_short_burst_cpu(clip)
            matched, trailing = self.matches_wake_phrase(transcript, custom_wake)
            if matched and not self.paused and not self._stop.is_set():
                self._last_wake_ts = time.monotonic()
                self.reset_buffers()
                self._dispatch_wake(WakeHit(wake_type="bare_jarvis", score=0.9, inline_command=trailing))
        finally:
            self._burst_inflight.release()

    def process_frame(self, frame_512: np.ndarray, async_burst: bool = False) -> WakeHit | None:
        """
        Evaluate a single 512-sample (32ms) frame @ 16kHz on CPU.
        Returns WakeHit when triggered, otherwise None.
        When `async_burst=True`, Whisper tiny bare-wake verification runs off the capture thread
        and triggers `self.on_wake(hit)` asynchronously if matched.
        """
        if self.paused:
            return None
        now = time.monotonic()
        if now - self._last_wake_ts < 1.8:
            return None

        self._ring.append(frame_512.copy())
        is_sp, prob, rms = self.vad.process_frame(frame_512)
        frame_sec = frame_512.size / 16000.0

        # Track isolated speech burst state
        if is_sp:
            if not self._in_speech:
                # Only start clean burst tracking if preceded by silence >= 0.35s
                self._in_speech = True
                self._burst_frames = list(self._ring)[-10:]  # ~320ms pre-roll
                self._speech_run_sec = frame_sec
                self._burst_checked = False
            else:
                self._burst_frames.append(frame_512.copy())
                self._speech_run_sec += frame_sec
            self._silence_run_sec = 0.0
        else:
            self._silence_run_sec += frame_sec
            if self._in_speech:
                self._burst_frames.append(frame_512.copy())

        # 1. Fast low-CPU OpenWakeWord ONNX check ("Hey JARVIS")
        if self.oww.available:
            ww_thresh = float(self.settings.get("voice.wake_word_threshold", 0.48))
            score = self.oww.feed_audio(frame_512)
            if score >= ww_thresh and (is_sp or self._speech_run_sec >= 0.2 or rms >= self.vad.noise_floor * 1.8):
                self._last_wake_ts = now
                self.reset_buffers()
                return WakeHit(wake_type="hey_jarvis", score=score)

        # 2. Isolated short burst bare "JARVIS" / "Wake up" check (rejects continuous TV chatter >2.4s)
        bare_enabled = bool(self.settings.get("voice.bare_wake_enabled", True))
        if bare_enabled and self._in_speech and not self._burst_checked:
            if self._speech_run_sec > 2.4:
                # Continuous conversation / TV speech: mark checked without invoking Whisper repeatedly
                self._burst_checked = True
            elif self._silence_run_sec >= 0.32 and 0.30 <= self._speech_run_sec <= 2.2:
                self._burst_checked = True
                clip = np.concatenate(self._burst_frames).astype(np.float32)
                custom_wake = str(self.settings.get("voice.wake_word", "jarvis"))
                if async_burst and not self._stop.is_set():
                    if self._burst_executor is None:
                        self._burst_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="WakeBurst")
                    self._burst_executor.submit(self._verify_burst_async, clip, custom_wake)
                else:
                    transcript = self._transcribe_short_burst_cpu(clip)
                    matched, trailing = self.matches_wake_phrase(transcript, custom_wake)
                    if matched:
                        self._last_wake_ts = now
                        self.reset_buffers()
                        return WakeHit(wake_type="bare_jarvis", score=0.9, inline_command=trailing)

        if self._in_speech and self._silence_run_sec >= 0.55:
            self._in_speech = False
            self._burst_frames.clear()
            self._speech_run_sec = 0.0
            self._burst_checked = False

        return None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="WakeWordListener")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        t = self._thread
        if t and t.is_alive():
            t.join(timeout=1.5)
        self._thread = None
        ex = self._burst_executor
        self._burst_executor = None
        if ex is not None:
            try:
                ex.shutdown(wait=False, cancel_futures=True)
            except Exception:
                pass

    def _loop(self) -> None:
        sr = 16000
        frame_samples = 512
        while not self._stop.is_set():
            if self.paused or not self.settings.get("voice.wake_word_enabled", True):
                self._stop.wait(0.35)
                continue
            try:
                with sd.InputStream(samplerate=sr, channels=1, dtype="float32", blocksize=frame_samples) as stream:
                    while (
                        not self._stop.is_set()
                        and not self.paused
                        and self.settings.get("voice.wake_word_enabled", True)
                    ):
                        data, _ = stream.read(frame_samples)
                        hit = self.process_frame(data.reshape(-1).copy(), async_burst=True)
                        if hit is not None:
                            self._dispatch_wake(hit)
                            self._stop.wait(1.0)
            except Exception as exc:
                logger.debug("WakeWordListener error: %s", exc)
                self._stop.wait(2.0)
