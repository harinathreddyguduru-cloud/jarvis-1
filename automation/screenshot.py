"""Desktop screenshot capture with verification."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import mss
from PIL import Image

from config.settings import SettingsManager
from core.verification import verify_file_exists


def capture_screenshot(settings: SettingsManager, name: str = "capture") -> tuple[bool, Path | None, str]:
    out_dir = settings.get_data_dir() / "screenshots"
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    safe_name = "".join(c for c in name if c.isalnum() or c in ("_", "-")) or "capture"
    out_path = out_dir / f"{safe_name}_{stamp}.png"

    try:
        with mss.mss() as sct:
            monitor = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
            raw = sct.grab(monitor)
            img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
            img.save(str(out_path), format="PNG")
    except Exception as exc:
        return False, None, f"Screenshot capture failed: {exc}"

    ver = verify_file_exists(out_path, min_bytes=100)
    if ver.ok:
        return True, out_path, ver.message
    return False, None, ver.message
