"""HTTP client for local Ollama inference and model management."""

from __future__ import annotations

import json
import logging
import re
import threading
from dataclasses import dataclass
from typing import Any, Callable, Generator

import httpx

logger = logging.getLogger("jarvis.ollama")


class OllamaCancelled(RuntimeError):
    """Raised when an in-flight Ollama request is aborted by user cancellation."""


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
            with httpx.Client(timeout=httpx.Timeout(1.0, connect=0.5)) as client:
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
        cancel_event: threading.Event | None = None,
    ) -> Generator[dict[str, Any], None, None]:
        """Stream model pull progress from Ollama."""
        try:
            stream_timeout = httpx.Timeout(300.0, connect=10.0, read=120.0)
            with httpx.Client(timeout=stream_timeout) as client:
                with client.stream(
                    "POST",
                    f"{self.base_url}/api/pull",
                    json={"name": model_name, "stream": True},
                ) as resp:
                    resp.raise_for_status()
                    for line in resp.iter_lines():
                        if cancel_event is not None and cancel_event.is_set():
                            raise OllamaCancelled(f"Model pull cancelled for '{model_name}'.")
                        if not line:
                            continue
                        try:
                            evt = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        if evt.get("error"):
                            raise OllamaError(f"Ollama pull error for '{model_name}': {evt['error']}")
                        status = evt.get("status", "")
                        total = evt.get("total", 0) or 0
                        completed = evt.get("completed", 0) or 0
                        pct = (completed / total * 100.0) if total > 0 else 0.0
                        if progress_cb:
                            progress_cb(status, pct)
                        yield evt
        except OllamaCancelled:
            raise
        except httpx.HTTPError as exc:
            raise OllamaError(f"Failed to pull model '{model_name}': {exc}") from exc

    def chat(
        self,
        model: str,
        messages: list[dict[str, str]],
        temperature: float = 0.3,
        num_ctx: int = 8192,
        num_predict: int = 512,
        keep_alive: str = "3m",
        format_json: bool = False,
        format_schema: dict[str, Any] | None = None,
        think: bool | None = None,
        num_gpu: int | None = None,
        gpu_manager=None,
        cancel_event: threading.Event | None = None,
    ) -> str:
        if cancel_event is not None and cancel_event.is_set():
            raise OllamaCancelled("Task cancelled before Ollama inference.")

        options: dict[str, Any] = {
            "temperature": temperature,
            "num_ctx": num_ctx,
            "num_predict": num_predict,
            "repeat_penalty": 1.15,
        }
        if num_gpu is not None:
            options["num_gpu"] = num_gpu

        use_stream = cancel_event is not None
        req_messages = [dict(m) for m in messages]
        # On installed Ollama + Qwen3:
        # - For free-text replies (format_json=False and no format_schema), top-level think=false leaks raw <think> text
        #   into message.content; using /no_think without think=false keeps thinking separate.
        # - For JSON/schema mode, think=false + format yields immediate structured JSON without CoT loops.
        is_qwen3 = "qwen3" in model.lower()
        is_structured = bool(format_json or format_schema is not None)
        if think is False and is_qwen3 and not is_structured and req_messages:
            for idx in range(len(req_messages) - 1, -1, -1):
                if req_messages[idx].get("role") in ("user", "system"):
                    txt = str(req_messages[idx].get("content", ""))
                    if "/no_think" not in txt:
                        req_messages[idx]["content"] = f"{txt.rstrip()}\n/no_think"
                    break

        payload: dict[str, Any] = {
            "model": model,
            "messages": req_messages,
            "stream": use_stream,
            "keep_alive": keep_alive,
            "options": options,
        }
        if format_schema is not None:
            payload["format"] = format_schema
        elif format_json:
            payload["format"] = "json"
        if is_qwen3 and (think is True or (think is False and is_structured)):
            payload["think"] = think

        if gpu_manager is not None:
            dev_label = "CPU" if num_gpu == 0 else "GPU"
            gpu_manager.set_ai_task(f"LLM ({model})", dev_label)

        def _read_stream(stream_req: dict[str, Any]) -> tuple[str, bool]:
            stream_timeout = httpx.Timeout(self.timeout, connect=10.0, read=self.timeout)
            chunks: list[str] = []
            with httpx.Client(timeout=stream_timeout) as client:
                with client.stream("POST", f"{self.base_url}/api/chat", json=stream_req) as resp:
                    if resp.status_code == 400 and "think" in stream_req:
                        return "", True
                    resp.raise_for_status()
                    for line in resp.iter_lines():
                        if cancel_event is not None and cancel_event.is_set():
                            raise OllamaCancelled("Task cancelled during Ollama inference.")
                        if not line:
                            continue
                        try:
                            evt = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        msg_part = (evt.get("message") or {}).get("content", "")
                        if msg_part:
                            chunks.append(msg_part)
            return "".join(chunks).strip(), False

        def _strip_thinking_tags(text: str) -> str:
            if not text:
                return ""
            cleaned = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
            if "</think>" in cleaned:
                cleaned = cleaned.rsplit("</think>", 1)[1]
            return cleaned.strip()

        def _post_once(req_payload: dict[str, Any]) -> str:
            req_copy = dict(req_payload)
            if not req_copy.get("stream"):
                with httpx.Client(timeout=self.timeout) as client:
                    resp = client.post(f"{self.base_url}/api/chat", json=req_copy)
                    if resp.status_code == 400 and (isinstance(req_copy.get("format"), dict) or "think" in req_copy):
                        if isinstance(req_copy.get("format"), dict):
                            req_copy["format"] = "json"
                        else:
                            req_copy.pop("think", None)
                        resp = client.post(f"{self.base_url}/api/chat", json=req_copy)
                    resp.raise_for_status()
                    data = resp.json()
                    raw_out = (data.get("message", {}) or {}).get("content", "")
                    return _strip_thinking_tags(raw_out)

            # Streaming path enables rapid cancellation between token chunks without nested streams
            out, retry_no_think = _read_stream(req_copy)
            if retry_no_think:
                if isinstance(req_copy.get("format"), dict):
                    req_copy["format"] = "json"
                else:
                    req_copy.pop("think", None)
                out, _ = _read_stream(req_copy)
            return _strip_thinking_tags(out)

        try:
            content = _post_once(payload)
            if gpu_manager is not None:
                proc = self.get_running_processor(model)
                if num_gpu == 0:
                    gpu_manager.report_gpu_success("ollama", "CPU (Forced)")
                elif "GPU" in proc:
                    gpu_manager.report_gpu_success("ollama", f"GPU ({proc})")
                elif proc:
                    gpu_manager.report_gpu_success("ollama", proc)
            return content
        except OllamaCancelled:
            raise
        except httpx.HTTPError as exc:
            # Only attempt CPU fallback on server/GPU runner failure (HTTP 5xx), not timeouts or connect/404 errors
            status_code = getattr(getattr(exc, "response", None), "status_code", 0)
            should_retry_cpu = (
                num_gpu != 0
                and gpu_manager is not None
                and gpu_manager.should_use_gpu("llm")
                and status_code >= 500
                and not (cancel_event is not None and cancel_event.is_set())
            )
            if should_retry_cpu:
                gpu_manager.report_fallback(
                    "ollama",
                    "Ollama GPU inference failed; using CPU fallback.",
                    str(exc),
                )
                fallback_payload = json.loads(json.dumps(payload))
                fallback_payload["options"]["num_gpu"] = 0
                try:
                    return _post_once(fallback_payload)
                except OllamaCancelled:
                    raise
                except httpx.HTTPError as exc2:
                    raise OllamaError(f"Ollama chat failed on both GPU and CPU fallback for '{model}': {exc2}") from exc2
            raise OllamaError(f"Ollama chat failed for '{model}': {exc}") from exc
        finally:
            if gpu_manager is not None:
                gpu_manager.set_ai_task("Idle")

    def get_running_processor(self, model_name: str = "") -> str:
        """Query Ollama /api/ps for actual active processor ('100% GPU', '100% CPU', etc.)."""
        try:
            with httpx.Client(timeout=3.0) as client:
                resp = client.get(f"{self.base_url}/api/ps")
                if resp.status_code != 200:
                    return ""
                target = model_name.strip().lower()
                for m in resp.json().get("models", []):
                    name = (m.get("name") or "").strip().lower()
                    base_name = name.split(":")[0]
                    target_base = target.split(":")[0]
                    if not target or name == target or (":" not in target and base_name == target_base):
                        vram = int(m.get("size_vram", 0) or 0)
                        total = int(m.get("size", 0) or 0)
                        if total > 0:
                            gpu_pct = round(vram / total * 100)
                            if gpu_pct >= 99:
                                return "100% GPU"
                            if gpu_pct == 0:
                                return "100% CPU"
                            return f"{gpu_pct}% GPU / {100 - gpu_pct}% CPU"
        except Exception:
            pass
        return ""
