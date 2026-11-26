"""Conversation history persistence for JARVIS."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from memory.database import Database


class ConversationManager:
    """Stores and retrieves conversation turns in SQLite."""

    def __init__(self, db: Database, session_id: str | None = None) -> None:
        self.db = db
        self.session_id = session_id or datetime.now().strftime("%Y%m%d_%H%M%S_") + uuid.uuid4().hex[:4]

    def add_message(self, role: str, content: str, language: str = "mixed") -> None:
        now = datetime.now().isoformat(timespec="seconds")
        with self.db._lock, self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO conversations (session_id, role, content, language, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (self.session_id, role, content, language, now),
            )
            conn.commit()

    def get_recent_messages(self, limit: int = 12, session_only: bool = True) -> list[dict[str, Any]]:
        with self.db._lock, self.db.connect() as conn:
            if session_only:
                rows = conn.execute(
                    """
                    SELECT role, content, language, created_at
                    FROM conversations
                    WHERE session_id=?
                    ORDER BY id DESC LIMIT ?
                    """,
                    (self.session_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT role, content, language, created_at
                    FROM conversations
                    ORDER BY id DESC LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
            return [dict(r) for r in reversed(rows)]

    def clear_session(self) -> None:
        with self.db._lock, self.db.connect() as conn:
            conn.execute("DELETE FROM conversations WHERE session_id=?", (self.session_id,))
            conn.commit()

    def new_session(self) -> str:
        self.session_id = datetime.now().strftime("%Y%m%d_%H%M%S_") + uuid.uuid4().hex[:4]
        return self.session_id
