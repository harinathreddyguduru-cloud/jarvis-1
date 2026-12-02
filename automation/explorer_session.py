"""Session-aware File Explorer controller reusing open Explorer windows via Windows Shell COM."""

from __future__ import annotations

import ctypes
import logging
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote, urlparse

import pythoncom
import win32com.client
import win32con
import win32gui

logger = logging.getLogger("jarvis.explorer")


@dataclass
class ExplorerWindowState:
    hwnd: int
    path: str
    title: str
    selected_paths: list[str] = field(default_factory=list)


def _location_url_to_path(url: str) -> str:
    if not url:
        return ""
    low = url.lower()
    if low.startswith("file:///"):
        return unquote(url[8:]).replace("/", "\\")
    if low.startswith("file://"):
        return "\\\\" + unquote(url[7:]).replace("/", "\\")
    return ""


class ExplorerSessionController:
    """Inspects and reuses open Windows File Explorer sessions instead of spawning duplicates."""

    def __init__(self) -> None:
        self.active_hwnd: int = 0
        self.history: list[str] = []
        self.last_folder: str = ""
        self.last_selected: list[str] = []

    @staticmethod
    def _focus_hwnd(hwnd: int) -> None:
        if not hwnd:
            return
        try:
            if win32gui.IsIconic(hwnd):
                win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
            ctypes.windll.user32.AllowSetForegroundWindow(-1)
            win32gui.SetForegroundWindow(hwnd)
        except Exception as exc:
            logger.debug("Explorer focus hwnd %s skipped: %s", hwnd, exc)

    def get_open_windows(self) -> list[ExplorerWindowState]:
        """Inspect live File Explorer windows, current folders, and selected files via Shell.Application."""
        result: list[ExplorerWindowState] = []
        co_init = False
        shell = None
        wins = None
        w = None
        doc = None
        sel = None
        try:
            pythoncom.CoInitialize()
            co_init = True
            shell = win32com.client.Dispatch("Shell.Application")
            wins = shell.Windows()
            fg_hwnd = 0
            try:
                fg_hwnd = win32gui.GetForegroundWindow()
            except Exception:
                pass

            for i in range(wins.Count):
                try:
                    w = wins.Item(i)
                    full_name = str(getattr(w, "FullName", "") or "").lower()
                    if "explorer.exe" not in full_name:
                        continue
                    hwnd = int(getattr(w, "HWND", 0) or 0)
                    loc_url = str(getattr(w, "LocationURL", "") or "")
                    path_str = _location_url_to_path(loc_url)
                    title = str(getattr(w, "LocationName", "") or path_str)
                    selected: list[str] = []
                    try:
                        doc = getattr(w, "Document", None)
                        if doc is not None:
                            sel = doc.SelectedItems()
                            for j in range(min(sel.Count, 25)):
                                sp = str(getattr(sel.Item(j), "Path", "") or "")
                                if sp:
                                    selected.append(sp)
                    except Exception:
                        pass
                    finally:
                        sel = None
                        doc = None
                    state = ExplorerWindowState(hwnd=hwnd, path=path_str, title=title, selected_paths=selected)
                    if hwnd == fg_hwnd:
                        result.insert(0, state)
                    else:
                        result.append(state)
                except Exception:
                    continue
                finally:
                    w = None
        except Exception as exc:
            logger.debug("Shell.Application Windows() unavailable: %s", exc)
        finally:
            sel = None
            doc = None
            w = None
            wins = None
            shell = None
            if co_init:
                try:
                    pythoncom.CoUninitialize()
                except Exception:
                    pass

        if result:
            top = result[0]
            self.active_hwnd = top.hwnd
            if top.path:
                self.last_folder = top.path
            self.last_selected = top.selected_paths
        return result

    def has_open_window(self) -> bool:
        return len(self.get_open_windows()) > 0

    def open_or_navigate(
        self,
        target_path: str | Path,
        new_window: bool = False,
    ) -> dict[str, object]:
        """
        Navigate an existing File Explorer window to `target_path` in-place unless `new_window=True`
        or no Explorer window exists yet. Verifies navigation via Shell COM or OS launch.
        """
        target = Path(target_path).expanduser().resolve()
        if not target.exists() or not target.is_dir():
            return {"ok": False, "reused": False, "path": str(target), "message": f"Folder does not exist: {target}"}

        if not new_window:
            co_init = False
            shell = None
            wins = None
            chosen = None
            w = None
            com_result: dict[str, object] | None = None
            try:
                pythoncom.CoInitialize()
                co_init = True
                shell = win32com.client.Dispatch("Shell.Application")
                wins = shell.Windows()
                chosen_hwnd = 0
                prev_path = ""
                for i in range(wins.Count):
                    w = wins.Item(i)
                    full_name = str(getattr(w, "FullName", "") or "").lower()
                    if "explorer.exe" not in full_name:
                        continue
                    hwnd = int(getattr(w, "HWND", 0) or 0)
                    cur_p = _location_url_to_path(str(getattr(w, "LocationURL", "") or ""))
                    if hwnd == self.active_hwnd or chosen is None:
                        chosen = w
                        chosen_hwnd = hwnd
                        prev_path = cur_p
                        if hwnd == self.active_hwnd:
                            break

                if chosen is not None:
                    self._focus_hwnd(chosen_hwnd)
                    # Already displaying exact target folder?
                    if prev_path and Path(prev_path).resolve() == target:
                        self.active_hwnd = chosen_hwnd
                        self.last_folder = str(target)
                        com_result = {
                            "ok": True,
                            "reused": True,
                            "hwnd": chosen_hwnd,
                            "path": str(target),
                            "message": f"Focused existing File Explorer window already showing {target}.",
                        }
                    else:
                        if prev_path and (not self.history or self.history[-1].lower() != prev_path.lower()):
                            self.history.append(prev_path)
                        chosen.Navigate2(str(target))
                        time.sleep(0.45)
                        new_loc = _location_url_to_path(str(getattr(chosen, "LocationURL", "") or ""))
                        self.active_hwnd = chosen_hwnd
                        self.last_folder = new_loc or str(target)
                        if not self.history or self.history[-1].lower() != self.last_folder.lower():
                            self.history.append(self.last_folder)
                        com_result = {
                            "ok": True,
                            "reused": True,
                            "hwnd": chosen_hwnd,
                            "path": self.last_folder,
                            "message": f"Navigated existing File Explorer window to {target}.",
                        }
            except Exception as exc:
                logger.debug("Explorer COM reuse fallback to startfile: %s", exc)
            finally:
                chosen = None
                w = None
                wins = None
                shell = None
                if co_init:
                    try:
                        pythoncom.CoUninitialize()
                    except Exception:
                        pass
            if com_result is not None:
                return com_result

        # No open window (or user requested a new Explorer window)
        try:
            os.startfile(str(target))  # type: ignore[attr-defined]
            time.sleep(0.75)
            open_wins = self.get_open_windows()
            hwnd = open_wins[0].hwnd if open_wins else 0
            self.active_hwnd = hwnd or self.active_hwnd
            self.last_folder = str(target)
            if not self.history or self.history[-1].lower() != str(target).lower():
                self.history.append(str(target))
            return {
                "ok": True,
                "reused": False,
                "hwnd": self.active_hwnd,
                "path": str(target),
                "message": f"Opened File Explorer at {target}.",
            }
        except Exception as exc:
            return {"ok": False, "reused": False, "path": str(target), "message": f"Failed opening Explorer: {exc}"}

    def go_back(self) -> dict[str, object]:
        """Navigate backward in the active File Explorer session."""
        co_init = False
        shell = None
        wins = None
        chosen = None
        w = None
        back_res: dict[str, object] | None = None
        try:
            pythoncom.CoInitialize()
            co_init = True
            shell = win32com.client.Dispatch("Shell.Application")
            wins = shell.Windows()
            chosen_hwnd = 0
            cur_before = ""
            for i in range(wins.Count):
                w = wins.Item(i)
                full_name = str(getattr(w, "FullName", "") or "").lower()
                if "explorer.exe" not in full_name:
                    continue
                hwnd = int(getattr(w, "HWND", 0) or 0)
                if hwnd == self.active_hwnd or chosen is None:
                    chosen = w
                    chosen_hwnd = hwnd
                    cur_before = _location_url_to_path(str(getattr(w, "LocationURL", "") or ""))
                    if hwnd == self.active_hwnd:
                        break
            if chosen is not None:
                self._focus_hwnd(chosen_hwnd)
                try:
                    chosen.GoBack()
                    time.sleep(0.45)
                    after = _location_url_to_path(str(getattr(chosen, "LocationURL", "") or ""))
                    if after and after.lower() != cur_before.lower():
                        self.last_folder = after
                        back_res = {"ok": True, "path": after, "message": f"Navigated back to {after}."}
                except Exception:
                    pass
                if back_res is None and len(self.history) >= 2:
                    self.history.pop()
                    prev = self.history[-1]
                    chosen.Navigate2(prev)
                    time.sleep(0.4)
                    self.last_folder = prev
                    back_res = {"ok": True, "path": prev, "message": f"Navigated back to {prev}."}
        except Exception as exc:
            logger.debug("Explorer go_back error: %s", exc)
        finally:
            chosen = None
            w = None
            wins = None
            shell = None
            if co_init:
                try:
                    pythoncom.CoUninitialize()
                except Exception:
                    pass

        if back_res is not None:
            return back_res
        return {"ok": False, "path": "", "message": "No active File Explorer window or navigation history available to go back."}
