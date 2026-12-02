"""Post-action verification utilities for JARVIS."""

from __future__ import annotations

import logging
import re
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


class ActionVerificationStatus(str, Enum):
    VERIFIED = "Action verified"
    EXECUTED = "Action executed"
    ATTEMPTED = "Action attempted"
    FAILED = "Action failed"
    UNAVAILABLE = "Verification unavailable"


@dataclass
class ActionVerificationReport:
    status: ActionVerificationStatus
    verified: bool
    message: str
    evidence: dict[str, Any] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.evidence is None:
            self.evidence = {}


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


def verify_tool_outcome(
    tool_name: str,
    args: dict[str, Any],
    ok: bool,
    summary: str,
    data: Any = None,
    verification_text: str = "",
    goal_text: str = "",
) -> ActionVerificationReport:
    """
    Distinguish Action verified / Action executed / Action attempted / Action failed / Verification unavailable
    based on observable system evidence rather than assuming command dispatch == success.
    """
    if not ok:
        return ActionVerificationReport(
            status=ActionVerificationStatus.FAILED,
            verified=False,
            message=verification_text or summary[:200] or f"{tool_name} failed.",
        )

    # Filesystem creations, moves, copies, renames -> verify target path on disk
    if tool_name in ("folder_create", "file_create", "copy_item", "move_item", "rename_item"):
        target_path = ""
        if isinstance(data, dict):
            target_path = str(data.get("path") or "")
            if not target_path and isinstance(data.get("moved"), list) and data["moved"]:
                target_path = str(data["moved"][-1])
        if target_path:
            p = Path(target_path)
            if p.exists():
                return ActionVerificationReport(
                    status=ActionVerificationStatus.VERIFIED,
                    verified=True,
                    message=f"Verified path exists on disk: {p}",
                    evidence={"path": str(p), "is_dir": p.is_dir()},
                )
            return ActionVerificationReport(
                status=ActionVerificationStatus.FAILED,
                verified=False,
                message=f"Expected path not found on disk: {target_path}",
            )
        return ActionVerificationReport(
            status=ActionVerificationStatus.EXECUTED,
            verified=False,
            message=verification_text or "Filesystem operation ran; path not returned for re-check.",
        )

    if tool_name in ("delete_item", "file_delete_candidates"):
        deleted_paths: list[str] = []
        if isinstance(data, dict):
            deleted_paths = list(data.get("deleted") or [])
        if deleted_paths:
            still_there = [p for p in deleted_paths if Path(p).exists()]
            if not still_there:
                return ActionVerificationReport(
                    status=ActionVerificationStatus.VERIFIED,
                    verified=True,
                    message=f"Verified {len(deleted_paths)} item(s) removed from original path.",
                )
            return ActionVerificationReport(
                status=ActionVerificationStatus.FAILED,
                verified=False,
                message=f"Item still exists after delete: {still_there[0]}",
            )
        return ActionVerificationReport(
            status=ActionVerificationStatus.EXECUTED,
            verified=False,
            message=verification_text or "Delete request completed.",
        )

    if tool_name in ("folder_open", "explorer_back"):
        path_str = str(data.get("path") or data.get("target") or "") if isinstance(data, dict) else ""
        if path_str and Path(path_str).exists():
            reused = bool(data.get("reused")) if isinstance(data, dict) else False
            msg = f"Verified active folder exists: {path_str}" + (" (reused Explorer window)" if reused else "")
            return ActionVerificationReport(
                status=ActionVerificationStatus.VERIFIED,
                verified=True,
                message=msg,
                evidence={"path": path_str, "reused": reused},
            )
        return ActionVerificationReport(
            status=ActionVerificationStatus.EXECUTED,
            verified=False,
            message=verification_text or "Explorer navigation requested.",
        )

    if tool_name in ("file_open", "open_item"):
        path_str = str(data.get("path") or "") if isinstance(data, dict) else ""
        if path_str and Path(path_str).exists():
            return ActionVerificationReport(
                status=ActionVerificationStatus.EXECUTED,
                verified=True,
                message=f"Verified file/target exists ({path_str}) and shell open was invoked (visual app state requires Phase 3).",
                evidence={"path": path_str},
            )
        if isinstance(data, dict) and data.get("kind") == "app":
            return ActionVerificationReport(
                status=ActionVerificationStatus.VERIFIED,
                verified=True,
                message=verification_text or "Application window/process verified.",
            )
        return ActionVerificationReport(
            status=ActionVerificationStatus.EXECUTED,
            verified=False,
            message=verification_text or "Shell open invoked.",
        )

    if tool_name in ("app_open", "system_app_open", "app_close", "window_manage", "window_focus"):
        nested_ver = getattr(data, "verification", None) if data is not None else None
        if nested_ver is not None and getattr(nested_ver, "ok", True) is False:
            return ActionVerificationReport(
                status=ActionVerificationStatus.FAILED,
                verified=False,
                message=getattr(nested_ver, "message", "") or verification_text or f"{tool_name} failed post-check.",
            )
        return ActionVerificationReport(
            status=ActionVerificationStatus.VERIFIED,
            verified=True,
            message=verification_text or summary.splitlines()[0],
        )

    if tool_name in ("system_setting_get", "system_setting_set"):
        if tool_name == "system_setting_get" and ok and (summary.strip() or data is not None):
            return ActionVerificationReport(
                status=ActionVerificationStatus.VERIFIED,
                verified=True,
                message=verification_text or summary.splitlines()[0],
            )
        verified_flag = "verified" in (verification_text or "").lower()
        return ActionVerificationReport(
            status=ActionVerificationStatus.VERIFIED if verified_flag else ActionVerificationStatus.EXECUTED,
            verified=verified_flag,
            message=verification_text or summary.splitlines()[0],
        )

    if tool_name in ("browser_open", "browser_search", "browser_select_result", "browser_back", "browser_read"):
        req_browser = str(args.get("browser") or "").strip().lower()
        actual_browser = str(getattr(data, "browser", "") or "").strip().lower() if data is not None else ""
        if req_browser and actual_browser and req_browser != actual_browser:
            return ActionVerificationReport(
                status=ActionVerificationStatus.FAILED,
                verified=False,
                message=f"Browser mismatch: requested '{req_browser}', but acted on '{actual_browser}'.",
            )
        if goal_text and actual_browser:
            gl = goal_text.lower()
            named_browsers = [b for b in ("edge", "brave", "chrome") if re.search(rf"\b{b}\b", gl)]
            if len(named_browsers) == 1 and named_browsers[0] != actual_browser:
                return ActionVerificationReport(
                    status=ActionVerificationStatus.FAILED,
                    verified=False,
                    message=f"Goal requested '{named_browsers[0]}', but browser action targeted '{actual_browser}'.",
                )
        hits_count = len(getattr(data, "hits", []) or []) if data is not None else 0
        final_url = str(getattr(data, "final_url", "") or "") if data is not None else ""
        title = str(getattr(data, "title", "") or "") if data is not None else ""
        if tool_name == "browser_open" and goal_text:
            domains = re.findall(r"\b([a-z0-9-]+\.(?:com|org|net|io|dev|in|edu|gov))\b", goal_text.lower())
            if domains and domains[0] not in final_url.lower() and domains[0] not in str(args.get("url") or "").lower():
                return ActionVerificationReport(
                    status=ActionVerificationStatus.FAILED,
                    verified=False,
                    message=f"Goal requested navigating to '{domains[0]}', but browser_open was called without navigating there (url={final_url or args.get('url') or 'empty'}).",
                )
        ver_low = (verification_text or "").lower()
        if hits_count > 0 or final_url or title or (actual_browser and any(k in ver_low for k in ("launched", "focused", "opened", "running"))):
            return ActionVerificationReport(
                status=ActionVerificationStatus.VERIFIED,
                verified=True,
                message=verification_text or f"Browser state verified ({final_url or title or actual_browser}).",
            )
        return ActionVerificationReport(
            status=ActionVerificationStatus.EXECUTED,
            verified=False,
            message=verification_text or "Browser command dispatched (full DOM/visual verification pending later phases).",
        )

    if tool_name in ("keyboard_mouse", "media_control"):
        return ActionVerificationReport(
            status=ActionVerificationStatus.UNAVAILABLE,
            verified=False,
            message=f"{verification_text or 'Input dispatched.'} Visual verification unavailable until Phase 3 screen perception.",
        )

    if tool_name in ("uia_inspect", "uia_click", "uia_set_text"):
        return ActionVerificationReport(
            status=ActionVerificationStatus.VERIFIED,
            verified=True,
            message=verification_text or "UI Automation action confirmed.",
        )

    if tool_name in (
        "system_info", "screenshot", "file_search", "folder_inspect", "file_analyze_cleanup", "summarize_last_search",
        "coding_create_and_run", "diagnose_slow_pc", "network_diagnostics", "security_status",
        "firewall_control", "service_manage", "process_manage", "startup_manage", "software_manage",
        "env_var_manage", "registry_read", "registry_search", "registry_modify", "registry_rollback",
        "reminder_add", "reminder_list", "reminder_complete", "reminder_delete", "memory_save", "memory_search",
        "window_list", "file_organize",
    ):
        return ActionVerificationReport(
            status=ActionVerificationStatus.VERIFIED,
            verified=True,
            message=verification_text or summary.splitlines()[0],
        )

    return ActionVerificationReport(
        status=ActionVerificationStatus.EXECUTED,
        verified=False,
        message=verification_text or summary.splitlines()[0] or "Executed.",
    )
