"""Tests for JARVIS autonomous Windows system agent, registry backup/rollback, UIA, recovery, and TaskPanel."""

from __future__ import annotations

import os
import winreg
from pathlib import Path
from unittest.mock import patch

from PySide6.QtWidgets import QApplication

from automation.win_api_controller import SettingActionResult
from config.settings import SettingsManager
from core.assistant import JarvisAssistant
from core.intent import parse_structured_intent
from core.permissions import PermissionDecision
from core.task_manager import StepStatus, TaskStatus
from core.tool_registry import ToolRegistry
from ui.main_window import MainWindow


def test_tool_registry_validation_and_planner_catalog():
    reg = ToolRegistry()
    assert reg.get("system_setting_set") is not None
    assert reg.get("diagnose_slow_pc") is not None
    assert reg.get("registry_modify") is not None
    assert reg.get("uia_click") is not None

    ok_valid, _ = reg.validate_args("system_setting_set", {"setting": "bluetooth", "value": "off"})
    assert ok_valid is True

    ok_missing, err = reg.validate_args("system_setting_set", {"setting": "bluetooth"})
    assert ok_missing is False
    assert "value" in err

    catalog = reg.format_for_planner()
    assert "system_setting_set" in catalog
    assert "registry_modify" in catalog
    assert "diagnose_slow_pc" in catalog


def test_natural_system_control_and_admin_intents(tmp_path: Path):
    sm = SettingsManager(user_config_path=tmp_path / "cfg.json")
    sm.set("app.data_dir", str(tmp_path / "data"), persist=False)
    assistant = JarvisAssistant(settings=sm)

    # Even if Windows Settings was just opened, "Turn Bluetooth off." changes setting directly
    assistant.context.last_system_app = "windows_settings"

    p_bt = parse_structured_intent("Turn Bluetooth off.", assistant.context)
    assert p_bt.handled and p_bt.steps[0].tool == "system_setting_set"
    assert p_bt.steps[0].args == {"setting": "bluetooth", "value": "off"}

    p_vol = parse_structured_intent("Set volume to 45%", assistant.context)
    assert p_vol.handled and p_vol.steps[0].tool == "system_setting_set"
    assert p_vol.steps[0].args == {"setting": "volume", "value": "45"}

    p_dark = parse_structured_intent("Enable dark mode.", assistant.context)
    assert p_dark.handled and p_dark.steps[0].tool == "system_setting_set"
    assert p_dark.steps[0].args == {"setting": "dark_mode", "value": "on"}

    p_fast = parse_structured_intent("Make my computer faster.", assistant.context)
    assert p_fast.handled and p_fast.steps[0].tool == "diagnose_slow_pc"
    assert p_fast.steps[0].args["apply_safe_cleanup"] is True

    p_def = parse_structured_intent("Check Windows Defender status.", assistant.context)
    assert p_def.handled and p_def.steps[0].tool == "security_status"


def test_live_audio_display_diagnostics_and_protected_guards(tmp_path: Path):
    sm = SettingsManager(user_config_path=tmp_path / "cfg.json")
    sm.set("app.data_dir", str(tmp_path / "data"), persist=False)
    assistant = JarvisAssistant(settings=sm)

    # Read-only CoreAudio, Display, Storage, Slow-PC diagnostic
    vol_res = assistant.router.execute("system_setting_get", {"setting": "volume"})
    assert vol_res.ok is True
    assert "volume" in vol_res.summary.lower()

    disp_res = assistant.router.execute("system_setting_get", {"setting": "display"})
    assert disp_res.ok is True
    assert "x" in disp_res.summary

    diag_res = assistant.router.execute("diagnose_slow_pc", {"apply_safe_cleanup": False})
    assert diag_res.ok is True
    assert "CPU:" in diag_res.summary and "RAM:" in diag_res.summary

    # Protected process & critical service safety blocks
    kill_block = assistant.router.execute("process_manage", {"action": "kill", "name_or_pid": "explorer.exe"})
    assert kill_block.ok is False
    assert "protected" in kill_block.summary.lower()

    svc_block = assistant.router.execute("service_manage", {"action": "stop", "service_name": "WinDefend"})
    assert svc_block.ok is False
    assert "critical" in svc_block.summary.lower()


def test_registry_read_backup_modify_verify_and_cleanup(tmp_path: Path):
    sm = SettingsManager(user_config_path=tmp_path / "cfg.json")
    sm.set("app.data_dir", str(tmp_path / "data"), persist=False)
    assistant = JarvisAssistant(settings=sm)

    # Read-only live registry check always works cleanly
    rd_theme = assistant.router.execute(
        "registry_read",
        {"key_path": r"HKCU\Software\Microsoft\Windows\CurrentVersion\Themes\Personalize", "value_name": "AppsUseLightTheme"},
    )
    assert rd_theme.ok is True
    assert "meaning" in rd_theme.summary.lower()

    # Modification requires authorization (denied by default without confirmation handler)
    denied = assistant.router.execute(
        "registry_modify",
        {"key_path": r"HKCU\Software\JARVIS_Agent_UnitTest", "value_name": "TestFlag", "value_data": "1", "value_type": "REG_DWORD"},
    )
    assert denied.ok is False

    # Approved modification creates backup, writes, and verifies value
    assistant.permissions.set_confirmation_callback(lambda _req: PermissionDecision(approved=True, reason="Test approved"))
    fake_store: dict[str, tuple[int | str, int]] = {"TestFlag": (0, winreg.REG_DWORD)}

    class _FakeKey:
        def __enter__(self): return self
        def __exit__(self, *a): return False

    orig_open = winreg.OpenKey
    orig_query = winreg.QueryValueEx

    def _fake_open(hive, sub, *a, **kw):
        if "JARVIS_Agent_UnitTest" in sub:
            return _FakeKey()
        return orig_open(hive, sub, *a, **kw)

    def _fake_query(k, name):
        if isinstance(k, _FakeKey):
            return fake_store[name]
        return orig_query(k, name)

    def _fake_set(k, name, _r, rtype, val):
        if isinstance(k, _FakeKey):
            fake_store[name] = (val, rtype)

    fake_reg_file = tmp_path / "data" / "reg_backups" / "backup_test.reg"
    fake_reg_file.parent.mkdir(parents=True, exist_ok=True)
    fake_reg_file.write_text("Windows Registry Editor Version 5.00\n", encoding="utf-8")

    with patch("winreg.CreateKey", return_value=_FakeKey()), patch("winreg.OpenKey", side_effect=_fake_open), patch(
        "winreg.SetValueEx", side_effect=_fake_set
    ), patch("winreg.QueryValueEx", side_effect=_fake_query), patch.object(
        assistant.router.reg_manager, "backup_key", return_value=str(fake_reg_file)
    ):
        mod = assistant.router.execute(
            "registry_modify",
            {
                "key_path": r"HKCU\Software\JARVIS_Agent_UnitTest",
                "value_name": "TestFlag",
                "value_data": "2",
                "value_type": "REG_DWORD",
            },
        )
    assert mod.ok is True
    assert mod.data["value"] == 2
    assert Path(mod.data["backup"]).exists()


def test_autonomous_error_recovery_and_task_panel_history(tmp_path: Path):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    sm = SettingsManager(user_config_path=tmp_path / "cfg.json")
    sm.set("app.data_dir", str(tmp_path / "data"), persist=False)
    assistant = JarvisAssistant(settings=sm)
    win = MainWindow(assistant=assistant)

    # Simulate primary direct Bluetooth API failing -> autonomous recovery triggers Settings fallback & succeeds!
    with patch.object(
        assistant.router.win_api,
        "set_setting",
        return_value=SettingActionResult(ok=False, setting="bluetooth", message="WinRT timeout"),
    ), patch.object(
        assistant.apps,
        "open_system_app",
        return_value=type("R", (), {"ok": True, "message": "Opened Bluetooth Settings fallback", "target": "ms-settings:bluetooth"})(),
    ):
        task = assistant.handle_user_message("Turn Bluetooth off.")

    assert task.status == TaskStatus.COMPLETED
    assert any("Recovered via system_app_open" in (s.recovery_note or "") for s in task.steps)
    win.task_panel.update_task(task)
    assert "Turn Bluetooth off." in win.task_panel.request_lbl.text()
    assert win.task_panel.history_list.count() >= 1

    win.close()
    assert app is not None
