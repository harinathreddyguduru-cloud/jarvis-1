"""Windows application discovery, safe launching, closing, and folder/file opening."""

from __future__ import annotations

import logging
import os
import subprocess
import time
import winreg
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psutil

from config.settings import SettingsManager
from core.permissions import PermissionManager
from core.verification import VerificationResult, VerificationState, verify_process_running

logger = logging.getLogger("jarvis.apps")

BUILTIN_APPS: dict[str, dict[str, Any]] = {
    "notepad": {"cmd": "notepad.exe", "procs": ["notepad.exe"]},
    "calculator": {"cmd": "calc.exe", "procs": ["calculatorapp.exe", "calc.exe"]},
    "calc": {"cmd": "calc.exe", "procs": ["calculatorapp.exe", "calc.exe"]},
    "paint": {"cmd": "mspaint.exe", "procs": ["mspaint.exe"]},
    "cmd": {"cmd": "cmd.exe", "procs": ["cmd.exe"]},
    "powershell": {"cmd": "powershell.exe", "procs": ["powershell.exe"]},
    "explorer": {"cmd": "explorer.exe", "procs": ["explorer.exe"]},
    "task manager": {"cmd": "taskmgr.exe", "procs": ["taskmgr.exe"]},
    "taskmgr": {"cmd": "taskmgr.exe", "procs": ["taskmgr.exe"]},
    "settings": {"cmd": "ms-settings:", "procs": ["systemsettings.exe"], "uri": True},
    "brave": {
        "cmd": r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
        "procs": ["brave.exe"],
    },
    "edge": {
        "cmd": r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        "procs": ["msedge.exe"],
    },
    "microsoft edge": {
        "cmd": r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        "procs": ["msedge.exe"],
    },
    "vscode": {"cmd": "code", "procs": ["code.exe"]},
    "vs code": {"cmd": "code", "procs": ["code.exe"]},
}

PROTECTED_PROCESSES = {
    "explorer.exe",
    "csrss.exe",
    "wininit.exe",
    "winlogon.exe",
    "services.exe",
    "lsass.exe",
    "svchost.exe",
    "system",
    "dwm.exe",
}


@dataclass
class AppLaunchResult:
    ok: bool
    message: str
    verification: VerificationResult | None = None
    target: str = ""


class ApplicationController:
    """Discovers, opens, closes, and verifies Windows applications, folders, and files."""

    def __init__(self, settings: SettingsManager, permissions: PermissionManager) -> None:
        self.settings = settings
        self.permissions = permissions
        self._shortcut_cache: dict[str, Path] | None = None

    def discover_installed_apps(self, refresh: bool = False) -> dict[str, str]:
        if self._shortcut_cache is None or refresh:
            cache: dict[str, Path] = {}
            start_dirs = [
                Path(os.environ.get("ProgramData", r"C:\ProgramData"))
                / "Microsoft"
                / "Windows"
                / "Start Menu"
                / "Programs",
                Path(os.environ.get("APPDATA", ""))
                / "Microsoft"
                / "Windows"
                / "Start Menu"
                / "Programs",
            ]
            for base in start_dirs:
                if base.exists():
                    for lnk in base.rglob("*.lnk"):
                        key = lnk.stem.lower().strip()
                        cache.setdefault(key, lnk)
            self._shortcut_cache = cache

        result: dict[str, str] = {k: str(v["cmd"]) for k, v in BUILTIN_APPS.items()}
        for name, path in self._shortcut_cache.items():
            result.setdefault(name, str(path))
        return result

    def _lookup_registry_app_path(self, exe_name: str) -> str | None:
        candidate = exe_name if exe_name.lower().endswith(".exe") else f"{exe_name}.exe"
        for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            subkey = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{candidate}"
            try:
                with winreg.OpenKey(root, subkey) as key:
                    val, _ = winreg.QueryValueEx(key, "")
                    if val and Path(val).exists():
                        return str(val)
            except OSError:
                continue
        return None

    def open_application(self, app_name: str) -> AppLaunchResult:
        query = app_name.strip().lower()
        if not query:
            return AppLaunchResult(ok=False, message="Application name is empty.")

        decision = self.permissions.check_and_confirm(
            "app_open", f"Open application '{app_name}'", details={"app_name": app_name}
        )
        if not decision.approved:
            return AppLaunchResult(ok=False, message=decision.reason)

        # 1. Built-in / known apps
        if query in BUILTIN_APPS:
            entry = BUILTIN_APPS[query]
            cmd = entry["cmd"]
            procs = entry["procs"]
            if entry.get("uri"):
                os.startfile(cmd)  # type: ignore[attr-defined]
                time.sleep(1.0)
                ver = verify_process_running(procs)
                return AppLaunchResult(ok=ver.ok, message=ver.message, verification=ver, target=cmd)
            try:
                proc = subprocess.Popen(cmd, shell=False)
                time.sleep(1.0)
                ver = verify_process_running(procs, pid=proc.pid)
                return AppLaunchResult(ok=ver.ok, message=ver.message, verification=ver, target=cmd)
            except FileNotFoundError:
                pass
            except Exception as exc:
                return AppLaunchResult(ok=False, message=f"Failed to start {app_name}: {exc}")

        # 2. Registry App Paths
        reg_path = self._lookup_registry_app_path(query)
        if reg_path:
            try:
                proc = subprocess.Popen([reg_path], shell=False)
                time.sleep(1.0)
                ver = verify_process_running([Path(reg_path).name], pid=proc.pid)
                return AppLaunchResult(ok=ver.ok, message=ver.message, verification=ver, target=reg_path)
            except Exception as exc:
                return AppLaunchResult(ok=False, message=f"Failed launching {reg_path}: {exc}")

        # 3. Start Menu shortcuts fuzzy match
        apps = self.discover_installed_apps()
        exact = apps.get(query)
        match_key = query if exact else next((k for k in apps if query in k), None)
        if match_key:
            target = apps[match_key]
            try:
                os.startfile(target)  # type: ignore[attr-defined]
                time.sleep(1.2)
                ver = VerificationResult(
                    ok=True,
                    state=VerificationState.COMPLETED,
                    message=f"Launched '{match_key}' via shortcut: {target}",
                    evidence={"shortcut": target},
                )
                return AppLaunchResult(ok=True, message=ver.message, verification=ver, target=target)
            except Exception as exc:
                return AppLaunchResult(ok=False, message=f"Failed opening shortcut '{target}': {exc}")

        return AppLaunchResult(
            ok=False,
            message=f"Application '{app_name}' was not found on this PC.",
        )

    def close_application(self, app_name: str) -> AppLaunchResult:
        query = app_name.strip().lower()
        target_names = BUILTIN_APPS.get(query, {}).get("procs", [f"{query}.exe", query])

        if any(p in PROTECTED_PROCESSES for p in target_names):
            return AppLaunchResult(ok=False, message=f"Refusing to close protected Windows process '{app_name}'.")

        decision = self.permissions.check_and_confirm(
            "app_close",
            f"Close running application '{app_name}'",
            details={"app_name": app_name, "targets": target_names},
        )
        if not decision.approved:
            return AppLaunchResult(ok=False, message=decision.reason)

        matched: list[psutil.Process] = []
        for proc in psutil.process_iter(["pid", "name"]):
            pname = (proc.info.get("name") or "").lower()
            if pname in PROTECTED_PROCESSES:
                continue
            if any(t.lower() in pname for t in target_names):
                matched.append(proc)

        if not matched:
            return AppLaunchResult(ok=False, message=f"No running process found matching '{app_name}'.")

        for proc in matched:
            try:
                proc.terminate()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass

        _, alive = psutil.wait_procs(matched, timeout=3.0)
        if not alive:
            ver = VerificationResult(
                ok=True,
                state=VerificationState.COMPLETED,
                message=f"Safely closed {len(matched)} process(es) for '{app_name}'.",
                evidence={"closed_count": len(matched)},
            )
            return AppLaunchResult(ok=True, message=ver.message, verification=ver)

        return AppLaunchResult(
            ok=False,
            message=f"{len(alive)} process(es) for '{app_name}' did not terminate cleanly.",
        )

    def resolve_folder_shortcut(self, raw_path: str) -> Path:
        from tools.locations import resolve_location

        resolved, _ = resolve_location(
            raw_path,
            workspace_dir=self.settings.get_workspace_dir(),
            default_location=str(self.settings.get("app.default_creation_location", "desktop")),
        )
        return resolved

    def open_folder(self, path_or_alias: str) -> AppLaunchResult:
        folder = self.resolve_folder_shortcut(path_or_alias)
        if (not folder.exists() or not folder.is_dir()) and any(
            seg in str(folder).lower() for seg in ("desktop", "documents", "pictures", "downloads")
        ):
            # Safe error recovery: re-resolve via Windows Known Folders if caller passed C:\Users\<user>\Desktop
            from tools.locations import get_known_folder
            for known in ("desktop", "documents", "pictures", "downloads"):
                marker = f"\\{known}"
                low_str = str(folder).lower()
                if marker in low_str:
                    idx = low_str.index(marker)
                    tail = str(folder)[idx + len(marker) :].lstrip("\\/")
                    base = get_known_folder(known)
                    candidate = (base / tail).resolve() if tail else base
                    if candidate.exists() and candidate.is_dir():
                        folder = candidate
                        break

        if not folder.exists() or not folder.is_dir():
            return AppLaunchResult(ok=False, message=f"Folder does not exist: {folder}")
        decision = self.permissions.check_and_confirm(
            "folder_open", f"Open folder '{folder}'", affected_paths=[str(folder)]
        )
        if not decision.approved:
            return AppLaunchResult(ok=False, message=decision.reason)
        os.startfile(str(folder))  # type: ignore[attr-defined]
        return AppLaunchResult(ok=True, message=f"Opened folder: {folder}", target=str(folder))

    def open_file(self, file_path: str) -> AppLaunchResult:
        p = Path(file_path).expanduser().resolve()
        if not p.exists() or not p.is_file():
            return AppLaunchResult(ok=False, message=f"File does not exist: {p}")
        decision = self.permissions.check_and_confirm(
            "file_open", f"Open file '{p.name}'", affected_paths=[str(p)]
        )
        if not decision.approved:
            return AppLaunchResult(ok=False, message=decision.reason)
        os.startfile(str(p))  # type: ignore[attr-defined]
        return AppLaunchResult(ok=True, message=f"Opened file: {p}", target=str(p))
