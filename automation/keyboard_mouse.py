"""Safe Windows keyboard/mouse automation helpers (Win32 API + Unicode SendInput)."""

from __future__ import annotations

import ctypes
import time
import win32api
import win32con

VK_MAP: dict[str, int] = {
    "ctrl": win32con.VK_CONTROL,
    "control": win32con.VK_CONTROL,
    "alt": win32con.VK_MENU,
    "shift": win32con.VK_SHIFT,
    "win": win32con.VK_LWIN,
    "enter": win32con.VK_RETURN,
    "return": win32con.VK_RETURN,
    "esc": win32con.VK_ESCAPE,
    "escape": win32con.VK_ESCAPE,
    "tab": win32con.VK_TAB,
    "space": win32con.VK_SPACE,
    "backspace": win32con.VK_BACK,
    "delete": win32con.VK_DELETE,
    "del": win32con.VK_DELETE,
    "insert": win32con.VK_INSERT,
    "home": win32con.VK_HOME,
    "end": win32con.VK_END,
    "pageup": win32con.VK_PRIOR,
    "pgup": win32con.VK_PRIOR,
    "pagedown": win32con.VK_NEXT,
    "pgdn": win32con.VK_NEXT,
    "up": win32con.VK_UP,
    "down": win32con.VK_DOWN,
    "left": win32con.VK_LEFT,
    "right": win32con.VK_RIGHT,
    "f1": win32con.VK_F1,
    "f2": win32con.VK_F2,
    "f3": win32con.VK_F3,
    "f4": win32con.VK_F4,
    "f5": win32con.VK_F5,
    "f6": win32con.VK_F6,
    "f7": win32con.VK_F7,
    "f8": win32con.VK_F8,
    "f9": win32con.VK_F9,
    "f10": win32con.VK_F10,
    "f11": win32con.VK_F11,
    "f12": win32con.VK_F12,
    "-": 0xBD,
    "=": 0xBB,
    ",": 0xBC,
    ".": 0xBE,
    "/": 0xBF,
}


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", ctypes.c_long),
        ("dy", ctypes.c_long),
        ("mouseData", ctypes.c_ulong),
        ("dwFlags", ctypes.c_ulong),
        ("time", ctypes.c_ulong),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", ctypes.c_ushort),
        ("wScan", ctypes.c_ushort),
        ("dwFlags", ctypes.c_ulong),
        ("time", ctypes.c_ulong),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT), ("padding", ctypes.c_ubyte * 32)]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", ctypes.c_ulong), ("union", _INPUT_UNION)]


def press_hotkey(*vk_codes: int, delay: float = 0.04) -> None:
    """Press and release a key combination safely, releasing modifiers on error."""
    pressed: list[int] = []
    try:
        for code in vk_codes:
            win32api.keybd_event(code, 0, 0, 0)
            pressed.append(code)
            time.sleep(delay)
    finally:
        for code in reversed(pressed):
            win32api.keybd_event(code, 0, win32con.KEYEVENTF_KEYUP, 0)
            time.sleep(delay)


def send_hotkey_str(combo: str) -> None:
    """Press a named key combo like 'ctrl+c', 'alt+tab', or 'win+d'."""
    codes: list[int] = []
    for part in combo.lower().replace(" ", "").split("+"):
        if not part:
            continue
        if part in VK_MAP:
            codes.append(VK_MAP[part])
        elif len(part) == 1 and part.isalnum():
            codes.append(ord(part.upper()))
    if codes:
        press_hotkey(*codes)


def type_text(text: str, interval: float = 0.005) -> None:
    """Type Unicode text using Win32 SendInput cleanly."""
    for ch in text:
        code = ord(ch)
        for flags in (0x0004, 0x0004 | 0x0002):  # KEYEVENTF_UNICODE | KEYEVENTF_KEYUP
            inp = _INPUT(type=1)
            inp.union.ki = _KEYBDINPUT(wVk=0, wScan=code, dwFlags=flags, time=0, dwExtraInfo=0)
            ctypes.windll.user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))
        if interval > 0:
            time.sleep(interval)


def get_screen_resolution() -> tuple[int, int]:
    return (
        win32api.GetSystemMetrics(win32con.SM_CXSCREEN),
        win32api.GetSystemMetrics(win32con.SM_CYSCREEN),
    )


def move_mouse(x: int, y: int) -> None:
    win32api.SetCursorPos((int(x), int(y)))


def click_mouse(x: int | None = None, y: int | None = None, button: str = "left", double: bool = False) -> None:
    if x is not None and y is not None:
        move_mouse(x, y)
        time.sleep(0.03)
    btn = button.lower().strip()
    if btn == "right":
        down, up = win32con.MOUSEEVENTF_RIGHTDOWN, win32con.MOUSEEVENTF_RIGHTUP
    elif btn == "middle":
        down, up = win32con.MOUSEEVENTF_MIDDLEDOWN, win32con.MOUSEEVENTF_MIDDLEUP
    else:
        down, up = win32con.MOUSEEVENTF_LEFTDOWN, win32con.MOUSEEVENTF_LEFTUP
    loops = 2 if double else 1
    for _ in range(loops):
        win32api.mouse_event(down, 0, 0, 0, 0)
        time.sleep(0.02)
        win32api.mouse_event(up, 0, 0, 0, 0)
        time.sleep(0.04)


def scroll_mouse(clicks: int = -3) -> None:
    win32api.mouse_event(win32con.MOUSEEVENTF_WHEEL, 0, 0, int(clicks) * 120, 0)
