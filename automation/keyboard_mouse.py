"""Safe, bounded Windows keyboard/mouse automation helpers."""

from __future__ import annotations

import time
import win32api
import win32con


def press_hotkey(*vk_codes: int, delay: float = 0.05) -> None:
    """Press and release a key combination safely."""
    for code in vk_codes:
        win32api.keybd_event(code, 0, 0, 0)
        time.sleep(delay)
    for code in reversed(vk_codes):
        win32api.keybd_event(code, 0, win32con.KEYEVENTF_KEYUP, 0)
        time.sleep(delay)


def get_screen_resolution() -> tuple[int, int]:
    return (
        win32api.GetSystemMetrics(win32con.SM_CXSCREEN),
        win32api.GetSystemMetrics(win32con.SM_CYSCREEN),
    )
