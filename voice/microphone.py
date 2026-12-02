"""Thread-safe single-stream 16kHz microphone hub with PTT, VAD capture, mute, and recovery."""

from __future__ import annotations

import logging
import queue
import threading
import time
from typing import Callable

import numpy as np
import sounddevice as sd

from voice.vad import VoiceActivityDetector, compute_waveform_bars

logger = logging.getLogger("jarvis.mic")


class MicrophoneRecorder:
    """
    Single shared 16kHz mono microphone capture hub using sounddevice.
    Prevents multiple competing InputStreams on Windows WASAPI/DirectSound while supporting
    continuous hands-free monitoring, Push-to-Talk, and single-utterance capture.
    """

    def __init__(self, sample_rate: int = 16000, frame_samples: int = 512) -> None:
        self.sample_rate = sample_rate
        self.frame_samples = frame_samples
        self._muted = False
        self.device_error: str = ""

        self._recording = False
        self._frames: list[np.ndarray] = []
        self._stream: sd.InputStream | None = None
        self._lock = threading.RLock()

        # Shared continuous stream state
        self._shared_running = False
        self._shared_stop = threading.Event()
        self._shared_thread: threading.Thread | None = None
        self._subscribers: list[Callable[[np.ndarray], None]] = []

        self.level_callback: Callable[[float], None] | None = None
        self.waveform_callback: Callable[[list[float]], None] | None = None
        self.error_callback: Callable[[str], None] | None = None
        self.recovery_callback: Callable[[], None] | None = None

    @property
    def muted(self) -> bool:
        with self._lock:
            return self._muted

    @muted.setter
    def muted(self, value: bool) -> None:
        with self._lock:
            self._muted = bool(value)

    @staticmethod
    def list_input_devices() -> list[dict]:
        devices = []
        try:
            for idx, dev in enumerate(sd.query_devices()):
                if dev.get("max_input_channels", 0) > 0:
                    devices.append({"index": idx, "name": dev.get("name", f"Mic {idx}")})
        except Exception as exc:
            logger.debug("Device enumeration error: %s", exc)
        return devices

    @staticmethod
    def has_input_device() -> bool:
        return len(MicrophoneRecorder.list_input_devices()) > 0

    @property
    def is_stream_active(self) -> bool:
        return self._shared_running and not self.muted and not self.device_error

    def subscribe_frames(self, cb: Callable[[np.ndarray], None]) -> None:
        with self._lock:
            if cb not in self._subscribers:
                self._subscribers.append(cb)

    def unsubscribe_frames(self, cb: Callable[[np.ndarray], None]) -> None:
        with self._lock:
            if cb in self._subscribers:
                self._subscribers.remove(cb)

    def _dispatch_frame(self, arr: np.ndarray) -> None:
        if self.muted:
            rms = 0.0
            if self.level_callback:
                self.level_callback(0.0)
            if self.waveform_callback:
                self.waveform_callback([0.0] * 16)
            return

        rms = float(np.sqrt(np.mean(np.square(arr)))) if arr.size else 0.0
        if self.level_callback:
            try:
                self.level_callback(min(1.0, rms * 10.0))
            except Exception:
                pass
        if self.waveform_callback:
            try:
                self.waveform_callback(compute_waveform_bars(arr, 16))
            except Exception:
                pass

        with self._lock:
            if self._recording:
                self._frames.append(arr.copy())
            subs = list(self._subscribers)

        for cb in subs:
            try:
                cb(arr)
            except Exception as exc:
                logger.debug("Mic subscriber error: %s", exc)

    def start_shared_stream(self) -> bool:
        """Start the single persistent microphone pump thread (auto-recovers on disconnection)."""
        with self._lock:
            if self._shared_thread and self._shared_thread.is_alive():
                return True
            self._shared_stop.clear()
            self._shared_thread = threading.Thread(
                target=self._shared_loop,
                daemon=True,
                name="SharedMicStream",
            )
            self._shared_thread.start()
            return True

    def stop_shared_stream(self) -> None:
        self._shared_stop.set()
        self._shared_running = False
        with self._lock:
            t = self._shared_thread
        if t and t.is_alive():
            t.join(timeout=1.5)
        with self._lock:
            if t is None or not t.is_alive():
                self._shared_thread = None

    def _shared_loop(self) -> None:
        retry_delay = 1.0
        while not self._shared_stop.is_set():
            if self.muted:
                self._shared_running = False
                if self.level_callback:
                    self.level_callback(0.0)
                if self.waveform_callback:
                    self.waveform_callback([0.0] * 16)
                self._shared_stop.wait(0.25)
                continue

            try:
                with sd.InputStream(
                    samplerate=self.sample_rate,
                    channels=1,
                    dtype="float32",
                    blocksize=self.frame_samples,
                ) as stream:
                    had_error = bool(self.device_error)
                    if had_error:
                        self.device_error = ""
                    self._shared_running = True
                    if had_error and self.recovery_callback:
                        try:
                            self.recovery_callback()
                        except Exception:
                            pass
                    retry_delay = 1.0
                    while not self._shared_stop.is_set() and not self.muted:
                        data, overflowed = stream.read(self.frame_samples)
                        if overflowed:
                            logger.debug("Microphone input overflow detected.")
                        arr = data.reshape(-1).copy()
                        self._dispatch_frame(arr)
            except Exception as exc:
                self._shared_running = False
                msg = f"Microphone error or disconnected: {exc}"
                if msg != self.device_error:
                    self.device_error = msg
                    logger.warning("%s", msg)
                    if self.error_callback:
                        try:
                            self.error_callback(msg)
                        except Exception:
                            pass
                self._shared_stop.wait(retry_delay)
                retry_delay = min(5.0, retry_delay * 1.5)
        self._shared_running = False

    def set_muted(self, muted: bool) -> None:
        self.muted = muted
        if muted:
            with self._lock:
                if self._recording:
                    self.stop_recording()
                self._frames.clear()
            if self.level_callback:
                self.level_callback(0.0)
            if self.waveform_callback:
                self.waveform_callback([0.0] * 16)

    def start_recording(self) -> bool:
        if self.muted:
            return False
        with self._lock:
            if self._recording:
                return True
            self._frames = []
            self._recording = True
            # If the shared stream thread is running or starting up, wait briefly to avoid opening a second stream
            if not self._shared_running and self._shared_thread and self._shared_thread.is_alive():
                for _ in range(6):
                    if self._shared_running or self.device_error:
                        break
                    time.sleep(0.05)
            if self._shared_running:
                return True

            def _callback(indata, frames, time_info, status):
                if status:
                    logger.debug("Audio input status: %s", status)
                with self._lock:
                    if self._recording and not self._muted:
                        chunk = indata.copy().reshape(-1)
                        self._frames.append(chunk)
                    else:
                        chunk = None
                if chunk is not None:
                    rms = float(np.sqrt(np.mean(np.square(chunk))))
                    if self.level_callback:
                        self.level_callback(min(1.0, rms * 10.0))
                    if self.waveform_callback:
                        self.waveform_callback(compute_waveform_bars(chunk, 16))

            try:
                self._stream = sd.InputStream(
                    samplerate=self.sample_rate,
                    channels=1,
                    dtype="float32",
                    callback=_callback,
                    blocksize=self.frame_samples,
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
            out = np.concatenate(self._frames).astype(np.float32)
            self._frames = []
            return out

    def record_utterance(
        self,
        max_seconds: float = 12.0,
        silence_threshold: float = 0.015,
        silence_duration: float = 1.2,
        stop_event: threading.Event | None = None,
    ) -> np.ndarray:
        """Record until speech ends (VAD after voice) or max_seconds without competing streams."""
        if self.muted:
            return np.array([], dtype=np.float32)

        vad = VoiceActivityDetector(
            sample_rate=self.sample_rate,
            energy_threshold=silence_threshold,
        )
        from voice.vad import UtteranceAccumulator

        acc = UtteranceAccumulator(
            sample_rate=self.sample_rate,
            frame_samples=self.frame_samples,
            silence_duration_sec=silence_duration,
            max_duration_sec=max_seconds,
            no_speech_timeout_sec=min(6.0, max_seconds),
        )

        # Piggyback on shared stream if active
        if self._shared_running:
            q: queue.Queue[np.ndarray] = queue.Queue(maxsize=120)

            def _on_frame(frame: np.ndarray) -> None:
                try:
                    q.put_nowait(frame)
                except queue.Full:
                    pass

            self.subscribe_frames(_on_frame)
            try:
                deadline = time.monotonic() + max_seconds + 0.5
                while time.monotonic() < deadline and not self.muted:
                    if stop_event and stop_event.is_set():
                        break
                    if not self._shared_running and q.empty():
                        break
                    try:
                        frame = q.get(timeout=0.25)
                    except queue.Empty:
                        continue
                    is_sp, _, _ = vad.process_frame(frame)
                    if acc.feed(frame, is_sp):
                        break
                return acc.audio()
            finally:
                self.unsubscribe_frames(_on_frame)

        # Standalone stream fallback when shared stream is off
        try:
            with sd.InputStream(
                samplerate=self.sample_rate,
                channels=1,
                dtype="float32",
                blocksize=self.frame_samples,
            ) as stream:
                deadline = time.monotonic() + max_seconds
                while time.monotonic() < deadline:
                    if self.muted or (stop_event and stop_event.is_set()):
                        break
                    data, _ = stream.read(self.frame_samples)
                    arr = data.reshape(-1).copy()
                    rms = float(np.sqrt(np.mean(np.square(arr))))
                    if self.level_callback:
                        self.level_callback(min(1.0, rms * 10.0))
                    if self.waveform_callback:
                        self.waveform_callback(compute_waveform_bars(arr, 16))
                    is_sp, _, _ = vad.process_frame(arr)
                    if acc.feed(arr, is_sp):
                        break
        except Exception as exc:
            logger.error("Microphone capture error: %s", exc)
            return np.array([], dtype=np.float32)

        return acc.audio()
