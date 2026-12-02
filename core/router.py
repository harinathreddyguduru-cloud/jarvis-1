"""Structured tool router separating AI decisions from verified execution."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from ai.coding_agent import AutonomousCodingAgent
from automation.application_control import ApplicationController
from automation.browser_control import BrowserController
from automation.keyboard_mouse import click_mouse, scroll_mouse, send_hotkey_str, type_text
from automation.screenshot import capture_screenshot
from automation.uia_controller import UIAutomationController
from automation.win_api_controller import WinApiController
from automation.windows_control import focus_window, list_visible_windows, manage_window
from config.settings import SettingsManager
from core.context_manager import ContextTracker
from core.permissions import PermissionManager
from core.tool_registry import ToolRegistry
from memory.memory_manager import MemoryManager
from tools.file_manager import FileManagerTool
from tools.file_search import FileSearchTool
from tools.locations import resolve_location
from tools.registry_manager import RegistryManager
from tools.reminders import ReminderManager
from tools.system_admin import SystemAdminAgent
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
        tool_registry: ToolRegistry | None = None,
        working_memory: Any = None,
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
        self.registry = tool_registry or ToolRegistry()
        self.working_memory = working_memory
        self.uia = UIAutomationController()
        self.win_api = WinApiController(uia_controller=self.uia)
        self.sys_admin = SystemAdminAgent(self.settings, self.permissions)
        self.reg_manager = RegistryManager(self.settings, self.permissions)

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
            if self.registry.get(tool_name) is not None:
                ok_args, err_args = self.registry.validate_args(tool_name, args)
                if not ok_args:
                    return ToolResult(ok=False, summary=err_args, verification="Tool argument validation failed.")
            return handler(args, progress_cb)
        except Exception as exc:
            logger.exception("Tool '%s' crashed", tool_name)
            return ToolResult(ok=False, summary=f"Tool '{tool_name}' encountered an error: {exc}")

    def _tool_system_app_open(self, args: dict[str, Any], _) -> ToolResult:
        from automation.system_apps import SYSTEM_APPS, resolve_system_app

        canonical_id = str(args.get("canonical_id", "")).strip()
        app_name = str(args.get("app_name", "")).strip()
        uri_override = str(args.get("uri_override", "")).strip()

        entry = next((e for e in SYSTEM_APPS if e.canonical_id == canonical_id), None)
        if entry is None and app_name:
            entry = resolve_system_app(app_name)
        if entry is None:
            return ToolResult(ok=False, summary=f"System application '{app_name or canonical_id}' not found in registry.")

        res = self.apps.open_system_app(
            entry,
            uri_override=uri_override,
            display_override=app_name if uri_override else "",
        )
        if res.ok and self.context:
            self.context.record_item(
                entry.canonical_id, "app", res.target or entry.target, "opened", location_label="system_app"
            )
        display = app_name if uri_override else entry.display_name
        detail = (
            f"Task: Open System Application\n"
            f"Application: {display}\n"
            f"Status: {'Completed' if res.ok else 'Failed'}\n"
            f"Launch Method: {'URI' if uri_override else entry.launch_method.upper()} ({res.target or entry.target})\n"
            f"Verification: {res.message}\n"
            f"Tool: Windows System Registry"
        )
        return ToolResult(
            ok=res.ok,
            summary=detail,
            data={"canonical_id": entry.canonical_id, "display_name": display, "target": res.target or entry.target},
            verification=res.message,
        )

    def _tool_app_open(self, args: dict[str, Any], _) -> ToolResult:
        app_name = str(args.get("app_name", ""))
        force_new = bool(args.get("force_new") is True or str(args.get("force_new", "")).lower() == "true")
        res = self.apps.open_application(app_name, force_new=force_new)
        if res.ok and self.context:
            self.context.record_item(app_name, "app", res.target or app_name, "opened")
        return ToolResult(ok=res.ok, summary=res.message, data={"target": res.target, "reused": res.reused}, verification=res.message)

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
        raw_path = str(args.get("path", "") or args.get("folder", "")).strip()
        if raw_path.lower() in ("", "current", "current folder", "here", "there", "this folder", "."):
            cur_dir = self.context.current_directory if self.context else None
            resolved, _ = resolve_location(
                raw_path or "current",
                workspace_dir=self.settings.get_workspace_dir(),
                default_location=str(self.settings.get("app.default_creation_location", "desktop")),
                current_dir=cur_dir,
            )
            raw_path = str(resolved)
        new_win = bool(args.get("new_window") is True or str(args.get("new_window", "")).lower() == "true")
        res = self.apps.open_folder(raw_path, new_window=new_win)
        if res.ok and self.context and res.target:
            p = Path(res.target)
            self.context.record_item(p.name, "folder", str(p), "opened", location_label=p.parent.name)
        return ToolResult(
            ok=res.ok,
            summary=res.message,
            data={"target": res.target, "path": res.target, "name": Path(res.target).name if res.target else "", "kind": "folder", "reused": res.reused},
            verification=res.message,
        )

    def _tool_explorer_back(self, _, __) -> ToolResult:
        res = self.apps.go_back_explorer()
        if res.ok and self.context and res.target:
            p = Path(res.target)
            self.context.record_item(p.name, "folder", str(p), "opened", location_label=p.parent.name)
        return ToolResult(ok=res.ok, summary=res.message, data={"path": res.target}, verification=res.message)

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

        # Guard: never allow "open File Explorer" style goals to accidentally create explorer.txt
        low_name = name.strip().lower()
        active_goal = str(getattr(getattr(self.working_memory, "state", None), "active_goal", "") or "").lower()
        if (
            low_name in ("explorer", "file explorer", "windows explorer")
            and "." not in low_name
            and active_goal
            and any(w in active_goal for w in ("open", "launch", "start"))
            and not any(w in active_goal for w in ("create file", "make file", "new text file", "explorer.txt"))
        ):
            return ToolResult(
                ok=False,
                summary=(
                    "Blocked creating 'explorer.txt' because the user wants to open File Explorer. "
                    "Use system_app_open(canonical_id='file_explorer', app_name='File Explorer') instead."
                ),
                verification="Blocked misrouted system app file creation.",
            )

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

        # 2. ContextTracker & WorkingMemoryManager (pronouns or recently created/opened/listed items)
        if self.context:
            ctx_hit = self.context.resolve_reference(t, expected_kind=kind)
            if ctx_hit and Path(ctx_hit.path).exists():
                return Path(ctx_hit.path).resolve(), []

        if self.working_memory is not None:
            wm_hit = self.working_memory.resolve_artifact_reference(t, expected_kind=kind)
            if wm_hit and wm_hit.get("path") and Path(str(wm_hit["path"])).exists():
                return Path(str(wm_hit["path"])).resolve(), []

        # 2b. Semantic & ordinal role hints inside Explorer selection or active directory
        # ("the image", "the first image", "second file", "the main file", direct child match)
        low_t = t.lower()
        cur_dir = self.context.current_directory if (self.context and self.context.current_directory) else None
        if cur_dir is None and self.apps.explorer.last_folder and Path(self.apps.explorer.last_folder).exists():
            cur_dir = Path(self.apps.explorer.last_folder)
        if cur_dir and cur_dir.exists() and cur_dir.is_dir():
            import re as _re

            img_exts = (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif")
            vid_exts = (".mp4", ".mkv", ".avi", ".mov", ".webm")
            doc_exts = (".pdf", ".docx", ".doc", ".pptx", ".xlsx", ".txt", ".md")

            m_ord = _re.match(
                r"^(?:the\s+)?(1st|first|2nd|second|3rd|third|4th|fourth|5th|fifth|last)"
                r"(?:\s+(image|photo|picture|pic|video|file|folder|directory|document|doc|item))?$",
                low_t,
            )
            if m_ord:
                ord_word = m_ord.group(1)
                noun = m_ord.group(2) or ("folder" if kind == "folder" else ("file" if kind == "file" else ""))
                if noun:
                    ord_idx_map = {
                        "1st": 0, "first": 0, "2nd": 1, "second": 1, "3rd": 2, "third": 2,
                        "4th": 3, "fourth": 3, "5th": 4, "fifth": 4, "last": -1,
                    }
                    if noun in ("folder", "directory"):
                        candidates = sorted((p for p in cur_dir.iterdir() if p.is_dir()), key=lambda p: p.name.lower())
                    elif noun in ("image", "photo", "picture", "pic"):
                        candidates = sorted(
                            (p for p in cur_dir.iterdir() if p.is_file() and p.suffix.lower() in img_exts),
                            key=lambda p: p.name.lower(),
                        )
                    elif noun == "video":
                        candidates = sorted(
                            (p for p in cur_dir.iterdir() if p.is_file() and p.suffix.lower() in vid_exts),
                            key=lambda p: p.name.lower(),
                        )
                    elif noun in ("document", "doc"):
                        candidates = sorted(
                            (p for p in cur_dir.iterdir() if p.is_file() and p.suffix.lower() in doc_exts),
                            key=lambda p: p.name.lower(),
                        )
                    elif noun == "file":
                        candidates = sorted((p for p in cur_dir.iterdir() if p.is_file()), key=lambda p: p.name.lower())
                    else:
                        candidates = sorted(cur_dir.iterdir(), key=lambda p: p.name.lower())

                    idx = ord_idx_map[ord_word]
                    if candidates and (idx == -1 or idx < len(candidates)):
                        return candidates[idx].resolve(), []

            if low_t in ("the image", "image", "photo", "the photo", "picture", "the picture"):
                imgs = sorted((p for p in cur_dir.iterdir() if p.is_file() and p.suffix.lower() in img_exts), key=lambda p: p.name.lower())
                if len(imgs) == 1:
                    return imgs[0].resolve(), []
                if imgs:
                    return None, imgs[:8]
            if low_t in ("main file", "the main file", "entry file"):
                for cand_name in ("main.py", "app.py", "index.py", "index.html", "README.md"):
                    p = cur_dir / cand_name
                    if p.exists() and p.is_file():
                        return p.resolve(), []
            if low_t in ("the text file", "text file", "the file", "file"):
                txts = sorted((p for p in cur_dir.iterdir() if p.is_file()), key=lambda p: p.name.lower())
                if len(txts) == 1:
                    return txts[0].resolve(), []
            # Match named folder/file directly inside active Explorer/session folder first (e.g., "wedding" inside Pictures)
            direct_children = [
                p
                for p in cur_dir.iterdir()
                if low_t in p.name.lower()
                and (kind == "auto" or (kind == "folder" and p.is_dir()) or (kind == "file" and p.is_file()))
            ]
            if len(direct_children) == 1:
                return direct_children[0].resolve(), []
            if len(direct_children) > 1:
                exact_c = [p for p in direct_children if p.stem.lower() == low_t or p.name.lower() == low_t]
                if len(exact_c) == 1:
                    return exact_c[0].resolve(), []
                return None, direct_children[:8]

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
            opts = "\n".join(f"{i}. {p.name} -> {p}" for i, p in enumerate(multi[:8], 1))
            if self.context:
                self.context.set_pending_choices(
                    [{"name": p.name, "kind": "folder" if p.is_dir() else "file", "path": str(p)} for p in multi[:8]],
                    action="open",
                )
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

        # Fallback: maybe it's a registered Windows system app or installed app (when kind == "auto")
        if kind == "auto" and raw_target:
            from automation.system_apps import resolve_system_app

            sys_entry = resolve_system_app(raw_target)
            if sys_entry is not None:
                sys_res = self.apps.open_system_app(sys_entry)
                if sys_res.ok and self.context:
                    self.context.record_item(
                        sys_entry.canonical_id, "app", sys_res.target or sys_entry.target, "opened", location_label="system_app"
                    )
                return ToolResult(
                    ok=sys_res.ok,
                    summary=sys_res.message,
                    data={"name": sys_entry.display_name, "kind": "app", "canonical_id": sys_entry.canonical_id, "path": sys_res.target or sys_entry.target},
                    verification=sys_res.message,
                )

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
            self.context.remove_item(str(resolved))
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
        dst = resolved.with_name(new_name) if new_name else resolved
        if ok and self.context:
            self.context.remove_item(str(resolved))
            kind = "folder" if dst.is_dir() else "file"
            self.context.record_item(dst.name, kind, str(dst), "renamed", location_label=dst.parent.name)
        return ToolResult(
            ok=ok,
            summary=msg,
            data={"path": str(dst), "old_path": str(resolved), "name": dst.name} if ok else None,
            verification=msg,
        )

    def _tool_move_item(self, args: dict[str, Any], _) -> ToolResult:
        raw_target = str(args.get("target", "")).strip()
        destination = str(args.get("destination", "")).strip()
        cur_dir = self.context.current_directory if self.context else None
        dst_dir = self.file_manager.resolve_folder(destination, current_dir=cur_dir)

        # Support batch selection phrases like "these files" / "them" / "selected" from Explorer or active folder
        if raw_target.lower() in ("these", "these files", "them", "selected", "those files", "those"):
            selected = [Path(p) for p in self.apps.explorer.last_selected if Path(p).exists()]
            if not selected and self.apps.explorer.has_open_window():
                selected = [Path(p) for p in self.apps.explorer.last_selected if Path(p).exists()]
            if not selected:
                return ToolResult(ok=False, summary="No selected files detected in File Explorer. Please select files or specify the file name.")
            moved = []
            for p in selected:
                ok_m, msg_m = self.file_manager.move_file(str(p), str(dst_dir))
                if ok_m:
                    moved.append((dst_dir / p.name))
            if self.context and moved:
                last_p = moved[-1]
                self.context.record_item(last_p.name, "folder" if last_p.is_dir() else "file", str(last_p), "moved")
            return ToolResult(
                ok=bool(moved),
                summary=f"Moved {len(moved)}/{len(selected)} selected item(s) to {dst_dir}." if moved else "Could not move selected items.",
                data={"moved": [str(x) for x in moved]},
                verification=f"Moved {len(moved)} selected item(s) into {dst_dir}.",
            )

        resolved, _ = self._resolve_filesystem_target(raw_target)
        if not resolved:
            return ToolResult(ok=False, summary=f"Could not find '{raw_target}' to move.")
        ok, msg = self.file_manager.move_file(str(resolved), str(dst_dir))
        new_path = dst_dir / resolved.name
        if ok and self.context:
            self.context.remove_item(str(resolved))
            self.context.record_item(new_path.name, "folder" if new_path.is_dir() else "file", str(new_path), "moved")
        return ToolResult(
            ok=ok,
            summary=msg,
            data={"path": str(new_path), "old_path": str(resolved)} if ok else None,
            verification=msg,
        )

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
        new_tab = bool(args.get("new_tab") is True or str(args.get("new_tab", "")).lower() == "true")
        new_win = bool(args.get("new_window") is True or str(args.get("new_window", "")).lower() == "true")
        kwargs: dict[str, Any] = {
            "url": str(args.get("url", "")),
            "browser": str(args.get("browser", "")),
        }
        if new_tab:
            kwargs["new_tab"] = True
        if new_win:
            kwargs["new_window"] = True
        res = self.browser.open_url(**kwargs)
        if res.ok and self.context:
            self.context.record_item(res.site or res.final_url or res.browser, "url", res.final_url, "opened", location_label=res.browser)
        return ToolResult(ok=res.ok, summary=res.message, data=res, verification=res.message)

    def _tool_browser_search(self, args: dict[str, Any], _) -> ToolResult:
        query = str(args.get("query", ""))
        new_tab = bool(args.get("new_tab") is True or str(args.get("new_tab", "")).lower() == "true")
        site_hint = str(args.get("site_hint", "")).strip()
        kwargs: dict[str, Any] = {
            "query": query,
            "browser": str(args.get("browser", "")),
        }
        if site_hint:
            kwargs["site_hint"] = site_hint
        if new_tab:
            kwargs["new_tab"] = True
        res = self.browser.search_web(**kwargs)
        summary = res.message
        if res.ok and res.content:
            summary += "\n" + res.content
        if res.ok and self.context:
            self.context.record_item(query, "url", res.final_url, "searched", location_label=res.browser)
            self.context.record_search_content(query, summary)
            if res.hits:
                self.context.record_search_results([{"name": h.title, "path": h.url} for h in res.hits])
        return ToolResult(ok=res.ok, summary=summary, data=res, verification=res.message)

    def _tool_browser_select_result(self, args: dict[str, Any], _) -> ToolResult:
        idx = int(args.get("index", 1))
        new_tab = bool(args.get("new_tab") is True or str(args.get("new_tab", "")).lower() == "true")
        res = self.browser.select_result(idx, browser=str(args.get("browser", "")), new_tab=new_tab)
        if res.ok and self.context:
            self.context.record_item(res.title or res.final_url, "url", res.final_url, "opened", location_label=res.browser)
        return ToolResult(ok=res.ok, summary=res.message, data=res, verification=res.message)

    def _tool_browser_back(self, args: dict[str, Any], _) -> ToolResult:
        res = self.browser.go_back(browser=str(args.get("browser", "")))
        return ToolResult(ok=res.ok, summary=res.message, data=res, verification=res.message)

    def _tool_media_control(self, args: dict[str, Any], _) -> ToolResult:
        res = self.browser.media_action(
            action=str(args.get("action", "play")),
            browser=str(args.get("browser", "")),
        )
        return ToolResult(ok=res.ok, summary=res.message, data=res, verification=res.message)

    def _tool_browser_read(self, args: dict[str, Any], _) -> ToolResult:
        url = str(args.get("url", ""))
        res = self.browser.read_page(
            url=url,
            browser=str(args.get("browser", "")),
        )
        summary = res.message + (f"\n\n{res.content[:2500]}" if res.ok else "")
        if res.ok and self.context:
            self.context.record_search_content(url, summary)
        return ToolResult(ok=res.ok, summary=summary, data=res, verification=res.message)

    def _tool_summarize_last_search(self, args: dict[str, Any], _) -> ToolResult:
        if not self.context or not self.context.last_search_content:
            return ToolResult(
                ok=False,
                summary="There is no recent web search or page content in session memory to summarize yet.",
            )
        return ToolResult(
            ok=True,
            summary=f"Recent results for '{self.context.last_search_query}':\n{self.context.last_search_content[:2500]}",
            data={"query": self.context.last_search_query},
            verification="Summarized verified search results from active session context.",
        )

    def _tool_file_search(self, args: dict[str, Any], _) -> ToolResult:
        search_kwargs: dict[str, Any] = {
            "query": str(args.get("query", "")),
            "folder": str(args.get("folder", "")),
            "extension": str(args.get("extension", "")),
        }
        cat = str(args.get("category", "")).strip()
        if cat:
            search_kwargs["category"] = cat
        if "recursive" in args:
            rec_val = args.get("recursive")
            search_kwargs["recursive"] = bool(rec_val is True or str(rec_val).lower() in ("true", "1", "yes"))
        matches = self.file_search.search(**search_kwargs)
        if not matches:
            return ToolResult(ok=True, summary="No matching files found in permitted folders.", data=[])
        if self.context:
            self.context.record_search_results([{"name": m.name, "path": m.path} for m in matches])
            self.context.set_pending_choices(
                [{"name": m.name, "kind": "folder" if m.is_dir else "file", "path": m.path} for m in matches[:10]],
                action="open",
            )
        lines = [f"{i}. {m.name} ({m.size_human}) -> {m.path}" for i, m in enumerate(matches[:15], 1)]
        return ToolResult(
            ok=True,
            summary=f"Found {len(matches)} match(es):\n" + "\n".join(lines),
            data=matches,
            verification=f"Scanned permitted directories; {len(matches)} verified path(s).",
        )

    def _tool_folder_inspect(self, args: dict[str, Any], _) -> ToolResult:
        raw_folder = str(args.get("folder", "")).strip()
        category = str(args.get("category", "")).strip()
        extension = str(args.get("extension", "")).strip()
        query = str(args.get("query", "")).strip()
        rec_raw = args.get("recursive", True)
        recursive = bool(rec_raw is True or str(rec_raw).lower() in ("true", "1", "yes", ""))

        # Resolve contextual folder references ("that folder", "it", "current") before inspection
        low_f = raw_folder.lower().strip(" .,'\"")
        if not low_f or low_f in ("it", "that", "this", "that folder", "the folder", "this folder", "there", "current", "current folder", "last folder"):
            if self.working_memory is not None:
                wm_hit = self.working_memory.resolve_artifact_reference(raw_folder or "that folder", expected_kind="folder")
                if wm_hit and wm_hit.get("path"):
                    raw_folder = str(wm_hit["path"])
            if (not raw_folder or raw_folder.lower() in ("it", "that", "that folder", "the folder")) and self.context:
                ctx_hit = self.context.resolve_reference(raw_folder or "it", expected_kind="folder")
                if ctx_hit and ctx_hit.path:
                    raw_folder = ctx_hit.path

        cur_dir = self.context.current_directory if self.context else None
        res = self.file_search.inspect_directory(
            folder=raw_folder,
            category=category,
            extension=extension,
            query=query,
            recursive=recursive,
            current_dir=cur_dir,
        )
        if not res.ok:
            return ToolResult(ok=False, summary=res.error or f"Could not inspect folder '{raw_folder}'.")

        listed_paths = [m.path for m in res.matching_files[:25]]
        if self.context:
            fp = Path(res.folder)
            self.context.record_item(fp.name or res.folder, "folder", res.folder, "opened", location_label=fp.parent.name)
            if listed_paths:
                self.context.record_search_results([{"name": m.name, "path": m.path} for m in res.matching_files[:15]])

        mode_lbl = "recursive" if res.recursive else "non-recursive"
        cat_lbl = category or ("all" if not extension else extension)
        ext_bits = ", ".join(f"{ext}: {cnt}" for ext, cnt in list(res.by_extension.items())[:8])
        lines = [
            f"Folder: {res.folder}",
            f"Mode: {mode_lbl} | Filter: {cat_lbl}",
            f"Total matching files: {res.total_count}" + (f" | Subfolders: {res.folder_count}" if not category and not extension else ""),
        ]
        if ext_bits:
            lines.append(f"By extension: {ext_bits}")
        if res.matching_files:
            lines.append("Files:")
            for idx, fm in enumerate(res.matching_files[:20], 1):
                lines.append(f"  {idx}. {fm.name} ({fm.size_human}) -> {fm.path}")
        if res.matching_folders and not category and not extension:
            lines.append("Subfolders:")
            for idx, dm in enumerate(res.matching_folders[:10], 1):
                lines.append(f"  {idx}. [DIR] {dm.name} -> {dm.path}")

        return ToolResult(
            ok=True,
            summary="\n".join(lines),
            data={
                "folder": res.folder,
                "recursive": res.recursive,
                "category": cat_lbl,
                "total_count": res.total_count,
                "folder_count": res.folder_count,
                "by_extension": res.by_extension,
                "paths": listed_paths,
            },
            verification=f"Inspected {res.folder} ({mode_lbl}); verified {res.total_count} matching file(s).",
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
        target_dir = str(args.get("target_dir", "")).strip() or None
        if not target_dir and self.context and str(args.get("use_active_folder", "")).lower() in ("true", "1"):
            active_folder = self.context.get_active_folder()
            if active_folder:
                target_dir = active_folder.path
        res = self.coding_agent.create_and_run_project(
            project_name=str(args.get("project_name", "jarvis_app")),
            requirements=str(args.get("requirements", "")),
            language=str(args.get("language", "python")),
            progress_cb=progress_cb,
            target_dir=target_dir,
        )
        if res.ok and self.context:
            self.context.record_item(
                res.project_dir.name,
                "folder",
                str(res.project_dir),
                "opened",
                location_label=res.project_dir.parent.name,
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

    # ------------------------------------------------------------------ Deep Windows System Control & Admin
    def _tool_system_setting_get(self, args: dict[str, Any], _) -> ToolResult:
        res = self.win_api.get_setting(str(args.get("setting", "")))
        return ToolResult(
            ok=res.ok,
            summary=res.message,
            data={"setting": res.setting, "value": res.value, "method": res.method_used},
            verification=f"Verified via {res.method_used}." if res.verified else "Unverified.",
        )

    def _tool_system_setting_set(self, args: dict[str, Any], _) -> ToolResult:
        setting = str(args.get("setting", "")).strip()
        value = str(args.get("value", "")).strip()
        res = self.win_api.set_setting(setting, value)
        return ToolResult(
            ok=res.ok,
            summary=res.message,
            data={
                "setting": res.setting,
                "value": res.value,
                "previous": res.previous_value,
                "method": res.method_used,
            },
            verification=(f"Verified via {res.method_used}: {res.value}" if res.verified else f"Fallback/verification note: {res.method_used}"),
        )

    def _tool_diagnose_slow_pc(self, args: dict[str, Any], _) -> ToolResult:
        apply_clean = str(args.get("apply_safe_cleanup", "false")).lower() in ("true", "1", "yes") or bool(
            args.get("apply_safe_cleanup") is True
        )
        res = self.sys_admin.diagnose_slow_pc(apply_safe_cleanup=apply_clean)
        return ToolResult(ok=res.ok, summary=res.summary, data=res.data, verification=res.verification)

    def _tool_network_diagnostics(self, args: dict[str, Any], _) -> ToolResult:
        repair = bool(args.get("repair") is True or str(args.get("repair", "")).lower() == "true")
        host = str(args.get("target_host", "1.1.1.1"))
        res = self.sys_admin.troubleshoot_network(repair=repair, target_host=host)
        return ToolResult(ok=res.ok, summary=res.summary, data=res.data, verification=res.verification)

    def _tool_security_status(self, _, __) -> ToolResult:
        res = self.sys_admin.security_status()
        return ToolResult(ok=res.ok, summary=res.summary, data=res.data, verification=res.verification)

    def _tool_firewall_control(self, args: dict[str, Any], _) -> ToolResult:
        prof = str(args.get("profile", "Private"))
        en = bool(args.get("enabled") is True or str(args.get("enabled", "")).lower() in ("true", "on", "1"))
        res = self.sys_admin.firewall_control(profile=prof, enabled=en)
        return ToolResult(ok=res.ok, summary=res.summary, data=res.data, verification=res.verification)

    def _tool_service_manage(self, args: dict[str, Any], _) -> ToolResult:
        res = self.sys_admin.manage_service(
            action=str(args.get("action", "list")),
            service_name=str(args.get("service_name", "")),
            filter_text=str(args.get("filter", "")),
        )
        return ToolResult(ok=res.ok, summary=res.summary, data=res.data, verification=res.verification)

    def _tool_process_manage(self, args: dict[str, Any], _) -> ToolResult:
        res = self.sys_admin.manage_process(
            action=str(args.get("action", "list")),
            name_or_pid=str(args.get("name_or_pid", "")),
            sort_by=str(args.get("sort_by", "memory")),
        )
        return ToolResult(ok=res.ok, summary=res.summary, data=res.data, verification=res.verification)

    def _tool_startup_manage(self, args: dict[str, Any], _) -> ToolResult:
        act = str(args.get("action", "list")).lower()
        if act == "list":
            res = self.sys_admin.list_startup_apps()
        else:
            res = self.sys_admin.toggle_startup_app(name=str(args.get("name", "")), enable=(act == "enable"))
        return ToolResult(ok=res.ok, summary=res.summary, data=res.data, verification=res.verification)

    def _tool_software_manage(self, args: dict[str, Any], _) -> ToolResult:
        res = self.sys_admin.software_manage(
            action=str(args.get("action", "list_installed")),
            query=str(args.get("query", "")),
        )
        return ToolResult(ok=res.ok, summary=res.summary, data=res.data, verification=res.verification)

    def _tool_env_var_manage(self, args: dict[str, Any], _) -> ToolResult:
        res = self.sys_admin.env_var_manage(
            action=str(args.get("action", "list")),
            name=str(args.get("name", "")),
            value=str(args.get("value", "")),
            scope=str(args.get("scope", "User")),
        )
        return ToolResult(ok=res.ok, summary=res.summary, data=res.data, verification=res.verification)

    def _tool_registry_read(self, args: dict[str, Any], _) -> ToolResult:
        res = self.reg_manager.read_key(
            key_path=str(args.get("key_path", "")),
            value_name=str(args.get("value_name", "")),
        )
        return ToolResult(ok=res.ok, summary=res.summary, data=res.data, verification=res.verification)

    def _tool_registry_search(self, args: dict[str, Any], _) -> ToolResult:
        res = self.reg_manager.search_keys(
            key_path=str(args.get("key_path", "")),
            query=str(args.get("query", "")),
            max_results=int(args.get("max_results", 15)),
        )
        return ToolResult(ok=res.ok, summary=res.summary, data=res.data, verification=res.verification)

    def _tool_registry_modify(self, args: dict[str, Any], _) -> ToolResult:
        res = self.reg_manager.modify_value(
            key_path=str(args.get("key_path", "")),
            value_name=str(args.get("value_name", "")),
            value_data=str(args.get("value_data", "")),
            value_type=str(args.get("value_type", "REG_SZ")),
        )
        return ToolResult(ok=res.ok, summary=res.summary, data=res.data, verification=res.verification)

    def _tool_registry_rollback(self, args: dict[str, Any], _) -> ToolResult:
        res = self.reg_manager.rollback_backup(str(args.get("backup_path", "")))
        return ToolResult(ok=res.ok, summary=res.summary, verification=res.verification)

    def _tool_uia_inspect(self, args: dict[str, Any], _) -> ToolResult:
        res = self.uia.inspect_controls(
            window_hint=str(args.get("window_title", "")),
            max_elements=int(args.get("max_elements", 40)),
        )
        lines = "\n".join(f"- {c['name']} ({c['automation_id'] or 'type=' + str(c['control_type'])})" for c in res.get("controls", [])[:25])
        return ToolResult(ok=res["ok"], summary=f"{res['message']}\n{lines}".strip(), data=res.get("controls"))

    def _tool_uia_click(self, args: dict[str, Any], _) -> ToolResult:
        res = self.uia.click_control(
            window_hint=str(args.get("window_title", "")),
            control_name=str(args.get("control_name", "")),
        )
        return ToolResult(ok=res["ok"], summary=res["message"], verification=res.get("method", "UIA Click"))

    def _tool_uia_set_text(self, args: dict[str, Any], _) -> ToolResult:
        res = self.uia.set_text(
            window_hint=str(args.get("window_title", "")),
            control_name=str(args.get("control_name", "")),
            text=str(args.get("text", "")),
        )
        return ToolResult(ok=res["ok"], summary=res["message"], verification=res.get("method", "UIA Text"))

    def _tool_window_manage(self, args: dict[str, Any], _) -> ToolResult:
        act = str(args.get("action", "focus")).lower()
        title = str(args.get("title", ""))
        if act == "close":
            decision = self.permissions.check_and_confirm(
                "app_close",
                f"Close window '{title or 'active window'}'",
                details={"action": act, "title": title},
            )
            if not decision.approved:
                return ToolResult(ok=False, summary=decision.reason)
        ok, msg = manage_window(
            action=act,
            title_query=title,
        )
        return ToolResult(ok=ok, summary=msg, verification=msg)

    def _tool_keyboard_mouse(self, args: dict[str, Any], _) -> ToolResult:
        act = str(args.get("action", "")).lower()
        if act == "type":
            txt = str(args.get("text", ""))
            type_text(txt)
            return ToolResult(ok=True, summary=f"Typed {len(txt)} character(s).", verification="Sent Unicode keystrokes via SendInput.")
        if act == "hotkey":
            keys = str(args.get("keys", ""))
            low_keys = keys.lower().replace(" ", "")
            if low_keys in ("win+r", "alt+f4"):
                perm_action = "shell_command" if low_keys == "win+r" else "app_close"
                dec = self.permissions.check_and_confirm(perm_action, f"Send system hotkey '{keys}'", details={"keys": keys})
                if not dec.approved:
                    return ToolResult(ok=False, summary=dec.reason)
            send_hotkey_str(keys)
            return ToolResult(ok=True, summary=f"Pressed hotkey '{keys}'.", verification="Executed Win32 keybd_event.")
        if act == "click":
            x = args.get("x")
            y = args.get("y")
            try:
                px = int(x) if x is not None and str(x).strip() != "" else None
                py = int(y) if y is not None and str(y).strip() != "" else None
            except (TypeError, ValueError):
                return ToolResult(ok=False, summary="Invalid click coordinates (x/y must be integers).")
            btn = str(args.get("button", "left")).lower()
            dbl = bool(args.get("double") is True or str(args.get("double", "")).lower() == "true")
            click_mouse(px, py, button=btn, double=dbl)
            return ToolResult(
                ok=True,
                summary=f"Clicked {btn} mouse button{' (double)' if dbl else ''} at ({px}, {py}).",
                verification="Sent Win32 mouse event.",
            )
        if act == "scroll":
            try:
                clicks = int(args.get("clicks", -3))
            except (TypeError, ValueError):
                return ToolResult(ok=False, summary="Invalid scroll amount (clicks must be an integer).")
            scroll_mouse(clicks)
            return ToolResult(ok=True, summary="Scrolled mouse wheel.", verification="Sent Win32 wheel event.")
        return ToolResult(ok=False, summary=f"Unsupported keyboard_mouse action '{act}'.")
