"""Structured tool router separating AI decisions from verified execution."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Callable

from ai.coding_agent import AutonomousCodingAgent
from automation.application_control import ApplicationController
from automation.browser_control import BrowserController
from automation.screenshot import capture_screenshot
from automation.windows_control import focus_window, list_visible_windows
from config.settings import SettingsManager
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
        res = self.apps.open_application(str(args.get("app_name", "")))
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
        return ToolResult(ok=res.ok, summary=res.message, data={"target": res.target}, verification=res.message)

    def _tool_file_open(self, args: dict[str, Any], _) -> ToolResult:
        res = self.apps.open_file(str(args.get("path", "")))
        return ToolResult(ok=res.ok, summary=res.message, data={"target": res.target}, verification=res.message)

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
        return ToolResult(ok=res.ok, summary=res.message, data=res, verification=res.message)

    def _tool_browser_search(self, args: dict[str, Any], _) -> ToolResult:
        res = self.browser.search_web(
            query=str(args.get("query", "")),
            browser=str(args.get("browser", "")),
        )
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
