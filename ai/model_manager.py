"""Model selection, hardware suitability, and fallback management."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from ai.ollama_client import OllamaClient, OllamaError, OllamaModelInfo
from config.settings import SettingsManager

logger = logging.getLogger("jarvis.models")


@dataclass(frozen=True)
class RecommendedModel:
    name: str
    role: str
    approx_size_gb: float
    vram_needed_gb: float
    description: str


RECOMMENDED_MODELS: list[RecommendedModel] = [
    RecommendedModel(
        name="qwen3:4b",
        role="main",
        approx_size_gb=2.33,
        vram_needed_gb=3.4,
        description="Best balance for RTX 3050 6GB: strong Telugu+English reasoning and structured JSON planning.",
    ),
    RecommendedModel(
        name="qwen2.5-coder:3b",
        role="coding",
        approx_size_gb=1.80,
        vram_needed_gb=2.8,
        description="Fast local coding and debugging model for Python, HTML/CSS/JS, and test fixes.",
    ),
    RecommendedModel(
        name="qwen2.5:3b",
        role="fallback",
        approx_size_gb=1.80,
        vram_needed_gb=2.8,
        description="Lightweight fallback conversational model when VRAM/RAM is constrained.",
    ),
]


class ModelManager:
    """Resolves available Ollama models and switches safely without loading two heavy models at once."""

    def __init__(self, settings: SettingsManager, client: OllamaClient | None = None, gpu_manager=None) -> None:
        self.settings = settings
        self.gpu_manager = gpu_manager
        self.client = client or OllamaClient(
            base_url=settings.get("ai.ollama_base_url", "http://127.0.0.1:11434"),
            timeout=float(settings.get("ai.request_timeout_seconds", 120)),
        )
        self._last_used_model: str | None = None
        self._last_compute_pref: str | None = None

    def check_status(self) -> dict:
        running = self.client.is_running()
        models: list[OllamaModelInfo] = []
        error = ""
        if running:
            try:
                models = self.client.list_models()
            except OllamaError as exc:
                error = str(exc)
        return {
            "running": running,
            "installed_models": [m.name for m in models],
            "details": models,
            "recommended": RECOMMENDED_MODELS,
            "error": error,
        }

    def resolve_model(self, role: str = "main") -> str | None:
        """Pick the configured model for `role`, or fallback to any installed model."""
        preferred = (
            self.settings.get("ai.coding_model", "qwen2.5-coder:3b")
            if role == "coding"
            else self.settings.get("ai.main_model", "qwen3:4b")
        )
        fallback = self.settings.get("ai.fallback_model", "qwen2.5-coder:3b")
        main_model = self.settings.get("ai.main_model", "qwen3:4b")

        try:
            installed = [m.name for m in self.client.list_models()]
        except OllamaError:
            return None

        if not installed:
            return None

        for candidate in (preferred, main_model, fallback):
            if candidate in installed:
                return candidate
            if ":" not in candidate and f"{candidate}:latest" in installed:
                return f"{candidate}:latest"

        return installed[0]

    def prepare_model(self, model_name: str) -> None:
        """Unload previously loaded model if switching model or compute mode, keeping 6GB VRAM free."""
        try:
            self.client.timeout = float(self.settings.get("ai.request_timeout_seconds", 120))
        except Exception:
            pass
        cur_pref = str(self.settings.get("ai.compute_device", "auto")).lower()
        if self._last_used_model and (
            self._last_used_model != model_name
            or (self._last_compute_pref is not None and self._last_compute_pref != cur_pref)
        ):
            logger.info("Reloading model %s -> %s (device=%s); unloading previous model.", self._last_used_model, model_name, cur_pref)
            self.client.unload_model(self._last_used_model)
        self._last_used_model = model_name
        self._last_compute_pref = cur_pref

    def chat_kwargs(self) -> dict:
        """Return device-aware num_gpu and gpu_manager options for OllamaClient.chat()."""
        use_gpu = (
            self.gpu_manager.should_use_gpu("llm")
            if self.gpu_manager is not None
            else str(self.settings.get("ai.compute_device", "auto")).lower() != "cpu"
        )
        return {
            "num_gpu": None if use_gpu else 0,
            "gpu_manager": self.gpu_manager,
        }

    @staticmethod
    def get_download_instructions() -> str:
        lines = ["Recommended free local models for RTX 3050 (6 GB VRAM) + 16 GB RAM:"]
        for rec in RECOMMENDED_MODELS:
            lines.append(
                f"  - ollama pull {rec.name}  (~{rec.approx_size_gb:.2f} GB) [{rec.role}] — {rec.description}"
            )
        return "\n".join(lines)
