"""Local memory & user preference manager backed by SQLite."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from memory.database import Database

SENSITIVE_PATTERNS = [
    re.compile(r"\b(password|passcode|pin|otp|secret|api[_\s-]?key|token|aadhaar|pan\s*card|bank\s*account|cvv|credit\s*card)\b", re.I),
]


@dataclass
class MemoryItem:
    id: int
    category: str
    content: str
    tags: str
    sensitive: bool
    created_at: str
    updated_at: str


class MemoryManager:
    """CRUD and search operations for user facts, preferences, and task history."""

    def __init__(self, db: Database) -> None:
        self.db = db

    @staticmethod
    def looks_sensitive(text: str) -> bool:
        return any(p.search(text) for p in SENSITIVE_PATTERNS)

    def set_preference(self, key: str, value: str) -> None:
        now = datetime.now().isoformat(timespec="seconds")
        with self.db._lock, self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO preferences (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at
                """,
                (key, value, now),
            )
            conn.commit()

    def get_preference(self, key: str, default: str | None = None) -> str | None:
        with self.db._lock, self.db.connect() as conn:
            row = conn.execute("SELECT value FROM preferences WHERE key=?", (key,)).fetchone()
            return row["value"] if row else default

    def get_all_preferences(self) -> dict[str, str]:
        with self.db._lock, self.db.connect() as conn:
            rows = conn.execute("SELECT key, value FROM preferences ORDER BY key").fetchall()
            return {r["key"]: r["value"] for r in rows}

    def add_memory(
        self,
        content: str,
        category: str = "general",
        tags: str = "",
        sensitive_confirmed: bool = False,
    ) -> tuple[bool, int | None, str]:
        if self.looks_sensitive(content) and not sensitive_confirmed:
            return (
                False,
                None,
                "This memory appears to contain sensitive information. Explicit user approval is required before storing it.",
            )
        now = datetime.now().isoformat(timespec="seconds")
        with self.db._lock, self.db.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO memories (category, content, tags, sensitive, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (category, content.strip(), tags.strip(), int(sensitive_confirmed), now, now),
            )
            conn.commit()
            return True, int(cur.lastrowid), "Memory saved."

    def search_memories(self, query: str = "", limit: int = 20) -> list[MemoryItem]:
        with self.db._lock, self.db.connect() as conn:
            if query.strip():
                escaped = query.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
                like = f"%{escaped}%"
                rows = conn.execute(
                    """
                    SELECT * FROM memories
                    WHERE content LIKE ? ESCAPE '\\' OR category LIKE ? ESCAPE '\\' OR tags LIKE ? ESCAPE '\\'
                    ORDER BY updated_at DESC LIMIT ?
                    """,
                    (like, like, like, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM memories ORDER BY updated_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [
                MemoryItem(
                    id=r["id"],
                    category=r["category"],
                    content=r["content"],
                    tags=r["tags"],
                    sensitive=bool(r["sensitive"]),
                    created_at=r["created_at"],
                    updated_at=r["updated_at"],
                )
                for r in rows
            ]

    def update_memory(self, memory_id: int, content: str, category: str | None = None) -> bool:
        now = datetime.now().isoformat(timespec="seconds")
        with self.db._lock, self.db.connect() as conn:
            if category is not None:
                cur = conn.execute(
                    "UPDATE memories SET content=?, category=?, updated_at=? WHERE id=?",
                    (content.strip(), category, now, memory_id),
                )
            else:
                cur = conn.execute(
                    "UPDATE memories SET content=?, updated_at=? WHERE id=?",
                    (content.strip(), now, memory_id),
                )
            conn.commit()
            return cur.rowcount > 0

    def delete_memory(self, memory_id: int) -> bool:
        with self.db._lock, self.db.connect() as conn:
            cur = conn.execute("DELETE FROM memories WHERE id=?", (memory_id,))
            conn.commit()
            return cur.rowcount > 0

    def record_task(self, task_id: str, user_request: str, status: str, summary: str = "") -> None:
        now = datetime.now().isoformat(timespec="seconds")
        with self.db._lock, self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO task_history (task_id, user_request, status, summary, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(task_id) DO UPDATE SET
                    status=excluded.status,
                    summary=excluded.summary,
                    updated_at=excluded.updated_at
                """,
                (task_id, user_request, status, summary, now, now),
            )
            conn.commit()

    def get_recent_tasks(self, limit: int = 15) -> list[dict[str, Any]]:
        with self.db._lock, self.db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM task_history ORDER BY updated_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]

    def build_context_snippet(self, max_items: int = 6) -> str:
        prefs = self.get_all_preferences()
        memories = self.search_memories(limit=max_items)
        parts: list[str] = []
        if prefs:
            pref_str = ", ".join(f"{k}={v}" for k, v in prefs.items())
            parts.append(f"User Preferences: {pref_str}")
        if memories:
            mem_lines = [f"- [{m.category}] {m.content}" for m in memories]
            parts.append("Saved Memories:\n" + "\n".join(mem_lines))
        return "\n".join(parts)

    def build_relevant_context(self, query: str = "", active_app: str = "", max_items: int = 5) -> str:
        """Select preferences & memories relevant to the current request/app instead of dumping all rows."""
        prefs = self.get_all_preferences()
        all_mem = self.search_memories(limit=30)
        tokens = {t for t in re.findall(r"[a-z0-9_]+", f"{query} {active_app}".lower()) if len(t) >= 3}

        scored: list[tuple[int, MemoryItem]] = []
        for idx, m in enumerate(all_mem):
            hay = f"{m.category} {m.content} {m.tags}".lower()
            overlap = sum(2 for tok in tokens if tok in hay)
            recency_bonus = 1 if idx < 3 else 0
            if overlap > 0 or recency_bonus > 0:
                scored.append((overlap + recency_bonus, m))

        scored.sort(key=lambda pair: pair[0], reverse=True)
        chosen = [m for _, m in scored[:max_items]]

        parts: list[str] = []
        if prefs:
            rel_prefs = {
                k: v for k, v in prefs.items()
                if not tokens or any(tok in k.lower() or tok in v.lower() for tok in tokens)
            } or dict(list(prefs.items())[:6])
            parts.append("Preferences: " + ", ".join(f"{k}={v}" for k, v in rel_prefs.items()))
        if chosen:
            parts.append("Memories:\n" + "\n".join(f"- [{m.category}] {m.content}" for m in chosen))
        return "\n".join(parts)
