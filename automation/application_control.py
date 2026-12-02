"""Windows application discovery, existing-session reuse, launching, closing, and folder/file opening."""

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
import win32con
import win32gui
import win32process

from automation.explorer_session import ExplorerSessionController
from automation.system_apps import (
    SystemAppEntry,
    is_launch_target_available,
    resolve_system_app,
)
from automation.windows_control import focus_window, list_visible_windows
from config.settings import SettingsManager
from core.permissions import PermissionManager
from core.verification import (
    VerificationResult,
    VerificationState,
    verify_process_running,
    verify_window_title_exists,
)

logger = logging.getLogger("jarvis.apps")

BUILTIN_APPS: dict[str, dict[str, Any]] = {
    "notepad": {"cmd": "notepad.exe", "procs": ["notepad.exe"]},
    "calculator": {"cmd": "calc.exe", "procs": ["calculatorapp.exe", "calc.exe"]},
    "calc": {"cmd": "calc.exe", "procs": ["calculatorapp.exe", "calc.exe"]},
    "paint": {"cmd": "mspaint.exe", "procs": ["mspaint.exe"]},
    "cmd": {"cmd": "cmd.exe", "procs": ["cmd.exe"]},
    "powershell": {"cmd": "powershell.exe", "procs": ["powershell.exe"]},
    "explorer": {"cmd": "explorer.exe", "procs": ["explorer.exe"]},
    "file explorer": {"cmd": "explorer.exe", "procs": ["explorer.exe"]},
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
    "dwm.exe",
    "smss.exe",
    "system",
    "system idle process",
    "registry",
    "memory compression",
}


@dataclass
class AppLaunchResult:
    ok: bool
    message: str
    verification: VerificationResult | None = None
    target: str = ""
    reused: bool = False


class ApplicationController:
    """Discovers, reuses running instances, opens, closes, and verifies Windows apps, Explorer, and files."""

    def __init__(self, settings: SettingsManager, permissions: PermissionManager) -> None:
        self.settings = settings
        self.permissions = permissions
        self._shortcut_cache: dict[str, Path] | None = None
        self.explorer = ExplorerSessionController()

    @staticmethod
    def find_running_window(proc_hints: list[str], title_hints: list[str] | None = None) -> tuple[int, str, str] | None:
        """Return (hwnd, title, proc_name) for an existing visible window matching process or title hints."""
        p_low = [p.lower() for p in proc_hints if p]
        t_low = [t.lower() for t in (title_hints or []) if t]
        for w in list_visible_windows():
            if "j.a.r.v.i.s" in w.title.lower():
                continue
            pname = ""
            try:
                _, pid = win32process.GetWindowThreadProcessId(w.hwnd)
                if pid:
                    pname = psutil.Process(pid).name().lower()
            except Exception:
                pass
            if pname and any(h == pname or h in pname for h in p_low):
                return w.hwnd, w.title, pname
            if t_low and any(h in w.title.lower() for h in t_low):
                return w.hwnd, w.title, pname
        return None

    @staticmethod
    def _activate_hwnd(hwnd: int) -> bool:
        try:
            if win32gui.IsIconic(hwnd):
                win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
            import ctypes
            ctypes.windll.user32.AllowSetForegroundWindow(-1)
            win32gui.SetForegroundWindow(hwnd)
            return True
        except Exception:
            return False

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

    def open_system_app(
        self,
        entry: SystemAppEntry,
        uri_override: str = "",
        display_override: str = "",
        force_new: bool = False,
    ) -> AppLaunchResult:
        """Launch or reuse a registered Windows system utility or Settings URI and verify launch."""
        display = display_override or entry.display_name
        method = "uri" if uri_override else entry.launch_method
        target = uri_override or entry.target

        # Handle File Explorer system tool through ExplorerSessionController to avoid duplicates
        if entry.canonical_id == "file_explorer" and not force_new:
            open_exps = self.explorer.get_open_windows()
            if open_exps:
                self.explorer._focus_hwnd(open_exps[0].hwnd)
                ver = VerificationResult(
                    ok=True,
                    state=VerificationState.COMPLETED,
                    message=f"Focused existing File Explorer window ({open_exps[0].path or open_exps[0].title}).",
                    evidence={"hwnd": open_exps[0].hwnd, "path": open_exps[0].path, "reused": True},
                )
                return AppLaunchResult(ok=True, message=ver.message, verification=ver, target=open_exps[0].path or target, reused=True)

        if not is_launch_target_available(method, target) and entry.fallback_target:
            method = entry.fallback_method or method
            target = entry.fallback_target

        if not is_launch_target_available(method, target):
            return AppLaunchResult(
                ok=False,
                message=f"System tool '{display}' ({target}) is not available on this Windows installation.",
                target=target,
            )

        decision = self.permissions.check_and_confirm(
            "app_open",
            f"Open Windows system tool '{display}' ({target})",
            details={"app_name": display, "target": target, "method": method, "sensitive": entry.sensitive},
        )
        if not decision.approved:
            return AppLaunchResult(ok=False, message=decision.reason, target=target)

        # Reuse non-URI running system utility window if already visible (unless URI switches Settings section)
        if not force_new and method != "uri" and entry.canonical_id != "file_explorer":
            existing = self.find_running_window(list(entry.process_names), list(entry.window_hints))
            if existing is not None:
                hwnd, wtitle, _ = existing
                self._activate_hwnd(hwnd)
                ver = VerificationResult(
                    ok=True,
                    state=VerificationState.COMPLETED,
                    message=f"Activated already-running {display} window ('{wtitle}').",
                    evidence={"hwnd": hwnd, "reused": True},
                )
                return AppLaunchResult(ok=True, message=ver.message, verification=ver, target=target, reused=True)

        pid: int | None = None
        try:
            if method in ("uri", "msc", "cpl"):
                os.startfile(target)  # type: ignore[attr-defined]
            else:
                flags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0) if entry.new_console else 0
                proc = subprocess.Popen([target], shell=False, creationflags=flags)
                pid = proc.pid
        except Exception as exc:
            if entry.fallback_target and target != entry.fallback_target:
                try:
                    fb_target = entry.fallback_target
                    fb_method = entry.fallback_method or "uri"
                    if fb_method in ("uri", "msc", "cpl"):
                        os.startfile(fb_target)  # type: ignore[attr-defined]
                    else:
                        proc = subprocess.Popen([fb_target], shell=False)
                        pid = proc.pid
                    target = fb_target
                    method = fb_method
                except Exception as fb_exc:
                    return AppLaunchResult(ok=False, message=f"Failed to open {display}: {fb_exc}", target=target)
            else:
                return AppLaunchResult(ok=False, message=f"Failed to open {display} ({target}): {exc}", target=target)

        time.sleep(0.9)
        if entry.canonical_id == "file_explorer":
            open_exps = self.explorer.get_open_windows()
            if open_exps:
                ver = VerificationResult(
                    ok=True,
                    state=VerificationState.COMPLETED,
                    message=f"Opened File Explorer ({open_exps[0].path or open_exps[0].title}).",
                    evidence={"hwnd": open_exps[0].hwnd},
                )
                return AppLaunchResult(ok=True, message=ver.message, verification=ver, target=open_exps[0].path or target)

        procs = list(entry.process_names)
        ver_proc = verify_process_running(procs, pid=pid) if (procs or pid is not None) else None
        ver_win = verify_window_title_exists(list(entry.window_hints)) if entry.window_hints else None

        if ver_win and ver_win.ok:
            return AppLaunchResult(ok=True, message=f"Opened {display} via {method.upper()} ({target}). {ver_win.message}", verification=ver_win, target=target)
        if ver_proc and ver_proc.ok:
            return AppLaunchResult(ok=True, message=f"Opened {display} via {method.upper()} ({target}). {ver_proc.message}", verification=ver_proc, target=target)
        if pid is not None:
            ver = VerificationResult(ok=True, state=VerificationState.COMPLETED, message=f"Launched {display} ({target}, PID {pid}).", evidence={"pid": pid, "target": target})
            return AppLaunchResult(ok=True, message=ver.message, verification=ver, target=target)
        return AppLaunchResult(ok=False, message=f"Attempted to open {display} ({target}), but could not verify its process or window.", verification=ver_proc or ver_win, target=target)

    def open_application(self, app_name: str, force_new: bool = False) -> AppLaunchResult:
        query = app_name.strip().lower()
        if not query:
            return AppLaunchResult(ok=False, message="Application name is empty.")

        # 0. Dedicated Windows System Application Registry (including File Explorer session handling)
        sys_entry = resolve_system_app(app_name)
        if sys_entry is not None:
            return self.open_system_app(sys_entry, force_new=force_new)

        decision = self.permissions.check_and_confirm(
            "app_open", f"Open application '{app_name}'", details={"app_name": app_name}
        )
        if not decision.approved:
            return AppLaunchResult(ok=False, message=decision.reason)

        # Reuse existing visible application window before spawning a duplicate instance!
        if not force_new:
            hint_procs = BUILTIN_APPS.get(query, {}).get("procs", [f"{query}.exe", query])
            existing = self.find_running_window(hint_procs, [query])
            if existing is not None:
                hwnd, wtitle, pname = existing
                self._activate_hwnd(hwnd)
                ver = VerificationResult(
                    ok=True,
                    state=VerificationState.COMPLETED,
                    message=f"Activated existing '{wtitle}' window instead of opening a duplicate instance.",
                    evidence={"hwnd": hwnd, "process": pname, "reused": True},
                )
                return AppLaunchResult(ok=True, message=ver.message, verification=ver, target=pname or query, reused=True)

        # 1. Built-in / known apps
        if query in BUILTIN_APPS:
            entry = BUILTIN_APPS[query]
            cmd = entry["cmd"]
            procs = entry["procs"]
            if entry.get("uri"):
                os.startfile(cmd)  # type: ignore[attr-defined]
                time.sleep(0.9)
                ver = verify_process_running(procs)
                return AppLaunchResult(ok=ver.ok, message=ver.message, verification=ver, target=cmd)
            try:
                proc = subprocess.Popen(cmd, shell=False)
                time.sleep(0.9)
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
                time.sleep(0.9)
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
                time.sleep(1.0)
                ver = VerificationResult(
                    ok=True,
                    state=VerificationState.COMPLETED,
                    message=f"Launched '{match_key}' via shortcut: {target}",
                    evidence={"shortcut": target},
                )
                return AppLaunchResult(ok=True, message=ver.message, verification=ver, target=target)
            except Exception as exc:
                return AppLaunchResult(ok=False, message=f"Failed opening shortcut '{target}': {exc}")

        return AppLaunchResult(ok=False, message=f"Application '{app_name}' was not found on this PC.")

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
            if not pname or pname in PROTECTED_PROCESSES:
                continue
            p_stem = pname.removesuffix(".exe")
            if any(pname == t.lower() or p_stem == t.lower().removesuffix(".exe") for t in target_names):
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

        return AppLaunchResult(ok=False, message=f"{len(alive)} process(es) for '{app_name}' did not terminate cleanly.")

    def resolve_folder_shortcut(self, raw_path: str) -> Path:
        from tools.locations import resolve_location

        resolved, _ = resolve_location(
            raw_path,
            workspace_dir=self.settings.get_workspace_dir(),
            default_location=str(self.settings.get("app.default_creation_location", "desktop")),
        )
        return resolved

    def open_folder(self, path_or_alias: str, new_window: bool = False) -> AppLaunchResult:
        folder = self.resolve_folder_shortcut(path_or_alias)
        if not folder.exists() or not folder.is_dir():
            import re
            m = re.match(
                r"^[a-zA-Z]:\\Users\\[^\\]+\\(desktop|documents|pictures|downloads|videos|music)(?:\\(.*))?$",
                str(folder),
                flags=re.I,
            )
            if m:
                from tools.locations import get_known_folder
                known = m.group(1).lower()
                tail = (m.group(2) or "").lstrip("\\/")
                base = get_known_folder(known)
                candidate = (base / tail).resolve() if tail else base
                if candidate.exists() and candidate.is_dir():
                    folder = candidate

        if not folder.exists() or not folder.is_dir():
            return AppLaunchResult(ok=False, message=f"Folder does not exist: {folder}")
        decision = self.permissions.check_and_confirm(
            "folder_open", f"Open folder '{folder}'", affected_paths=[str(folder)]
        )
        if not decision.approved:
            return AppLaunchResult(ok=False, message=decision.reason)

        exp_res = self.explorer.open_or_navigate(folder, new_window=new_window)
        return AppLaunchResult(
            ok=bool(exp_res["ok"]),
            message=str(exp_res["message"]),
            target=str(exp_res.get("path") or folder),
            reused=bool(exp_res.get("reused", False)),
        )

    def go_back_explorer(self) -> AppLaunchResult:
        exp_res = self.explorer.go_back()
        return AppLaunchResult(
            ok=bool(exp_res["ok"]),
            message=str(exp_res["message"]),
            target=str(exp_res.get("path") or ""),
            reused=True,
        )

    def open_file(self, file_path: str) -> AppLaunchResult:
        p = Path(file_path).expanduser().resolve()
        if not p.exists() or not p.is_file():
            return AppLaunchResult(ok=False, message=f"File does not exist: {p}")
        decision = self.permissions.check_and_confirm(
            "file_open", f"Open file '{p.name}'", affected_paths=[str(p)]
        )
        if not decision.approved:
            return AppLaunchResult(ok=False, message=decision.reason)
        try:
            os.startfile(str(p))  # type: ignore[attr-defined]
        except OSError as exc:
            return AppLaunchResult(ok=False, message=f"Failed opening file '{p.name}': {exc}", target=str(p))
        return AppLaunchResult(ok=True, message=f"Opened file: {p}", target=str(p))
