"""Permission and safety guardrails for JARVIS actions."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Callable

from config.settings import PROJECT_ROOT, SettingsManager
from core.logger import log_action

logger = logging.getLogger("jarvis.permissions")


class RiskLevel(str, Enum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"


# Default tool-to-risk mapping; specific parameters can escalate risk.
TOOL_RISK_MAP: dict[str, RiskLevel] = {
    "system_info": RiskLevel.LOW,
    "system_setting_get": RiskLevel.LOW,
    "system_setting_set": RiskLevel.LOW,
    "diagnose_slow_pc": RiskLevel.LOW,
    "network_diagnostics": RiskLevel.LOW,
    "security_status": RiskLevel.LOW,
    "process_manage": RiskLevel.LOW,
    "startup_manage": RiskLevel.LOW,
    "software_manage": RiskLevel.LOW,
    "env_var_manage": RiskLevel.LOW,
    "registry_read": RiskLevel.LOW,
    "registry_search": RiskLevel.LOW,
    "uia_inspect": RiskLevel.LOW,
    "uia_click": RiskLevel.LOW,
    "uia_set_text": RiskLevel.LOW,
    "window_manage": RiskLevel.LOW,
    "window_focus": RiskLevel.LOW,
    "window_list": RiskLevel.LOW,
    "keyboard_mouse": RiskLevel.LOW,
    "system_app_open": RiskLevel.LOW,
    "web_search": RiskLevel.LOW,
    "browser_navigate": RiskLevel.LOW,
    "browser_search": RiskLevel.LOW,
    "browser_read": RiskLevel.LOW,
    "browser_select_result": RiskLevel.LOW,
    "browser_back": RiskLevel.LOW,
    "media_control": RiskLevel.LOW,
    "explorer_back": RiskLevel.LOW,
    "summarize_last_search": RiskLevel.LOW,
    "app_open": RiskLevel.LOW,
    "app_list": RiskLevel.LOW,
    "folder_open": RiskLevel.LOW,
    "folder_create": RiskLevel.LOW,
    "file_open": RiskLevel.LOW,
    "file_create": RiskLevel.LOW,
    "open_item": RiskLevel.LOW,
    "item_open": RiskLevel.LOW,
    "file_copy": RiskLevel.LOW,
    "file_search": RiskLevel.LOW,
    "folder_inspect": RiskLevel.LOW,
    "file_analyze": RiskLevel.LOW,
    "file_analyze_cleanup": RiskLevel.LOW,
    "screenshot": RiskLevel.LOW,
    "reminder_add": RiskLevel.LOW,
    "reminder_list": RiskLevel.LOW,
    "reminder_complete": RiskLevel.LOW,
    "reminder_delete": RiskLevel.MEDIUM,
    "memory_save": RiskLevel.LOW,
    "memory_search": RiskLevel.LOW,
    "memory_delete": RiskLevel.MEDIUM,
    "coding_create_and_run": RiskLevel.LOW,
    "coding_create_project": RiskLevel.LOW,
    "coding_write_file": RiskLevel.LOW,
    "coding_run": RiskLevel.MEDIUM,
    "coding_install_deps": RiskLevel.MEDIUM,
    "app_close": RiskLevel.MEDIUM,
    "service_control": RiskLevel.MEDIUM,
    "startup_toggle": RiskLevel.MEDIUM,
    "winget_install": RiskLevel.MEDIUM,
    "env_var_set": RiskLevel.MEDIUM,
    "network_repair": RiskLevel.MEDIUM,
    "file_move": RiskLevel.MEDIUM,
    "file_rename": RiskLevel.MEDIUM,
    "file_organize": RiskLevel.MEDIUM,
    "browser_download": RiskLevel.MEDIUM,
    "browser_interact": RiskLevel.MEDIUM,
    "file_delete": RiskLevel.HIGH,
    "file_delete_candidates": RiskLevel.HIGH,
    "browser_submit_form": RiskLevel.HIGH,
    "registry_modify": RiskLevel.HIGH,
    "registry_rollback": RiskLevel.HIGH,
    "firewall_control": RiskLevel.HIGH,
    "shell_command": RiskLevel.HIGH,
    "admin_powershell": RiskLevel.HIGH,
}


@dataclass
class PermissionRequest:
    action_name: str
    risk_level: RiskLevel
    summary: str
    details: dict[str, Any] = field(default_factory=dict)
    affected_paths: list[str] = field(default_factory=list)


@dataclass
class PermissionDecision:
    approved: bool
    reason: str = ""


ConfirmationCallback = Callable[[PermissionRequest], PermissionDecision]


class PermissionManager:
    """Evaluates action risk, enforces path boundaries, and requests user confirmation."""

    def __init__(
        self,
        settings: SettingsManager,
        confirmation_callback: ConfirmationCallback | None = None,
    ) -> None:
        self.settings = settings
        self.confirmation_callback = confirmation_callback

    def set_confirmation_callback(self, cb: ConfirmationCallback) -> None:
        self.confirmation_callback = cb

    def is_path_blocked(self, path: str | Path) -> bool:
        try:
            target = Path(path).resolve()
        except OSError:
            return True
        for blocked in self.settings.get_blocked_paths():
            try:
                if target == blocked or blocked in target.parents:
                    return True
            except OSError:
                continue
        return False

    def is_within_workspace(self, path: str | Path) -> bool:
        try:
            target = Path(path).resolve()
            ws = self.settings.get_workspace_dir().resolve()
            return target == ws or ws in target.parents
        except OSError:
            return False

    def classify_risk(self, action_name: str, details: dict[str, Any] | None = None) -> RiskLevel:
        details = details or {}
        base = TOOL_RISK_MAP.get(action_name, RiskLevel.HIGH)

        # Escalate file writes outside the JARVIS projects workspace
        if action_name == "coding_write_file":
            target = details.get("path", "")
            if target and not self.is_within_workspace(target):
                return RiskLevel.MEDIUM
            if details.get("overwrite_existing", False):
                return RiskLevel.MEDIUM

        if action_name == "file_create" and details.get("overwrite_existing", False):
            return RiskLevel.HIGH

        if action_name == "coding_create_project" and details.get("exists", False):
            return RiskLevel.HIGH

        if action_name in ("file_move", "file_rename", "file_organize"):
            count = int(details.get("count", 1))
            if count > 10:
                return RiskLevel.HIGH

        for p in details.get("paths", []):
            if self.is_path_blocked(p):
                return RiskLevel.HIGH

        return base

    def check_and_confirm(
        self,
        action_name: str,
        summary: str,
        details: dict[str, Any] | None = None,
        affected_paths: list[str] | None = None,
    ) -> PermissionDecision:
        details = details or {}
        affected_paths = affected_paths or []

        # Hard-block destructive actions on Windows/system directories
        for p in affected_paths:
            if self.is_path_blocked(p) and action_name in (
                "file_delete",
                "file_move",
                "file_rename",
                "file_create",
                "file_copy",
                "file_organize",
                "folder_create",
                "coding_write_file",
                "coding_create_project",
                "system_setting_set",
            ):
                msg = f"Blocked protected system path: {p}"
                log_action(action_name, "DENIED_SYSTEM_PATH", {"path": p}, "HIGH")
                return PermissionDecision(approved=False, reason=msg)

        risk = self.classify_risk(action_name, {**details, "paths": affected_paths})

        if risk == RiskLevel.LOW and self.settings.get("security.auto_approve_low_risk", True):
            log_action(action_name, "AUTO_APPROVED", details, risk.value)
            return PermissionDecision(approved=True, reason="Low-risk action auto-approved.")

        should_confirm = (
            (risk == RiskLevel.MEDIUM and self.settings.get("security.confirm_medium_risk", True))
            or risk == RiskLevel.HIGH
        )
        if not should_confirm:
            log_action(action_name, "APPROVED_BY_POLICY", details, risk.value)
            return PermissionDecision(approved=True, reason="Approved by settings policy.")

        if self.confirmation_callback is None:
            msg = f"Action '{action_name}' ({risk.value}) requires user confirmation, but no confirmation handler is attached."
            log_action(action_name, "DENIED_NO_HANDLER", details, risk.value)
            return PermissionDecision(approved=False, reason=msg)

        req = PermissionRequest(
            action_name=action_name,
            risk_level=risk,
            summary=summary,
            details=details,
            affected_paths=affected_paths,
        )
        decision = self.confirmation_callback(req)
        log_action(
            action_name,
            "USER_APPROVED" if decision.approved else "USER_DENIED",
            {"summary": summary, "reason": decision.reason, **details},
            risk.value,
        )
        return decision
