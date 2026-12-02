"""Reliable Windows Known-Folder and user location resolver (supports OneDrive & folder redirection)."""

from __future__ import annotations

import ctypes
import logging
import os
import winreg
from pathlib import Path
from uuid import UUID

logger = logging.getLogger("jarvis.locations")

# Official Windows KNOWNFOLDERID GUIDs
KNOWN_FOLDER_GUIDS: dict[str, str] = {
    "desktop": "{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}",
    "documents": "{FDD39AD0-238F-46AF-ADB4-6C85480369C7}",
    "downloads": "{374DE290-123F-4565-9164-39C4925E467B}",
    "pictures": "{33E28130-4E1E-4676-835A-98395C3BC3BB}",
    "videos": "{18989B1D-99B5-455B-841C-AB7C74E4DDFC}",
    "music": "{4BD8D571-6D19-48D3-BE97-422220080E43}",
}

SHELL_REG_NAMES: dict[str, str] = {
    "desktop": "Desktop",
    "documents": "Personal",
    "downloads": "{374DE290-123F-4565-9164-39C4925E467B}",
    "pictures": "My Pictures",
    "videos": "My Video",
    "music": "My Music",
}

FOLDER_ALIASES: dict[str, str] = {
    "desktop": "desktop",
    "desk": "desktop",
    "documents": "documents",
    "document": "documents",
    "docs": "documents",
    "my documents": "documents",
    "downloads": "downloads",
    "download": "downloads",
    "pictures": "pictures",
    "photos": "pictures",
    "pics": "pictures",
    "videos": "videos",
    "video": "videos",
    "music": "music",
    "home": "home",
    "user": "home",
}


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_ulong),
        ("Data2", ctypes.c_ushort),
        ("Data3", ctypes.c_ushort),
        ("Data4", ctypes.c_ubyte * 8),
    ]


def _sh_get_known_folder_path(guid_str: str) -> Path | None:
    """Query Windows Shell32 SHGetKnownFolderPath for the real redirected folder path."""
    try:
        u = UUID(guid_str)
        guid = _GUID()
        guid.Data1, guid.Data2, guid.Data3 = u.fields[0], u.fields[1], u.fields[2]
        raw_bytes = u.bytes_le
        for i in range(8):
            guid.Data4[i] = raw_bytes[8 + i]

        ptr = ctypes.c_wchar_p()
        hr = ctypes.windll.shell32.SHGetKnownFolderPath(
            ctypes.byref(guid), 0, None, ctypes.byref(ptr)
        )
        if hr == 0 and ptr.value:
            path = Path(ptr.value).resolve()
            ctypes.windll.ole32.CoTaskMemFree(ptr)
            return path
    except Exception as exc:
        logger.debug("SHGetKnownFolderPath failed for %s: %s", guid_str, exc)
    return None


def _registry_shell_folder(key_name: str) -> Path | None:
    try:
        subkey = r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, subkey) as key:
            raw_val, _ = winreg.QueryValueEx(key, key_name)
            if raw_val:
                expanded = os.path.expandvars(str(raw_val))
                return Path(expanded).resolve()
    except OSError:
        pass
    return None


def get_known_folder(name: str) -> Path:
    """Resolve real Windows user folder (handling OneDrive & custom folder redirection)."""
    canonical = FOLDER_ALIASES.get(name.strip().lower(), name.strip().lower())
    home = Path.home().resolve()
    if canonical == "home":
        return home

    # 1. Windows Known Folder API
    guid = KNOWN_FOLDER_GUIDS.get(canonical)
    if guid:
        p = _sh_get_known_folder_path(guid)
        if p and p.exists():
            return p

    # 2. Windows Registry User Shell Folders
    reg_key = SHELL_REG_NAMES.get(canonical)
    if reg_key:
        p = _registry_shell_folder(reg_key)
        if p and p.exists():
            return p

    # 3. OneDrive / standard home folder fallback
    cap = canonical.capitalize()
    candidates = [
        home / "OneDrive" / cap,
        home / cap,
    ]
    for c in candidates:
        if c.exists():
            return c.resolve()

    # Last resort: return first candidate even if missing so callers can surface real path
    if guid:
        p = _sh_get_known_folder_path(guid)
        if p:
            return p
    return (home / cap).resolve()


def get_all_known_folders(workspace_dir: Path | None = None) -> dict[str, Path]:
    folders = {
        "desktop": get_known_folder("desktop"),
        "documents": get_known_folder("documents"),
        "downloads": get_known_folder("downloads"),
        "pictures": get_known_folder("pictures"),
        "videos": get_known_folder("videos"),
        "music": get_known_folder("music"),
        "home": Path.home().resolve(),
    }
    if workspace_dir is not None:
        folders["projects"] = workspace_dir.resolve()
        folders["workspace"] = workspace_dir.resolve()
    return folders


def resolve_location(
    raw_location: str = "",
    workspace_dir: Path | None = None,
    default_location: str = "desktop",
    current_dir: Path | None = None,
) -> tuple[Path, str]:
    """
    Resolve a location name, shortcut, or explicit path into (Path, human_label).

    Handles Windows known folders (including OneDrive redirection), workspace/projects,
    context 'current'/'there', and explicit filesystem paths.
    """
    loc = raw_location.strip()
    low = loc.lower()

    if not loc:
        if default_location.lower() in ("workspace", "projects") and workspace_dir is not None:
            return workspace_dir.resolve(), "JARVIS Workspace"
        if default_location.lower() == "current" and current_dir is not None and current_dir.exists():
            return current_dir.resolve(), current_dir.name
        return resolve_location(
            default_location or "desktop",
            workspace_dir=workspace_dir,
            current_dir=current_dir,
        )

    if low in ("current", "current folder", "here", "there", "inside it", "inside that", "this folder", "."):
        if current_dir is not None and current_dir.exists():
            return current_dir.resolve(), current_dir.name
        if low in ("current", "current folder", "here", "this folder", "."):
            cwd = Path.cwd().resolve()
            return cwd, cwd.name or str(cwd)

    if low in ("projects", "project", "workspace", "jarvis workspace") and workspace_dir is not None:
        return workspace_dir.resolve(), "JARVIS Workspace"

    # Support explicit OneDrive/<KnownFolder> phrasing cleanly
    for sep in ("\\", "/"):
        if low.startswith(f"onedrive{sep}"):
            tail = loc.split(sep, 1)[1].strip("\\/")
            tail_low = tail.lower()
            if tail_low in FOLDER_ALIASES:
                canon = FOLDER_ALIASES[tail_low]
                return get_known_folder(canon), canon.capitalize()

    canonical = FOLDER_ALIASES.get(low)
    if canonical:
        resolved = get_known_folder(canonical)
        return resolved, canonical.capitalize()

    # Check if user wrote e.g. "Desktop\Subfolder" without allowing .. escape
    for alias, canon in FOLDER_ALIASES.items():
        prefix = alias + "\\"
        prefix_slash = alias + "/"
        if low.startswith(prefix) or low.startswith(prefix_slash):
            sub = loc[len(alias) + 1 :].strip("\\/")
            base = get_known_folder(canon).resolve()
            candidate = (base / sub).resolve()
            if candidate == base or base in candidate.parents:
                return candidate, f"{canon.capitalize()}\\{sub}"
            return base, canon.capitalize()

    expanded = os.path.expandvars(loc)
    p = Path(expanded).expanduser()
    if not p.is_absolute() and current_dir is not None and current_dir.exists():
        p = current_dir / p
    return p.resolve(), p.name or str(p)
