"""Unified Tool Registry with metadata, schemas, risk classification, validation, and rollback hints."""

from __future__ import annotations

import re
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
    # Phase 3 semantic capability metadata (extensible for future capabilities)
    purpose: str = ""
    capability_domain: str = ""
    produces: list[str] = field(default_factory=list)
    alternatives: list[str] = field(default_factory=list)
    examples: list[str] = field(default_factory=list)


_CAPABILITY_ENRICHMENTS: dict[str, dict[str, Any]] = {
    "system_setting_get": {
        "purpose": "Inspect live Windows hardware or OS configuration state before acting or answering questions about audio, display, power, network radios, or storage.",
        "produces": ["setting_value"],
        "alternatives": ["system_info", "registry_read", "uia_inspect"],
        "examples": ["check current speaker level", "why is screen dim", "is bluetooth currently on"],
    },
    "system_setting_set": {
        "purpose": "Adjust Windows settings directly (audio level/mute, screen brightness, dark/light theme, night light, Wi-Fi, Bluetooth, power plan, DND, wallpaper).",
        "produces": ["updated_os_setting"],
        "alternatives": ["system_app_open", "uia_click", "registry_modify"],
        "examples": ["dim the display", "turn speakers down", "reduce eye strain at night", "make it dark mode"],
    },
    "diagnose_slow_pc": {
        "purpose": "Investigate sluggish performance, high resource consumption, heavy background processes, startup clutter, or temporary storage bloat.",
        "produces": ["diagnostic_report"],
        "alternatives": ["process_manage", "startup_manage", "system_info", "folder_inspect"],
        "examples": ["why is my laptop sluggish", "something is slowing down the computer"],
    },
    "network_diagnostics": {
        "purpose": "Check internet connectivity, network interfaces, DNS resolution, or repair network/DNS cache issues.",
        "produces": ["network_report"],
        "alternatives": ["system_setting_get", "service_manage", "system_app_open"],
        "examples": ["pages are not loading", "troubleshoot internet connection"],
    },
    "security_status": {
        "purpose": "Inspect Windows Defender antivirus protection and firewall profile status.",
        "produces": ["security_report"],
        "alternatives": ["service_manage", "system_app_open"],
        "examples": ["is antivirus active", "check PC protection"],
    },
    "firewall_control": {
        "purpose": "Turn a Windows Firewall profile on or off with explicit confirmation.",
        "produces": ["firewall_state"],
        "alternatives": ["security_status", "system_app_open"],
    },
    "service_manage": {
        "purpose": "Inspect or control Windows background services safely.",
        "produces": ["service_state"],
        "alternatives": ["process_manage", "system_app_open"],
    },
    "process_manage": {
        "purpose": "Inspect running applications/processes by CPU or memory usage, or safely terminate a hung/noisy user process.",
        "produces": ["process_list"],
        "alternatives": ["diagnose_slow_pc", "window_manage", "app_close"],
        "examples": ["what is eating my RAM", "stop the frozen program"],
    },
    "startup_manage": {
        "purpose": "Inspect or change applications configured to launch on Windows sign-in.",
        "produces": ["startup_list"],
        "alternatives": ["diagnose_slow_pc", "registry_read"],
    },
    "software_manage": {
        "purpose": "Query installed software, drivers, event logs, scheduled tasks, or install applications via winget.",
        "produces": ["software_list"],
        "alternatives": ["file_search", "system_app_open"],
    },
    "env_var_manage": {
        "purpose": "Inspect or update Windows environment variables.",
        "produces": ["env_var_state"],
        "alternatives": ["system_app_open"],
    },
    "registry_read": {
        "purpose": "Read and explain a Windows Registry configuration value.",
        "produces": ["registry_value"],
        "alternatives": ["registry_search", "system_setting_get"],
    },
    "registry_search": {
        "purpose": "Discover registry keys or values matching a topic.",
        "produces": ["registry_matches"],
        "alternatives": ["registry_read"],
    },
    "registry_modify": {
        "purpose": "Update a Windows Registry setting safely with automatic backup and verification.",
        "produces": ["registry_value"],
        "alternatives": ["system_setting_set", "system_app_open"],
    },
    "registry_rollback": {
        "purpose": "Restore a saved registry backup.",
        "produces": ["registry_value"],
        "alternatives": ["registry_read"],
    },
    "uia_inspect": {
        "purpose": "Inspect interactive buttons, fields, tabs, and visible controls inside an open desktop or browser window.",
        "produces": ["ui_tree"],
        "alternatives": ["window_manage", "screenshot"],
        "examples": ["see what buttons are on screen", "inspect the active window UI"],
    },
    "uia_click": {
        "purpose": "Click or toggle a named control inside a visible application window.",
        "produces": ["ui_action"],
        "alternatives": ["uia_inspect", "keyboard_mouse", "window_manage"],
    },
    "uia_set_text": {
        "purpose": "Type text into a named field inside a visible application window.",
        "produces": ["ui_action"],
        "alternatives": ["uia_inspect", "keyboard_mouse"],
    },
    "window_manage": {
        "purpose": "Focus, minimize, maximize, restore, snap side-by-side, close, or list open desktop windows.",
        "produces": ["window_state"],
        "alternatives": ["window_list", "window_focus", "uia_inspect", "app_close"],
        "examples": ["arrange two windows side by side", "bring VS Code to front", "list open windows"],
    },
    "keyboard_mouse": {
        "purpose": "Send keyboard typing, hotkeys, mouse clicks, or scroll input to the active window when direct APIs are unavailable.",
        "produces": ["input_event"],
        "alternatives": ["uia_click", "uia_set_text", "window_manage"],
    },
    "system_app_open": {
        "purpose": "Launch built-in Windows OS tools and Settings pages ONLY (File Explorer, Settings, Task Manager, Terminal, Device Manager, Control Panel, Calculator, Notepad — use browser_open for Edge/Brave).",
        "produces": ["window_state"],
        "alternatives": ["app_open", "browser_open", "system_setting_set"],
    },
    "app_open": {
        "purpose": "Launch installed user applications by name.",
        "produces": ["window_state"],
        "alternatives": ["system_app_open", "file_search", "browser_open"],
    },
    "app_close": {
        "purpose": "Close a running user application safely.",
        "produces": ["process_closed"],
        "alternatives": ["window_manage", "process_manage"],
    },
    "window_focus": {
        "purpose": "Bring a specific visible window into foreground focus.",
        "produces": ["window_state"],
        "alternatives": ["window_manage", "window_list"],
    },
    "window_list": {
        "purpose": "Observe all currently visible windows on the desktop.",
        "produces": ["window_list"],
        "alternatives": ["window_manage", "process_manage"],
    },
    "folder_open": {
        "purpose": "Open a folder in File Explorer (reusing active Explorer session unless a new window is requested).",
        "produces": ["folder_path", "explorer_window"],
        "alternatives": ["folder_inspect", "open_item", "file_search"],
    },
    "explorer_back": {
        "purpose": "Navigate backward in the active File Explorer window.",
        "produces": ["folder_path"],
        "alternatives": ["folder_open"],
    },
    "folder_create": {
        "purpose": "Create a new directory at a requested or contextual location.",
        "produces": ["folder_path"],
        "alternatives": ["folder_inspect", "folder_open"],
    },
    "file_open": {
        "purpose": "Open a file with its associated desktop program.",
        "produces": ["file_path"],
        "alternatives": ["file_search", "folder_inspect", "open_item"],
    },
    "file_create": {
        "purpose": "Create a file with optional initial content inside a target folder.",
        "produces": ["file_path"],
        "alternatives": ["folder_inspect", "coding_create_and_run"],
    },
    "open_item": {
        "purpose": "Resolve an artifact reference or partial name against working memory and filesystem to open the file, folder, or app.",
        "produces": ["opened_artifact"],
        "alternatives": ["file_search", "folder_open", "file_open", "app_open"],
    },
    "delete_item": {
        "purpose": "Safely move a specific file/folder or verified contextual artifact to the Recycle Bin (requires confirmation).",
        "produces": ["deleted_path"],
        "alternatives": ["file_search", "folder_inspect"],
    },
    "rename_item": {
        "purpose": "Rename an existing file or folder.",
        "produces": ["file_path", "folder_path"],
        "alternatives": ["file_search", "folder_inspect"],
    },
    "move_item": {
        "purpose": "Relocate a file, folder, or matched items from one directory to another (requires confirmation).",
        "produces": ["moved_paths"],
        "alternatives": ["copy_item", "file_search", "folder_inspect"],
    },
    "copy_item": {
        "purpose": "Duplicate a file or folder into another directory.",
        "produces": ["copied_path"],
        "alternatives": ["move_item", "file_search"],
    },
    "file_search": {
        "purpose": "Find files or directories matching a name, extension, or file category across permitted roots or a given folder.",
        "produces": ["matched_paths"],
        "alternatives": ["folder_inspect", "folder_open"],
    },
    "folder_inspect": {
        "purpose": "Examine a directory on disk to count files/folders, filter by type/query, and list real existing paths.",
        "produces": ["directory_listing", "observed_paths"],
        "alternatives": ["file_search", "folder_open"],
    },
    "file_analyze_cleanup": {
        "purpose": "Audit a directory non-destructively for temporary files, duplicates, or oversized items.",
        "produces": ["cleanup_report"],
        "alternatives": ["folder_inspect", "diagnose_slow_pc"],
    },
    "file_delete_candidates": {
        "purpose": "Send confirmed cleanup candidates to the Recycle Bin.",
        "produces": ["deleted_paths"],
        "alternatives": ["file_analyze_cleanup"],
    },
    "file_organize": {
        "purpose": "Sort and group files inside a folder automatically into type-based subfolders.",
        "produces": ["organized_folder"],
        "alternatives": ["folder_inspect", "move_item"],
        "examples": ["tidy up a messy directory", "group photos and documents into subfolders"],
    },
    "browser_open": {
        "purpose": "Open or focus Microsoft Edge or Brave browser window, and optionally navigate to a URL (leave url='' when simply opening/focusing the browser).",
        "produces": ["browser_state"],
        "alternatives": ["browser_search", "app_open", "browser_read"],
        "examples": ["open Edge", "launch Brave browser", "open YouTube in Edge"],
    },
    "browser_search": {
        "purpose": "Perform a search in Brave/Edge, automatically staying within the active website/tab when appropriate.",
        "produces": ["search_results", "browser_state"],
        "alternatives": ["browser_open", "browser_read", "uia_inspect"],
    },
    "browser_select_result": {
        "purpose": "Open the Nth search hit from the current browser search results.",
        "produces": ["browser_state"],
        "alternatives": ["browser_search", "browser_open"],
    },
    "browser_back": {
        "purpose": "Step back in the active browser tab's navigation history.",
        "produces": ["browser_state"],
        "alternatives": ["browser_open"],
    },
    "media_control": {
        "purpose": "Play, pause, or toggle audio/video playback in the active browser or media window.",
        "produces": ["media_state"],
        "alternatives": ["keyboard_mouse", "uia_click", "system_setting_set"],
    },
    "browser_read": {
        "purpose": "Navigate to a web page and extract readable text content for inspection or summarization.",
        "produces": ["page_text"],
        "alternatives": ["browser_search", "browser_open"],
    },
    "summarize_last_search": {
        "purpose": "Synthesize previously captured web search results or page text from session context.",
        "produces": ["summary"],
        "alternatives": ["browser_search", "browser_read"],
    },
    "coding_create_and_run": {
        "purpose": "Design, write, test, execute, and iteratively debug a software project or script on disk.",
        "produces": ["project_dir", "test_results"],
        "alternatives": ["file_create", "folder_create"],
    },
    "system_info": {
        "purpose": "Read overall CPU, RAM, GPU, VRAM, disk, and OS telemetry.",
        "produces": ["telemetry_snapshot"],
        "alternatives": ["diagnose_slow_pc", "system_setting_get"],
    },
    "screenshot": {
        "purpose": "Capture an image of the current screen on disk.",
        "produces": ["file_path"],
        "alternatives": ["uia_inspect", "window_list"],
    },
    "reminder_add": {
        "purpose": "Schedule a persistent local reminder with date/time parsing.",
        "produces": ["reminder_record"],
        "alternatives": ["memory_save"],
    },
    "reminder_list": {
        "purpose": "Retrieve pending, completed, or all saved reminders.",
        "produces": ["reminder_list"],
        "alternatives": ["memory_search"],
    },
    "reminder_complete": {
        "purpose": "Mark a specific reminder ID as completed.",
        "produces": ["reminder_record"],
        "alternatives": ["reminder_list"],
    },
    "reminder_delete": {
        "purpose": "Remove a saved reminder by ID.",
        "produces": ["reminder_deleted"],
        "alternatives": ["reminder_list"],
    },
    "memory_save": {
        "purpose": "Persist a user preference, fact, or ongoing instruction locally in SQLite.",
        "produces": ["memory_record"],
        "alternatives": ["reminder_add"],
    },
    "memory_search": {
        "purpose": "Recall saved preferences or facts from local SQLite memory.",
        "produces": ["memory_matches"],
        "alternatives": ["reminder_list"],
    },
}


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

    def discover_capabilities(
        self,
        goal_text: str,
        active_app: str = "",
        active_site: str = "",
        active_folder: str = "",
        extra_categories: set[str] | None = None,
        used_tools: list[str] | None = None,
        failed_tools: list[str] | None = None,
        limit: int = 18,
    ) -> list[ToolDefinition]:
        """
        Capability-driven discovery combining semantic descriptor scoring, active OS/session
        affinity, failure-recovery alternatives, and full multi-domain representation so JARVIS
        is never blinded on unfamiliar or indirect user phrasing.
        """
        query_tokens = {
            tok for tok in re.findall(r"[a-zA-Z0-9_]+", f"{goal_text} {active_app} {active_site}".lower())
            if len(tok) >= 2
        }
        used_set = set(used_tools or [])
        failed_set = set(failed_tools or [])
        extra_cats = set(extra_categories or ())

        # Collect explicit alternative tools for any failed capability
        alt_boost: set[str] = set()
        for ft in failed_set:
            fdef = self.get(ft)
            if fdef is not None:
                if fdef.fallback_tool:
                    alt_boost.add(fdef.fallback_tool)
                alt_boost.update(fdef.alternatives)

        scored: list[tuple[float, ToolDefinition]] = []
        for t in self._tools.values():
            score = 0.0
            if t.category in extra_cats:
                score += 4.5
            if t.name in used_set:
                score += 4.0
            if t.name in alt_boost:
                score += 6.0

            # Environment affinity
            if active_app in ("brave", "edge", "chrome") or active_site:
                if t.category == "Browser & Web":
                    score += 3.5
            if active_folder or active_app == "explorer":
                if t.category == "Files & Storage":
                    score += 3.5
            if active_app == "vscode" and t.category == "Coding":
                score += 3.5
            if active_app in ("windows_settings", "powershell", "terminal") and t.category in ("Windows Settings", "Diagnostics & Admin"):
                score += 3.0

            # Semantic text overlap across name, description, purpose, params, produces, and examples
            profile = " ".join([
                t.name.replace("_", " "),
                t.description,
                t.purpose,
                " ".join(t.parameters.keys()),
                " ".join(t.produces),
                " ".join(t.examples),
            ]).lower()
            prof_tokens = set(re.findall(r"[a-zA-Z0-9_]+", profile))
            overlap = query_tokens & prof_tokens
            score += len(overlap) * 1.6
            # Substring stems for partial/morphological matches (e.g. "slow" <-> "sluggish"/"slowing")
            for qt in query_tokens:
                if len(qt) >= 4 and qt not in overlap and qt in profile:
                    score += 0.9

            scored.append((score, t))

        scored.sort(key=lambda pair: pair[0], reverse=True)

        chosen: list[ToolDefinition] = []
        chosen_names: set[str] = set()

        def _add(td: ToolDefinition) -> None:
            if td.name not in chosen_names:
                chosen.append(td)
                chosen_names.add(td.name)

        # Guarantee minimum representation across active/relevant domains, or across ALL domains on unfamiliar/low-signal requests
        cat_best: dict[str, float] = {}
        for sc, td in scored:
            cat_best[td.category] = max(cat_best.get(td.category, 0.0), sc)
        max_overall = max(cat_best.values(), default=0.0)
        unfamiliar_fallback = max_overall < 2.5

        core_always = {"UI & Desktop Interaction", "Applications"}
        for cat in self.list_categories():
            include_cat = unfamiliar_fallback or (cat in core_always) or (cat in extra_cats) or (cat_best.get(cat, 0.0) >= 1.5)
            if include_cat:
                cat_candidates = [td for _sc, td in scored if td.category == cat]
                if cat_candidates:
                    _add(cat_candidates[0])

        # Fill remaining budget with highest-scoring tools from relevant/expanded domains (or all if unfamiliar)
        for sc, td in scored:
            if len(chosen) >= max(len(chosen), limit):
                break
            if unfamiliar_fallback or (td.category in core_always) or (td.category in extra_cats) or (sc >= 1.5) or (td.name in alt_boost) or (td.name in used_set):
                _add(td)

        # Keep catalog order grouped nicely for readable prompt formatting
        order = {t.name: i for i, t in enumerate(self._tools.values())}
        chosen.sort(key=lambda t: order.get(t.name, 999))
        return chosen

    def select_relevant_tools(
        self,
        goal_text: str,
        active_app: str = "",
        active_site: str = "",
        active_folder: str = "",
        extra_categories: set[str] | None = None,
        used_tools: list[str] | None = None,
        failed_tools: list[str] | None = None,
    ) -> list[ToolDefinition]:
        """Select capabilities using semantic discovery and full-domain representation."""
        return self.discover_capabilities(
            goal_text=goal_text,
            active_app=active_app,
            active_site=active_site,
            active_folder=active_folder,
            extra_categories=extra_categories,
            used_tools=used_tools,
            failed_tools=failed_tools,
        )

    def get_recovery_alternatives(self, failed_tool: str, error_text: str = "") -> list[ToolDefinition]:
        """Return distinct alternative capabilities sorted by recovery utility for a failed tool."""
        failed = self.get(failed_tool)
        if failed is None:
            return []
        ordered_names: list[str] = []
        for cand in [*failed.alternatives, failed.fallback_tool]:
            if cand and cand != failed_tool and cand not in ordered_names:
                ordered_names.append(cand)
        err_low = (error_text or "").lower()
        if any(w in err_low for w in ("not found", "does not exist", "cannot find", "missing")):
            for obs_tool in ("folder_inspect", "file_search", "window_list", "uia_inspect"):
                if obs_tool != failed_tool and obs_tool not in ordered_names:
                    ordered_names.insert(0, obs_tool)
        return [t for name in ordered_names if (t := self.get(name)) is not None]

    def format_capability_directory(self) -> str:
        """Render concise domain-level capability summary for unfamiliar goal understanding."""
        by_cat: dict[str, list[str]] = {}
        for t in self._tools.values():
            by_cat.setdefault(t.category, []).append(t.name)
        return "\n".join(f"- {cat}: {', '.join(names)}" for cat, names in by_cat.items())

    def format_compact_for_agent(self, tools: list[ToolDefinition]) -> str:
        """Render ultra-compact semantic schema for discovered tools + omitted capability details."""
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
                summary = (t.purpose or t.description).split(".", 1)[0][:125]
                alt_hint = f" (alt: {','.join(t.alternatives[:2])})" if t.alternatives else ""
                lines.append(f"- {t.name}({params}): {risk}{summary}{alt_hint}")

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
        domain_map = {
            "Windows Settings": "system_settings",
            "Diagnostics & Admin": "diagnostics_admin",
            "Windows Registry": "windows_registry",
            "UI & Desktop Interaction": "desktop_ui",
            "Applications": "apps_windows",
            "Files & Storage": "filesystem",
            "Browser & Web": "browser_web",
            "Coding": "coding",
            "Reminders & Memory": "memory_reminders",
        }
        for item in catalog:
            meta = _CAPABILITY_ENRICHMENTS.get(item.name, {})
            if meta:
                if not item.purpose:
                    item.purpose = str(meta.get("purpose", ""))
                if not item.produces:
                    item.produces = list(meta.get("produces", []))
                if not item.alternatives:
                    item.alternatives = list(meta.get("alternatives", []))
                if not item.examples:
                    item.examples = list(meta.get("examples", []))
            if not item.capability_domain:
                item.capability_domain = domain_map.get(item.category, item.category.lower().replace(" ", "_"))
            self.register(item)
