"""Tests for GPU detection, workload routing, automatic CPU fallback, and retry behavior."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
import numpy as np

from ai.ollama_client import OllamaClient
from config.settings import SettingsManager
from core.gpu_manager import GpuManager, GpuStatus
from voice.speech_recognition import SpeechRecognizer


def test_gpu_manager_workload_routing_and_cpu_preference(tmp_path: Path):
    sm = SettingsManager(user_config_path=tmp_path / "cfg.json")
    gm = GpuManager(sm)

    # Lightweight/non-AI tasks NEVER forced onto GPU
    assert gm.should_use_gpu("file_ops") is False
    assert gm.should_use_gpu("windows_automation") is False
    assert gm.should_use_gpu("ui") is False
    assert gm.should_use_gpu("tts") is False
    assert gm.should_use_gpu("tts_piper") is False

    # Force CPU disables GPU for AI tasks, while retry restores it when switched back to auto
    sm.set("ai.compute_device", "cpu", persist=False)
    snap_cpu = gm.retry_gpu()
    assert snap_cpu.status in (GpuStatus.CPU_FORCED, GpuStatus.UNAVAILABLE)
    assert gm.should_use_gpu("llm") is False
    assert gm.should_use_gpu("stt") is False

    sm.set("ai.compute_device", "auto", persist=False)
    snap_auto = gm.retry_gpu()
    if snap_auto.gpu_present:
        assert snap_auto.status == GpuStatus.AVAILABLE
        assert gm.should_use_gpu("llm") is True


def test_stt_runtime_cuda_error_automatically_falls_back_to_cpu_and_allows_retry(tmp_path: Path):
    sm = SettingsManager(user_config_path=tmp_path / "cfg.json")
    sm.set("voice.stt_model", "tiny", persist=False)
    sm.set("voice.stt_device", "cuda", persist=False)
    gm = GpuManager(sm)
    notices: list[str] = []
    gm.subscribe_notices(notices.append)

    stt = SpeechRecognizer(sm, gpu_manager=gm)

    fake_cuda_model = MagicMock()
    fake_cuda_model.transcribe.side_effect = RuntimeError("Library cublas64_12.dll is not found")

    fake_cpu_model = MagicMock()
    seg = MagicMock()
    seg.text = "hello jarvis"
    info = MagicMock()
    info.language = "en"
    info.language_probability = 0.99
    fake_cpu_model.transcribe.return_value = ([seg], info)

    def _fake_load(model_size: str, device: str, compute_type: str):
        stt._model = fake_cuda_model if device == "cuda" else fake_cpu_model
        stt._loaded_size = model_size
        stt._loaded_device = device
        stt._loaded_compute = compute_type
        return stt._model

    audio = np.ones(16000, dtype=np.float32) * 0.1
    with patch.object(stt, "_load_model", side_effect=_fake_load):
        res = stt.transcribe(audio)

    assert res.ok is True
    assert res.text == "hello jarvis"
    assert res.device_used == "CPU"
    assert gm.get_snapshot().status == GpuStatus.FALLBACK
    assert any("CPU fallback" in n for n in notices)

    # GPU is NOT permanently disabled: retry restores Available
    stt.reset_for_gpu_retry()
    gm.retry_gpu()
    if gm.get_snapshot().gpu_present:
        assert gm.get_snapshot().status == GpuStatus.AVAILABLE


def test_ollama_gpu_error_automatically_falls_back_to_cpu(tmp_path: Path):
    sm = SettingsManager(user_config_path=tmp_path / "cfg.json")
    gm = GpuManager(sm)
    gm._snapshot.gpu_present = True
    gm._snapshot.status = GpuStatus.AVAILABLE
    notices: list[str] = []
    gm.subscribe_notices(notices.append)

    client = OllamaClient()
    req = httpx.Request("POST", "http://127.0.0.1:11434/api/chat")
    err_resp = httpx.Response(500, request=req, text="CUDA out of memory")
    ok_resp = httpx.Response(200, request=req, json={"message": {"content": "CPU fallback OK"}})

    with patch("httpx.Client.post", side_effect=[httpx.HTTPStatusError("500 CUDA OOM", request=req, response=err_resp), ok_resp]):
        out = client.chat("qwen2.5-coder:3b", [{"role": "user", "content": "hi"}], gpu_manager=gm)

    assert out == "CPU fallback OK"
    assert gm.get_snapshot().status == GpuStatus.FALLBACK
    assert gm.get_snapshot().ollama_device == "CPU (Fallback)"
    assert any("CPU fallback" in n for n in notices)
