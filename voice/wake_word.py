"""Low-CPU energy-gated wake word detector."""

from __future__ import annotations

import logging
import threading
from typing import Callable

import numpy as np
import sounddevice as sd

from config.settings import SettingsManager
from voice.speech_recognition import SpeechRecognizer

logger = logging.getLogger("jarvis.wakeword")


class WakeWordListener:
    """Listens passively with negligible CPU by gating Whisper behind RMS energy detection."""

    def __init__(
        self,
        settings: SettingsManager,
        recognizer: SpeechRecognizer,
        on_wake: Callable[[], None],
    ) -> None:
        self.settings = settings
        self.recognizer = recognizer
        self.on_wake = on_wake
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.paused = False

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="WakeWordListener")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        sr = 16000
        window_samples = int(sr * 1.6)
        chunk_samples = int(sr * 0.2)
        ring: list[np.ndarray] = []

        while not self._stop.is_set():
            if self.paused or not self.settings.get("voice.wake_word_enabled", False):
                self._stop.wait(0.5)
                continue
            try:
                with sd.InputStream(samplerate=sr, channels=1, dtype="float32") as stream:
                    while not self._stop.is_set() and not self.paused and self.settings.get("voice.wake_word_enabled", False):
                        data, _ = stream.read(chunk_samples)
                        arr = data.reshape(-1).copy()
                        ring.append(arr)
                        if len(ring) > 8:
                            ring.pop(0)

                        rms = float(np.sqrt(np.mean(np.square(arr))))
                        threshold = float(self.settings.get("voice.silence_threshold", 0.015)) * 1.5
                        if rms >= threshold and len(ring) >= 4:
                            clip = np.concatenate(ring)[-window_samples:]
                            res = self.recognizer.transcribe(clip, sample_rate=sr)
                            wake = str(self.settings.get("voice.wake_word", "jarvis")).lower().strip()
                            if res.ok and wake in res.text.lower():
                                ring.clear()
                                self.on_wake()
                                self._stop.wait(1.5)
            except Exception as exc:
                logger.debug("WakeWordListener error: %s", exc)
                self._stop.wait(2.0)
