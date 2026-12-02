"""Dedicated Windows System Application Registry with Telugu-English aliases and native launch specs."""

from __future__ import annotations

import difflib
import os
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class SystemAppEntry:
    canonical_id: str
    display_name: str
    launch_method: str  # "uri" | "exe" | "msc" | "cpl"
    target: str
    aliases: tuple[str, ...]
    process_names: tuple[str, ...] = ()
    window_hints: tuple[str, ...] = ()
    fallback_target: str = ""
    fallback_method: str = ""
    sensitive: bool = False
    new_console: bool = False


SYSTEM_APPS: tuple[SystemAppEntry, ...] = (
    SystemAppEntry(
        canonical_id="windows_settings",
        display_name="Windows Settings",
        launch_method="uri",
        target="ms-settings:",
        aliases=(
            "settings",
            "windows settings",
            "system settings",
            "pc settings",
            "win settings",
            "computer settings",
            "ms-settings",
            "సెట్టింగ్స్",
            "విండోస్ సెట్టింగ్స్",
        ),
        process_names=("systemsettings.exe",),
        window_hints=("settings",),
    ),
    SystemAppEntry(
        canonical_id="control_panel",
        display_name="Control Panel",
        launch_method="exe",
        target="control.exe",
        aliases=(
            "control panel",
            "control pannel",
            "control",
            "ctrl panel",
            "windows control panel",
            "నియంత్రణ ప్యానెల్",
        ),
        process_names=("control.exe", "explorer.exe"),
        window_hints=("control panel", "all control panel items"),
    ),
    SystemAppEntry(
        canonical_id="registry_editor",
        display_name="Registry Editor",
        launch_method="exe",
        target="regedit.exe",
        aliases=(
            "registry editor",
            "regedit",
            "regedit.exe",
            "registry",
            "reg editor",
            "windows registry",
            "రిజిస్ట్రీ",
        ),
        process_names=("regedit.exe",),
        window_hints=("registry editor",),
        sensitive=True,
    ),
    SystemAppEntry(
        canonical_id="task_manager",
        display_name="Task Manager",
        launch_method="exe",
        target="taskmgr.exe",
        aliases=(
            "task manager",
            "taskmanager",
            "taskmgr",
            "task mgr",
            "windows task manager",
        ),
        process_names=("taskmgr.exe",),
        window_hints=("task manager",),
    ),
    SystemAppEntry(
        canonical_id="device_manager",
        display_name="Device Manager",
        launch_method="msc",
        target="devmgmt.msc",
        aliases=(
            "device manager",
            "devmgmt",
            "devmgmt.msc",
            "devices manager",
            "devices",
        ),
        process_names=("mmc.exe",),
        window_hints=("device manager",),
    ),
    SystemAppEntry(
        canonical_id="disk_management",
        display_name="Disk Management",
        launch_method="msc",
        target="diskmgmt.msc",
        aliases=(
            "disk management",
            "manage disks",
            "diskmgmt",
            "diskmgmt.msc",
            "disk manager",
        ),
        process_names=("mmc.exe",),
        window_hints=("disk management",),
    ),
    SystemAppEntry(
        canonical_id="command_prompt",
        display_name="Command Prompt",
        launch_method="exe",
        target="cmd.exe",
        aliases=(
            "cmd",
            "cmd.exe",
            "command prompt",
            "command line",
            "cmd prompt",
        ),
        process_names=("cmd.exe",),
        window_hints=("command prompt", "cmd.exe"),
        new_console=True,
    ),
    SystemAppEntry(
        canonical_id="powershell",
        display_name="Windows PowerShell",
        launch_method="exe",
        target="powershell.exe",
        aliases=(
            "powershell",
            "ps",
            "windows powershell",
            "power shell",
        ),
        process_names=("powershell.exe", "pwsh.exe"),
        window_hints=("powershell",),
        new_console=True,
    ),
    SystemAppEntry(
        canonical_id="windows_terminal",
        display_name="Windows Terminal",
        launch_method="exe",
        target="wt.exe",
        aliases=(
            "terminal",
            "windows terminal",
            "wt",
        ),
        process_names=("windowsterminal.exe", "wt.exe", "powershell.exe"),
        window_hints=("terminal", "powershell"),
        fallback_target="powershell.exe",
        fallback_method="exe",
        new_console=True,
    ),
    SystemAppEntry(
        canonical_id="file_explorer",
        display_name="File Explorer",
        launch_method="exe",
        target="explorer.exe",
        aliases=(
            "explorer",
            "file explorer",
            "windows explorer",
            "my computer",
            "this pc",
        ),
        process_names=("explorer.exe",),
        window_hints=("file explorer", "this pc", "home"),
    ),
    SystemAppEntry(
        canonical_id="calculator",
        display_name="Calculator",
        launch_method="exe",
        target="calc.exe",
        aliases=(
            "calculator",
            "calc",
            "calci",
            "calculater",
        ),
        process_names=("calculatorapp.exe", "calc.exe"),
        window_hints=("calculator",),
    ),
    SystemAppEntry(
        canonical_id="notepad",
        display_name="Notepad",
        launch_method="exe",
        target="notepad.exe",
        aliases=(
            "notepad",
            "note pad",
            "windows notepad",
        ),
        process_names=("notepad.exe",),
        window_hints=("notepad",),
    ),
    SystemAppEntry(
        canonical_id="snipping_tool",
        display_name="Snipping Tool",
        launch_method="exe",
        target="SnippingTool.exe",
        aliases=(
            "snipping tool",
            "screenshot tool",
            "snip tool",
            "screen snip",
        ),
        process_names=("snippingtool.exe", "screenclippinghost.exe"),
        window_hints=("snipping tool",),
        fallback_target="ms-screenclip:",
        fallback_method="uri",
    ),
    SystemAppEntry(
        canonical_id="services",
        display_name="Services",
        launch_method="msc",
        target="services.msc",
        aliases=(
            "services",
            "services manager",
            "services.msc",
            "windows services",
        ),
        process_names=("mmc.exe",),
        window_hints=("services",),
    ),
    SystemAppEntry(
        canonical_id="event_viewer",
        display_name="Event Viewer",
        launch_method="msc",
        target="eventvwr.msc",
        aliases=(
            "event viewer",
            "event logs",
            "eventvwr",
            "eventvwr.msc",
        ),
        process_names=("mmc.exe",),
        window_hints=("event viewer",),
    ),
    SystemAppEntry(
        canonical_id="resource_monitor",
        display_name="Resource Monitor",
        launch_method="exe",
        target="resmon.exe",
        aliases=(
            "resource monitor",
            "resmon",
            "resmon.exe",
        ),
        process_names=("perfmon.exe", "resmon.exe"),
        window_hints=("resource monitor",),
    ),
    SystemAppEntry(
        canonical_id="system_information",
        display_name="System Information",
        launch_method="exe",
        target="msinfo32.exe",
        aliases=(
            "system information",
            "system info",
            "msinfo32",
            "msinfo",
        ),
        process_names=("msinfo32.exe",),
        window_hints=("system information",),
    ),
    SystemAppEntry(
        canonical_id="windows_security",
        display_name="Windows Security",
        launch_method="uri",
        target="windowsdefender:",
        aliases=(
            "windows security",
            "defender",
            "windows defender",
            "security center",
        ),
        process_names=("sechealthui.exe", "msmpeng.exe"),
        window_hints=("windows security",),
    ),
    SystemAppEntry(
        canonical_id="network_connections",
        display_name="Network Connections",
        launch_method="cpl",
        target="ncpa.cpl",
        aliases=(
            "network connections",
            "ncpa.cpl",
            "network adapters",
        ),
        process_names=("explorer.exe", "rundll32.exe"),
        window_hints=("network connections",),
    ),
    SystemAppEntry(
        canonical_id="programs_and_features",
        display_name="Programs and Features",
        launch_method="cpl",
        target="appwiz.cpl",
        aliases=(
            "programs and features",
            "installed programs",
            "uninstall programs",
            "add or remove programs",
            "appwiz.cpl",
        ),
        process_names=("explorer.exe", "systemsettings.exe"),
        window_hints=("programs and features", "installed apps"),
        fallback_target="ms-settings:appsfeatures",
        fallback_method="uri",
    ),
    SystemAppEntry(
        canonical_id="startup_apps",
        display_name="Startup Apps",
        launch_method="uri",
        target="ms-settings:startupapps",
        aliases=(
            "startup apps",
            "startup applications",
            "startup programs",
        ),
        process_names=("systemsettings.exe",),
        window_hints=("settings",),
    ),
    SystemAppEntry(
        canonical_id="sound_settings",
        display_name="Sound Settings",
        launch_method="uri",
        target="ms-settings:sound",
        aliases=(
            "sound settings",
            "audio settings",
            "sound",
        ),
        process_names=("systemsettings.exe",),
        window_hints=("settings",),
    ),
    SystemAppEntry(
        canonical_id="display_settings",
        display_name="Display Settings",
        launch_method="uri",
        target="ms-settings:display",
        aliases=(
            "display settings",
            "screen settings",
            "display",
        ),
        process_names=("systemsettings.exe",),
        window_hints=("settings",),
    ),
    SystemAppEntry(
        canonical_id="bluetooth_settings",
        display_name="Bluetooth Settings",
        launch_method="uri",
        target="ms-settings:bluetooth",
        aliases=(
            "bluetooth",
            "bluetooth settings",
        ),
        process_names=("systemsettings.exe",),
        window_hints=("settings",),
    ),
    SystemAppEntry(
        canonical_id="wifi_settings",
        display_name="Wi-Fi Settings",
        launch_method="uri",
        target="ms-settings:network-wifi",
        aliases=(
            "wi-fi settings",
            "wifi settings",
            "wi-fi",
            "wifi",
            "network settings",
        ),
        process_names=("systemsettings.exe",),
        window_hints=("settings",),
    ),
)

# Settings deep-link sections for context-aware follow-ups (e.g., "Open Settings" -> "System section open chey")
SETTINGS_SECTION_URIS: dict[str, tuple[str, str]] = {
    "system": ("System Settings", "ms-settings:about"),
    "about": ("System About Settings", "ms-settings:about"),
    "display": ("Display Settings", "ms-settings:display"),
    "screen": ("Display Settings", "ms-settings:display"),
    "sound": ("Sound Settings", "ms-settings:sound"),
    "audio": ("Sound Settings", "ms-settings:sound"),
    "bluetooth": ("Bluetooth Settings", "ms-settings:bluetooth"),
    "wifi": ("Wi-Fi Settings", "ms-settings:network-wifi"),
    "wi-fi": ("Wi-Fi Settings", "ms-settings:network-wifi"),
    "network": ("Network Settings", "ms-settings:network-status"),
    "apps": ("Apps Settings", "ms-settings:appsfeatures"),
    "startup": ("Startup Apps", "ms-settings:startupapps"),
    "update": ("Windows Update", "ms-settings:windowsupdate"),
    "windows update": ("Windows Update", "ms-settings:windowsupdate"),
    "privacy": ("Privacy & Security", "ms-settings:privacy"),
    "power": ("Power & Battery", "ms-settings:powersleep"),
    "battery": ("Power & Battery", "ms-settings:powersleep"),
    "storage": ("Storage Settings", "ms-settings:storagesense"),
    "personalization": ("Personalization", "ms-settings:personalization"),
}

# Common spelling typo normalization
_TYPO_FIXES: dict[str, str] = {
    "pannel": "panel",
    "panal": "panel",
    "setings": "settings",
    "seting": "settings",
    "settngs": "settings",
    "registery": "registry",
    "registy": "registry",
    "editer": "editor",
    "managar": "manager",
    "manger": "manager",
    "calculater": "calculator",
    "explorar": "explorer",
    "notpad": "notepad",
    "terminel": "terminal",
    "blutooth": "bluetooth",
    "defendar": "defender",
}

# Overly broad single words that should NEVER trigger a system app alone
_DISALLOWED_BROAD_WORDS = {"system", "windows", "app", "tool", "open", "panel", "section", "manager"}

_ALIAS_INDEX: dict[str, SystemAppEntry] = {}
for _entry in SYSTEM_APPS:
    for _alias in _entry.aliases:
        _ALIAS_INDEX[_alias.lower()] = _entry


def normalize_app_query(raw: str) -> str:
    text = raw.strip().lower()
    text = re.sub(r"[\"'`?!.,:;]+", " ", text)
    words = []
    for w in text.split():
        words.append(_TYPO_FIXES.get(w, w))
    return " ".join(words).strip()


def resolve_system_app(query: str) -> SystemAppEntry | None:
    """Resolve a user phrase or alias to a registered Windows SystemAppEntry."""
    norm = normalize_app_query(query)
    if not norm or norm in _DISALLOWED_BROAD_WORDS:
        return None

    if norm in _ALIAS_INDEX:
        return _ALIAS_INDEX[norm]

    # Exact match without spaces/hyphens (e.g. "taskmanager", "devicemanager")
    compact = norm.replace(" ", "").replace("-", "")
    for alias, entry in _ALIAS_INDEX.items():
        if alias.replace(" ", "").replace("-", "") == compact:
            return entry

    # High-confidence fuzzy match for minor typos (cutoff 0.86 prevents false positives)
    if len(norm) >= 5:
        close = difflib.get_close_matches(norm, list(_ALIAS_INDEX.keys()), n=1, cutoff=0.86)
        if close:
            return _ALIAS_INDEX[close[0]]

    return None


def resolve_settings_section(query: str) -> tuple[str, str] | None:
    norm = normalize_app_query(query)
    norm = re.sub(r"\b(section|tab|page|open|go to|chey|cheyyi|ki|loki|vellu|vellandi)\b", " ", norm)
    norm = re.sub(r"\s+", " ", norm).strip()
    if norm in SETTINGS_SECTION_URIS:
        return SETTINGS_SECTION_URIS[norm]
    for key, val in SETTINGS_SECTION_URIS.items():
        if re.search(rf"\b{re.escape(key)}\b", norm):
            return val
    return None


def is_launch_target_available(method: str, target: str) -> bool:
    """Check whether a Windows system executable, .msc, .cpl, or URI mechanism is present."""
    if method == "uri":
        return bool(target and ":" in target)
    if shutil.which(target):
        return True
    sys32 = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / target
    if sys32.exists():
        return True
    win_dir = Path(os.environ.get("SystemRoot", r"C:\Windows")) / target
    return win_dir.exists()
