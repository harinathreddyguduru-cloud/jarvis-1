"""Structured tool router separating AI decisions from verified execution."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from ai.coding_agent import AutonomousCodingAgent
from automation.application_control import ApplicationController
from automation.browser_control import BrowserController
from automation.screenshot import capture_screenshot
from automation.windows_control import focus_window, list_visible_windows
from config.settings import SettingsManager
from core.context_manager import ContextTracker
from core.permissions import PermissionManager
from memory.memory_manager import MemoryManager
from tools.file_manager import FileManagerTool
from tools.file_search import FileSearchTool
from tools.reminders import ReminderManager
from tools.system_info import format_system_summary

logger = logging.getLogger("jarvis.router")


@dataclass
class ToolResult:
    ok: bool
    summary: str
    data: Any = None
    verification: str = ""


class ToolRouter:
    """Executes only explicitly registered, validated JARVIS tools."""

    def __init__(
        self,
        settings: SettingsManager,
        permissions: PermissionManager,
        memory: MemoryManager,
        reminders: ReminderManager,
        apps: ApplicationController,
        browser: BrowserController,
        file_search: FileSearchTool,
        file_manager: FileManagerTool,
        coding_agent: AutonomousCodingAgent,
        context: ContextTracker | None = None,
    ) -> None:
        self.settings = settings
        self.permissions = permissions
        self.memory = memory
        self.reminders = reminders
        self.apps = apps
        self.browser = browser
        self.file_search = file_search
        self.file_manager = file_manager
        self.coding_agent = coding_agent
        self.context = context

    def execute(
        self,
        tool_name: str,
        args: dict[str, Any],
        progress_cb: Callable[[str], None] | None = None,
    ) -> ToolResult:
        try:
            handler = getattr(self, f"_tool_{tool_name}", None)
            if handler is None:
                return ToolResult(ok=False, summary=f"Unknown or unsupported tool '{tool_name}'.")
            return handler(args, progress_cb)
        except Exception as exc:
            logger.exception("Tool '%s' crashed", tool_name)
            return ToolResult(ok=False, summary=f"Tool '{tool_name}' encountered an error: {exc}")

    def _tool_app_open(self, args: dict[str, Any], _) -> ToolResult:
        app_name = str(args.get("app_name", ""))
        res = self.apps.open_application(app_name)
        if res.ok and self.context:
            self.context.record_item(app_name, "app", res.target or app_name, "opened")
        return ToolResult(ok=res.ok, summary=res.message, data={"target": res.target}, verification=res.message)

    def _tool_app_close(self, args: dict[str, Any], _) -> ToolResult:
        res = self.apps.close_application(str(args.get("app_name", "")))
        return ToolResult(ok=res.ok, summary=res.message, verification=res.message)

    def _tool_window_focus(self, args: dict[str, Any], _) -> ToolResult:
        ok, msg = focus_window(str(args.get("title", "")))
        return ToolResult(ok=ok, summary=msg, verification=msg)

    def _tool_window_list(self, _, __) -> ToolResult:
        wins = list_visible_windows()
        titles = [w.title for w in wins[:20]]
        return ToolResult(ok=True, summary=f"Found {len(wins)} open windows.", data=titles)

    def _tool_folder_open(self, args: dict[str, Any], _) -> ToolResult:
        res = self.apps.open_folder(str(args.get("path", "")))
        if res.ok and self.context and res.target:
            p = Path(res.target)
            self.context.record_item(p.name, "folder", str(p), "opened", location_label=p.parent.name)
        return ToolResult(
            ok=res.ok,
            summary=res.message,
            data={"target": res.target, "path": res.target, "name": Path(res.target).name if res.target else "", "kind": "folder"},
            verification=res.message,
        )

    def _tool_file_open(self, args: dict[str, Any], _) -> ToolResult:
        res = self.apps.open_file(str(args.get("path", "")))
        if res.ok and self.context and res.target:
            p = Path(res.target)
            self.context.record_item(p.name, "file", str(p), "opened", location_label=p.parent.name)
        return ToolResult(
            ok=res.ok,
            summary=res.message,
            data={"target": res.target, "path": res.target, "name": Path(res.target).name if res.target else "", "kind": "file"},
            verification=res.message,
        )

    def _tool_folder_create(self, args: dict[str, Any], _) -> ToolResult:
        name = str(args.get("name", ""))
        location = str(args.get("location", ""))
        cur_dir = self.context.current_directory if self.context else None
        res = self.file_manager.create_folder(name=name, location=location, current_dir=cur_dir)
        if res["ok"] and self.context and res.get("path"):
            self.context.record_item(
                res["name"], "folder", res["path"], "created", location_label=res.get("location_label", "")
            )
        detail = (
            f"Task: Create Folder\n"
            f"Status: {'Completed' if res['ok'] else 'Failed'}\n"
            f"Folder: {res.get('name', name)}\n"
            f"Location: {res.get('path', '')}\n"
            f"Verification: {res['message']}\n"
            f"Tool: Windows File System"
        )
        return ToolResult(ok=bool(res["ok"]), summary=detail, data=res, verification=res["message"])

    def _tool_file_create(self, args: dict[str, Any], _) -> ToolResult:
        name = str(args.get("name", ""))
        location = str(args.get("location", ""))
        content = str(args.get("content", ""))
        overwrite = bool(args.get("overwrite", False))
        cur_dir = self.context.current_directory if self.context else None
        res = self.file_manager.create_file(
            name=name, location=location, current_dir=cur_dir, content=content, overwrite=overwrite
        )
        if res["ok"] and self.context and res.get("path"):
            self.context.record_item(
                res["name"], "file", res["path"], "created", location_label=res.get("location_label", "")
            )
        ext_note = " (defaulted to .txt)" if res.get("default_ext_applied") else ""
        detail = (
            f"Task: Create File\n"
            f"Status: {'Completed' if res['ok'] else 'Failed'}\n"
            f"File: {res.get('name', name)}{ext_note}\n"
            f"Location: {res.get('path', '')}\n"
            f"Verification: {res['message']}\n"
            f"Tool: Windows File System"
        )
        return ToolResult(ok=bool(res["ok"]), summary=detail, data=res, verification=res["message"])

    def _resolve_filesystem_target(self, raw_target: str, kind: str = "auto") -> tuple[Path | None, list[Path]]:
        """Resolve an existing file/folder from direct path, ContextTracker, or permitted search."""
        t = raw_target.strip()
        if not t:
            return None, []

        # 1. Direct path
        direct = Path(t).expanduser()
        if direct.is_absolute() and direct.exists():
            if kind == "auto" or (kind == "folder" and direct.is_dir()) or (kind == "file" and direct.is_file()):
                return direct.resolve(), []

        # 2. ContextTracker (pronouns or recently created/opened items)
        if self.context:
            ctx_hit = self.context.resolve_reference(t, expected_kind=kind)
            if ctx_hit and Path(ctx_hit.path).exists():
                return Path(ctx_hit.path).resolve(), []

        # 3. Search permitted roots
        matches = self.file_search.search(query=t, max_results=10)
        filtered = [
            Path(m.path)
            for m in matches
            if (kind == "auto")
            or (kind == "folder" and m.is_dir)
            or (kind == "file" and not m.is_dir)
        ]
        exact = [p for p in filtered if p.name.lower() == t.lower() or p.stem.lower() == t.lower()]
        candidates = exact or filtered
        if len(candidates) == 1:
            return candidates[0].resolve(), []
        if len(candidates) > 1:
            return None, candidates
        return None, []

    def _tool_open_item(self, args: dict[str, Any], _) -> ToolResult:
        raw_target = str(args.get("target", "")).strip()
        kind = str(args.get("kind", "auto")).lower()

        resolved, multi = self._resolve_filesystem_target(raw_target, kind=kind)
        if multi:
            opts = "\n".join(f"- {p.name} -> {p}" for p in multi[:8])
            return ToolResult(
                ok=False,
                summary=f"Multiple matching items found for '{raw_target}'. Which one should I open?\n{opts}",
                data={"multiple": True, "matches": [str(p) for p in multi[:8]]},
                verification="Multiple matches require user choice.",
            )

        if resolved:
            if resolved.is_dir():
                res = self.apps.open_folder(str(resolved))
                item_kind = "folder"
            else:
                res = self.apps.open_file(str(resolved))
                item_kind = "file"
            if res.ok and self.context:
                self.context.record_item(resolved.name, item_kind, str(resolved), "opened", location_label=resolved.parent.name)
            detail = (
                f"Task: Open {item_kind.title()}\n"
                f"Status: {'Completed' if res.ok else 'Failed'}\n"
                f"Name: {resolved.name}\n"
                f"Location: {resolved}\n"
                f"Verification: {res.message}\n"
                f"Tool: Windows Shell"
            )
            return ToolResult(
                ok=res.ok,
                summary=detail,
                data={"name": resolved.name, "kind": item_kind, "path": str(resolved)},
                verification=res.message,
            )

        # Fallback: maybe it's an installed Windows application (when kind == "auto")
        if kind == "auto" and raw_target:
            app_res = self.apps.open_application(raw_target)
            if app_res.ok:
                if self.context:
                    self.context.record_item(raw_target, "app", app_res.target or raw_target, "opened")
                return ToolResult(
                    ok=True,
                    summary=app_res.message,
                    data={"name": raw_target, "kind": "app", "path": app_res.target},
                    verification=app_res.message,
                )

        return ToolResult(
            ok=False,
            summary=f"Could not find '{raw_target}' in recent context, permitted folders, or installed apps.",
            data={"name": raw_target, "kind": kind},
            verification=f"No matching item found for '{raw_target}'.",
        )

    def _tool_delete_item(self, args: dict[str, Any], _) -> ToolResult:
        raw_target = str(args.get("target", "")).strip()
        kind = str(args.get("kind", "auto")).lower()
        resolved, multi = self._resolve_filesystem_target(raw_target, kind=kind)
        if multi:
            opts = "\n".join(f"- {p.name} -> {p}" for p in multi[:8])
            return ToolResult(
                ok=False,
                summary=f"Multiple items matched '{raw_target}'. Please specify which exact path to delete:\n{opts}",
                data={"multiple": True, "matches": [str(p) for p in multi[:8]]},
            )
        if not resolved:
            return ToolResult(ok=False, summary=f"Could not locate '{raw_target}' to delete.")

        res = self.file_manager.delete_to_recycle_bin([str(resolved)])
        if res["ok"] and self.context:
            if self.context.current_directory == resolved:
                self.context.current_directory = resolved.parent if resolved.parent.exists() else None
        return ToolResult(ok=res["ok"], summary=res["message"], data=res, verification=res["message"])

    def _tool_rename_item(self, args: dict[str, Any], _) -> ToolResult:
        raw_target = str(args.get("target", "")).strip()
        new_name = str(args.get("new_name", "")).strip()
        resolved, multi = self._resolve_filesystem_target(raw_target)
        if multi:
            return ToolResult(ok=False, summary=f"Multiple matches for '{raw_target}'; specify exact path.")
        if not resolved:
            return ToolResult(ok=False, summary=f"Could not find '{raw_target}' to rename.")
        ok, msg = self.file_manager.rename_file(str(resolved), new_name)
        if ok and self.context:
            dst = resolved.with_name(new_name)
            kind = "folder" if dst.is_dir() else "file"
            self.context.record_item(dst.name, kind, str(dst), "renamed", location_label=dst.parent.name)
        return ToolResult(ok=ok, summary=msg, verification=msg)

    def _tool_move_item(self, args: dict[str, Any], _) -> ToolResult:
        raw_target = str(args.get("target", "")).strip()
        destination = str(args.get("destination", "")).strip()
        resolved, _ = self._resolve_filesystem_target(raw_target)
        if not resolved:
            return ToolResult(ok=False, summary=f"Could not find '{raw_target}' to move.")
        cur_dir = self.context.current_directory if self.context else None
        dst_dir = self.file_manager.resolve_folder(destination, current_dir=cur_dir)
        ok, msg = self.file_manager.move_file(str(resolved), str(dst_dir))
        if ok and self.context:
            new_path = dst_dir / resolved.name
            self.context.record_item(new_path.name, "folder" if new_path.is_dir() else "file", str(new_path), "moved")
        return ToolResult(ok=ok, summary=msg, verification=msg)

    def _tool_copy_item(self, args: dict[str, Any], _) -> ToolResult:
        raw_target = str(args.get("target", "")).strip()
        destination = str(args.get("destination", "")).strip()
        resolved, _ = self._resolve_filesystem_target(raw_target)
        if not resolved:
            return ToolResult(ok=False, summary=f"Could not find '{raw_target}' to copy.")
        cur_dir = self.context.current_directory if self.context else None
        ok, dst_path, msg = self.file_manager.copy_file(str(resolved), destination, current_dir=cur_dir)
        if ok and self.context and dst_path:
            p = Path(dst_path)
            self.context.record_item(p.name, "folder" if p.is_dir() else "file", str(p), "copied")
        return ToolResult(ok=ok, summary=msg, data={"path": dst_path}, verification=msg)

    def _tool_system_info(self, _, __) -> ToolResult:
        summary = format_system_summary()
        return ToolResult(ok=True, summary=summary, verification="Live system metrics sampled.")

    def _tool_screenshot(self, args: dict[str, Any], _) -> ToolResult:
        ok, path, msg = capture_screenshot(self.settings, name=str(args.get("name", "capture")))
        return ToolResult(ok=ok, summary=msg, data={"path": str(path) if path else ""}, verification=msg)

    def _tool_browser_open(self, args: dict[str, Any], _) -> ToolResult:
        res = self.browser.open_url(
            url=str(args.get("url", "")),
            browser=str(args.get("browser", "")),
        )
        if res.ok and self.context:
            self.context.record_item(res.final_url or res.browser, "url", res.final_url, "opened", location_label=res.browser)
        return ToolResult(ok=res.ok, summary=res.message, data=res, verification=res.message)

    def _tool_browser_search(self, args: dict[str, Any], _) -> ToolResult:
        res = self.browser.search_web(
            query=str(args.get("query", "")),
            browser=str(args.get("browser", "")),
        )
        if res.ok and self.context:
            self.context.record_item(str(args.get("query", "")), "url", res.final_url, "searched", location_label=res.browser)
        summary = res.message
        if res.ok and res.content:
            summary += "\n" + res.content
        return ToolResult(ok=res.ok, summary=summary, data=res, verification=res.message)

    def _tool_browser_read(self, args: dict[str, Any], _) -> ToolResult:
        res = self.browser.read_page(
            url=str(args.get("url", "")),
            browser=str(args.get("browser", "")),
        )
        summary = res.message + (f"\n\n{res.content[:2500]}" if res.ok else "")
        return ToolResult(ok=res.ok, summary=summary, data=res, verification=res.message)

    def _tool_file_search(self, args: dict[str, Any], _) -> ToolResult:
        matches = self.file_search.search(
            query=str(args.get("query", "")),
            folder=str(args.get("folder", "")),
            extension=str(args.get("extension", "")),
        )
        if not matches:
            return ToolResult(ok=True, summary="No matching files found in permitted folders.", data=[])
        if self.context:
            self.context.record_search_results([{"name": m.name, "path": m.path} for m in matches])
        lines = [f"- {m.name} ({m.size_human}) -> {m.path}" for m in matches[:15]]
        return ToolResult(
            ok=True,
            summary=f"Found {len(matches)} match(es):\n" + "\n".join(lines),
            data=matches,
            verification=f"Scanned permitted directories; {len(matches)} verified path(s).",
        )

    def _tool_file_analyze_cleanup(self, args: dict[str, Any], _) -> ToolResult:
        report = self.file_manager.analyze_cleanup(folder=str(args.get("folder", "downloads")))
        if not report.candidates:
            return ToolResult(
                ok=True,
                summary=f"Scanned {report.total_scanned} files in {report.folder}. No unnecessary/duplicate candidates found.",
                data=report,
            )
        lines = [
            f"- [{c.category}] {c.name} ({c.size_human}) — {c.reason}\n  Path: {c.path}"
            for c in report.candidates[:25]
        ]
        mb = round(report.total_reclaimable_bytes / (1024**2), 2)
        return ToolResult(
            ok=True,
            summary=(
                f"Scanned {report.total_scanned} files in {report.folder}. "
                f"Found {len(report.candidates)} candidate(s) (~{mb} MB). Nothing was deleted:\n"
                + "\n".join(lines)
            ),
            data=report,
            verification="Read-only scan complete; zero files modified.",
        )

    def _tool_file_delete_candidates(self, args: dict[str, Any], _) -> ToolResult:
        paths = [str(p) for p in (args.get("paths") or [])]
        res = self.file_manager.delete_to_recycle_bin(paths)
        return ToolResult(ok=res["ok"], summary=res["message"], data=res, verification=res["message"])

    def _tool_file_organize(self, args: dict[str, Any], _) -> ToolResult:
        ok, msg = self.file_manager.organize_by_type(str(args.get("folder", "downloads")))
        return ToolResult(ok=ok, summary=msg, verification=msg)

    def _tool_coding_create_and_run(self, args: dict[str, Any], progress_cb) -> ToolResult:
        res = self.coding_agent.create_and_run_project(
            project_name=str(args.get("project_name", "jarvis_app")),
            requirements=str(args.get("requirements", "")),
            language=str(args.get("language", "python")),
            progress_cb=progress_cb,
        )
        detail = res.message
        if res.stdout:
            detail += f"\nOutput:\n{res.stdout[:800]}"
        if not res.ok and res.stderr:
            detail += f"\nErrors:\n{res.stderr[:800]}"
        return ToolResult(ok=res.ok, summary=detail, data=res, verification=res.message)

    def _tool_reminder_add(self, args: dict[str, Any], _) -> ToolResult:
        ok, rem, msg = self.reminders.add_reminder(
            title=str(args.get("title", "Reminder")),
            due_text=str(args.get("due_text", "in 1 hour")),
            recurrence=str(args.get("recurrence", "none")),
        )
        return ToolResult(ok=ok, summary=msg, data=rem, verification=msg)

    def _tool_reminder_list(self, args: dict[str, Any], _) -> ToolResult:
        items = self.reminders.list_reminders(status_filter=str(args.get("filter", "pending")))
        if not items:
            return ToolResult(ok=True, summary="No reminders found.", data=[])
        lines = [f"- #{r.id}: {r.title} (Due: {r.due_at}, {r.status})" for r in items]
        return ToolResult(ok=True, summary="\n".join(lines), data=items)

    def _tool_reminder_complete(self, args: dict[str, Any], _) -> ToolResult:
        rid = int(args.get("reminder_id", 0))
        ok = self.reminders.complete_reminder(rid)
        return ToolResult(
            ok=ok,
            summary=f"Reminder #{rid} marked completed." if ok else f"Reminder #{rid} not found.",
        )

    def _tool_reminder_delete(self, args: dict[str, Any], _) -> ToolResult:
        rid = int(args.get("reminder_id", 0))
        decision = self.permissions.check_and_confirm(
            "reminder_delete", f"Delete reminder #{rid}", details={"reminder_id": rid}
        )
        if not decision.approved:
            return ToolResult(ok=False, summary=decision.reason)
        ok = self.reminders.delete_reminder(rid)
        return ToolResult(
            ok=ok,
            summary=f"Reminder #{rid} deleted." if ok else f"Reminder #{rid} not found.",
        )

    def _tool_memory_save(self, args: dict[str, Any], _) -> ToolResult:
        ok, mid, msg = self.memory.add_memory(
            content=str(args.get("content", "")),
            category=str(args.get("category", "general")),
        )
        return ToolResult(ok=ok, summary=msg, data={"id": mid}, verification=msg)

    def _tool_memory_search(self, args: dict[str, Any], _) -> ToolResult:
        items = self.memory.search_memories(query=str(args.get("query", "")))
        if not items:
            return ToolResult(ok=True, summary="No matching memories found.", data=[])
        lines = [f"- #{m.id} [{m.category}]: {m.content}" for m in items]
        return ToolResult(ok=True, summary="\n".join(lines), data=items)
