"""Persistent structured working memory & active goal tracker for continuous agent execution."""

from __future__ import annotations

import json
import logging
import os
import re
import threading
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from core.context_budget import clip_text
from memory.database import Database

logger = logging.getLogger("jarvis.working_memory")

_GENERIC_FOLLOWUP_REFS = {
    "", "it", "that", "this", "there", "here", "idhi", "adhi", "daani", "daanini",
    "dani", "danini", "the file", "that file", "this file", "last file", "recent file",
    "latest file", "created file", "opened file", "listed file", "the folder", "that folder",
    "this folder", "last folder", "recent folder", "current folder", "that directory",
    "the directory", "previous one", "last one", "just created", "we just made", "i created",
}


def _norm_path_key(path_str: str) -> str:
    try:
        return os.path.normcase(os.path.abspath(path_str))
    except Exception:
        return path_str.strip().lower()


def _infer_provenance(action: str) -> str:
    act = (action or "").strip().lower()
    if act == "created":
        return "created_by_jarvis"
    if act == "opened":
        return "opened_by_jarvis"
    if act in ("modified", "renamed", "moved", "copied"):
        return "modified_by_jarvis"
    if act == "selected":
        return "selected_by_user"
    return "observed_existing"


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
    recent_files: list[dict[str, Any]] = field(default_factory=list)
    recent_folders: list[dict[str, Any]] = field(default_factory=list)
    recent_windows: list[dict[str, Any]] = field(default_factory=list)
    recent_observations: list[str] = field(default_factory=list)
    tool_results: list[dict[str, Any]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    # Phase 3 provenance, goal-history, and failure-strategy memory
    observed_items: list[dict[str, Any]] = field(default_factory=list)
    goal_history: list[dict[str, Any]] = field(default_factory=list)
    failed_strategies: list[dict[str, Any]] = field(default_factory=list)
    active_constraints: list[str] = field(default_factory=list)
    conversation_summary: str = ""
    updated_at: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))


class WorkingMemoryManager:
    """Persists active agent working state in SQLite across turns and workflow updates."""

    STATE_KEY = "active"

    def __init__(self, db: Database) -> None:
        self.db = db
        self._lock = threading.RLock()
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
                    with self._lock:
                        self.state = WorkingMemoryState(**filtered)
        except Exception as exc:
            logger.debug("WorkingMemory load skipped: %s", exc)
        return self.state

    def save(self) -> None:
        with self._lock:
            self.state.updated_at = datetime.now().isoformat(timespec="seconds")
            payload = json.dumps(asdict(self.state), ensure_ascii=False)
            ts = self.state.updated_at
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
                    (self.STATE_KEY, payload, ts),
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
        prev_files = list(self.state.recent_files) if preserve_env else []
        prev_folders = list(self.state.recent_folders) if preserve_env else []
        prev_windows = list(self.state.recent_windows) if preserve_env else []
        prev_observed = list(self.state.observed_items) if preserve_env else []
        prev_goals = list(self.state.goal_history) if preserve_env else []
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
            recent_files=prev_files,
            recent_folders=prev_folders,
            recent_windows=prev_windows,
            observed_items=prev_observed,
            goal_history=prev_goals,
        )
        self.save()
        return self.state

    def continue_or_modify_goal(
        self,
        new_instruction: str,
        modify: bool = False,
        updated_goal: str = "",
    ) -> WorkingMemoryState:
        cleaned = new_instruction.strip()
        if modify and updated_goal.strip():
            self.state.active_goal = updated_goal.strip()
            if cleaned and cleaned not in self.state.active_constraints:
                self.state.active_constraints.append(cleaned[:140])
                self.state.active_constraints = self.state.active_constraints[-6:]
        elif modify:
            self.state.active_goal = f"{self.state.active_goal} -> {cleaned}".strip(" ->")
            if cleaned and cleaned not in self.state.active_constraints:
                self.state.active_constraints.append(cleaned[:140])
                self.state.active_constraints = self.state.active_constraints[-6:]
        else:
            if not self.state.active_goal:
                self.state.active_goal = cleaned
            else:
                self.state.next_intended_step = cleaned
        self.add_observation(f"Follow-up instruction: {cleaned}")
        self.save()
        return self.state

    def record_goal_outcome(
        self,
        task_id: str,
        goal: str,
        status: str,
        summary: str,
    ) -> None:
        """Record completed/partial/failed goal decision & artifacts into cross-session goal history."""
        if not goal.strip():
            return
        entry = {
            "task_id": task_id,
            "goal": clip_text(goal.strip(), 140, tail_keep=0),
            "status": status,
            "summary": clip_text(summary.strip(), 180, tail_keep=0),
            "timestamp": datetime.now().isoformat(timespec="seconds"),
        }
        self.state.goal_history = [g for g in self.state.goal_history if g.get("task_id") != task_id]
        self.state.goal_history.insert(0, entry)
        self.state.goal_history = self.state.goal_history[:10]
        self.save()

    def record_file_artifact(
        self,
        path: str,
        action: str = "opened",
        name: str = "",
        persist: bool = True,
    ) -> None:
        raw = str(path or "").strip()
        if not raw:
            return
        p = Path(raw)
        norm = _norm_path_key(str(p))
        ts = datetime.now().isoformat(timespec="microseconds")
        prov = _infer_provenance(action)
        entry = {
            "path": str(p),
            "name": name or p.name,
            "parent": str(p.parent),
            "action": action,
            "provenance": prov,
            "timestamp": ts,
            "deleted": action == "deleted",
        }
        self.state.recent_files = [
            it for it in self.state.recent_files if _norm_path_key(str(it.get("path", ""))) != norm
        ]
        self.state.recent_files.insert(0, entry)
        self.state.recent_files = self.state.recent_files[:25]
        if prov == "observed_existing":
            self.state.observed_items = [
                it for it in self.state.observed_items if _norm_path_key(str(it.get("path", ""))) != norm
            ]
            self.state.observed_items.insert(0, {**entry, "kind": "file"})
            self.state.observed_items = self.state.observed_items[:20]
        if action in ("created", "opened", "modified", "renamed", "moved", "copied"):
            fs_ctx = dict(self.state.filesystem_context or {})
            if action == "created":
                fs_ctx["last_created"] = str(p)
            elif action == "opened":
                fs_ctx["last_opened"] = str(p)
            if p.parent.exists():
                fs_ctx["current_dir"] = str(p.parent)
            self.state.filesystem_context = fs_ctx
        if persist:
            self.save()

    def record_folder_artifact(
        self,
        path: str,
        action: str = "opened",
        name: str = "",
        persist: bool = True,
    ) -> None:
        raw = str(path or "").strip()
        if not raw:
            return
        p = Path(raw)
        norm = _norm_path_key(str(p))
        ts = datetime.now().isoformat(timespec="microseconds")
        prov = _infer_provenance(action)
        entry = {
            "path": str(p),
            "name": name or p.name or str(p),
            "action": action,
            "provenance": prov,
            "timestamp": ts,
            "deleted": action == "deleted",
        }
        self.state.recent_folders = [
            it for it in self.state.recent_folders if _norm_path_key(str(it.get("path", ""))) != norm
        ]
        self.state.recent_folders.insert(0, entry)
        self.state.recent_folders = self.state.recent_folders[:20]
        if prov == "observed_existing":
            self.state.observed_items = [
                it for it in self.state.observed_items if _norm_path_key(str(it.get("path", ""))) != norm
            ]
            self.state.observed_items.insert(0, {**entry, "kind": "folder"})
            self.state.observed_items = self.state.observed_items[:20]
        if action in ("created", "opened", "listed") and p.exists():
            fs_ctx = dict(self.state.filesystem_context or {})
            fs_ctx["current_dir"] = str(p)
            if action == "created":
                fs_ctx["last_created"] = str(p)
            elif action == "opened":
                fs_ctx["last_opened"] = str(p)
            self.state.filesystem_context = fs_ctx
        if persist:
            self.save()

    def record_window_artifact(
        self,
        app: str,
        title: str,
        hwnd: int = 0,
        persist: bool = True,
    ) -> None:
        app_clean = (app or "").strip()
        title_clean = (title or "").strip()
        if not app_clean and not title_clean:
            return
        if "j.a.r.v.i.s" in title_clean.lower() or "jarvis" == app_clean.lower():
            return
        ts = datetime.now().isoformat(timespec="microseconds")
        key = (app_clean.lower(), title_clean.lower())
        entry = {
            "app": app_clean,
            "title": title_clean[:120],
            "hwnd": int(hwnd or 0),
            "timestamp": ts,
        }
        self.state.recent_windows = [
            w for w in self.state.recent_windows
            if (str(w.get("app", "")).lower(), str(w.get("title", "")).lower()) != key
        ]
        self.state.recent_windows.insert(0, entry)
        self.state.recent_windows = self.state.recent_windows[:15]
        if persist:
            self.save()

    def _is_marked_deleted(self, path_str: str) -> bool:
        nk = _norm_path_key(path_str)
        for col in (self.state.recent_files, self.state.recent_folders):
            for it in col:
                if _norm_path_key(str(it.get("path", ""))) == nk and it.get("deleted"):
                    return True
        return False

    def resolve_artifact_reference(
        self,
        reference: str,
        expected_kind: str = "auto",
    ) -> dict[str, Any] | None:
        """
        Resolve pronouns ('it', 'that', 'that file', 'that folder', 'idhi', 'adhi')
        or partial names against recorded WorkingMemoryManager files/folders on disk.
        """
        low = re.sub(r"\s+", " ", (reference or "").strip().lower()).strip(" .,'\"?!")
        kind_hint = expected_kind
        if kind_hint == "auto":
            if any(w in low for w in ("folder", "directory", "dir", "there", "inside it")):
                kind_hint = "folder"
            elif "file" in low:
                kind_hint = "file"

        def _valid_files() -> list[dict[str, Any]]:
            out = []
            for it in self.state.recent_files:
                if it.get("deleted"):
                    continue
                p_str = str(it.get("path", ""))
                if p_str and Path(p_str).exists() and Path(p_str).is_file():
                    out.append({**it, "kind": "file"})
            return out

        def _valid_folders() -> list[dict[str, Any]]:
            out = []
            for it in self.state.recent_folders:
                if it.get("deleted"):
                    continue
                p_str = str(it.get("path", ""))
                if p_str and Path(p_str).exists() and Path(p_str).is_dir():
                    out.append({**it, "kind": "folder"})
            cur = (self.state.filesystem_context or {}).get("current_dir", "")
            if cur and Path(cur).exists() and Path(cur).is_dir():
                if not any(_norm_path_key(str(x.get("path", ""))) == _norm_path_key(cur) for x in out):
                    out.append({"path": cur, "name": Path(cur).name or cur, "action": "current", "timestamp": "", "kind": "folder"})
            return out

        files = _valid_files() if kind_hint in ("auto", "file") else []
        folders = _valid_folders() if kind_hint in ("auto", "folder") else []

        is_generic = (
            low in _GENERIC_FOLLOWUP_REFS
            or any(
                p in low
                for p in (
                    "just created", "just made", "i created", "we created",
                    "just opened", "just listed", "previous one", "last one",
                    "that file", "the file", "that folder", "the folder",
                    "this file", "this folder", "recent file", "recent folder",
                )
            )
        )
        wants_created = any(w in low for w in ("created", "just made", "i made", "we made", "tayaru"))
        wants_opened = any(w in low for w in ("just opened", "opened"))
        wants_previous = any(w in low for w in ("previous one", "earlier one", "before that", "other one"))

        if is_generic:
            if wants_created:
                created_files = [f for f in files if f.get("provenance") == "created_by_jarvis" or f.get("action") == "created"]
                created_folders = [d for d in folders if d.get("provenance") == "created_by_jarvis" or d.get("action") == "created"]
                if kind_hint == "file":
                    return created_files[0] if created_files else (files[0] if files else None)
                if kind_hint == "folder":
                    return created_folders[0] if created_folders else (folders[0] if folders else None)
                created_all = sorted(created_files + created_folders, key=lambda x: str(x.get("timestamp", "")), reverse=True)
                if created_all:
                    return created_all[0]
            if wants_opened:
                opened_files = [f for f in files if f.get("provenance") == "opened_by_jarvis" or f.get("action") == "opened"]
                opened_folders = [d for d in folders if d.get("provenance") == "opened_by_jarvis" or d.get("action") == "opened"]
                if kind_hint == "file" and opened_files:
                    return opened_files[0]
                if kind_hint == "folder" and opened_folders:
                    return opened_folders[0]
            if kind_hint == "file":
                if self.state.recent_files and self.state.recent_files[0].get("deleted"):
                    return None
                if wants_previous and len(files) >= 2:
                    return files[1]
                return files[0] if files else None
            if kind_hint == "folder":
                if self.state.recent_folders and self.state.recent_folders[0].get("deleted"):
                    return None
                if wants_previous and len(folders) >= 2:
                    return folders[1]
                return folders[0] if folders else None
            all_tracked = list(self.state.recent_files) + list(self.state.recent_folders)
            all_tracked.sort(key=lambda x: str(x.get("timestamp", "")), reverse=True)
            if all_tracked and all_tracked[0].get("deleted"):
                return None
            combined = files + folders
            combined.sort(key=lambda x: str(x.get("timestamp", "")), reverse=True)
            if wants_previous and len(combined) >= 2:
                return combined[1]
            return combined[0] if combined else None

        # Named / partial match in working memory artifacts
        candidates = files + folders
        exact = [
            c for c in candidates
            if str(c.get("name", "")).lower() == low or str(c.get("path", "")).lower() == low
        ]
        if exact:
            return exact[0]
        stem_hits = [c for c in candidates if Path(str(c.get("path", ""))).stem.lower() == low]
        if stem_hits:
            return stem_hits[0]
        partial = [c for c in candidates if low in str(c.get("name", "")).lower()]
        if partial:
            return partial[0]
        return None

    def sync_environment(self, live_state: Any, context: Any, browser_ctrl: Any = None) -> None:
        if live_state is not None:
            if getattr(live_state, "foreground_app", "") and "jarvis" not in getattr(live_state, "foreground_title", "").lower():
                self.state.current_app = live_state.foreground_app
                self.state.current_window = live_state.foreground_title
                self.record_window_artifact(
                    live_state.foreground_app,
                    live_state.foreground_title,
                    hwnd=getattr(live_state, "foreground_hwnd", 0),
                    persist=False,
                )
            elif getattr(live_state, "active_browser", ""):
                self.state.current_app = live_state.active_browser
                self.state.current_window = getattr(live_state, "browser_title", "")
            elif getattr(live_state, "explorer_hwnd", 0):
                self.state.current_app = "explorer"

            sessions = getattr(live_state, "sessions", None) or {}
            for app_id, win in list(sessions.items())[:8]:
                self.record_window_artifact(
                    app_id,
                    getattr(win, "title", ""),
                    hwnd=getattr(win, "hwnd", 0),
                    persist=False,
                )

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

        fs_ctx: dict[str, Any] = dict(self.state.filesystem_context or {})
        existing_file_keys = {_norm_path_key(str(it.get("path", ""))) for it in self.state.recent_files}
        existing_folder_keys = {_norm_path_key(str(it.get("path", ""))) for it in self.state.recent_folders}

        if context is not None:
            if getattr(context, "current_directory", None):
                cur_str = str(context.current_directory)
                fs_ctx["current_dir"] = cur_str
                if _norm_path_key(cur_str) not in existing_folder_keys and not self._is_marked_deleted(cur_str):
                    self.record_folder_artifact(cur_str, action="opened", persist=False)
                    existing_folder_keys.add(_norm_path_key(cur_str))
            if getattr(context, "last_created_item", None):
                fs_ctx["last_created"] = context.last_created_item.path
            if getattr(context, "last_opened_item", None):
                fs_ctx["last_opened"] = context.last_opened_item.path
            fs_ctx["recent_items"] = [
                {"kind": it.kind, "name": it.name, "path": it.path, "action": it.action}
                for it in (getattr(context, "recent_items", []) or [])[:6]
                if it.kind in ("file", "folder")
            ]
            for it in (getattr(context, "recent_items", []) or [])[:10]:
                if it.kind == "file" and _norm_path_key(it.path) not in existing_file_keys and not self._is_marked_deleted(it.path):
                    self.record_file_artifact(it.path, action=it.action or "opened", name=it.name, persist=False)
                    existing_file_keys.add(_norm_path_key(it.path))
                elif it.kind == "folder" and _norm_path_key(it.path) not in existing_folder_keys and not self._is_marked_deleted(it.path):
                    self.record_folder_artifact(it.path, action=it.action or "opened", name=it.name, persist=False)
                    existing_folder_keys.add(_norm_path_key(it.path))

        if live_state is not None and getattr(live_state, "explorer_selected", None):
            fs_ctx["explorer_selected"] = list(live_state.explorer_selected)[:6]
            for sel_path in fs_ctx["explorer_selected"]:
                p_sel = Path(sel_path)
                if p_sel.is_file() and _norm_path_key(sel_path) not in existing_file_keys:
                    self.record_file_artifact(sel_path, action="selected", persist=False)
                elif p_sel.is_dir() and _norm_path_key(sel_path) not in existing_folder_keys:
                    self.record_folder_artifact(sel_path, action="selected", persist=False)
        if live_state is not None and getattr(live_state, "explorer_folder", ""):
            fs_ctx["explorer_folder"] = live_state.explorer_folder
            if _norm_path_key(live_state.explorer_folder) not in existing_folder_keys:
                self.record_folder_artifact(live_state.explorer_folder, action="opened", persist=False)
        if fs_ctx:
            self.state.filesystem_context = fs_ctx
        self.save()

    def _record_artifacts_from_tool(self, tool: str, args: dict[str, Any], ok: bool, data: Any) -> None:
        if not ok:
            return
        if tool in ("folder_create", "folder_open", "explorer_back"):
            path = ""
            if isinstance(data, dict):
                path = str(data.get("path") or data.get("target") or "")
            if not path and isinstance(args, dict):
                path = str(args.get("path") or "")
            if path:
                act = "created" if tool == "folder_create" else "opened"
                self.record_folder_artifact(path, action=act, persist=False)
        elif tool in ("file_create", "file_open"):
            path = ""
            if isinstance(data, dict):
                path = str(data.get("path") or data.get("target") or "")
            if not path and isinstance(args, dict):
                path = str(args.get("path") or "")
            if path:
                act = "created" if tool == "file_create" else "opened"
                self.record_file_artifact(path, action=act, persist=False)
        elif tool == "open_item" and isinstance(data, dict):
            path = str(data.get("path") or "")
            kind = str(data.get("kind") or "")
            name = str(data.get("name") or "")
            if kind == "folder" and path:
                self.record_folder_artifact(path, action="opened", name=name, persist=False)
            elif kind == "file" and path:
                self.record_file_artifact(path, action="opened", name=name, persist=False)
            elif kind == "app":
                self.record_window_artifact(name or path, name or path, persist=False)
        elif tool in ("rename_item", "move_item", "copy_item"):
            paths: list[str] = []
            if isinstance(data, dict):
                if data.get("path"):
                    paths.append(str(data["path"]))
                for mp in (data.get("moved") or []):
                    paths.append(str(mp))
            act = "modified" if tool == "rename_item" else ("moved" if tool == "move_item" else "copied")
            for p_str in paths[:8]:
                p = Path(p_str)
                if p.is_dir():
                    self.record_folder_artifact(p_str, action=act, persist=False)
                else:
                    self.record_file_artifact(p_str, action=act, persist=False)
        elif tool in ("delete_item", "file_delete_candidates"):
            deleted_list = []
            if isinstance(data, dict):
                deleted_list = [str(p) for p in (data.get("deleted") or []) if str(p)]
            if not deleted_list and isinstance(args, dict) and args.get("target"):
                deleted_list = [str(args["target"])]
            for dpath in deleted_list:
                p = Path(dpath)
                nk = _norm_path_key(dpath)
                in_folders = any(_norm_path_key(str(it.get("path", ""))) == nk for it in self.state.recent_folders)
                if in_folders or p.is_dir():
                    self.record_folder_artifact(dpath, action="deleted", persist=False)
                else:
                    self.record_file_artifact(dpath, action="deleted", persist=False)
        elif tool in ("folder_inspect", "file_search", "file_analyze_cleanup"):
            if isinstance(data, dict):
                folder = str(data.get("folder") or "")
                if folder:
                    self.record_folder_artifact(folder, action="listed", persist=False)
                for p_str in reversed(list(data.get("paths") or [])[:10]):
                    p = Path(str(p_str))
                    if p.is_dir():
                        self.record_folder_artifact(str(p), action="listed", persist=False)
                    else:
                        self.record_file_artifact(str(p), action="listed", persist=False)
            elif isinstance(data, list):
                for m in reversed(data[:10]):
                    m_path = getattr(m, "path", "") or (m.get("path", "") if isinstance(m, dict) else "")
                    is_dir = getattr(m, "is_dir", False) if not isinstance(m, dict) else bool(m.get("is_dir"))
                    if m_path:
                        if is_dir:
                            self.record_folder_artifact(m_path, action="listed", persist=False)
                        else:
                            self.record_file_artifact(m_path, action="listed", persist=False)
        elif tool == "screenshot" and isinstance(data, dict) and data.get("path"):
            self.record_file_artifact(str(data["path"]), action="created", persist=False)
        elif tool == "coding_create_and_run" and getattr(data, "project_dir", None):
            self.record_folder_artifact(str(data.project_dir), action="created", persist=False)
        elif tool in ("system_app_open", "app_open", "window_focus"):
            title = ""
            app = ""
            if isinstance(data, dict):
                app = str(data.get("canonical_id") or data.get("display_name") or args.get("app_name") or args.get("title") or "")
                title = str(data.get("display_name") or args.get("title") or app)
            else:
                app = str(args.get("app_name") or args.get("title") or "")
                title = app
            self.record_window_artifact(app, title, persist=False)

    def record_action(
        self,
        tool: str,
        args: dict[str, Any],
        ok: bool,
        summary: str,
        verification_status: str,
        verification_detail: str,
        data: Any = None,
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
        self._record_artifacts_from_tool(tool, args, ok, data)
        if not ok:
            self.state.errors.append(f"{tool}: {clip_text(summary, 220, tail_keep=80)}")
            self.state.errors = self.state.errors[-6:]
            self.state.failed_strategies.append({
                "tool": tool,
                "args": clip_text(json.dumps(args, ensure_ascii=False), 120, tail_keep=0),
                "error": clip_text(summary, 180, tail_keep=60),
                "timestamp": entry["timestamp"],
            })
            self.state.failed_strategies = self.state.failed_strategies[-6:]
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
        if not st.active_goal and not st.completed_actions and not st.recent_files and not st.recent_folders:
            return ""
        lines = [
            f"Working state for goal '{st.active_goal}' (task {st.task_id or '--'}, currently {st.status}).",
        ]
        if st.completion_criteria:
            lines.append(f"Done criteria: {st.completion_criteria}")
        if st.current_app:
            lines.append(f"Focused app: {st.current_app} ('{st.current_window[:70]}')")
        active_files = [f for f in st.recent_files if not f.get("deleted")]
        jarvis_files = [f for f in active_files if (f.get("provenance") or _infer_provenance(str(f.get("action", "")))) != "observed_existing"][:4]
        observed_files = [f for f in active_files if (f.get("provenance") or _infer_provenance(str(f.get("action", "")))) == "observed_existing"][:4]
        if jarvis_files:
            f_desc = "; ".join(f"{f.get('name')} [{f.get('provenance', f.get('action'))}]: {f.get('path')}" for f in jarvis_files)
            lines.append(f"Files created/opened/modified by JARVIS: {f_desc}")
        if observed_files:
            o_desc = "; ".join(f"{f.get('name')} [observed_existing]: {f.get('path')}" for f in observed_files)
            lines.append(f"Other existing files observed in directory: {o_desc}")
        active_folders = [d for d in st.recent_folders if not d.get("deleted")][:4]
        if active_folders:
            d_desc = "; ".join(f"{d.get('name')} [{d.get('provenance', d.get('action'))}]: {d.get('path')}" for d in active_folders)
            lines.append(f"Recent folders: {d_desc}")
        if st.active_constraints:
            lines.append("Active goal constraints/updates: " + " | ".join(st.active_constraints[-3:]))
        if st.recent_windows:
            w_desc = "; ".join(f"{w.get('app')} ('{w.get('title', '')[:40]}')" for w in st.recent_windows[:4])
            lines.append(f"Recent windows: {w_desc}")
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
        if st.failed_strategies:
            fs_txt = "; ".join(f"{f['tool']}: {f['error'][:90]}" for f in st.failed_strategies[-3:])
            lines.append(f"Failed strategies to avoid repeating: {fs_txt}")
        elif st.errors:
            lines.append("Recent errors: " + " | ".join(st.errors[-2:]))
        if st.goal_history:
            gh_txt = "; ".join(f"{g['goal'][:50]} [{g['status']}]" for g in st.goal_history[:2])
            lines.append(f"Recent goal history: {gh_txt}")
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
