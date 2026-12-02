"""Windows window enumeration, focusing, snapping, minimizing, maximizing, and closing via Win32 API."""

from __future__ import annotations

import ctypes
from dataclasses import dataclass

import win32api
import win32con
import win32gui


@dataclass
class WindowInfo:
    hwnd: int
    title: str


def list_visible_windows() -> list[WindowInfo]:
    windows: list[WindowInfo] = []

    def _enum_cb(hwnd: int, _: int) -> bool:
        try:
            if win32gui.IsWindowVisible(hwnd):
                title = win32gui.GetWindowText(hwnd).strip()
                if title:
                    windows.append(WindowInfo(hwnd=hwnd, title=title))
        except Exception:
            pass
        return True

    try:
        win32gui.EnumWindows(_enum_cb, 0)
    except Exception:
        # Handle transient Win32 EnumWindows error (e.g. error 158 segment unlocked) gracefully with collected items
        pass
    return windows


def _find_window(title_query: str) -> WindowInfo | None:
    q = title_query.strip().lower()
    if not q:
        return None
    for win in list_visible_windows():
        if q in win.title.lower():
            return win
    return None


def focus_window(title_query: str) -> tuple[bool, str]:
    q = title_query.strip().lower()
    if not q:
        return False, "Window title query is empty."
    win = _find_window(q)
    if not win:
        return False, f"No visible window matched '{title_query}'."
    try:
        if win32gui.IsIconic(win.hwnd):
            win32gui.ShowWindow(win.hwnd, win32con.SW_RESTORE)
        ctypes.windll.user32.AllowSetForegroundWindow(-1)
        win32gui.SetForegroundWindow(win.hwnd)
        return True, f"Switched focus to '{win.title}'."
    except Exception as exc:
        return False, f"Found window '{win.title}' but could not focus it: {exc}"


def manage_window(action: str, title_query: str = "") -> tuple[bool, str]:
    act = action.strip().lower()
    if act == "list":
        wins = [w.title for w in list_visible_windows()[:25]]
        return True, f"Visible windows ({len(wins)}): " + "; ".join(wins)

    win = _find_window(title_query) if title_query.strip() else None
    if win is None and not title_query.strip():
        hwnd = win32gui.GetForegroundWindow()
        title = win32gui.GetWindowText(hwnd).strip() or "Foreground Window"
        win = WindowInfo(hwnd=hwnd, title=title)
    if win is None:
        return False, f"No visible window matched '{title_query}'."

    try:
        if act == "focus":
            return focus_window(win.title)
        if act == "minimize":
            win32gui.ShowWindow(win.hwnd, win32con.SW_MINIMIZE)
            return True, f"Minimized '{win.title}'."
        if act == "maximize":
            win32gui.ShowWindow(win.hwnd, win32con.SW_MAXIMIZE)
            return True, f"Maximized '{win.title}'."
        if act == "restore":
            win32gui.ShowWindow(win.hwnd, win32con.SW_RESTORE)
            return True, f"Restored '{win.title}'."
        if act == "close":
            win32gui.PostMessage(win.hwnd, win32con.WM_CLOSE, 0, 0)
            return True, f"Sent close request to '{win.title}'."
        if act in ("snap_left", "snap_right"):
            sw = win32api.GetSystemMetrics(win32con.SM_CXSCREEN)
            sh = win32api.GetSystemMetrics(win32con.SM_CYSCREEN) - 48
            win32gui.ShowWindow(win.hwnd, win32con.SW_RESTORE)
            x = 0 if act == "snap_left" else sw // 2
            win32gui.MoveWindow(win.hwnd, x, 0, sw // 2, sh, True)
            return True, f"Snapped '{win.title}' to {'left' if act == 'snap_left' else 'right'} half."
        return False, f"Unsupported window action '{action}'."
    except Exception as exc:
        return False, f"Window action '{act}' failed on '{win.title}': {exc}"
