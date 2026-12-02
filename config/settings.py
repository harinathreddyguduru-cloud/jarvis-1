"""Configuration loader and saver for JARVIS."""

from __future__ import annotations

import copy
import json
import os
import threading
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULTS_PATH = PROJECT_ROOT / "config" / "defaults.json"
USER_CONFIG_PATH = PROJECT_ROOT / "data" / "user_config.json"


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    result = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def resolve_path_token(raw_path: str) -> Path:
    """Expand USER_HOME, WORKSPACE, and Windows Known-Folder placeholders into concrete Paths."""
    from tools.locations import get_known_folder

    home = str(Path.home())
    ws = str(PROJECT_ROOT)
    known_map = (
        ("user_home\\desktop", str(get_known_folder("desktop"))),
        ("user_home/desktop", str(get_known_folder("desktop"))),
        ("user_home\\documents", str(get_known_folder("documents"))),
        ("user_home/documents", str(get_known_folder("documents"))),
        ("user_home\\downloads", str(get_known_folder("downloads"))),
        ("user_home/downloads", str(get_known_folder("downloads"))),
        ("user_home\\pictures", str(get_known_folder("pictures"))),
        ("user_home/pictures", str(get_known_folder("pictures"))),
        ("user_home\\videos", str(get_known_folder("videos"))),
        ("user_home/videos", str(get_known_folder("videos"))),
        ("user_home\\music", str(get_known_folder("music"))),
        ("user_home/music", str(get_known_folder("music"))),
    )
    low_raw = raw_path.strip().lower()
    for token, actual in known_map:
        if low_raw == token or low_raw.startswith(token + "\\") or low_raw.startswith(token + "/"):
            rest = raw_path.strip()[len(token) :].lstrip("\\/")
            return (Path(actual) / rest).resolve() if rest else Path(actual).resolve()
    expanded = raw_path.replace("USER_HOME", home).replace("WORKSPACE", ws)
    return Path(expanded).resolve()


class SettingsManager:
    """Manages runtime configuration backed by defaults.json and data/user_config.json."""

    def __init__(
        self,
        defaults_path: Path = DEFAULTS_PATH,
        user_config_path: Path = USER_CONFIG_PATH,
    ) -> None:
        self.defaults_path = defaults_path
        self.user_config_path = user_config_path
        self._lock = threading.RLock()
        self._data: dict[str, Any] = {}
        self.reload()

    def reload(self) -> dict[str, Any]:
        with self._lock:
            with self.defaults_path.open("r", encoding="utf-8") as fh:
                defaults = json.load(fh)
            if self.user_config_path.exists():
                try:
                    with self.user_config_path.open("r", encoding="utf-8") as fh:
                        user_cfg = json.load(fh)
                    self._data = _deep_merge(defaults, user_cfg)
                except (json.JSONDecodeError, OSError):
                    self._data = defaults
            else:
                self._data = defaults
            return self._data

    def save(self) -> None:
        with self._lock:
            self.user_config_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = self.user_config_path.with_suffix(f"{self.user_config_path.suffix}.tmp")
            with tmp_path.open("w", encoding="utf-8") as fh:
                json.dump(self._data, fh, indent=2, ensure_ascii=False)
            os.replace(tmp_path, self.user_config_path)

    def get(self, dotted_key: str, default: Any = None) -> Any:
        with self._lock:
            node: Any = self._data
            for part in dotted_key.split("."):
                if isinstance(node, dict) and part in node:
                    node = node[part]
                else:
                    return default
            return node

    def set(self, dotted_key: str, value: Any, persist: bool = True) -> None:
        with self._lock:
            parts = dotted_key.split(".")
            node = self._data
            for part in parts[:-1]:
                if part not in node or not isinstance(node[part], dict):
                    node[part] = {}
                node = node[part]
            node[parts[-1]] = value
            if persist:
                self.save()

    @property
    def data(self) -> dict[str, Any]:
        return self._data

    def get_allowed_search_roots(self) -> list[Path]:
        raw = self.get("security.allowed_search_roots", [])
        roots: list[Path] = []
        for item in raw:
            p = resolve_path_token(item)
            if p.exists():
                roots.append(p)
        return roots

    def get_blocked_paths(self) -> list[Path]:
        raw = self.get("security.blocked_paths", [])
        return [resolve_path_token(item) for item in raw]

    def get_workspace_dir(self) -> Path:
        rel = self.get("app.workspace_dir", "projects")
        path = (PROJECT_ROOT / rel).resolve()
        path.mkdir(parents=True, exist_ok=True)
        return path

    def get_data_dir(self) -> Path:
        rel = self.get("app.data_dir", "data")
        path = (PROJECT_ROOT / rel).resolve()
        path.mkdir(parents=True, exist_ok=True)
        return path

    def get_logs_dir(self) -> Path:
        rel = self.get("app.logs_dir", "logs")
        path = (PROJECT_ROOT / rel).resolve()
        path.mkdir(parents=True, exist_ok=True)
        return path
