"""Post-action verification utilities for JARVIS."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any

import psutil

logger = logging.getLogger("jarvis.verification")


class VerificationState(str, Enum):
    COMPLETED = "Completed"
    PARTIAL = "Partially completed"
    FAILED = "Failed"
    WAITING_PERMISSION = "Waiting for permission"
    WAITING_INPUT = "Waiting for user input"


@dataclass
class VerificationResult:
    ok: bool
    state: VerificationState
    message: str
    evidence: dict[str, Any]


def verify_file_exists(path: str | Path, min_bytes: int = 0) -> VerificationResult:
    p = Path(path)
    if p.exists() and p.is_file():
        size = p.stat().st_size
        if size >= min_bytes:
            return VerificationResult(
                ok=True,
                state=VerificationState.COMPLETED,
                message=f"Verified file exists: {p} ({size} bytes)",
                evidence={"path": str(p), "size": size},
            )
        return VerificationResult(
            ok=False,
            state=VerificationState.PARTIAL,
            message=f"File exists but is smaller than expected ({size} < {min_bytes} bytes): {p}",
            evidence={"path": str(p), "size": size},
        )
    return VerificationResult(
        ok=False,
        state=VerificationState.FAILED,
        message=f"File not found after operation: {p}",
        evidence={"path": str(p)},
    )


def verify_file_removed(path: str | Path) -> VerificationResult:
    p = Path(path)
    if not p.exists():
        return VerificationResult(
            ok=True,
            state=VerificationState.COMPLETED,
            message=f"Verified path no longer exists at original location: {p}",
            evidence={"path": str(p)},
        )
    return VerificationResult(
        ok=False,
        state=VerificationState.FAILED,
        message=f"Path still exists at original location: {p}",
        evidence={"path": str(p)},
    )


def verify_process_running(process_names: list[str], pid: int | None = None) -> VerificationResult:
    if pid is not None:
        try:
            proc = psutil.Process(pid)
            if proc.is_running():
                return VerificationResult(
                    ok=True,
                    state=VerificationState.COMPLETED,
                    message=f"Verified process PID {pid} ({proc.name()}) is running.",
                    evidence={"pid": pid, "name": proc.name()},
                )
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass

    lowered = {n.lower() for n in process_names}
    for proc in psutil.process_iter(["pid", "name"]):
        try:
            name = (proc.info.get("name") or "").lower()
            if any(target in name for target in lowered):
                return VerificationResult(
                    ok=True,
                    state=VerificationState.COMPLETED,
                    message=f"Verified process '{proc.info.get('name')}' (PID {proc.info.get('pid')}) is running.",
                    evidence={"pid": proc.info.get("pid"), "name": proc.info.get("name")},
                )
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue

    return VerificationResult(
        ok=False,
        state=VerificationState.FAILED,
        message=f"No matching running process found for {process_names}.",
        evidence={"expected": process_names},
    )


def verify_window_title_exists(title_hints: list[str]) -> VerificationResult:
    if not title_hints:
        return VerificationResult(
            ok=False,
            state=VerificationState.FAILED,
            message="No window hints supplied.",
            evidence={},
        )
    try:
        from automation.windows_control import list_visible_windows

        lowered = [h.lower() for h in title_hints]
        for win in list_visible_windows():
            t = win.title.lower()
            if any(h in t for h in lowered):
                return VerificationResult(
                    ok=True,
                    state=VerificationState.COMPLETED,
                    message=f"Verified window '{win.title}' is open.",
                    evidence={"window_title": win.title, "hwnd": win.hwnd},
                )
    except Exception:
        pass
    return VerificationResult(
        ok=False,
        state=VerificationState.FAILED,
        message=f"No visible window matched {title_hints}.",
        evidence={"expected_windows": title_hints},
    )


def verify_command_exit(returncode: int, stdout: str = "", stderr: str = "") -> VerificationResult:
    if returncode == 0:
        return VerificationResult(
            ok=True,
            state=VerificationState.COMPLETED,
            message="Command exited with code 0.",
            evidence={"returncode": returncode, "stdout_len": len(stdout)},
        )
    return VerificationResult(
        ok=False,
        state=VerificationState.FAILED,
        message=f"Command failed with exit code {returncode}.",
        evidence={"returncode": returncode, "stderr": stderr[:500]},
    )
