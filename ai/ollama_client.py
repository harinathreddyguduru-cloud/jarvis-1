"""HTTP client for local Ollama inference and model management."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any, Callable, Generator

import httpx

logger = logging.getLogger("jarvis.ollama")


@dataclass
class OllamaModelInfo:
    name: str
    size_bytes: int
    modified_at: str = ""
    family: str = ""
    parameter_size: str = ""
    quantization: str = ""

    @property
    def size_gb(self) -> float:
        return round(self.size_bytes / (1024**3), 2)


class OllamaError(RuntimeError):
    """Raised when Ollama is unreachable or returns an error."""


class OllamaClient:
    """Thin, reliable client for Ollama REST API on localhost."""

    def __init__(self, base_url: str = "http://127.0.0.1:11434", timeout: float = 120.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def is_running(self) -> bool:
        try:
            with httpx.Client(timeout=3.0) as client:
                resp = client.get(f"{self.base_url}/api/tags")
                return resp.status_code == 200
        except httpx.HTTPError:
            return False

    def list_models(self) -> list[OllamaModelInfo]:
        try:
            with httpx.Client(timeout=5.0) as client:
                resp = client.get(f"{self.base_url}/api/tags")
                resp.raise_for_status()
                data = resp.json()
        except httpx.HTTPError as exc:
            raise OllamaError(f"Could not connect to Ollama at {self.base_url}: {exc}") from exc

        models: list[OllamaModelInfo] = []
        for item in data.get("models", []):
            details = item.get("details", {}) or {}
            models.append(
                OllamaModelInfo(
                    name=item.get("name", ""),
                    size_bytes=int(item.get("size", 0)),
                    modified_at=item.get("modified_at", ""),
                    family=details.get("family", ""),
                    parameter_size=details.get("parameter_size", ""),
                    quantization=details.get("quantization_level", ""),
                )
            )
        return models

    def has_model(self, model_name: str) -> bool:
        try:
            installed = {m.name for m in self.list_models()}
        except OllamaError:
            return False
        if model_name in installed:
            return True
        if ":" not in model_name and f"{model_name}:latest" in installed:
            return True
        return False

    def unload_model(self, model_name: str) -> bool:
        """Ask Ollama to immediately free VRAM/RAM for a loaded model."""
        try:
            with httpx.Client(timeout=10.0) as client:
                resp = client.post(
                    f"{self.base_url}/api/generate",
                    json={"model": model_name, "keep_alive": 0, "prompt": ""},
                )
                return resp.status_code == 200
        except httpx.HTTPError:
            return False

    def pull_model(
        self,
        model_name: str,
        progress_cb: Callable[[str, float], None] | None = None,
    ) -> Generator[dict[str, Any], None, None]:
        """Stream model pull progress from Ollama."""
        try:
            with httpx.Client(timeout=None) as client:
                with client.stream(
                    "POST",
                    f"{self.base_url}/api/pull",
                    json={"name": model_name, "stream": True},
                ) as resp:
                    resp.raise_for_status()
                    for line in resp.iter_lines():
                        if not line:
                            continue
                        evt = json.loads(line)
                        status = evt.get("status", "")
                        total = evt.get("total", 0) or 0
                        completed = evt.get("completed", 0) or 0
                        pct = (completed / total * 100.0) if total > 0 else 0.0
                        if progress_cb:
                            progress_cb(status, pct)
                        yield evt
        except httpx.HTTPError as exc:
            raise OllamaError(f"Failed to pull model '{model_name}': {exc}") from exc

    def chat(
        self,
        model: str,
        messages: list[dict[str, str]],
        temperature: float = 0.3,
        num_ctx: int = 4096,
        num_predict: int = 512,
        keep_alive: str = "3m",
        format_json: bool = False,
        think: bool | None = None,
    ) -> str:
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": False,
            "keep_alive": keep_alive,
            "options": {
                "temperature": temperature,
                "num_ctx": num_ctx,
                "num_predict": num_predict,
                "repeat_penalty": 1.15,
            },
        }
        if format_json:
            payload["format"] = "json"
        if think is not None and "qwen3" in model.lower():
            payload["think"] = think

        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.post(f"{self.base_url}/api/chat", json=payload)
                if resp.status_code == 400 and "think" in payload:
                    payload.pop("think", None)
                    resp = client.post(f"{self.base_url}/api/chat", json=payload)
                resp.raise_for_status()
                data = resp.json()
                return (data.get("message", {}) or {}).get("content", "").strip()
        except httpx.HTTPError as exc:
            raise OllamaError(f"Ollama chat failed for '{model}': {exc}") from exc
