"""Local multilingual speech-to-text using Faster-Whisper with CUDA GPU acceleration and CPU fallback."""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from typing import Any

import numpy as np

from config.settings import SettingsManager

logger = logging.getLogger("jarvis.stt")


@dataclass
class TranscriptionResult:
    ok: bool
    text: str
    language: str = ""
    confidence: float = 0.0
    error: str = ""
    device_used: str = ""


class SpeechRecognizer:
    """Lazy-loaded Faster-Whisper speech recognizer with RTX 3050 CUDA support and automatic CPU fallback."""

    def __init__(self, settings: SettingsManager, gpu_manager=None) -> None:
        self.settings = settings
        self.gpu_manager = gpu_manager
        self._lock = threading.RLock()
        self._model: Any = None
        self._loaded_size: str = ""
        self._loaded_device: str = ""
        self._loaded_compute: str = ""

    def _resolve_target_device(self) -> tuple[str, str]:
        pref = str(self.settings.get("voice.stt_device", "auto")).lower()
        global_pref = str(self.settings.get("ai.compute_device", "auto")).lower()
        compute_pref = str(self.settings.get("voice.stt_compute_type", "auto")).lower()

        if global_pref == "cpu" or pref == "cpu":
            device = "cpu"
        elif pref == "cuda":
            device = "cuda"
        elif self.gpu_manager is not None:
            device = "cuda" if self.gpu_manager.should_use_gpu("stt") else "cpu"
        else:
            try:
                import ctranslate2
                device = "cuda" if ctranslate2.get_cuda_device_count() > 0 else "cpu"
            except Exception:
                device = "cpu"

        if compute_pref == "auto":
            compute_type = "int8_float16" if device == "cuda" else "int8"
        else:
            compute_type = compute_pref
        return device, compute_type

    def _load_model(self, model_size: str, device: str, compute_type: str) -> Any:
        from faster_whisper import WhisperModel

        with self._lock:
            if device == "cuda" and self.gpu_manager is not None:
                self.gpu_manager.register_local_cuda_dlls()

            model = WhisperModel(model_size, device=device, compute_type=compute_type)
            self._model = model
            self._loaded_size = model_size
            self._loaded_device = device
            self._loaded_compute = compute_type
            return model

    def _ensure_model(self) -> Any:
        with self._lock:
            model_size = str(self.settings.get("voice.stt_model", "small"))
            device, compute_type = self._resolve_target_device()

            if (
                self._model is not None
                and self._loaded_size == model_size
                and self._loaded_device == device
                and self._loaded_compute == compute_type
            ):
                return self._model

            try:
                return self._load_model(model_size, device, compute_type)
            except Exception as exc:
                if device == "cuda":
                    if self.gpu_manager is not None:
                        self.gpu_manager.report_fallback(
                            "stt",
                            "Whisper CUDA initialization failed; using CPU.",
                            str(exc),
                        )
                    else:
                        logger.warning("CUDA Whisper load failed (%s); falling back to CPU int8.", exc)
                    return self._load_model(model_size, "cpu", "int8")
                raise

    def unload(self) -> None:
        with self._lock:
            self._model = None
            self._loaded_size = ""
            self._loaded_device = ""
            self._loaded_compute = ""

    def reset_for_gpu_retry(self) -> None:
        """Unload cached model so the next transcription retries GPU after dependency/settings updates."""
        self.unload()

    def _run_transcribe(self, model: Any, audio: np.ndarray) -> TranscriptionResult:
        lang_mode = self.settings.get("voice.language_mode", "telugu_english_mix")
        lang_hint = "en" if lang_mode == "english" else ("te" if lang_mode == "telugu" else None)

        segments, info = model.transcribe(
            audio,
            language=lang_hint,
            vad_filter=False,
            beam_size=3,
            condition_on_previous_text=False,
            no_speech_threshold=0.6,
            log_prob_threshold=-1.0,
            initial_prompt=(
                "Jarvis, Hey Jarvis, Brave, Edge, Downloads, Desktop, Project X, Python, "
                "cheyyi, unnayo, cheppu, repu, morning, search cheyyi, open cheyyi, go to sleep."
            ),
        )
        text = " ".join(seg.text.strip() for seg in segments).strip()
        return TranscriptionResult(
            ok=bool(text),
            text=text,
            language=getattr(info, "language", "") or "",
            confidence=float(getattr(info, "language_probability", 0.0) or 0.0),
            error="" if text else "No speech recognized.",
            device_used=self._loaded_device.upper() or "CPU",
        )

    def transcribe(self, audio: np.ndarray, sample_rate: int = 16000) -> TranscriptionResult:
        if sample_rate <= 0:
            return TranscriptionResult(ok=False, text="", error="Invalid sample rate.")
        if audio.size < int(sample_rate * 0.25):
            return TranscriptionResult(ok=False, text="", error="Audio too short or silent.")
        rms = float(np.sqrt(np.mean(np.square(audio))))
        if rms < 0.0025:
            return TranscriptionResult(ok=False, text="", error="No speech detected (silent audio).")

        audio_16k = audio.astype(np.float32, copy=False).reshape(-1)
        if sample_rate != 16000:
            target_len = max(1, int(round(audio_16k.size * 16000.0 / float(sample_rate))))
            x_old = np.linspace(0.0, 1.0, num=audio_16k.size, endpoint=False)
            x_new = np.linspace(0.0, 1.0, num=target_len, endpoint=False)
            audio_16k = np.interp(x_new, x_old, audio_16k).astype(np.float32)

        model_size = str(self.settings.get("voice.stt_model", "small"))
        with self._lock:
            try:
                model = self._ensure_model()
                if self.gpu_manager is not None:
                    self.gpu_manager.set_ai_task("STT (Whisper)", self._loaded_device.upper())
                try:
                    res = self._run_transcribe(model, audio_16k)
                    if self.gpu_manager is not None:
                        label = "GPU (CUDA)" if self._loaded_device == "cuda" else "CPU"
                        self.gpu_manager.report_gpu_success("stt", label)
                    return res
                except Exception as exc:
                    # Runtime CUDA error (e.g. missing cublas64_12.dll / cudnn64_9.dll during inference)
                    if self._loaded_device == "cuda":
                        if self.gpu_manager is not None:
                            self.gpu_manager.report_fallback(
                                "stt",
                                "Whisper CUDA runtime error; switched to CPU fallback.",
                                str(exc),
                            )
                        else:
                            logger.warning("CUDA Whisper transcribe failed (%s); falling back to CPU int8.", exc)
                        self.unload()
                        cpu_model = self._load_model(model_size, "cpu", "int8")
                        if self.gpu_manager is not None:
                            self.gpu_manager.set_ai_task("STT (Whisper)", "CPU")
                        return self._run_transcribe(cpu_model, audio_16k)
                    raise
            except Exception as exc:
                logger.error("STT transcription error: %s", exc)
                return TranscriptionResult(ok=False, text="", error=str(exc))
            finally:
                if self.gpu_manager is not None:
                    self.gpu_manager.set_ai_task("Idle")
