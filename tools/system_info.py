"""System hardware, resource usage, and GPU telemetry for JARVIS."""

from __future__ import annotations

import platform
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass

import psutil


@dataclass
class SystemSnapshot:
    cpu_percent: float
    ram_used_gb: float
    ram_total_gb: float
    ram_percent: float
    disk_free_gb: float
    disk_total_gb: float
    gpu_name: str
    gpu_vram_used_mb: int
    gpu_vram_total_mb: int
    gpu_util_percent: int
    os_name: str
    gpu_status: str = "Unknown"
    active_device: str = "CPU"
    current_ai_task: str = "Idle"
    ollama_device: str = "CPU"
    stt_device: str = "CPU"
    tts_device: str = "CPU"


_GPU_CACHE_LOCK = threading.Lock()
_LAST_GPU_CHECK = 0.0
_CACHED_GPU = ("N/A", 0, 0, 0)


def query_gpu_info(cache_seconds: float = 5.0) -> tuple[str, int, int, int]:
    global _LAST_GPU_CHECK, _CACHED_GPU
    now = time.monotonic()
    with _GPU_CACHE_LOCK:
        if now - _LAST_GPU_CHECK < cache_seconds:
            return _CACHED_GPU

    if not shutil.which("nvidia-smi"):
        with _GPU_CACHE_LOCK:
            _LAST_GPU_CHECK = now
            return _CACHED_GPU

    try:
        proc = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=name,memory.used,memory.total,utilization.gpu",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=3,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if proc.returncode == 0 and proc.stdout.strip():
            parts = [p.strip() for p in proc.stdout.strip().splitlines()[0].split(",")]
            if len(parts) >= 4:
                val = (parts[0], int(parts[1]), int(parts[2]), int(parts[3]))
                with _GPU_CACHE_LOCK:
                    _CACHED_GPU = val
                    _LAST_GPU_CHECK = now
                return val
    except Exception:
        pass
    with _GPU_CACHE_LOCK:
        _LAST_GPU_CHECK = now
        return _CACHED_GPU


def get_system_snapshot(gpu_manager=None) -> SystemSnapshot:
    vm = psutil.virtual_memory()
    disk = shutil.disk_usage("C:/")
    if gpu_manager is not None:
        gs = gpu_manager.get_snapshot(refresh_telemetry=True)
        gpu_name = gs.gpu_name
        vram_used = gs.vram_used_mb
        vram_total = gs.vram_total_mb
        gpu_util = gs.gpu_util_percent
        gpu_status = gs.status.value
        active_device = gs.active_device
        current_ai_task = gs.current_ai_task
        ollama_device = gs.ollama_device
        stt_device = gs.stt_device
        tts_device = gs.tts_device
    else:
        gpu_name, vram_used, vram_total, gpu_util = query_gpu_info()
        gpu_status = "Available" if gpu_name != "N/A" else "Unavailable"
        active_device = "GPU" if gpu_name != "N/A" else "CPU"
        current_ai_task = "Idle"
        ollama_device = "GPU" if gpu_name != "N/A" else "CPU"
        stt_device = "CPU"
        tts_device = "CPU"
    return SystemSnapshot(
        cpu_percent=psutil.cpu_percent(interval=0.1),
        ram_used_gb=round(vm.used / (1024**3), 2),
        ram_total_gb=round(vm.total / (1024**3), 2),
        ram_percent=vm.percent,
        disk_free_gb=round(disk.free / (1024**3), 2),
        disk_total_gb=round(disk.total / (1024**3), 2),
        gpu_name=gpu_name,
        gpu_vram_used_mb=vram_used,
        gpu_vram_total_mb=vram_total,
        gpu_util_percent=gpu_util,
        os_name=f"{platform.system()} {platform.release()}",
        gpu_status=gpu_status,
        active_device=active_device,
        current_ai_task=current_ai_task,
        ollama_device=ollama_device,
        stt_device=stt_device,
        tts_device=tts_device,
    )


def format_system_summary() -> str:
    s = get_system_snapshot()
    return (
        f"OS: {s.os_name} | CPU: {s.cpu_percent:.0f}% | "
        f"RAM: {s.ram_used_gb}/{s.ram_total_gb} GB ({s.ram_percent:.0f}%) | "
        f"GPU: {s.gpu_name} ({s.gpu_vram_used_mb}/{s.gpu_vram_total_mb} MB VRAM, {s.gpu_util_percent}%) | "
        f"C: Free {s.disk_free_gb}/{s.disk_total_gb} GB"
    )
