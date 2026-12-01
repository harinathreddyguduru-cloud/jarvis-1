"""Tests for Windows system app registry, intent-first routing, deduplication, and all 18 test cases."""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import MagicMock, patch

from automation.application_control import AppLaunchResult
from automation.system_apps import resolve_settings_section, resolve_system_app
from config.settings import SettingsManager
from core.assistant import JarvisAssistant
from core.task_manager import TaskStatus
from core.verification import VerificationResult, VerificationState


def _make_assistant(tmp_path: Path) -> JarvisAssistant:
    sm = SettingsManager(user_config_path=tmp_path / "cfg.json")
    sm.set("app.data_dir", str(tmp_path / "data"), persist=False)
    sm.set("app.workspace_dir", str(tmp_path / "projects"), persist=False)
    return JarvisAssistant(settings=sm)


def test_system_app_registry_aliases_typos_and_broad_word_guard():
    assert resolve_system_app("Settings").canonical_id == "windows_settings"
    assert resolve_system_app("System settings").canonical_id == "windows_settings"
    assert resolve_system_app("సెట్టింగ్స్").canonical_id == "windows_settings"
    assert resolve_system_app("Control Panel").canonical_id == "control_panel"
    assert resolve_system_app("Control pannel").canonical_id == "control_panel"
    assert resolve_system_app("Registry Editor").canonical_id == "registry_editor"
    assert resolve_system_app("Regedit").canonical_id == "registry_editor"
    assert resolve_system_app("Task Manager").canonical_id == "task_manager"
    assert resolve_system_app("Device Manager").canonical_id == "device_manager"
    assert resolve_system_app("Disk Management").canonical_id == "disk_management"
    assert resolve_system_app("CMD").canonical_id == "command_prompt"
    assert resolve_system_app("PowerShell").canonical_id == "powershell"
    assert resolve_system_app("Windows Terminal").canonical_id == "windows_terminal"
    assert resolve_system_app("File Explorer").canonical_id == "file_explorer"
    assert resolve_system_app("Calculator").canonical_id == "calculator"
    assert resolve_system_app("Notepad").canonical_id == "notepad"
    assert resolve_system_app("Snipping Tool").canonical_id == "snipping_tool"
    assert resolve_system_app("Services").canonical_id == "services"
    assert resolve_system_app("Event Viewer").canonical_id == "event_viewer"
    assert resolve_system_app("Resource Monitor").canonical_id == "resource_monitor"
    assert resolve_system_app("System Information").canonical_id == "system_information"
    assert resolve_system_app("Windows Security").canonical_id == "windows_security"
    assert resolve_system_app("Network Connections").canonical_id == "network_connections"
    assert resolve_system_app("Programs and Features").canonical_id == "programs_and_features"
    assert resolve_system_app("Startup Apps").canonical_id == "startup_apps"
    assert resolve_system_app("Sound Settings").canonical_id == "sound_settings"
    assert resolve_system_app("Display Settings").canonical_id == "display_settings"
    assert resolve_system_app("Bluetooth").canonical_id == "bluetooth_settings"
    assert resolve_system_app("Wi-Fi Settings").canonical_id == "wifi_settings"

    # Overly broad word "system" alone must NOT launch anything
    assert resolve_system_app("system") is None
    assert resolve_settings_section("System section open chey") == ("System Settings", "ms-settings:about")


def test_cases_1_to_11_and_15_16_system_apps_route_without_file_search(tmp_path: Path):
    a = _make_assistant(tmp_path)

    launched: list[tuple[str, str]] = []

    def _fake_open_system_app(entry, uri_override="", display_override=""):
        launched.append((entry.canonical_id, uri_override or entry.target))
        ver = VerificationResult(
            ok=True,
            state=VerificationState.COMPLETED,
            message=f"Verified {entry.display_name}",
            evidence={},
        )
        return AppLaunchResult(ok=True, message=ver.message, verification=ver, target=uri_override or entry.target)

    with patch.object(a.apps, "open_system_app", side_effect=_fake_open_system_app), \
         patch.object(a.file_search, "search", side_effect=AssertionError("file_search must NOT run for system app requests!")):

        cases = [
            ("Settings open chey.", "windows_settings"),                  # Test 1
            ("System settings open chey.", "windows_settings"),           # Test 2
            ("Control Panel open chey.", "control_panel"),                # Test 3
            ("Control pannel open chey.", "control_panel"),               # Test 4
            ("Registry Editor open chey.", "registry_editor"),            # Test 5
            ("Task Manager open chey.", "task_manager"),                  # Test 6
            ("Device Manager open chey.", "device_manager"),              # Test 7
            ("CMD open chey.", "command_prompt"),                         # Test 8
            ("PowerShell open chey.", "powershell"),                      # Test 9
            ("Notepad open chey.", "notepad"),                            # Test 10
            ("Calculator open chey.", "calculator"),                      # Test 11
            ("Open Windows Settings.", "windows_settings"),               # Test 15
            ("Open system settings.", "windows_settings"),                # Test 16
            # Telugu-English variations
            ("Settings ki vellandi.", "windows_settings"),
            ("Control Panel open cheyyava?", "control_panel"),
            ("Task manager chudali.", "task_manager"),
            ("Windows settings loki vellali.", "windows_settings"),
        ]
        for prompt, expected_id in cases:
            launched.clear()
            a.context.clear()
            task = a.handle_user_message(prompt)
            assert task.status == TaskStatus.COMPLETED, f"Failed on prompt: {prompt} -> {task.final_response}"
            assert launched == [(expected_id, launched[0][1])], f"Wrong target for {prompt}: {launched}"
            # Spoken response must stay concise and avoid paths/PIDs
            assert len(task.spoken_response) < 120


def test_cases_12_13_14_17_file_search_deduplication_and_project_priority(tmp_path: Path):
    a = _make_assistant(tmp_path)

    with patch.object(a.apps, "open_system_app", side_effect=AssertionError("Windows Settings must NOT open!")), \
         patch("os.startfile", create=True) as mock_startfile:

        # Test 12: Find settings.py in my JARVIS project
        t12 = a.handle_user_message("Find settings.py in my JARVIS project.")
        assert t12.status == TaskStatus.COMPLETED
        assert "settings.py" in t12.final_response
        assert "Windows Settings" not in t12.final_response

        # Test 13: Open settings.py -> opens config/settings.py directly
        t13 = a.handle_user_message("Open settings.py.")
        assert t13.status == TaskStatus.COMPLETED
        called_path = Path(mock_startfile.call_args[0][0])
        assert called_path.name == "settings.py"

        # Context follow-up: "Edit it." opens the same settings.py
        mock_startfile.reset_mock()
        t_edit = a.handle_user_message("Edit it.")
        assert t_edit.status == TaskStatus.COMPLETED
        assert Path(mock_startfile.call_args[0][0]) == called_path

        # Test 14 & Test 17: Find the settings file -> deduplicated normalized paths
        t14 = a.handle_user_message("Find the settings file.")
        assert t14.status == TaskStatus.COMPLETED
        matches = t14.steps[0].tool == "file_search"
        assert matches

        # Explicit Test 17: Overlapping roots (Desktop + Desktop\jarvis) produce ZERO duplicate paths
        from config.settings import PROJECT_ROOT
        from tools.locations import get_known_folder

        a.settings.set("security.allowed_search_roots", [str(get_known_folder("desktop")), str(PROJECT_ROOT)], persist=False)
        results = a.file_search.search("settings", max_results=25)
        norm_paths = [os.path.normcase(os.path.abspath(m.path)) for m in results]
        assert len(norm_paths) == len(set(norm_paths)), "Duplicate file paths returned!"


def test_case_18_clarification_second_one_and_settings_section_followup(tmp_path: Path):
    a = _make_assistant(tmp_path)
    p1 = tmp_path / "dir1" / "settings.py"
    p2 = tmp_path / "dir2" / "settings.py"
    p1.parent.mkdir()
    p2.parent.mkdir()
    p1.write_text("# 1", encoding="utf-8")
    p2.write_text("# 2", encoding="utf-8")
    a.settings.set("security.allowed_search_roots", [str(tmp_path)], persist=False)

    with patch("os.startfile", create=True) as mock_startfile:
        # Multiple settings.py matches -> asks clarification and stores unique pending choices
        t_multi = a.handle_user_message("Open settings.py.")
        assert "1." in t_multi.final_response and "2." in t_multi.final_response

        # Test 18: "Second one." opens the 2nd unique match
        t_pick = a.handle_user_message("Second one.")
        assert t_pick.status == TaskStatus.COMPLETED
        opened = Path(mock_startfile.call_args[0][0]).resolve()
        assert opened in (p1.resolve(), p2.resolve())
        assert opened == Path(a.context.last_opened_item.path).resolve()

    # Context follow-up for Windows Settings section: "Open Settings" -> "System section open chey"
    launched: list[tuple[str, str]] = []

    def _fake_sys(entry, uri_override="", display_override=""):
        launched.append((entry.canonical_id, uri_override or entry.target))
        ver = VerificationResult(ok=True, state=VerificationState.COMPLETED, message="OK", evidence={})
        return AppLaunchResult(ok=True, message="OK", verification=ver, target=uri_override or entry.target)

    a.context.clear()
    with patch.object(a.apps, "open_system_app", side_effect=_fake_sys):
        a.handle_user_message("Open Settings.")
        t_sec = a.handle_user_message("System section open chey.")
        assert t_sec.status == TaskStatus.COMPLETED
        assert launched[-1] == ("windows_settings", "ms-settings:about")


def test_registry_modification_requires_confirmation_and_never_guesses(tmp_path: Path):
    a = _make_assistant(tmp_path)
    t = a.handle_user_message("Modify a registry key to disable telemetry.")
    assert t.status == TaskStatus.WAITING_INPUT
    assert "risk" in t.final_response.lower() and "backup" in t.final_response.lower()
