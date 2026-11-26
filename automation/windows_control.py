"""Windows window enumeration and focus switching via Win32 API."""

from __future__ import annotations

import ctypes
from dataclasses import dataclass

import win32con
import win32gui


@dataclass
class WindowInfo:
    hwnd: int
    title: str


def list_visible_windows() -> list[WindowInfo]:
    windows: list[WindowInfo] = []

    def _enum_cb(hwnd: int, _: int) -> None:
        if win32gui.IsWindowVisible(hwnd):
            title = win32gui.GetWindowText(hwnd).strip()
            if title:
                windows.append(WindowInfo(hwnd=hwnd, title=title))

    win32gui.EnumWindows(_enum_cb, 0)
    return windows


def focus_window(title_query: str) -> tuple[bool, str]:
    q = title_query.strip().lower()
    if not q:
        return False, "Window title query is empty."

    for win in list_visible_windows():
        if q in win.title.lower():
            try:
                if win32gui.IsIconic(win.hwnd):
                    win32gui.ShowWindow(win.hwnd, win32con.SW_RESTORE)
                # Allow foreground window switch safely
                ctypes.windll.user32.AllowSetForegroundWindow(-1)
                win32gui.SetForegroundWindow(win.hwnd)
                return True, f"Switched focus to '{win.title}'."
            except Exception as exc:
                return False, f"Found window '{win.title}' but could not focus it: {exc}"
    return False, f"No visible window matched '{title_query}'."
