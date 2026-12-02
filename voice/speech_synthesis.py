"""Permanent unified Telugu + Indian English Text-to-Speech engine using te-IN-MohanNeural."""

from __future__ import annotations

import asyncio
import logging
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable

import numpy as np
import sounddevice as sd

from config.settings import SettingsManager

logger = logging.getLogger("jarvis.tts")

PERMANENT_VOICE_ID = "te-IN-MohanNeural"
PERMANENT_VOICE_LABEL = "Telugu-English Male (te-IN-MohanNeural)"
PERMANENT_TTS_ENGINE = "edge_tts"
LEGACY_REMOVED_VOICE_KEYS = ("english_voice", "edge_english_voice", "telugu_voice", "edge_telugu_voice")


class SpeechSynthesizer:
    """
    Unified single-voice TTS permanently locked to Telugu-English Male (`te-IN-MohanNeural`),
    with ~32ms interruptible chunk playback, acoustic echo telemetry, and honest error reporting
    (never silently falling back to another male or female voice).
    """

    PREFERRED_VOICE_ID = PERMANENT_VOICE_ID
    PREFERRED_VOICE_LABEL = PERMANENT_VOICE_LABEL

    def __init__(self, settings: SettingsManager, gpu_manager=None) -> None:
        self.settings = settings
        self.gpu_manager = gpu_manager
        self._lock = threading.Lock()
        self._seq_lock = threading.Lock()
        self._speak_seq = 0
        self._cancel_seq = 0
        self._speaking = False
        self._cancel_flag = threading.Event()
        self._async_thread: threading.Thread | None = None
        self.active_voice_id: str = PERMANENT_VOICE_ID
        self.last_voice_used: str = ""
        self.last_error: str = ""
        self._last_attempt_error: str = ""
        self.error_callback: Callable[[str], None] | None = None

        # Real-time playback echo telemetry for safe barge-in / anti-self-triggering
        self.current_output_rms: float = 0.0
        self.last_spoken_end_ts: float = 0.0
        self.last_spoken_text: str = ""

        self.enforce_permanent_voice_config(persist=False)

    def enforce_permanent_voice_config(self, persist: bool = False) -> str:
        """Ensure configuration is locked to the permanent voice and strip removed legacy voice keys."""
        voice_section = self.settings.data.get("voice")
        if isinstance(voice_section, dict):
            for old_key in LEGACY_REMOVED_VOICE_KEYS:
                voice_section.pop(old_key, None)
        self.settings.set("voice.tts_engine", PERMANENT_TTS_ENGINE, persist=False)
        self.settings.set("voice.primary_voice", PERMANENT_VOICE_ID, persist=False)
        self.settings.set("voice.voice_display_name", PERMANENT_VOICE_LABEL, persist=persist)
        self.active_voice_id = PERMANENT_VOICE_ID
        return PERMANENT_VOICE_ID

    def get_active_voice(self) -> str:
        """Always return the sole permanent JARVIS voice ID."""
        return PERMANENT_VOICE_ID

    @property
    def is_speaking(self) -> bool:
        return self._speaking

    def stop_speaking(self) -> None:
        with self._seq_lock:
            self._cancel_seq = self._speak_seq
        was_speaking = self._speaking
        self._cancel_flag.set()
        self.current_output_rms = 0.0
        if was_speaking:
            try:
                sd.stop()
            except Exception:
                pass

    def _play_pcm_cancellable(self, pcm: np.ndarray, sample_rate: int) -> bool:
        """Play float32 mono PCM in ~30ms chunks so barge-in stops audio cleanly in <35ms."""
        if pcm.size == 0 or self._cancel_flag.is_set():
            return False

        audio = np.clip(pcm.astype(np.float32, copy=False).reshape(-1, 1), -1.0, 1.0)
        chunk_frames = max(512, int(sample_rate * 0.032))
        idx = 0
        completed = True
        try:
            with sd.OutputStream(samplerate=sample_rate, channels=1, dtype="float32") as stream:
                while idx < len(audio):
                    if self._cancel_flag.is_set():
                        completed = False
                        break
                    end = min(len(audio), idx + chunk_frames)
                    blk = audio[idx:end]
                    self.current_output_rms = float(np.sqrt(np.mean(np.square(blk))))
                    stream.write(blk)
                    idx = end
        except Exception as exc:
            logger.debug("Chunked OutputStream fallback (%s); trying sd.play.", exc)
            try:
                if not self._cancel_flag.is_set():
                    self.current_output_rms = float(np.sqrt(np.mean(np.square(audio))))
                    sd.play(audio.reshape(-1), samplerate=sample_rate)
                    sd.wait()
            except Exception:
                completed = False
        finally:
            self.current_output_rms = 0.0
        return completed and not self._cancel_flag.is_set()

    @staticmethod
    def list_windows_voices() -> list[str]:
        ps_winrt = (
            "Add-Type -AssemblyName System.Runtime.WindowsRuntime; "
            "[Windows.Media.SpeechSynthesis.SpeechSynthesizer, Windows.Media.SpeechSynthesis, ContentType=WindowsRuntime] | Out-Null; "
            "[Windows.Media.SpeechSynthesis.SpeechSynthesizer]::AllVoices | ForEach-Object { $_.DisplayName }"
        )
        try:
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps_winrt],
                capture_output=True,
                text=True,
                timeout=6,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if proc.returncode == 0:
                voices = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
                if voices:
                    return voices
        except Exception:
            pass

        ps = (
            "Add-Type -AssemblyName System.Speech; "
            "(New-Object System.Speech.Synthesis.SpeechSynthesizer).GetInstalledVoices() | "
            "ForEach-Object { $_.VoiceInfo.Name }"
        )
        try:
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps],
                capture_output=True,
                text=True,
                timeout=5,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if proc.returncode == 0:
                return [line.strip() for line in proc.stdout.splitlines() if line.strip()]
        except Exception:
            pass
        return []

    def _emit_error(self, message: str) -> None:
        self.last_error = message
        logger.warning(message)
        if self.error_callback is not None:
            try:
                self.error_callback(message)
            except Exception:
                pass

    def synthesize_audio_chunks(self, text: str, voice: str = PERMANENT_VOICE_ID, rate: float = 1.0, volume: float = 0.9) -> tuple[np.ndarray | None, int]:
        """Synthesize `text` via Edge-TTS using ONLY the permanent voice, returning `(pcm, sample_rate)`."""
        import edge_tts

        rate_pct = int(round((rate - 1.0) * 100))
        rate_str = f"{rate_pct:+d}%"
        vol_pct = int(round((volume - 1.0) * 100))
        vol_str = f"{vol_pct:+d}%"

        with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as tmp:
            tmp_path = Path(tmp.name)

        async def _gen():
            comm = edge_tts.Communicate(text, voice=voice, rate=rate_str, volume=vol_str)
            await asyncio.wait_for(comm.save(str(tmp_path)), timeout=15.0)

        try:
            asyncio.run(_gen())
            if self._cancel_flag.is_set() or not tmp_path.exists() or tmp_path.stat().st_size == 0:
                return None, 24000

            import av

            container = av.open(str(tmp_path))
            try:
                pcm_chunks: list[np.ndarray] = []
                sr = 24000
                for frame in container.decode(audio=0):
                    sr = frame.sample_rate
                    arr = frame.to_ndarray()
                    if arr.ndim > 1:
                        arr = arr[0]
                    if arr.dtype == np.int16:
                        arr = arr.astype(np.float32) / 32768.0
                    else:
                        arr = arr.astype(np.float32)
                    pcm_chunks.append(arr)
            finally:
                container.close()
            if not pcm_chunks:
                return None, sr
            return np.concatenate(pcm_chunks), sr
        finally:
            tmp_path.unlink(missing_ok=True)

    def _speak_edge_tts(self, text: str, voice: str, rate: float, volume: float) -> bool:
        self._last_attempt_error = ""
        try:
            pcm, sr = self.synthesize_audio_chunks(text, voice=voice, rate=rate, volume=volume)
            if pcm is not None and pcm.size > 0 and not self._cancel_flag.is_set():
                return self._play_pcm_cancellable(pcm, sr)
        except Exception as exc:
            self._last_attempt_error = str(exc)
            logger.debug("Edge-TTS attempt failed for voice '%s': %s", voice, exc)
        return False

    def speak(self, text: str, blocking: bool = True, _req_seq: int | None = None) -> None:
        if not self.settings.get("voice.tts_enabled", True) or not text.strip():
            return
        if not blocking:
            with self._seq_lock:
                self._speak_seq += 1
                seq = self._speak_seq
            self._async_thread = threading.Thread(
                target=self.speak,
                args=(text, True, seq),
                daemon=True,
                name="JarvisTTS",
            )
            self._async_thread.start()
            return

        with self._seq_lock:
            if _req_seq is None:
                self._speak_seq += 1
                seq = self._speak_seq
            else:
                seq = _req_seq

        with self._lock:
            with self._seq_lock:
                if self._cancel_seq >= seq:
                    return
            self._cancel_flag.clear()
            self._speaking = True
            self.last_error = ""
            self._last_attempt_error = ""
            self.last_spoken_text = text.strip()
            if self.gpu_manager is not None:
                self.gpu_manager.set_ai_task("TTS (Speech)", "CPU")
            try:
                rate = float(self.settings.get("voice.speech_rate", 1.0))
                volume = float(self.settings.get("voice.volume", 0.9))
                voice_id = self.get_active_voice()

                ok = False
                for attempt in range(2):
                    if self._cancel_flag.is_set():
                        break
                    if self._speak_edge_tts(text, voice_id, rate, volume):
                        self.last_voice_used = voice_id
                        ok = True
                        break
                    if attempt == 0 and not self._cancel_flag.is_set():
                        time.sleep(0.2)

                if not ok and not self._cancel_flag.is_set():
                    detail = f" ({self._last_attempt_error})" if self._last_attempt_error else ""
                    self._emit_error(
                        f"Voice output failed: preferred voice '{voice_id}' could not synthesize speech{detail} "
                        "(check internet/Edge-TTS availability; alternate voices are disabled)."
                    )
            finally:
                self.current_output_rms = 0.0
                self.last_spoken_end_ts = time.monotonic()
                self._speaking = False
                if self.gpu_manager is not None:
                    self.gpu_manager.set_ai_task("Idle")

    def synthesize_to_wav(self, text: str, out_path: Path, voice_name: str = PERMANENT_VOICE_ID) -> bool:
        """Synthesize audio directly to a WAV file using the permanent JARVIS voice for testing."""
        import wave

        try:
            pcm, sr = self.synthesize_audio_chunks(text, voice=PERMANENT_VOICE_ID)
            if pcm is None or pcm.size == 0:
                return False
            int16_pcm = (np.clip(pcm, -1.0, 1.0) * 32767.0).astype(np.int16)
            with wave.open(str(out_path), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(sr)
                wf.writeframes(int16_pcm.tobytes())
            return out_path.exists() and out_path.stat().st_size > 44
        except Exception as exc:
            logger.warning("synthesize_to_wav failed: %s", exc)
            return False
