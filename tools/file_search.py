"""Intelligent local file search across permitted user folders."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from config.settings import SettingsManager
from core.permissions import PermissionManager

STOP_WORDS = {
    "find", "search", "file", "files", "folder", "related", "to", "my", "the", "a", "an",
    "in", "on", "of", "for", "ki", "lo", "sambandhinchina", "cheyyi", "unnayo", "chudu",
    "project", "document",
}

SKIP_DIRS = {
    ".git", ".venv", "venv", "node_modules", "__pycache__", "$recycle.bin", "appdata",
}


@dataclass
class FileMatch:
    name: str
    path: str
    size_bytes: int
    modified: str
    score: int
    is_dir: bool = False

    @property
    def size_human(self) -> str:
        size = float(self.size_bytes)
        for unit in ("B", "KB", "MB", "GB"):
            if size < 1024 or unit == "GB":
                return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
            size /= 1024
        return f"{self.size_bytes} B"


def _extract_keywords(query: str) -> list[str]:
    tokens = re.findall(r"[a-zA-Z0-9_\u0c00-\u0c7f]+", query.lower())
    meaningful = [t for t in tokens if t not in STOP_WORDS and len(t) >= 2]
    return meaningful or tokens


class FileSearchTool:
    """Searches permitted roots with fuzzy keyword scoring."""

    def __init__(self, settings: SettingsManager, permissions: PermissionManager) -> None:
        self.settings = settings
        self.permissions = permissions

    def search(
        self,
        query: str,
        folder: str = "",
        extension: str = "",
        max_results: int = 25,
        max_depth: int = 5,
    ) -> list[FileMatch]:
        keywords = _extract_keywords(query)
        ext_norm = extension.strip().lower()
        if ext_norm and not ext_norm.startswith("."):
            ext_norm = "." + ext_norm

        if folder.strip():
            root_candidate = self._resolve_folder(folder)
            roots = [root_candidate] if root_candidate.exists() else []
        else:
            roots = self.settings.get_allowed_search_roots()

        matches: list[FileMatch] = []
        for root in roots:
            if self.permissions.is_path_blocked(root):
                continue
            root_depth = len(root.parts)
            for dirpath, dirnames, filenames in os.walk(root):
                cur = Path(dirpath)
                dirnames[:] = [
                    d for d in dirnames
                    if d.lower() not in SKIP_DIRS and not d.startswith(".")
                ]
                if len(cur.parts) - root_depth > max_depth:
                    dirnames.clear()
                    continue

                for dname in dirnames:
                    score = self._score_name(dname, cur / dname, keywords, query)
                    if score > 0 and not ext_norm:
                        full = cur / dname
                        matches.append(self._to_match(full, score + 1, is_dir=True))

                for fname in filenames:
                    if ext_norm and not fname.lower().endswith(ext_norm):
                        continue
                    full = cur / fname
                    score = self._score_name(fname, full, keywords, query)
                    if score > 0 or (not keywords and ext_norm):
                        matches.append(self._to_match(full, max(score, 1), is_dir=False))

        matches.sort(key=lambda m: (m.score, m.modified), reverse=True)
        return matches[:max_results]

    @staticmethod
    def _score_name(name: str, full_path: Path, keywords: list[str], raw_query: str) -> int:
        low_name = name.lower()
        low_path = str(full_path).lower()
        score = 0
        if raw_query.strip().lower() in low_name:
            score += 10
        for kw in keywords:
            if kw in low_name:
                score += 4
            elif kw in low_path:
                score += 2
        return score

    @staticmethod
    def _to_match(path: Path, score: int, is_dir: bool) -> FileMatch:
        try:
            st = path.stat()
            size = 0 if is_dir else st.st_size
            mod = datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M")
        except OSError:
            size = 0
            mod = ""
        return FileMatch(
            name=path.name,
            path=str(path),
            size_bytes=size,
            modified=mod,
            score=score,
            is_dir=is_dir,
        )

    def _resolve_folder(self, raw: str) -> Path:
        home = Path.home()
        aliases = {
            "desktop": home / "Desktop",
            "downloads": home / "Downloads",
            "documents": home / "Documents",
            "pictures": home / "Pictures",
            "projects": self.settings.get_workspace_dir(),
        }
        key = raw.strip().lower()
        return aliases.get(key, Path(raw).expanduser()).resolve()
