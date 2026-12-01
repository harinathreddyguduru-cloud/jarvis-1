"""Persistent structured working memory & active goal tracker for continuous agent execution."""

from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any

from core.context_budget import clip_text
from memory.database import Database

logger = logging.getLogger("jarvis.working_memory")


@dataclass
class WorkingMemoryState:
    task_id: str = ""
    active_goal: str = ""
    original_request: str = ""
    status: str = "Idle"
    completion_criteria: str = ""
    current_plan: list[str] = field(default_factory=list)
    completed_actions: list[dict[str, Any]] = field(default_factory=list)
    current_step: str = ""
    next_intended_step: str = ""
    current_app: str = ""
    current_window: str = ""
    browser_context: dict[str, Any] = field(default_factory=dict)
    filesystem_context: dict[str, Any] = field(default_factory=dict)
    recent_observations: list[str] = field(default_factory=list)
    tool_results: list[dict[str, Any]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    conversation_summary: str = ""
    updated_at: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))


class WorkingMemoryManager:
    """Persists active agent working state in SQLite across turns and workflow updates."""

    STATE_KEY = "active"

    def __init__(self, db: Database) -> None:
        self.db = db
        self.state = WorkingMemoryState()
        self.load()

    def load(self) -> WorkingMemoryState:
        try:
            with self.db._lock, self.db.connect() as conn:
                row = conn.execute(
                    "SELECT payload_json FROM working_state WHERE key=?",
                    (self.STATE_KEY,),
                ).fetchone()
            if row and row["payload_json"]:
                data = json.loads(row["payload_json"])
                if isinstance(data, dict):
                    valid_fields = {f for f in WorkingMemoryState.__dataclass_fields__}
                    filtered = {k: v for k, v in data.items() if k in valid_fields}
                    self.state = WorkingMemoryState(**filtered)
        except Exception as exc:
            logger.debug("WorkingMemory load skipped: %s", exc)
        return self.state

    def save(self) -> None:
        self.state.updated_at = datetime.now().isoformat(timespec="seconds")
        payload = json.dumps(asdict(self.state), ensure_ascii=False)
        try:
            with self.db._lock, self.db.connect() as conn:
                conn.execute(
                    """
                    INSERT INTO working_state (key, payload_json, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET
                        payload_json=excluded.payload_json,
                        updated_at=excluded.updated_at
                    """,
                    (self.STATE_KEY, payload, self.state.updated_at),
                )
                conn.commit()
        except Exception as exc:
            logger.debug("WorkingMemory save skipped: %s", exc)

    def start_new_goal(
        self,
        task_id: str,
        user_request: str,
        completion_criteria: str = "",
        preserve_env: bool = True,
    ) -> WorkingMemoryState:
        prev_browser = dict(self.state.browser_context) if preserve_env else {}
        prev_fs = dict(self.state.filesystem_context) if preserve_env else {}
        prev_app = self.state.current_app if preserve_env else ""
        prev_win = self.state.current_window if preserve_env else ""
        self.state = WorkingMemoryState(
            task_id=task_id,
            active_goal=user_request.strip(),
            original_request=user_request.strip(),
            status="Understanding request",
            completion_criteria=completion_criteria or f"Fulfill and verify: {user_request.strip()}",
            current_app=prev_app,
            current_window=prev_win,
            browser_context=prev_browser,
            filesystem_context=prev_fs,
        )
        self.save()
        return self.state

    def continue_or_modify_goal(
        self,
        new_instruction: str,
        modify: bool = False,
        updated_goal: str = "",
    ) -> WorkingMemoryState:
        if modify and updated_goal.strip():
            self.state.active_goal = updated_goal.strip()
        elif modify:
            self.state.active_goal = f"{self.state.active_goal} -> {new_instruction.strip()}".strip(" ->")
        else:
            if not self.state.active_goal:
                self.state.active_goal = new_instruction.strip()
            else:
                self.state.next_intended_step = new_instruction.strip()
        self.add_observation(f"Follow-up instruction: {new_instruction.strip()}")
        self.save()
        return self.state

    def sync_environment(self, live_state: Any, context: Any, browser_ctrl: Any = None) -> None:
        if live_state is not None:
            if getattr(live_state, "foreground_app", "") and "jarvis" not in getattr(live_state, "foreground_title", "").lower():
                self.state.current_app = live_state.foreground_app
                self.state.current_window = live_state.foreground_title
            elif getattr(live_state, "active_browser", ""):
                self.state.current_app = live_state.active_browser
                self.state.current_window = getattr(live_state, "browser_title", "")
            elif getattr(live_state, "explorer_hwnd", 0):
                self.state.current_app = "explorer"

            if getattr(live_state, "active_browser", "") or (browser_ctrl and getattr(browser_ctrl, "active_browser", "")):
                self.state.browser_context = {
                    "browser": getattr(live_state, "active_browser", "") or getattr(browser_ctrl, "active_browser", ""),
                    "url": getattr(live_state, "browser_url", "") or getattr(browser_ctrl, "active_url", ""),
                    "site": getattr(live_state, "browser_site", "") or getattr(browser_ctrl, "active_site", ""),
                    "title": getattr(live_state, "browser_title", "") or getattr(browser_ctrl, "active_title", ""),
                    "tabs": list(getattr(live_state, "browser_tabs", []) or [])[:5],
                    "recent_hits": [
                        {"title": h.title[:70], "url": h.url}
                        for h in (getattr(browser_ctrl, "last_hits", []) or [])[:5]
                    ],
                }

        fs_ctx: dict[str, Any] = {}
        if context is not None:
            if getattr(context, "current_directory", None):
                fs_ctx["current_dir"] = str(context.current_directory)
            if getattr(context, "last_created_item", None):
                fs_ctx["last_created"] = context.last_created_item.path
            if getattr(context, "last_opened_item", None):
                fs_ctx["last_opened"] = context.last_opened_item.path
            fs_ctx["recent_items"] = [
                {"kind": it.kind, "name": it.name, "path": it.path, "action": it.action}
                for it in (getattr(context, "recent_items", []) or [])[:6]
                if it.kind in ("file", "folder")
            ]
        if live_state is not None and getattr(live_state, "explorer_selected", None):
            fs_ctx["explorer_selected"] = list(live_state.explorer_selected)[:6]
        if live_state is not None and getattr(live_state, "explorer_folder", ""):
            fs_ctx["explorer_folder"] = live_state.explorer_folder
        if fs_ctx:
            self.state.filesystem_context = fs_ctx
        self.save()

    def record_action(
        self,
        tool: str,
        args: dict[str, Any],
        ok: bool,
        summary: str,
        verification_status: str,
        verification_detail: str,
    ) -> None:
        entry = {
            "tool": tool,
            "args": args,
            "ok": ok,
            "summary": clip_text(summary, 420, tail_keep=120),
            "verification_status": verification_status,
            "verification_detail": clip_text(verification_detail, 220, tail_keep=0),
            "timestamp": datetime.now().isoformat(timespec="seconds"),
        }
        self.state.completed_actions.append(entry)
        self.state.completed_actions = self.state.completed_actions[-14:]
        self.state.tool_results.append(entry)
        self.state.tool_results = self.state.tool_results[-8:]
        if not ok:
            self.state.errors.append(f"{tool}: {clip_text(summary, 220, tail_keep=80)}")
            self.state.errors = self.state.errors[-6:]
        self.save()

    def add_observation(self, text: str) -> None:
        cleaned = clip_text(text, 350, tail_keep=100)
        if not cleaned:
            return
        self.state.recent_observations.append(cleaned)
        self.state.recent_observations = self.state.recent_observations[-8:]

    def update_plan(
        self,
        status: str = "",
        current_step: str = "",
        next_intended: str = "",
        upcoming_plan: list[str] | None = None,
    ) -> None:
        if status:
            self.state.status = status
        if current_step:
            self.state.current_step = current_step
        if next_intended is not None:
            self.state.next_intended_step = next_intended
        if upcoming_plan is not None:
            self.state.current_plan = [str(p)[:90] for p in upcoming_plan[:8]]
        self.save()

    def to_prompt_block(self) -> str:
        st = self.state
        if not st.active_goal and not st.completed_actions:
            return ""
        lines = [
            f"Working state for goal '{st.active_goal}' (task {st.task_id or '--'}, currently {st.status}).",
        ]
        if st.completion_criteria:
            lines.append(f"Done criteria: {st.completion_criteria}")
        if st.current_app:
            lines.append(f"Focused app: {st.current_app} ('{st.current_window[:70]}')")
        if st.current_step:
            lines.append(f"Last step attempted: {st.current_step}")
        if st.next_intended_step:
            lines.append(f"Intended next step: {st.next_intended_step}")
        if st.current_plan:
            lines.append(f"Planned remaining: {' -> '.join(st.current_plan[:5])}")
        if st.completed_actions:
            lines.append("Completed actions:")
            for idx, act in enumerate(st.completed_actions[-5:], 1):
                lines.append(
                    f"  {idx}) {act['tool']}({json.dumps(act['args'], ensure_ascii=False)[:90]}) "
                    f"[{act['verification_status']}] -> {act['summary'][:180]}"
                )
        if st.errors:
            lines.append("Recent errors: " + " | ".join(st.errors[-2:]))
        if st.recent_observations:
            lines.append("Observations: " + " | ".join(st.recent_observations[-3:]))
        return "\n".join(lines)

    def clear(self) -> None:
        self.state = WorkingMemoryState()
        try:
            with self.db._lock, self.db.connect() as conn:
                conn.execute("DELETE FROM working_state WHERE key=?", (self.STATE_KEY,))
                conn.commit()
        except Exception:
            pass
