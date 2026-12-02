"""Intelligent, deduplicated, relevance-ranked local file search across permitted folders."""

from __future__ import annotations

import os
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from config.settings import PROJECT_ROOT, SettingsManager
from core.permissions import PermissionManager

FILE_CATEGORIES: dict[str, set[str]] = {
    "images": {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".tiff", ".tif", ".svg", ".heic", ".ico"},
    "videos": {".mp4", ".mkv", ".avi", ".mov", ".webm", ".wmv", ".m4v", ".flv"},
    "audio": {".mp3", ".wav", ".flac", ".m4a", ".ogg", ".aac", ".wma"},
    "documents": {".pdf", ".doc", ".docx", ".txt", ".md", ".rtf", ".xlsx", ".xls", ".csv", ".pptx", ".ppt"},
    "code": {".py", ".js", ".ts", ".jsx", ".tsx", ".html", ".css", ".json", ".yaml", ".yml", ".sql", ".ps1"},
    "archives": {".zip", ".rar", ".7z", ".tar", ".gz", ".bz2"},
}

CATEGORY_ALIASES: dict[str, str] = {
    "image": "images", "images": "images", "photo": "images", "photos": "images",
    "picture": "images", "pictures": "images", "pic": "images", "pics": "images",
    "video": "videos", "videos": "videos", "movie": "videos", "movies": "videos",
    "audio": "audio", "music": "audio", "song": "audio", "songs": "audio",
    "doc": "documents", "docs": "documents", "document": "documents", "documents": "documents",
    "code": "code", "script": "code", "scripts": "code",
    "archive": "archives", "archives": "archives", "zip": "archives",
}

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


@dataclass
class DirectoryInspectionResult:
    ok: bool
    folder: str
    recursive: bool
    total_count: int
    folder_count: int = 0
    matching_files: list[FileMatch] = field(default_factory=list)
    matching_folders: list[FileMatch] = field(default_factory=list)
    by_extension: dict[str, int] = field(default_factory=dict)
    error: str = ""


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
        recursive: bool = True,
        category: str = "",
    ) -> list[FileMatch]:
        cat_key = CATEGORY_ALIASES.get(category.strip().lower(), "")
        if not cat_key and not extension.strip():
            q_tokens = re.findall(r"[a-zA-Z]+", query.lower())
            if len(q_tokens) <= 3:
                for tok in q_tokens:
                    if tok in CATEGORY_ALIASES:
                        cat_key = CATEGORY_ALIASES[tok]
                        break
        cat_exts = FILE_CATEGORIES.get(cat_key, set()) if cat_key else set()

        keywords = _extract_keywords(query)
        if cat_key:
            keywords = [k for k in keywords if k not in CATEGORY_ALIASES]

        ext_norm = extension.strip().lower()
        if ext_norm and not ext_norm.startswith("."):
            ext_norm = "." + ext_norm

        # Extract explicit filename target (e.g., "settings.py") for precision scoring; ignore numeric tokens like "1.2"
        m_fname = re.search(r"\b([a-zA-Z0-9_\-]+\.[a-zA-Z][a-zA-Z0-9]{0,7})\b", query.strip())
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

        effective_depth = max_depth if recursive else 0
        matches_by_path: dict[str, FileMatch] = {}
        for root in dedup_roots:
            root_depth = len(root.parts)
            for dirpath, dirnames, filenames in os.walk(root):
                cur = Path(dirpath)
                rel_depth = len(cur.parts) - root_depth
                if rel_depth > effective_depth:
                    dirnames.clear()
                    continue
                dirnames[:] = [
                    d for d in dirnames
                    if d.lower() not in SKIP_DIRS and not d.startswith(".") and not (cur / d).is_symlink()
                ]

                for dname in dirnames:
                    if ext_norm or cat_exts:
                        continue
                    try:
                        full = (cur / dname).resolve()
                    except OSError:
                        continue
                    score = self._score_name(dname, full, keywords, exact_filename or query)
                    if score >= 4:
                        pk = _norm_key(full)
                        if pk not in matches_by_path or score + 1 > matches_by_path[pk].score:
                            matches_by_path[pk] = self._to_match(full, score + 1, is_dir=True)

                if rel_depth >= effective_depth:
                    dirnames.clear()

                for fname in filenames:
                    f_ext = Path(fname).suffix.lower()
                    if ext_norm and f_ext != ext_norm:
                        continue
                    if cat_exts and f_ext not in cat_exts:
                        continue
                    try:
                        full = (cur / fname).resolve()
                    except OSError:
                        continue
                    score = self._score_name(fname, full, keywords, exact_filename or query)
                    if score >= 4 or (not keywords and (ext_norm or cat_exts)):
                        pk = _norm_key(full)
                        final_score = max(score, 4)
                        if pk not in matches_by_path or final_score > matches_by_path[pk].score:
                            matches_by_path[pk] = self._to_match(full, final_score, is_dir=False)

        matches = list(matches_by_path.values())
        matches.sort(key=lambda m: (m.score, m.modified), reverse=True)
        return matches[:max_results]

    def inspect_directory(
        self,
        folder: str = "",
        category: str = "",
        extension: str = "",
        query: str = "",
        recursive: bool = True,
        max_paths: int = 50,
        current_dir: Path | None = None,
    ) -> DirectoryInspectionResult:
        """Reliably list and count files/folders using pathlib (recursive or non-recursive)."""
        raw_folder = (folder or "").strip()
        if raw_folder:
            direct = Path(raw_folder).expanduser()
            if direct.is_absolute() and direct.exists():
                target_dir = direct.resolve()
            else:
                target_dir = self._resolve_folder(raw_folder, current_dir=current_dir)
        elif current_dir and current_dir.exists():
            target_dir = current_dir.resolve()
        else:
            roots = self.settings.get_allowed_search_roots()
            target_dir = roots[0].resolve() if roots else self.settings.get_workspace_dir().resolve()

        if not target_dir.exists() or not target_dir.is_dir():
            return DirectoryInspectionResult(
                ok=False,
                folder=str(target_dir),
                recursive=recursive,
                total_count=0,
                error=f"Directory does not exist: {target_dir}",
            )
        if self.permissions.is_path_blocked(target_dir):
            return DirectoryInspectionResult(
                ok=False,
                folder=str(target_dir),
                recursive=recursive,
                total_count=0,
                error=f"Access to protected directory is blocked: {target_dir}",
            )

        cat_key = CATEGORY_ALIASES.get(category.strip().lower(), "")
        allowed_exts: set[str] = set(FILE_CATEGORIES.get(cat_key, set())) if cat_key else set()
        if extension.strip():
            parsed_exts = {
                (part.strip().lower() if part.strip().startswith(".") else "." + part.strip().lower())
                for part in extension.split(",")
                if part.strip()
            }
            allowed_exts = (allowed_exts & parsed_exts) if allowed_exts else parsed_exts

        q_low = query.strip().lower()
        matching_files: list[FileMatch] = []
        matching_folders: list[FileMatch] = []
        ext_counts: Counter[str] = Counter()

        def _iter_entries(root: Path):
            if not recursive:
                try:
                    for item in root.iterdir():
                        yield item
                except OSError:
                    return
                return
            stack = [root]
            while stack:
                cur_d = stack.pop()
                try:
                    children = sorted(cur_d.iterdir(), key=lambda p: p.name.lower())
                except OSError:
                    continue
                for item in children:
                    if item.is_symlink():
                        continue
                    if item.is_dir():
                        if item.name.lower() in SKIP_DIRS or item.name.startswith("."):
                            continue
                        stack.append(item)
                        yield item
                    else:
                        yield item

        total_files = 0
        total_folders = 0
        for item in _iter_entries(target_dir):
            if item.is_dir():
                if allowed_exts:
                    continue
                if q_low and q_low not in item.name.lower():
                    continue
                total_folders += 1
                if len(matching_folders) < max_paths:
                    try:
                        matching_folders.append(self._to_match(item.resolve(), 10, is_dir=True))
                    except OSError:
                        pass
                continue

            if not item.is_file():
                continue
            ext = item.suffix.lower() or "(no ext)"
            if allowed_exts and item.suffix.lower() not in allowed_exts:
                continue
            if q_low and q_low not in item.name.lower():
                continue
            total_files += 1
            ext_counts[ext] += 1
            if len(matching_files) < max_paths:
                try:
                    matching_files.append(self._to_match(item.resolve(), 10, is_dir=False))
                except OSError:
                    pass

        matching_files.sort(key=lambda m: m.name.lower())
        matching_folders.sort(key=lambda m: m.name.lower())
        return DirectoryInspectionResult(
            ok=True,
            folder=str(target_dir),
            recursive=recursive,
            total_count=total_files,
            folder_count=total_folders,
            matching_files=matching_files,
            matching_folders=matching_folders,
            by_extension=dict(sorted(ext_counts.items())),
        )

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

    def _resolve_folder(self, raw: str, current_dir: Path | None = None) -> Path:
        low = raw.strip().lower()
        if low in ("jarvis", "jarvis_project", "jarvis project", "this project"):
            return PROJECT_ROOT.resolve()

        from tools.locations import resolve_location

        resolved, _ = resolve_location(
            raw,
            workspace_dir=self.settings.get_workspace_dir(),
            default_location=str(self.settings.get("app.default_creation_location", "desktop")),
            current_dir=current_dir,
        )
        return resolved
