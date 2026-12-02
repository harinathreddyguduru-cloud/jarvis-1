"""Central GPU detection, capability probing, workload routing, and automatic CPU fallback manager."""

from __future__ import annotations

import ctypes
import logging
import os
import subprocess
import threading
import time
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Callable

from config.settings import SettingsManager

logger = logging.getLogger("jarvis.gpu")


class GpuStatus(str, Enum):
    AVAILABLE = "Available"
    BUSY = "Busy"
    FALLBACK = "Fallback"
    ERROR = "Error"
    UNAVAILABLE = "Unavailable"
    CPU_FORCED = "CPU Mode"


@dataclass
class GpuSnapshot:
    gpu_present: bool = False
    gpu_name: str = "N/A"
    vram_used_mb: int = 0
    vram_total_mb: int = 0
    gpu_util_percent: int = 0
    cuda_driver_version: str = ""
    ctranslate2_cuda_count: int = 0
    cublas_available: bool = False
    ollama_device: str = "CPU"
    stt_device: str = "CPU"
    tts_device: str = "CPU"
    active_device: str = "CPU"
    status: GpuStatus = GpuStatus.UNAVAILABLE
    current_ai_task: str = "Idle"
    last_error: str = ""


class GpuManager:
    """Detects NVIDIA/CUDA availability, manages AI device selection, and handles safe CPU fallback."""

    def __init__(self, settings: SettingsManager) -> None:
        self.settings = settings
        self._lock = threading.RLock()
        self._dll_handles: list[object] = []
        self._registered_dll_dirs: set[str] = set()
        self._notice_callbacks: list[Callable[[str], None]] = []
        self._snapshot = GpuSnapshot()
        self._last_telemetry_ts: float = 0.0
        self.probe_startup()

    def subscribe_notices(self, cb: Callable[[str], None]) -> None:
        with self._lock:
            if cb not in self._notice_callbacks:
                self._notice_callbacks.append(cb)

    def unsubscribe_notices(self, cb: Callable[[str], None]) -> None:
        with self._lock:
            if cb in self._notice_callbacks:
                self._notice_callbacks.remove(cb)

    def _emit_notice(self, short_message: str) -> None:
        for cb in list(self._notice_callbacks):
            try:
                cb(short_message)
            except Exception:
                pass

    def register_local_cuda_dlls(self) -> bool:
        """
        Make existing local CUDA 12 runtime DLLs (e.g. bundled with Ollama) visible to the
        current Python process via os.add_dll_directory without modifying Windows system PATH.
        """
        candidates = [
            Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Ollama" / "lib" / "ollama" / "cuda_v12",
        ]
        # First check if cublas64_12.dll is already resolvable
        try:
            ctypes.WinDLL("cublas64_12.dll")
            return True
        except OSError:
            pass

        for folder in candidates:
            if not folder.exists():
                continue
            cublas = folder / "cublas64_12.dll"
            if not cublas.exists():
                continue
            fstr = str(folder)
            if fstr not in self._registered_dll_dirs:
                try:
                    handle = os.add_dll_directory(fstr)
                    self._dll_handles.append(handle)
                    self._registered_dll_dirs.add(fstr)
                    cur_path = os.environ.get("PATH", "")
                    if fstr.lower() not in cur_path.lower():
                        os.environ["PATH"] = fstr + os.pathsep + cur_path
                except OSError as exc:
                    logger.debug("os.add_dll_directory failed for %s: %s", fstr, exc)
            try:
                ctypes.WinDLL(str(cublas))
                return True
            except OSError as exc:
                logger.debug("Could not load %s: %s", cublas, exc)
        return False

    @staticmethod
    def _query_nvidia_smi() -> tuple[bool, str, int, int, int, str]:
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
                    # Also read CUDA driver version quickly from header if needed
                    drv = ""
                    try:
                        import re
                        hdr = subprocess.run(
                            ["nvidia-smi"],
                            capture_output=True,
                            text=True,
                            timeout=3,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                        )
                        m = re.search(r"CUDA(?:\s+UMD)?\s+Version:\s*([0-9.]+)", hdr.stdout)
                        if m:
                            drv = m.group(1)
                    except Exception:
                        pass
                    return True, parts[0], int(parts[1]), int(parts[2]), int(parts[3]), drv
        except Exception:
            pass
        return False, "N/A", 0, 0, 0, ""

    def probe_startup(self) -> GpuSnapshot:
        """Detect NVIDIA GPU, VRAM, CUDA/cuBLAS availability, and initial component devices."""
        with self._lock:
            present, name, v_used, v_tot, util, drv = self._query_nvidia_smi()
            cublas_ok = self.register_local_cuda_dlls() if present else False

            ct2_count = 0
            if present:
                try:
                    import ctranslate2
                    ct2_count = int(ctranslate2.get_cuda_device_count())
                except Exception as exc:
                    logger.debug("CTranslate2 CUDA probe failed: %s", exc)

            pref = str(self.settings.get("ai.compute_device", "auto")).lower()
            stt_pref = str(self.settings.get("voice.stt_device", "auto")).lower()

            stt_gpu_ready = present and ct2_count > 0 and cublas_ok
            ollama_gpu_ready = present  # Verified dynamically on live Ollama responses too

            if pref == "cpu":
                status = GpuStatus.CPU_FORCED
                active_dev = "CPU"
                ollama_dev = "CPU (Forced)"
            elif present:
                status = GpuStatus.AVAILABLE
                active_dev = "GPU"
                ollama_dev = "GPU"
            else:
                status = GpuStatus.UNAVAILABLE
                active_dev = "CPU"
                ollama_dev = "CPU"

            if pref == "cpu" or stt_pref == "cpu":
                stt_dev = "CPU (Forced)"
            elif stt_gpu_ready:
                stt_dev = "GPU (CUDA)"
            elif present:
                stt_dev = "CPU (Fallback)"
            else:
                stt_dev = "CPU"

            self._snapshot = GpuSnapshot(
                gpu_present=present,
                gpu_name=name,
                vram_used_mb=v_used,
                vram_total_mb=v_tot,
                gpu_util_percent=util,
                cuda_driver_version=drv,
                ctranslate2_cuda_count=ct2_count,
                cublas_available=cublas_ok,
                ollama_device=ollama_dev,
                stt_device=stt_dev,
                tts_device="CPU",
                active_device=active_dev,
                status=status,
                current_ai_task="Idle",
                last_error="",
            )
            logger.info(
                "GPU startup probe: present=%s name=%s vram=%s/%sMB cuda_driver=%s ct2_cuda=%s cublas=%s status=%s",
                present, name, v_used, v_tot, drv, ct2_count, cublas_ok, status.value,
            )
            return self._snapshot

    def retry_gpu(self) -> GpuSnapshot:
        """Re-probe GPU/CUDA availability so temporary failures never disable GPU permanently."""
        return self.probe_startup()

    def get_snapshot(self, refresh_telemetry: bool = False) -> GpuSnapshot:
        with self._lock:
            now = time.monotonic()
            if refresh_telemetry and self._snapshot.gpu_present and (now - self._last_telemetry_ts) >= 2.0:
                present, name, v_used, v_tot, util, _ = self._query_nvidia_smi()
                self._last_telemetry_ts = now
                if present:
                    self._snapshot.gpu_name = name
                    self._snapshot.vram_used_mb = v_used
                    self._snapshot.vram_total_mb = v_tot
                    self._snapshot.gpu_util_percent = util
            return GpuSnapshot(**self._snapshot.__dict__)

    def should_use_gpu(self, workload: str) -> bool:
        """
        Decide whether a workload should attempt GPU acceleration.
        Lightweight / non-AI tasks (file ops, UI, Windows automation, cloud TTS) always return False.
        Once a component switches to CPU fallback, stays on CPU until retry_gpu() / probe_startup().
        """
        if workload in ("file_ops", "windows_automation", "ui", "tts_piper", "tts"):
            return False

        pref = str(self.settings.get("ai.compute_device", "auto")).lower()
        if pref == "cpu":
            return False

        with self._lock:
            snap = GpuSnapshot(**self._snapshot.__dict__)

        if workload == "stt":
            if snap.stt_device == "CPU (Fallback)":
                return False
            stt_pref = str(self.settings.get("voice.stt_device", "auto")).lower()
            if stt_pref == "cpu":
                return False
            if stt_pref == "cuda":
                return snap.gpu_present
            return snap.gpu_present and snap.ctranslate2_cuda_count > 0 and snap.cublas_available

        if workload in ("llm", "ollama", "image_gen"):
            if workload in ("llm", "ollama") and snap.ollama_device == "CPU (Fallback)":
                return False
            return snap.gpu_present

        return False

    def set_ai_task(self, task_name: str, device_used: str = "") -> None:
        with self._lock:
            self._snapshot.current_ai_task = task_name or "Idle"
            if task_name and task_name != "Idle":
                if device_used:
                    self._snapshot.active_device = device_used
                if self._snapshot.status == GpuStatus.AVAILABLE and "GPU" in self._snapshot.active_device:
                    self._snapshot.status = GpuStatus.BUSY
            else:
                if self._snapshot.status == GpuStatus.BUSY:
                    self._snapshot.status = GpuStatus.AVAILABLE

    def report_gpu_success(self, component: str, detail: str = "") -> None:
        with self._lock:
            if component == "ollama":
                self._snapshot.ollama_device = detail or "GPU"
            elif component == "stt":
                self._snapshot.stt_device = detail or "GPU (CUDA)"
            elif component == "tts":
                self._snapshot.tts_device = detail or "CPU"
            used_gpu = "GPU" in (detail or "GPU") and "100% CPU" not in (detail or "")
            if used_gpu:
                self._snapshot.active_device = "GPU"
                if self._snapshot.status in (GpuStatus.FALLBACK, GpuStatus.ERROR):
                    self._snapshot.status = GpuStatus.AVAILABLE
                    self._snapshot.last_error = ""
            elif detail and "CPU" in detail:
                self._snapshot.active_device = "CPU"

    def report_fallback(self, component: str, short_ui_reason: str, technical_error: str) -> None:
        """Log full error details and switch only the affected AI component cleanly to CPU fallback."""
        logger.warning("GPU fallback triggered for %s: %s | detail=%s", component, short_ui_reason, technical_error)
        with self._lock:
            self._snapshot.status = GpuStatus.FALLBACK
            self._snapshot.last_error = short_ui_reason
            if component == "stt":
                self._snapshot.stt_device = "CPU (Fallback)"
            elif component == "ollama":
                self._snapshot.ollama_device = "CPU (Fallback)"
                self._snapshot.active_device = "CPU"
            elif component == "tts":
                self._snapshot.tts_device = "CPU"
        self._emit_notice(f"{component.upper()}: {short_ui_reason} Switched to CPU fallback.")
