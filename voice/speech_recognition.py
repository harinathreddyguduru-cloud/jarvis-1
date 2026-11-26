"""Local multilingual speech-to-text using Faster-Whisper (Telugu + English)."""

from __future__ import annotations

import logging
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


class SpeechRecognizer:
    """Lazy-loaded Faster-Whisper speech recognizer optimized for RTX 3050 / CPU."""

    def __init__(self, settings: SettingsManager) -> None:
        self.settings = settings
        self._model: Any = None
        self._loaded_size: str = ""

    def _ensure_model(self) -> Any:
        model_size = self.settings.get("voice.stt_model", "small")
        if self._model is not None and self._loaded_size == model_size:
            return self._model

        from faster_whisper import WhisperModel

        device = self.settings.get("voice.stt_device", "auto")
        compute_type = self.settings.get("voice.stt_compute_type", "int8")
        if device == "auto":
            # CTranslate2 uses CUDA if cuBLAS/cuDNN DLLs exist, else safely falls back to CPU
            try:
                import ctranslate2
                device = "cuda" if ctranslate2.get_cuda_device_count() > 0 else "cpu"
            except Exception:
                device = "cpu"

        try:
            self._model = WhisperModel(model_size, device=device, compute_type=compute_type)
        except Exception as exc:
            if device == "cuda":
                logger.warning("CUDA Whisper load failed (%s); falling back to CPU int8.", exc)
                self._model = WhisperModel(model_size, device="cpu", compute_type="int8")
            else:
                raise
        self._loaded_size = model_size
        return self._model

    def unload(self) -> None:
        self._model = None
        self._loaded_size = ""

    def transcribe(self, audio: np.ndarray, sample_rate: int = 16000) -> TranscriptionResult:
        if audio.size < int(sample_rate * 0.25):
            return TranscriptionResult(ok=False, text="", error="Audio too short or silent.")

        try:
            model = self._ensure_model()
            lang_mode = self.settings.get("voice.language_mode", "telugu_english_mix")
            # For mixed Telugu-English, auto language detection + prompt handles code-switching best
            lang_hint = "en" if lang_mode == "english" else ("te" if lang_mode == "telugu" else None)

            segments, info = model.transcribe(
                audio,
                language=lang_hint,
                vad_filter=False,
                beam_size=3,
                initial_prompt=(
                    "Jarvis, Brave, Edge, Downloads, Python, cheyyi, unnayo, "
                    "cheppu, repu, morning, search cheyyi, open cheyyi."
                ),
            )
            text = " ".join(seg.text.strip() for seg in segments).strip()
            return TranscriptionResult(
                ok=bool(text),
                text=text,
                language=getattr(info, "language", "") or "",
                confidence=float(getattr(info, "language_probability", 0.0) or 0.0),
                error="" if text else "No speech recognized.",
            )
        except Exception as exc:
            logger.error("STT transcription error: %s", exc)
            return TranscriptionResult(ok=False, text="", error=str(exc))
