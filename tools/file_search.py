"""Intelligent, deduplicated, relevance-ranked local file search across permitted folders."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from config.settings import PROJECT_ROOT, SettingsManager
from core.permissions import PermissionManager

STOP_WORDS = {
    "find", "search", "locate", "open", "file", "files", "folder", "folders",
    "related", "to", "my", "the", "a", "an", "in", "on", "of", "for", "ki",
    "lo", "sambandhinchina", "cheyyi", "chey", "unnayo", "chudu", "ekkada", "undho",
    "jarvis",
}

SKIP_DIRS = {
    ".git", ".venv", "venv", "node_modules", "__pycache__", "$recycle.bin", "appdata", ".pytest_cache",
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
    # Keep filenames with dots intact too (e.g. "settings.py")
    tokens = re.findall(r"[a-zA-Z0-9_.\u0c00-\u0c7f]+", query.lower())
    meaningful = [t.strip(".") for t in tokens if t.strip(".") not in STOP_WORDS and len(t.strip(".")) >= 2]
    # Expand dotted tokens like settings.py into ["settings.py", "settings", "py"]
    expanded: list[str] = []
    for tok in meaningful:
        expanded.append(tok)
        if "." in tok:
            stem, ext = tok.rsplit(".", 1)
            if len(stem) >= 2:
                expanded.append(stem)
    return list(dict.fromkeys(expanded))


def _norm_key(path: Path) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


class FileSearchTool:
    """Searches permitted roots with normalized-path deduplication and strict relevance ranking."""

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

        # Extract explicit filename target (e.g., "settings.py") for precision scoring
        m_fname = re.search(r"\b([a-zA-Z0-9_\-]+\.[a-zA-Z0-9]{1,8})\b", query.strip())
        exact_filename = m_fname.group(1).lower() if m_fname else ""
        if exact_filename and not ext_norm and "." in exact_filename:
            # Prefer matching the exact file extension if specified in query
            ext_norm = "." + exact_filename.rsplit(".", 1)[1]

        if folder.strip():
            root_candidate = self._resolve_folder(folder)
            roots = [root_candidate] if root_candidate.exists() else []
        else:
            roots = self.settings.get_allowed_search_roots()
            # If user asks about JARVIS project files, include PROJECT_ROOT safely
            if re.search(r"\bjarvis\b", query, re.I) or exact_filename:
                if PROJECT_ROOT.exists():
                    roots = [PROJECT_ROOT, *roots]

        # Deduplicate overlapping search roots (e.g. workspace inside Desktop)
        dedup_roots: list[Path] = []
        seen_roots: set[str] = set()
        for r in roots:
            resolved_r = r.resolve()
            rk = _norm_key(resolved_r)
            if rk not in seen_roots and not self.permissions.is_path_blocked(resolved_r):
                seen_roots.add(rk)
                dedup_roots.append(resolved_r)

        matches_by_path: dict[str, FileMatch] = {}
        for root in dedup_roots:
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
                    if ext_norm:
                        continue
                    full = (cur / dname).resolve()
                    score = self._score_name(dname, full, keywords, exact_filename or query)
                    if score >= 4:
                        pk = _norm_key(full)
                        if pk not in matches_by_path or score + 1 > matches_by_path[pk].score:
                            matches_by_path[pk] = self._to_match(full, score + 1, is_dir=True)

                for fname in filenames:
                    if ext_norm and not fname.lower().endswith(ext_norm):
                        continue
                    full = (cur / fname).resolve()
                    score = self._score_name(fname, full, keywords, exact_filename or query)
                    if score >= 4 or (not keywords and ext_norm):
                        pk = _norm_key(full)
                        final_score = max(score, 4)
                        if pk not in matches_by_path or final_score > matches_by_path[pk].score:
                            matches_by_path[pk] = self._to_match(full, final_score, is_dir=False)

        matches = list(matches_by_path.values())
        matches.sort(key=lambda m: (m.score, m.modified), reverse=True)
        return matches[:max_results]

    @staticmethod
    def _score_name(name: str, full_path: Path, keywords: list[str], target_phrase: str) -> int:
        low_name = name.lower()
        stem = full_path.stem.lower()
        low_path = str(full_path).lower()
        phrase = target_phrase.strip().lower()

        score = 0
        if phrase and low_name == phrase:
            score += 30
        elif phrase and stem == phrase:
            score += 22
        elif phrase and phrase in low_name:
            score += 14

        name_hits = 0
        for kw in keywords:
            if kw == low_name:
                score += 20
                name_hits += 1
            elif kw == stem:
                score += 15
                name_hits += 1
            elif kw in low_name:
                score += 6
                name_hits += 1

        # Only add path bonus when the filename itself matched at least one keyword
        if name_hits > 0:
            for kw in keywords:
                if kw in low_path:
                    score += 1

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
        low = raw.strip().lower()
        if low in ("jarvis", "jarvis_project", "jarvis project", "this project"):
            return PROJECT_ROOT.resolve()

        from tools.locations import resolve_location

        resolved, _ = resolve_location(
            raw,
            workspace_dir=self.settings.get_workspace_dir(),
            default_location=str(self.settings.get("app.default_creation_location", "desktop")),
        )
        return resolved
