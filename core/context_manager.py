"""Structured conversation context & entity tracker for JARVIS."""

from __future__ import annotations

import logging
import os
import re
import threading
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from memory.database import Database

logger = logging.getLogger("jarvis.context")

PRONOUN_WORDS = {
    "it", "that", "this", "there", "idhi", "adhi", "daani", "daanini",
    "dani", "danini", "the folder", "the file", "that folder", "that file",
    "previous one", "last one", "just created", "we just made", "i created",
}


@dataclass
class ContextItem:
    name: str
    kind: str  # "file" | "folder" | "app" | "url"
    path: str
    parent_path: str = ""
    location_label: str = ""
    action: str = ""
    timestamp: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))


class ContextTracker:
    """Maintains structured short-term + SQLite-backed entity context across turns."""

    def __init__(self, db: Database) -> None:
        self.db = db
        self._lock = threading.RLock()
        self.recent_items: list[ContextItem] = []
        self.last_created_item: ContextItem | None = None
        self.last_opened_item: ContextItem | None = None
        self.current_directory: Path | None = None
        self.last_browser: str = ""
        self.last_url: str = ""
        self.last_app: str = ""
        self.last_system_app: str = ""
        self.last_search_results: list[dict[str, str]] = []
        self.last_search_query: str = ""
        self.last_search_content: str = ""
        self.pending_choices: list[dict[str, str]] = []
        self.pending_action: str = ""
        self._load_recent_from_db()

    def _load_recent_from_db(self) -> None:
        try:
            with self.db._lock, self.db.connect() as conn:
                rows = conn.execute(
                    "SELECT name, kind, path, parent_path, location_label, action, timestamp "
                    "FROM context_entities ORDER BY id DESC LIMIT 25"
                ).fetchall()
            items = [
                ContextItem(
                    name=r["name"],
                    kind=r["kind"],
                    path=r["path"],
                    parent_path=r["parent_path"],
                    location_label=r["location_label"],
                    action=r["action"],
                    timestamp=r["timestamp"],
                )
                for r in rows
            ]
            self.recent_items = items
            for it in items:
                if self.last_created_item is None and it.action == "created" and it.kind in ("file", "folder"):
                    self.last_created_item = it
                if self.last_opened_item is None and it.action == "opened" and it.kind in ("file", "folder"):
                    self.last_opened_item = it
                if self.current_directory is None and it.kind == "folder" and Path(it.path).exists():
                    self.current_directory = Path(it.path)
        except Exception as exc:
            logger.debug("Context load skipped: %s", exc)

    def record_item(
        self,
        name: str,
        kind: str,
        path: str,
        action: str,
        location_label: str = "",
    ) -> ContextItem:
        p = Path(path)
        parent = str(p.parent) if kind in ("file", "folder") else ""
        item = ContextItem(
            name=name,
            kind=kind,
            path=str(p) if kind in ("file", "folder") else path,
            parent_path=parent,
            location_label=location_label,
            action=action,
        )
        # Keep most recent first, deduplicated by (kind, path.lower())
        self.recent_items = [
            it for it in self.recent_items
            if not (it.kind == kind and it.path.lower() == item.path.lower())
        ]
        self.recent_items.insert(0, item)
        self.recent_items = self.recent_items[:30]

        if action == "created" and kind in ("file", "folder"):
            self.last_created_item = item
        if action == "opened" and kind in ("file", "folder"):
            self.last_opened_item = item
        if kind == "folder" and p.exists():
            self.current_directory = p.resolve()
        elif kind == "file" and p.parent.exists():
            self.current_directory = p.parent.resolve()
        elif kind == "url":
            self.last_url = path
            if location_label:
                self.last_browser = location_label
        elif kind == "app":
            self.last_app = name
            if location_label == "system_app":
                self.last_system_app = name

        try:
            with self.db._lock, self.db.connect() as conn:
                conn.execute(
                    """
                    INSERT INTO context_entities (name, kind, path, parent_path, location_label, action, timestamp)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (item.name, item.kind, item.path, item.parent_path, item.location_label, item.action, item.timestamp),
                )
        except Exception as exc:
            logger.debug("Failed persisting context entity: %s", exc)
        return item

    def record_search_results(self, results: list[dict[str, str]]) -> None:
        self.last_search_results = results[:15]

    def record_search_content(self, query: str, content: str) -> None:
        self.last_search_query = query.strip()
        self.last_search_content = content.strip()[:4000]

    def set_pending_choices(self, choices: list[dict[str, str]], action: str = "open") -> None:
        self.pending_choices = choices[:10]
        self.pending_action = action

    def clear_pending_choices(self) -> None:
        self.pending_choices = []
        self.pending_action = ""

    def resolve_ordinal_choice(self, text: str) -> dict[str, str] | None:
        """Resolve '2nd one', 'second', '1', 'rendodi' against latest clarification choices."""
        if not self.pending_choices:
            return None
        low = text.strip().lower()
        ordinals: dict[str, int] = {
            "1": 0, "1st": 0, "first": 0, "first one": 0, "1st one": 0, "modatidi": 0, "oka": 0,
            "2": 1, "2nd": 1, "second": 1, "second one": 1, "2nd one": 1, "rendodi": 1, "rendo": 1,
            "3": 2, "3rd": 2, "third": 2, "third one": 2, "3rd one": 2, "mudodi": 2,
            "4": 3, "4th": 3, "fourth": 3, "fourth one": 3, "4th one": 3,
            "5": 4, "5th": 4, "fifth": 4, "fifth one": 4, "5th one": 4,
        }
        cleaned = low.strip(" .!?")
        idx = ordinals.get(cleaned)
        if idx is None:
            for key, val in ordinals.items():
                if len(key) >= 3 and re.search(rf"\b{re.escape(key)}\b", cleaned):
                    idx = val
                    break
        if idx is not None and 0 <= idx < len(self.pending_choices):
            return self.pending_choices[idx]
        return None

    def get_active_filesystem_item(self, expected_kind: str = "auto") -> ContextItem | None:
        """Return the most relevant recent file/folder for pronoun references like 'it' / 'that'."""
        for it in self.recent_items:
            if it.kind not in ("file", "folder"):
                continue
            if expected_kind != "auto" and it.kind != expected_kind:
                continue
            if Path(it.path).exists():
                return it
        return None

    def get_active_folder(self) -> ContextItem | None:
        return self.get_active_filesystem_item(expected_kind="folder")

    def find_by_name(self, query: str, expected_kind: str = "auto") -> list[ContextItem]:
        q = query.strip().lower()
        if not q:
            return []
        exact: list[ContextItem] = []
        stem_matches: list[ContextItem] = []
        partial: list[ContextItem] = []
        for it in self.recent_items:
            if it.kind not in ("file", "folder"):
                continue
            if expected_kind != "auto" and it.kind != expected_kind:
                continue
            if not Path(it.path).exists():
                continue
            p = Path(it.path)
            name_low = it.name.lower()
            stem_low = p.stem.lower()
            if name_low == q or str(p).lower() == q:
                exact.append(it)
            elif stem_low == q:
                stem_matches.append(it)
            elif q in name_low:
                partial.append(it)
        return exact or stem_matches or partial

    def resolve_reference(self, target: str, expected_kind: str = "auto") -> ContextItem | None:
        low = target.strip().lower()
        if not low or low in PRONOUN_WORDS or any(p in low for p in (
            "just made", "just created", "i created", "we created", "previous one", "last one", "that folder", "that file"
        )):
            if "file" in low:
                return self.get_active_filesystem_item("file")
            if "folder" in low or "directory" in low:
                return self.get_active_filesystem_item("folder")
            return self.get_active_filesystem_item(expected_kind)

        found = self.find_by_name(target, expected_kind=expected_kind)
        return found[0] if found else None

    def remove_item(self, path_str: str) -> None:
        """Remove deleted paths from in-memory active context so prompts stay truthful."""
        norm = os.path.normcase(os.path.abspath(str(path_str)))
        with self._lock:
            self.recent_items = [
                it for it in self.recent_items
                if not (it.kind in ("file", "folder") and os.path.normcase(os.path.abspath(it.path)) == norm)
            ]
            if self.last_created_item and os.path.normcase(os.path.abspath(self.last_created_item.path)) == norm:
                self.last_created_item = None
            if self.last_opened_item and os.path.normcase(os.path.abspath(self.last_opened_item.path)) == norm:
                self.last_opened_item = None

    def to_prompt_summary(self) -> str:
        lines: list[str] = []
        with self._lock:
            if self.last_created_item and (
                self.last_created_item.kind not in ("file", "folder") or Path(self.last_created_item.path).exists()
            ):
                it = self.last_created_item
                lines.append(f"- Last created {it.kind}: {it.name} -> {it.path}")
            if self.last_opened_item and (
                self.last_opened_item.kind not in ("file", "folder") or Path(self.last_opened_item.path).exists()
            ):
                it = self.last_opened_item
                lines.append(f"- Last opened {it.kind}: {it.name} -> {it.path}")
            if self.current_directory and self.current_directory.exists():
                lines.append(f"- Current active directory: {self.current_directory}")
            if self.last_browser:
                lines.append(f"- Last browser used: {self.last_browser}")
            if self.last_url:
                lines.append(f"- Last website opened: {self.last_url}")
            recent_fs = [it for it in self.recent_items if it.kind in ("file", "folder") and Path(it.path).exists()][:5]
            if recent_fs:
                lines.append("- Recent files/folders:")
                for it in recent_fs:
                    lines.append(f"  * [{it.kind}] {it.name} ({it.action}) => {it.path}")
        return "\n".join(lines)

    def clear(self) -> None:
        self.recent_items.clear()
        self.last_created_item = None
        self.last_opened_item = None
        self.current_directory = None
        self.last_browser = ""
        self.last_url = ""
        self.last_app = ""
        self.last_system_app = ""
        self.last_search_results.clear()
        self.pending_choices.clear()
        self.pending_action = ""
        try:
            with self.db._lock, self.db.connect() as conn:
                conn.execute("DELETE FROM context_entities")
        except Exception:
            pass
