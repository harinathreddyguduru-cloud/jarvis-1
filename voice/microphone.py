"""Microphone capture with push-to-talk, mute control, and RMS energy monitoring."""

from __future__ import annotations

import logging
import threading
from typing import Callable

import numpy as np
import sounddevice as sd

logger = logging.getLogger("jarvis.mic")


class MicrophoneRecorder:
    """Thread-safe 16kHz mono microphone capture using sounddevice."""

    def __init__(self, sample_rate: int = 16000) -> None:
        self.sample_rate = sample_rate
        self.muted = False
        self._recording = False
        self._frames: list[np.ndarray] = []
        self._stream: sd.InputStream | None = None
        self._lock = threading.Lock()
        self.level_callback: Callable[[float], None] | None = None

    @staticmethod
    def list_input_devices() -> list[dict]:
        devices = []
        for idx, dev in enumerate(sd.query_devices()):
            if dev.get("max_input_channels", 0) > 0:
                devices.append({"index": idx, "name": dev.get("name", f"Mic {idx}")})
        return devices

    def set_muted(self, muted: bool) -> None:
        self.muted = muted
        if muted and self._recording:
            self.stop_recording()

    def start_recording(self) -> bool:
        if self.muted:
            return False
        with self._lock:
            if self._recording:
                return True
            self._frames = []
            self._recording = True

            def _callback(indata, frames, time_info, status):
                if status:
                    logger.debug("Audio input status: %s", status)
                if self._recording and not self.muted:
                    chunk = indata.copy().reshape(-1)
                    self._frames.append(chunk)
                    if self.level_callback:
                        rms = float(np.sqrt(np.mean(np.square(chunk))))
                        self.level_callback(min(1.0, rms * 10.0))

            try:
                self._stream = sd.InputStream(
                    samplerate=self.sample_rate,
                    channels=1,
                    dtype="float32",
                    callback=_callback,
                    blocksize=1024,
                )
                self._stream.start()
                return True
            except Exception as exc:
                self._recording = False
                logger.error("Failed to open microphone stream: %s", exc)
                return False

    def stop_recording(self) -> np.ndarray:
        with self._lock:
            self._recording = False
            if self._stream is not None:
                try:
                    self._stream.stop()
                    self._stream.close()
                except Exception:
                    pass
                self._stream = None
            if not self._frames:
                return np.array([], dtype=np.float32)
            return np.concatenate(self._frames).astype(np.float32)

    def record_utterance(
        self,
        max_seconds: float = 10.0,
        silence_threshold: float = 0.015,
        silence_duration: float = 1.2,
        stop_event: threading.Event | None = None,
    ) -> np.ndarray:
        """Record until speech ends (silence after voice) or max_seconds."""
        if self.muted:
            return np.array([], dtype=np.float32)

        chunk_samples = int(self.sample_rate * 0.1)
        chunks: list[np.ndarray] = []
        heard_speech = False
        silent_time = 0.0
        elapsed = 0.0

        try:
            with sd.InputStream(samplerate=self.sample_rate, channels=1, dtype="float32") as stream:
                while elapsed < max_seconds:
                    if self.muted or (stop_event and stop_event.is_set()):
                        break
                    data, _ = stream.read(chunk_samples)
                    arr = data.reshape(-1).copy()
                    chunks.append(arr)
                    rms = float(np.sqrt(np.mean(np.square(arr))))
                    if self.level_callback:
                        self.level_callback(min(1.0, rms * 10.0))

                    if rms >= silence_threshold:
                        heard_speech = True
                        silent_time = 0.0
                    elif heard_speech:
                        silent_time += 0.1
                        if silent_time >= silence_duration:
                            break
                    elapsed += 0.1
        except Exception as exc:
            logger.error("Microphone capture error: %s", exc)
            return np.array([], dtype=np.float32)

        if not chunks or not heard_speech:
            return np.array([], dtype=np.float32)
        return np.concatenate(chunks).astype(np.float32)
