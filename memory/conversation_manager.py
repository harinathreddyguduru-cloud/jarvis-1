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

    def build_summarized_history(
        self,
        recent_limit: int = 6,
        total_fetch: int = 20,
        include_prior_sessions: bool = True,
    ) -> tuple[str, list[dict[str, Any]]]:
        """
        Return `(older_summary, recent_turns)` so local LLM prompts keep cross-turn continuity
        without overflowing `num_ctx`.
        """
        msgs = self.get_recent_messages(limit=total_fetch, session_only=True)
        if len(msgs) < 3 and include_prior_sessions:
            msgs = self.get_recent_messages(limit=total_fetch, session_only=False)
        if not msgs:
            return "", []
        if len(msgs) <= recent_limit:
            return "", msgs

        older = msgs[:-recent_limit]
        recent = msgs[-recent_limit:]
        bullets: list[str] = []
        for m in older:
            role = "User" if m.get("role") == "user" else "JARVIS"
            txt = " ".join(str(m.get("content", "")).split())
            if len(txt) > 130:
                txt = txt[:127] + "..."
            bullets.append(f"- {role}: {txt}")
        return "\n".join(bullets[-10:]), recent
