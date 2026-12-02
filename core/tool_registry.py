"""Unified Tool Registry with metadata, schemas, risk classification, validation, and rollback hints."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from core.permissions import RiskLevel


@dataclass
class ToolDefinition:
    name: str
    description: str
    category: str
    parameters: dict[str, str] = field(default_factory=dict)
    required_params: list[str] = field(default_factory=list)
    risk_level: RiskLevel = RiskLevel.LOW
    requires_confirmation: bool = False
    validation_method: str = ""
    supports_rollback: bool = False
    rollback_note: str = ""
    fallback_tool: str = ""


class ToolRegistry:
    """Central catalog of all JARVIS capabilities, schemas, risk metadata, and verification specs."""

    def __init__(self) -> None:
        self._tools: dict[str, ToolDefinition] = {}
        self._register_builtin_catalog()

    def register(self, tool: ToolDefinition) -> None:
        self._tools[tool.name] = tool

    def get(self, name: str) -> ToolDefinition | None:
        return self._tools.get(name)

    def list_all(self) -> list[ToolDefinition]:
        return list(self._tools.values())

    def validate_args(self, name: str, args: dict[str, Any]) -> tuple[bool, str]:
        tool = self._tools.get(name)
        if tool is None:
            return False, f"Unknown tool '{name}'."
        if not isinstance(args, dict):
            return False, f"Tool '{name}' arguments must be a dictionary."
        for req in tool.required_params:
            val = args.get(req)
            if val is None or (isinstance(val, str) and not val.strip()):
                return False, f"Tool '{name}' missing required parameter '{req}'."
        for pname, pspec in tool.parameters.items():
            if pname in args and args[pname] is not None and str(args[pname]).strip() != "" and pspec.startswith("int"):
                try:
                    int(args[pname])
                except (TypeError, ValueError):
                    return False, f"Tool '{name}' parameter '{pname}' must be an integer."
        return True, ""

    def format_for_planner(self) -> str:
        """Render compact structured tool list grouped by category for the local LLM planner."""
        by_cat: dict[str, list[ToolDefinition]] = {}
        for t in self._tools.values():
            by_cat.setdefault(t.category, []).append(t)

        lines: list[str] = []
        for cat, items in by_cat.items():
            lines.append(f"[{cat}]")
            for t in items:
                params = ", ".join(f"{k}: {v}" for k, v in t.parameters.items())
                risk_tag = f" [RISK:{t.risk_level.value}]" if t.risk_level != RiskLevel.LOW else ""
                lines.append(f"- {t.name}({params}){risk_tag} -> {t.description}")
        return "\n".join(lines)

    def list_categories(self) -> list[str]:
        cats: list[str] = []
        for t in self._tools.values():
            if t.category not in cats:
                cats.append(t.category)
        return cats

    def select_relevant_tools(
        self,
        goal_text: str,
        active_app: str = "",
        active_site: str = "",
        active_folder: str = "",
        extra_categories: set[str] | None = None,
        used_tools: list[str] | None = None,
    ) -> list[ToolDefinition]:
        """Select a focused, dynamically budgeted subset of tools relevant to the active task & OS state."""
        low = f"{goal_text} {active_app} {active_site}".lower()
        chosen_cats: set[str] = {"UI & Desktop Interaction", "Applications"}
        if extra_categories:
            chosen_cats.update(extra_categories)

        # Always keep Browser & Web if browser/site is active or web terms appear
        if active_app in ("brave", "edge", "chrome") or active_site or any(
            k in low for k in (
                "browser", "brave", "edge", "youtube", "google", "github", "wikipedia",
                "search", "web", "url", "http", "tab", "video", "trailer", "news",
                "article", "page", "site", "pause", "play", "watch", "back",
            )
        ):
            chosen_cats.add("Browser & Web")

        # Files & Storage
        if active_folder or active_app == "explorer" or any(
            k in low for k in (
                "file", "folder", "dir", "desktop", "documents", "downloads", "pictures",
                "image", "photo", "picture", "video", "count", "how many", "list", "inspect",
                "check", "move", "copy", "rename", "delete", "trash", "clean", "organize",
                "search", "open", "create", "back", "explorer", "it", "that", "there",
            )
        ):
            chosen_cats.add("Files & Storage")

        # Windows Settings / Diagnostics / Admin / Registry
        if active_app in ("windows_settings", "powershell", "terminal") or any(
            k in low for k in (
                "setting", "volume", "mute", "brightness", "dark", "light", "night",
                "bluetooth", "wifi", "wi-fi", "power", "battery", "wallpaper", "dnd",
                "slow", "speed", "cpu", "ram", "disk", "memory", "network", "dns",
                "internet", "firewall", "defender", "service", "process", "kill",
                "startup", "install", "software", "winget", "driver", "event", "env",
                "registry", "regedit", "hklm", "hkcu", "display", "resolution", "system",
            )
        ):
            chosen_cats.update({"Windows Settings", "Diagnostics & Admin"})
            if any(k in low for k in ("registry", "regedit", "hklm", "hkcu", "key")):
                chosen_cats.add("Windows Registry")

        # Coding
        if active_app == "vscode" or any(
            k in low for k in ("code", "python", "script", "project", "program", "bug", "test", "app", "build", "fix", "repo")
        ):
            chosen_cats.update({"Coding", "Files & Storage"})

        # Reminders & Memory
        if any(k in low for k in ("remind", "reminder", "memory", "remember", "preference", "todo", "task")):
            chosen_cats.add("Reminders & Memory")

        # Include categories of any tools already executed in this workflow so follow-ups stay coherent
        for ut in (used_tools or []):
            tdef = self.get(ut)
            if tdef is not None:
                chosen_cats.add(tdef.category)

        # If nothing domain-specific triggered (very vague or general request), keep common core categories
        if len(chosen_cats) <= 2:
            chosen_cats.update({"Files & Storage", "Browser & Web", "Windows Settings"})

        return [t for t in self._tools.values() if t.category in chosen_cats]

    def format_compact_for_agent(self, tools: list[ToolDefinition]) -> str:
        """Render ultra-compact schema for selected tools + omitted category list for on-demand expansion."""
        selected_names = {t.name for t in tools}
        by_cat: dict[str, list[ToolDefinition]] = {}
        for t in tools:
            by_cat.setdefault(t.category, []).append(t)

        lines: list[str] = []
        for cat, items in by_cat.items():
            lines.append(f"[{cat}]")
            for t in items:
                params = ", ".join(
                    f"{k}*" if k in t.required_params else k for k in t.parameters
                )
                risk = f"[{t.risk_level.value}] " if t.risk_level != RiskLevel.LOW else ""
                desc = t.description.split(".", 1)[0][:220]
                lines.append(f"- {t.name}({params}): {risk}{desc}")

        omitted = [c for c in self.list_categories() if all(t.name not in selected_names for t in self._tools.values() if t.category == c)]
        if omitted:
            lines.append(f"[Omitted categories — request expand_tools if needed: {', '.join(omitted)}]")
        return "\n".join(lines)

    def _register_builtin_catalog(self) -> None:
        catalog = [
            # --- Windows Settings & Direct Control ---
            ToolDefinition(
                name="system_setting_get",
                description="Read live state of a Windows setting (volume, mute, brightness, night_light, dark_mode, wifi, bluetooth, power_plan, battery, display, timezone, notifications, dnd, printers, storage).",
                category="Windows Settings",
                parameters={"setting": "str"},
                required_params=["setting"],
                risk_level=RiskLevel.LOW,
                validation_method="Reads actual OS state via CoreAudio/WMI/WinRT/Registry.",
            ),
            ToolDefinition(
                name="system_setting_set",
                description="Directly change a Windows setting and verify resulting state: volume (0-100), mute (on/off), brightness (0-100), dark_mode (on/off), night_light (on/off), bluetooth (on/off), wifi (on/off), power_plan (balanced/high_performance/power_saver), wallpaper (image path), dnd (on/off).",
                category="Windows Settings",
                parameters={"setting": "str", "value": "str"},
                required_params=["setting", "value"],
                risk_level=RiskLevel.LOW,
                validation_method="Re-queries OS setting after change and confirms expected value.",
                supports_rollback=True,
                rollback_note="Previous value captured prior to update.",
                fallback_tool="system_app_open",
            ),
            # --- System Administration & Diagnostics ---
            ToolDefinition(
                name="diagnose_slow_pc",
                description="Autonomously inspect CPU, RAM, disk space, top resource-heavy processes, startup programs, and temp bloat, then return verified causes and safe cleanup stats.",
                category="Diagnostics & Admin",
                parameters={"apply_safe_cleanup": "bool = false"},
                risk_level=RiskLevel.LOW,
                validation_method="Live psutil + startup + temp folder scan with measurable stats.",
            ),
            ToolDefinition(
                name="network_diagnostics",
                description="Inspect Wi-Fi/Ethernet adapters, IP/gateway, DNS resolution, internet reachability, or flush DNS cache when repair=true.",
                category="Diagnostics & Admin",
                parameters={"repair": "bool = false", "target_host": "str = '1.1.1.1'"},
                risk_level=RiskLevel.LOW,
                validation_method="Live adapter state + DNS & TCP connectivity verification.",
            ),
            ToolDefinition(
                name="security_status",
                description="Inspect Windows Defender antivirus, real-time protection, and Windows Firewall profile states.",
                category="Diagnostics & Admin",
                parameters={},
                risk_level=RiskLevel.LOW,
                validation_method="Get-MpComputerStatus and Get-NetFirewallProfile verification.",
            ),
            ToolDefinition(
                name="firewall_control",
                description="Enable or disable a Windows Firewall profile (Domain/Private/Public) when explicitly authorized.",
                category="Diagnostics & Admin",
                parameters={"profile": "str = 'Private'", "enabled": "bool = true"},
                required_params=["enabled"],
                risk_level=RiskLevel.HIGH,
                requires_confirmation=True,
                supports_rollback=True,
            ),
            ToolDefinition(
                name="service_manage",
                description="List Windows services or start/stop/restart a specific service safely.",
                category="Diagnostics & Admin",
                parameters={"action": "'list'|'status'|'start'|'stop'|'restart'", "service_name": "str = ''", "filter": "str = ''"},
                required_params=["action"],
                risk_level=RiskLevel.MEDIUM,
                validation_method="Checks service Status via Get-Service after action.",
            ),
            ToolDefinition(
                name="process_manage",
                description="List top CPU/RAM processes or terminate a non-protected user process safely.",
                category="Diagnostics & Admin",
                parameters={"action": "'list'|'kill'", "name_or_pid": "str = ''", "sort_by": "'cpu'|'memory'"},
                required_params=["action"],
                risk_level=RiskLevel.LOW,
                validation_method="Verifies process list or process exit via psutil.",
            ),
            ToolDefinition(
                name="startup_manage",
                description="Inspect Windows startup programs or enable/disable an HKCU startup entry safely.",
                category="Diagnostics & Admin",
                parameters={"action": "'list'|'enable'|'disable'", "name": "str = ''"},
                required_params=["action"],
                risk_level=RiskLevel.LOW,
                supports_rollback=True,
            ),
            ToolDefinition(
                name="software_manage",
                description="Search installed applications, inspect scheduled tasks/drivers/event logs, or install free software via official winget (e.g., VS Code, Git, VLC).",
                category="Diagnostics & Admin",
                parameters={"action": "'list_installed'|'install'|'drivers'|'event_logs'|'scheduled_tasks'", "query": "str = ''"},
                required_params=["action"],
                risk_level=RiskLevel.LOW,
                validation_method="Verifies installed state via winget/registry/WMI.",
            ),
            ToolDefinition(
                name="env_var_manage",
                description="Read or safely set User environment variables (system scope requires authorization).",
                category="Diagnostics & Admin",
                parameters={"action": "'get'|'list'|'set'", "name": "str = ''", "value": "str = ''", "scope": "'User'|'Machine'"},
                required_params=["action"],
                risk_level=RiskLevel.LOW,
            ),
            # --- Registry Control ---
            ToolDefinition(
                name="registry_read",
                description="Read a Windows Registry key or value and explain what it controls.",
                category="Windows Registry",
                parameters={"key_path": "str", "value_name": "str = ''"},
                required_params=["key_path"],
                risk_level=RiskLevel.LOW,
            ),
            ToolDefinition(
                name="registry_search",
                description="Search Windows Registry values/subkeys safely under a root path.",
                category="Windows Registry",
                parameters={"key_path": "str", "query": "str", "max_results": "int = 15"},
                required_params=["key_path", "query"],
                risk_level=RiskLevel.LOW,
            ),
            ToolDefinition(
                name="registry_modify",
                description="Modify a Registry value with automatic .reg backup, verification, and rollback support (requires explicit authorization).",
                category="Windows Registry",
                parameters={"key_path": "str", "value_name": "str", "value_data": "str", "value_type": "'REG_SZ'|'REG_DWORD'"},
                required_params=["key_path", "value_name", "value_data"],
                risk_level=RiskLevel.HIGH,
                requires_confirmation=True,
                supports_rollback=True,
                rollback_note="Automatic .reg backup exported to data/reg_backups before modification.",
            ),
            ToolDefinition(
                name="registry_rollback",
                description="Restore a previous .reg Registry backup after explicit confirmation.",
                category="Windows Registry",
                parameters={"backup_path": "str"},
                required_params=["backup_path"],
                risk_level=RiskLevel.HIGH,
                requires_confirmation=True,
            ),
            # --- Real Desktop, UI Automation & Input Control ---
            ToolDefinition(
                name="uia_inspect",
                description="Inspect visible UI controls (buttons, toggles, inputs) inside a window using Windows UI Automation.",
                category="UI & Desktop Interaction",
                parameters={"window_title": "str = ''", "max_elements": "int = 40"},
                risk_level=RiskLevel.LOW,
            ),
            ToolDefinition(
                name="uia_click",
                description="Find and invoke/toggle a UI control by name inside a window via Windows UI Automation.",
                category="UI & Desktop Interaction",
                parameters={"window_title": "str", "control_name": "str"},
                required_params=["control_name"],
                risk_level=RiskLevel.LOW,
            ),
            ToolDefinition(
                name="uia_set_text",
                description="Find an input field via UI Automation and enter text.",
                category="UI & Desktop Interaction",
                parameters={"window_title": "str", "control_name": "str", "text": "str"},
                required_params=["control_name", "text"],
                risk_level=RiskLevel.LOW,
            ),
            ToolDefinition(
                name="window_manage",
                description="Focus, minimize, maximize, restore, close, or snap a visible window left/right.",
                category="UI & Desktop Interaction",
                parameters={"action": "'focus'|'minimize'|'maximize'|'restore'|'close'|'snap_left'|'snap_right'|'list'", "title": "str = ''"},
                required_params=["action"],
                risk_level=RiskLevel.LOW,
            ),
            ToolDefinition(
                name="keyboard_mouse",
                description="Type text, press hotkeys (e.g. 'ctrl+c', 'alt+tab', 'win+d'), click coordinates, or scroll safely.",
                category="UI & Desktop Interaction",
                parameters={"action": "'type'|'hotkey'|'click'|'scroll'", "text": "str = ''", "keys": "str = ''", "x": "int = 0", "y": "int = 0"},
                required_params=["action"],
                risk_level=RiskLevel.LOW,
            ),
            # --- Applications & System Tools ---
            ToolDefinition(
                name="system_app_open",
                description="Open a Windows system utility or Settings page (File Explorer, Settings, Control Panel, Task Manager, Device Manager, Regedit, Terminal, Services, etc.).",
                category="Applications",
                parameters={"app_name": "str", "canonical_id": "str = ''"},
                required_params=["app_name"],
                risk_level=RiskLevel.LOW,
            ),
            ToolDefinition(
                name="app_open",
                description="Launch any installed Windows desktop application by name.",
                category="Applications",
                parameters={"app_name": "str"},
                required_params=["app_name"],
                risk_level=RiskLevel.LOW,
            ),
            ToolDefinition(
                name="app_close",
                description="Safely close a running user application (protected Windows system processes are blocked).",
                category="Applications",
                parameters={"app_name": "str"},
                required_params=["app_name"],
                risk_level=RiskLevel.MEDIUM,
                requires_confirmation=True,
            ),
            ToolDefinition(
                name="window_focus",
                description="Focus a visible window matching title.",
                category="UI & Desktop Interaction",
                parameters={"title": "str"},
                required_params=["title"],
                risk_level=RiskLevel.LOW,
            ),
            ToolDefinition(
                name="window_list",
                description="List currently visible window titles.",
                category="UI & Desktop Interaction",
                parameters={},
                risk_level=RiskLevel.LOW,
            ),
            # --- Files, Folders & Search ---
            ToolDefinition(
                name="folder_open",
                description="Open a folder in File Explorer, reusing the active Explorer window unless new_window=true.",
                category="Files & Storage",
                parameters={"path": "str", "new_window": "bool = false"},
                required_params=["path"],
                risk_level=RiskLevel.LOW,
            ),
            ToolDefinition(
                name="explorer_back",
                description="Navigate backward to the previous folder inside the active File Explorer window.",
                category="Files & Storage",
                parameters={},
                risk_level=RiskLevel.LOW,
            ),
            ToolDefinition(
                name="folder_create",
                description="Create a folder at a location ('desktop', 'documents', 'downloads', 'projects', 'current', or path).",
                category="Files & Storage",
                parameters={"name": "str", "location": "str = ''"},
                required_params=["name"],
                risk_level=RiskLevel.LOW,
            ),
            ToolDefinition(
                name="file_open",
                description="Open a file with its default Windows application.",
                category="Files & Storage",
                parameters={"path": "str"},
                required_params=["path"],
                risk_level=RiskLevel.LOW,
            ),
            ToolDefinition(
                name="file_create",
                description="Create a new file (missing extension defaults to .txt).",
                category="Files & Storage",
                parameters={"name": "str", "location": "str = ''", "content": "str = ''"},
                required_params=["name"],
                risk_level=RiskLevel.LOW,
            ),
            ToolDefinition(
                name="open_item",
                description="Resolve context reference ('it', 'that', recent name) or search and open file/folder/app.",
                category="Files & Storage",
                parameters={"target": "str", "kind": "'auto'|'file'|'folder'"},
                required_params=["target"],
                risk_level=RiskLevel.LOW,
            ),
            ToolDefinition(
                name="delete_item",
                description="Move a file/folder or context target to the Recycle Bin after explicit approval.",
                category="Files & Storage",
                parameters={"target": "str", "kind": "'auto'|'file'|'folder'"},
                required_params=["target"],
                risk_level=RiskLevel.HIGH,
                requires_confirmation=True,
            ),
            ToolDefinition(
                name="rename_item",
                description="Rename a file or folder.",
                category="Files & Storage",
                parameters={"target": "str", "new_name": "str"},
                required_params=["target", "new_name"],
                risk_level=RiskLevel.MEDIUM,
                requires_confirmation=True,
            ),
            ToolDefinition(
                name="move_item",
                description="Move a file or folder to a destination.",
                category="Files & Storage",
                parameters={"target": "str", "destination": "str"},
                required_params=["target", "destination"],
                risk_level=RiskLevel.MEDIUM,
                requires_confirmation=True,
            ),
            ToolDefinition(
                name="copy_item",
                description="Copy a file or folder to a destination.",
                category="Files & Storage",
                parameters={"target": "str", "destination": "str"},
                required_params=["target", "destination"],
                risk_level=RiskLevel.LOW,
            ),
            ToolDefinition(
                name="file_search",
                description="Search permitted folders (Desktop, Documents, Downloads, Pictures, projects) for matching files.",
                category="Files & Storage",
                parameters={"query": "str", "folder": "str = ''", "extension": "str = ''", "category": "str = ''", "recursive": "bool = true"},
                required_params=["query"],
                risk_level=RiskLevel.LOW,
            ),
            ToolDefinition(
                name="folder_inspect",
                description="List and accurately count files/subfolders or file types (e.g., images, photos, videos, documents) in a directory recursively or non-recursively.",
                category="Files & Storage",
                parameters={"folder": "str = ''", "category": "str = ''", "extension": "str = ''", "query": "str = ''", "recursive": "bool = true"},
                risk_level=RiskLevel.LOW,
                validation_method="Direct pathlib directory traversal returning verified total count and paths.",
            ),
            ToolDefinition(
                name="file_analyze_cleanup",
                description="Scan folder read-only for temp, duplicate, or large cleanup candidates.",
                category="Files & Storage",
                parameters={"folder": "str = 'downloads'"},
                risk_level=RiskLevel.LOW,
            ),
            ToolDefinition(
                name="file_delete_candidates",
                description="Move approved cleanup file paths to Recycle Bin.",
                category="Files & Storage",
                parameters={"paths": "list[str]"},
                required_params=["paths"],
                risk_level=RiskLevel.HIGH,
                requires_confirmation=True,
            ),
            ToolDefinition(
                name="file_organize",
                description="Organize files in a folder by file type.",
                category="Files & Storage",
                parameters={"folder": "str", "by": "str = 'type'"},
                required_params=["folder"],
                risk_level=RiskLevel.MEDIUM,
                requires_confirmation=True,
            ),
            # --- Browser, Web, Coding, Telemetry, Reminders & Memory ---
            ToolDefinition(
                name="browser_open",
                description="Activate existing Brave/Edge window (or open it) and navigate active tab to URL unless new_tab/new_window=true.",
                category="Browser & Web",
                parameters={"browser": "'brave'|'edge'", "url": "str = ''", "new_tab": "bool = false", "new_window": "bool = false"},
                risk_level=RiskLevel.LOW,
            ),
            ToolDefinition(
                name="browser_search",
                description="Search inside the active website (e.g. YouTube, GitHub) or web in the active Brave/Edge tab.",
                category="Browser & Web",
                parameters={"query": "str", "browser": "'brave'|'edge'", "site_hint": "str = ''", "new_tab": "bool = false"},
                required_params=["query"],
                risk_level=RiskLevel.LOW,
            ),
            ToolDefinition(
                name="browser_select_result",
                description="Open the Nth search result (1-based index) from the current search inside the active browser tab.",
                category="Browser & Web",
                parameters={"index": "int", "browser": "str = ''", "new_tab": "bool = false"},
                required_params=["index"],
                risk_level=RiskLevel.LOW,
            ),
            ToolDefinition(
                name="browser_back",
                description="Navigate back in the active browser tab history.",
                category="Browser & Web",
                parameters={"browser": "str = ''"},
                risk_level=RiskLevel.LOW,
            ),
            ToolDefinition(
                name="media_control",
                description="Play, pause, or toggle media in the currently active browser/media window.",
                category="Browser & Web",
                parameters={"action": "'play'|'pause'|'toggle'", "browser": "str = ''"},
                risk_level=RiskLevel.LOW,
            ),
            ToolDefinition(
                name="browser_read",
                description="Open a URL in Brave/Edge and extract readable page text.",
                category="Browser & Web",
                parameters={"url": "str", "browser": "'brave'|'edge'"},
                required_params=["url"],
                risk_level=RiskLevel.LOW,
            ),
            ToolDefinition(
                name="summarize_last_search",
                description="Summarize the most recent verified web search results or page read in session context.",
                category="Browser & Web",
                parameters={},
                risk_level=RiskLevel.LOW,
            ),
            ToolDefinition(
                name="coding_create_and_run",
                description="Generate, test, execute, and debug a Python/coding project inside JARVIS workspace or active target folder.",
                category="Coding",
                parameters={"project_name": "str", "requirements": "str", "language": "str = 'python'", "target_dir": "str = ''"},
                required_params=["project_name", "requirements"],
                risk_level=RiskLevel.LOW,
            ),
            ToolDefinition(
                name="system_info",
                description="Get live CPU, RAM, GPU, VRAM, disk, and OS hardware telemetry.",
                category="Diagnostics & Admin",
                parameters={"detail": "str = 'summary'"},
                risk_level=RiskLevel.LOW,
            ),
            ToolDefinition(
                name="screenshot",
                description="Capture a PNG screenshot of the desktop.",
                category="UI & Desktop Interaction",
                parameters={"name": "str = 'capture'"},
                risk_level=RiskLevel.LOW,
            ),
            ToolDefinition(
                name="reminder_add",
                description="Save a local SQLite reminder.",
                category="Reminders & Memory",
                parameters={"title": "str", "due_text": "str", "recurrence": "str = 'none'"},
                required_params=["title"],
                risk_level=RiskLevel.LOW,
            ),
            ToolDefinition(
                name="reminder_list",
                description="List pending or all saved reminders.",
                category="Reminders & Memory",
                parameters={"filter": "'pending'|'completed'|'all'"},
                risk_level=RiskLevel.LOW,
            ),
            ToolDefinition(
                name="reminder_complete",
                description="Mark a reminder completed by ID.",
                category="Reminders & Memory",
                parameters={"reminder_id": "int"},
                required_params=["reminder_id"],
                risk_level=RiskLevel.LOW,
            ),
            ToolDefinition(
                name="reminder_delete",
                description="Delete a saved reminder by ID.",
                category="Reminders & Memory",
                parameters={"reminder_id": "int"},
                required_params=["reminder_id"],
                risk_level=RiskLevel.MEDIUM,
                requires_confirmation=True,
            ),
            ToolDefinition(
                name="memory_save",
                description="Store an approved user preference or fact locally.",
                category="Reminders & Memory",
                parameters={"content": "str", "category": "str = 'general'"},
                required_params=["content"],
                risk_level=RiskLevel.LOW,
            ),
            ToolDefinition(
                name="memory_search",
                description="Search saved local memories.",
                category="Reminders & Memory",
                parameters={"query": "str = ''"},
                risk_level=RiskLevel.LOW,
            ),
        ]
        for item in catalog:
            self.register(item)
