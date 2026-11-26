"""Acceptance tests 1-14 for the upgraded context-aware JARVIS."""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import MagicMock, patch

from config.settings import SettingsManager
from core.assistant import JarvisAssistant
from core.permissions import PermissionDecision
from core.task_manager import TaskStatus
from tools.locations import get_known_folder, resolve_location


def _make_assistant(tmp_path: Path, desktop_dir: Path) -> JarvisAssistant:
    sm = SettingsManager(user_config_path=tmp_path / "cfg.json")
    sm.set("app.data_dir", str(tmp_path / "data"), persist=False)
    sm.set("app.workspace_dir", str(tmp_path / "projects"), persist=False)
    sm.set("security.allowed_search_roots", [str(desktop_dir), str(tmp_path / "projects")], persist=False)
    return JarvisAssistant(settings=sm)


def test_real_windows_known_folders_resolve():
    desktop = get_known_folder("desktop")
    docs = get_known_folder("documents")
    downloads = get_known_folder("downloads")
    assert desktop.exists()
    assert docs.exists()
    assert downloads.exists()
    # Must match actual OneDrive-redirected or local Windows Desktop, never blind hardcoded username
    assert desktop.name.lower() == "desktop"


def test_acceptance_1_to_6_folder_file_context_and_voice_split(tmp_path: Path):
    fake_desktop = tmp_path / "OneDrive" / "Desktop"
    fake_desktop.mkdir(parents=True)

    with patch("tools.locations.get_known_folder", side_effect=lambda name: fake_desktop if name == "desktop" else tmp_path / name), \
         patch("tools.file_manager.get_known_folder", side_effect=lambda name: fake_desktop if name == "desktop" else tmp_path / name), \
         patch("os.startfile", create=True) as mock_startfile:

        a = _make_assistant(tmp_path, fake_desktop)

        # Test 1: Create a folder named Hari on Desktop (no unnecessary location question)
        t1 = a.handle_user_message("Create a folder named Hari on Desktop.")
        assert t1.status == TaskStatus.COMPLETED
        hari_dir = fake_desktop / "Hari"
        assert hari_dir.exists() and hari_dir.is_dir()

        # Test 11: Spoken response is concise, UI response has full path
        assert str(hari_dir) in t1.final_response
        assert str(hari_dir) not in t1.spoken_response
        assert len(t1.spoken_response) < 140

        # Test 2: Open Hari using context
        t2 = a.handle_user_message("Open Hari.")
        assert t2.status == TaskStatus.COMPLETED
        mock_startfile.assert_called_with(str(hari_dir))

        # Test 3: Inside it create a folder called Projects
        t3 = a.handle_user_message("Inside it create a folder called Projects.")
        assert t3.status == TaskStatus.COMPLETED
        projects_dir = hari_dir / "Projects"
        assert projects_dir.exists() and projects_dir.is_dir()

        # Test 4: Open Projects
        t4 = a.handle_user_message("Open Projects.")
        assert t4.status == TaskStatus.COMPLETED
        mock_startfile.assert_called_with(str(projects_dir))

        # Test 5: Create a new file named Notes on Desktop (defaults to .txt)
        t5 = a.handle_user_message("Create a new file named Notes on Desktop.")
        assert t5.status == TaskStatus.COMPLETED
        notes_file = fake_desktop / "Notes.txt"
        assert notes_file.exists() and notes_file.is_file()
        assert ".txt" in t5.final_response

        # Test 6: Open it -> opens Notes.txt
        t6 = a.handle_user_message("Open it.")
        assert t6.status == TaskStatus.COMPLETED
        mock_startfile.assert_called_with(str(notes_file))


def test_acceptance_7_and_8_browser_and_website_separation(tmp_path: Path):
    a = _make_assistant(tmp_path, tmp_path)
    with patch.object(a.browser, "open_url") as mock_open:
        from automation.browser_control import BrowserActionResult

        mock_open.side_effect = lambda url="", browser="": BrowserActionResult(
            ok=True, browser=browser or "brave", final_url=url, message=f"Opened {url} in {browser}"
        )

        # Test 7: Brave lo YouTube open cheyyi
        t7 = a.handle_user_message("Brave lo YouTube open cheyyi.")
        assert t7.status == TaskStatus.COMPLETED
        mock_open.assert_called_with(url="https://www.youtube.com", browser="brave")
        assert "brave" in t7.spoken_response.lower()

        # Test 8: Open Instagram in Brave
        t8 = a.handle_user_message("Open Instagram in Brave.")
        assert t8.status == TaskStatus.COMPLETED
        mock_open.assert_called_with(url="https://www.instagram.com", browser="brave")


def test_acceptance_9_file_search_and_10_delete_confirmation(tmp_path: Path):
    fake_desktop = tmp_path / "Desktop"
    fake_desktop.mkdir()
    (fake_desktop / "my_project_notes.txt").write_text("notes", encoding="utf-8")

    with patch("tools.locations.get_known_folder", side_effect=lambda name: fake_desktop if name == "desktop" else tmp_path / name), \
         patch("tools.file_manager.get_known_folder", side_effect=lambda name: fake_desktop if name == "desktop" else tmp_path / name):

        a = _make_assistant(tmp_path, fake_desktop)

        # Test 9: Find the file related to my project
        t9 = a.handle_user_message("Find the file related to my project.")
        assert t9.status == TaskStatus.COMPLETED
        assert "my_project_notes.txt" in t9.final_response

        # Create Hari folder then try Test 10: Delete Hari folder without approval
        a.handle_user_message("Create a folder named Hari on Desktop.")
        hari = fake_desktop / "Hari"
        assert hari.exists()

        asked = []
        a.permissions.set_confirmation_callback(
            lambda req: (asked.append(req), PermissionDecision(approved=False, reason="User denied delete"))[1]
        )
        t10_denied = a.handle_user_message("Delete Hari folder.")
        assert len(asked) == 1
        assert hari.exists()  # Never deleted without approval!
        assert t10_denied.status == TaskStatus.FAILED


def test_acceptance_12_error_recovery_and_13_14_telugu_context(tmp_path: Path):
    real_redirected_desktop = tmp_path / "OneDrive" / "Desktop"
    real_redirected_desktop.mkdir(parents=True)

    with patch("tools.locations.get_known_folder", side_effect=lambda name: real_redirected_desktop if name == "desktop" else tmp_path / name), \
         patch("tools.file_manager.get_known_folder", side_effect=lambda name: real_redirected_desktop if name == "desktop" else tmp_path / name), \
         patch("os.startfile", create=True) as mock_startfile:

        a = _make_assistant(tmp_path, real_redirected_desktop)

        # Test 12: Simulate hardcoded non-existent C:\Users\fake\Desktop path -> recovers to real Desktop!
        res = a.file_manager.create_folder("RecoveredFolder", location=r"C:\Users\nonexistent_user\Desktop")
        assert res["ok"] is True
        assert (real_redirected_desktop / "RecoveredFolder").exists()

        # Test 13: Desktop lo Hari folder create cheyyi
        t13 = a.handle_user_message("Desktop lo Hari folder create cheyyi.")
        assert t13.status == TaskStatus.COMPLETED
        assert (real_redirected_desktop / "Hari").exists()

        # Test 14: Create folder without explicit location -> default Desktop, then "Open it."
        t14a = a.handle_user_message("Create Raju folder.")
        assert t14a.status == TaskStatus.COMPLETED
        raju_dir = real_redirected_desktop / "Raju"
        assert raju_dir.exists()

        t14b = a.handle_user_message("Open it.")
        assert t14b.status == TaskStatus.COMPLETED
        mock_startfile.assert_called_with(str(raju_dir))


def test_folder_already_exists_and_file_overwrite_protection(tmp_path: Path):
    fake_desktop = tmp_path / "Desktop"
    fake_desktop.mkdir()
    with patch("tools.locations.get_known_folder", side_effect=lambda name: fake_desktop if name == "desktop" else tmp_path / name), \
         patch("tools.file_manager.get_known_folder", side_effect=lambda name: fake_desktop if name == "desktop" else tmp_path / name):
        a = _make_assistant(tmp_path, fake_desktop)

        # Existing folder does not crash/error unnecessarily
        a.handle_user_message("Create a folder named Hari on Desktop.")
        t_dup = a.handle_user_message("Create a folder named Hari on Desktop.")
        assert t_dup.status == TaskStatus.COMPLETED
        assert "already" in t_dup.spoken_response.lower()

        # Existing file never overwritten silently
        a.handle_user_message("Create a new file named Notes on Desktop.")
        a.permissions.set_confirmation_callback(lambda req: PermissionDecision(approved=False, reason="Do not overwrite"))
        t_ov = a.handle_user_message("Create a new file named Notes on Desktop.")
        assert t_ov.status == TaskStatus.FAILED
        assert "already exists" in t_ov.final_response.lower()
