"""Tests A-E for continuous agent architecture, app reuse, Explorer & browser sessions, and voice continuity."""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import MagicMock, patch

from PySide6.QtWidgets import QApplication

from automation.application_control import AppLaunchResult
from automation.browser_control import BrowserActionResult, SearchHit
from config.settings import SettingsManager
from core.assistant import JarvisAssistant
from core.permissions import PermissionDecision
from core.task_manager import StepStatus, TaskStatus
from ui.task_panel import TaskPanel
from voice.voice_controller import VoiceController


def test_a_file_explorer_continuous_window_reuse_and_back(tmp_path: Path):
    sm = SettingsManager(user_config_path=tmp_path / "cfg.json")
    sm.set("app.data_dir", str(tmp_path / "data"), persist=False)
    assistant = JarvisAssistant(settings=sm)

    pic_dir = tmp_path / "Pictures"
    dl_dir = tmp_path / "Downloads"
    pic_dir.mkdir()
    dl_dir.mkdir()

    def _fake_known(name: str) -> Path:
        return {"pictures": pic_dir, "downloads": dl_dir, "desktop": tmp_path}.get(name.lower(), tmp_path)

    win_calls: list[tuple[str, bool]] = []

    def _fake_open_or_nav(target_path, new_window: bool = False):
        p = str(target_path)
        reused = bool(assistant.apps.explorer.active_hwnd) and not new_window
        if not assistant.apps.explorer.active_hwnd or new_window:
            assistant.apps.explorer.active_hwnd = 101 if not new_window else 202
        if assistant.apps.explorer.last_folder and assistant.apps.explorer.last_folder != p:
            assistant.apps.explorer.history.append(assistant.apps.explorer.last_folder)
        assistant.apps.explorer.last_folder = p
        win_calls.append((p, new_window))
        return {"ok": True, "reused": reused, "hwnd": assistant.apps.explorer.active_hwnd, "path": p, "message": f"Navigated to {p}"}

    with patch("tools.locations.get_known_folder", side_effect=_fake_known), patch(
        "automation.application_control.resolve_system_app"
    ) as mock_sys, patch.object(assistant.apps, "open_system_app") as mock_open_sys, patch.object(
        assistant.apps.explorer, "open_or_navigate", side_effect=_fake_open_or_nav
    ), patch.object(
        assistant.apps.explorer, "go_back", return_value={"ok": True, "path": str(pic_dir), "message": f"Back to {pic_dir}"}
    ), patch.object(
        assistant.apps.explorer,
        "get_open_windows",
        side_effect=lambda: (
            [type("EW", (), {"hwnd": assistant.apps.explorer.active_hwnd, "path": assistant.apps.explorer.last_folder, "title": "Explorer", "selected_paths": []})()]
            if assistant.apps.explorer.active_hwnd
            else []
        ),
    ):
        from automation.system_apps import resolve_system_app as real_resolve
        mock_sys.side_effect = real_resolve
        mock_open_sys.return_value = AppLaunchResult(ok=True, message="Opened File Explorer", target="explorer.exe")

        # 1. Open File Explorer
        t1 = assistant.handle_user_message("Open File Explorer.")
        assert t1.status == TaskStatus.COMPLETED
        assistant.apps.explorer.active_hwnd = 101

        # 2. Open Pictures -> reuses SAME Explorer window & continues SAME task!
        t2 = assistant.handle_user_message("Open Pictures.")
        assert t2.task_id == t1.task_id
        assert win_calls[-1] == (str(pic_dir), False)

        # 3. Go to Downloads -> reuses SAME Explorer window & continues SAME task!
        t3 = assistant.handle_user_message("Go to Downloads.")
        assert t3.task_id == t1.task_id
        assert win_calls[-1] == (str(dl_dir), False)

        # 4. Go back -> stays in SAME Explorer session & goes back!
        t4 = assistant.handle_user_message("Go back.")
        assert t4.task_id == t1.task_id
        assert len(t4.steps) == 4
        assert all(s.status == StepStatus.DONE for s in t4.steps)


def test_b_youtube_browser_session_continuity_without_duplicate_tabs(tmp_path: Path):
    sm = SettingsManager(user_config_path=tmp_path / "cfg.json")
    sm.set("app.data_dir", str(tmp_path / "data"), persist=False)
    assistant = JarvisAssistant(settings=sm)

    live_browser_state = {"open": False, "browser": "", "hwnd": 0, "title": "", "url": "", "site": "", "tabs": []}

    def _fake_observe(preferred_browser="", inspect_uia=True):
        return dict(live_browser_state)

    def _fake_open_url(url="", browser="", new_tab=False, new_window=False):
        live_browser_state.update(
            open=True,
            browser=browser or "brave",
            hwnd=505,
            title="YouTube",
            url=url,
            site="youtube" if "youtube" in url else "web",
            tabs=["YouTube"],
        )
        assistant.browser.active_browser = browser or "brave"
        assistant.browser.active_hwnd = 505
        assistant.browser.active_url = url
        assistant.browser.active_site = live_browser_state["site"]
        return BrowserActionResult(ok=True, browser=browser or "brave", final_url=url, site=assistant.browser.active_site, reused=(not new_window), message=f"Opened {url}")

    search_calls: list[tuple[str, str, bool]] = []

    def _fake_search(query="", browser="", site_hint="", max_results=5, open_in_visible_browser=True, new_tab=False):
        used_site = site_hint or live_browser_state["site"] or "brave"
        search_calls.append((query, used_site, new_tab))
        hits = [
            SearchHit(title="Avengers: Doomsday | Official Trailer", url="https://www.youtube.com/watch?v=abc123"),
            SearchHit(title="Second Trailer", url="https://www.youtube.com/watch?v=xyz789"),
        ]
        assistant.browser.last_hits = hits
        assistant.browser.active_site = used_site
        live_browser_state["site"] = used_site
        live_browser_state["title"] = f"{query} - {used_site.title()}"
        return BrowserActionResult(ok=True, browser="brave", final_url=hits[0].url, hits=hits, site=used_site, reused=True, message=f"Searched {used_site} for {query}")

    with patch.object(assistant.browser, "observe_live_state", side_effect=_fake_observe), patch.object(
        assistant.browser, "open_url", side_effect=_fake_open_url
    ), patch.object(
        assistant.browser, "search_web", side_effect=_fake_search
    ), patch.object(
        assistant.session.explorer, "get_open_windows", return_value=[]
    ):
        # 1. Open Brave and open YouTube
        t1 = assistant.handle_user_message("Open Brave and open YouTube.")
        assert t1.status == TaskStatus.COMPLETED
        assert assistant.browser.active_site == "youtube"

        # 2. Search inside active YouTube session (NOT generic Google search, NOT new tab!)
        t2 = assistant.handle_user_message("Search for Doomsday trailer.")
        assert t2.task_id == t1.task_id
        assert search_calls[-1] == ("doomsday trailer", "youtube", False)

        # 3. Open the first video -> opens first YouTube hit in same tab!
        t3 = assistant.handle_user_message("Open the first video.")
        assert t3.task_id == t1.task_id
        assert t3.steps[-1].tool == "browser_select_result"
        assert t3.steps[-1].args["index"] == 1
        assert t3.steps[-1].args["new_tab"] is False

        # 4. Find another trailer -> continues inside YouTube session!
        t4 = assistant.handle_user_message("Find another trailer.")
        assert t4.task_id == t1.task_id
        assert search_calls[-1][1] == "youtube"

        # 5. Search Google explicitly -> switches to google while keeping same Brave window!
        t5 = assistant.handle_user_message("Search Google for the director.")
        assert t5.task_id == t1.task_id
        assert search_calls[-1][1] == "google"
        assert len(t5.steps) == 5


def test_c_contextual_folder_file_creation_and_open_chain(tmp_path: Path):
    sm = SettingsManager(user_config_path=tmp_path / "cfg.json")
    sm.set("app.data_dir", str(tmp_path / "data"), persist=False)
    sm.set("security.allowed_search_roots", [str(tmp_path)], persist=False)
    assistant = JarvisAssistant(settings=sm)

    opened_paths: list[str] = []

    with patch("tools.locations.get_known_folder", return_value=tmp_path), patch(
        "tools.file_manager.get_known_folder", return_value=tmp_path
    ), patch.object(
        assistant.apps, "open_folder", side_effect=lambda p, new_window=False: (opened_paths.append(str(p)), AppLaunchResult(ok=True, message=f"Opened {p}", target=str(tmp_path / "Test Project")))[1]
    ), patch.object(
        assistant.apps, "open_file", side_effect=lambda p: (opened_paths.append(str(p)), AppLaunchResult(ok=True, message=f"Opened {p}", target=str(p)))[1]
    ), patch.object(
        assistant.session, "refresh_from_os", side_effect=lambda inspect_browser_uia=True: assistant.session.state
    ):
        # 1. Create folder Test Project
        t1 = assistant.handle_user_message("Create a folder on Desktop called Test Project.")
        proj_dir = tmp_path / "Test Project"
        assert proj_dir.exists()

        # 2. "Open it." -> resolves Test Project
        t2 = assistant.handle_user_message("Open it.")
        assert t2.task_id == t1.task_id
        assert any("Test Project" in p for p in opened_paths)

        # 3. "Create a text file inside it." -> creates notes.txt inside Test Project!
        t3 = assistant.handle_user_message("Create a text file inside it.")
        assert t3.task_id == t1.task_id
        note_file = proj_dir / "notes.txt"
        assert note_file.exists()

        # 4. "Open that file." -> opens notes.txt!
        t4 = assistant.handle_user_message("Open that file.")
        assert t4.task_id == t1.task_id
        assert any(Path(p) == note_file for p in opened_paths)


def test_d_and_e_manual_browser_observation_voice_continuity_and_task_panel(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("JARVIS_MUTE_CHIMES", "1")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])

    sm = SettingsManager(user_config_path=tmp_path / "cfg.json")
    sm.set("app.data_dir", str(tmp_path / "data"), persist=False)
    assistant = JarvisAssistant(settings=sm)
    panel = TaskPanel()
    assistant.task_manager.subscribe(panel.update_task)

    # Test D: User manually opened Brave & navigated to YouTube (JARVIS never launched it!)
    manual_obs = {
        "open": True,
        "browser": "brave",
        "hwnd": 999,
        "title": "YouTube",
        "url": "https://www.youtube.com",
        "site": "youtube",
        "tabs": ["YouTube"],
    }
    navigated: list[tuple[int, str, bool]] = []

    with patch.object(assistant.browser, "observe_live_state", return_value=manual_obs), patch.object(
        assistant.browser, "_navigate_in_existing_window", side_effect=lambda hwnd, u, new_tab=False: (navigated.append((hwnd, u, new_tab)), True)[1]
    ), patch.object(
        assistant.browser, "check_internet", return_value=True
    ), patch.object(
        assistant.browser, "_fetch_youtube_hits", return_value=[SearchHit(title="Trailer 1", url="https://www.youtube.com/watch?v=test1")]
    ), patch.object(
        assistant.session.explorer, "get_open_windows", return_value=[]
    ):
        # VoiceController uses the EXACT same continuous SessionEngine & TaskManager!
        vc = VoiceController(assistant)
        with patch.object(assistant.tts, "speak"):
            vc.start(start_mic_stream=False)
            assert vc.handle_recognized_text("Search for Avengers trailer.", from_voice=True) is True
            # Reused existing manual HWND 999 and searched YouTube without new tab!
            assert navigated and navigated[0][0] == 999
            assert "youtube.com/results" in navigated[0][1]
            assert navigated[0][2] is False

            # Follow-up in same voice session -> continues active task without re-running step 1!
            t_before = assistant.task_manager.get_active_task()
            assert vc.handle_recognized_text("Open the first video.", from_voice=True) is True
            t_after = assistant.task_manager.get_active_task()
            assert t_after is not None and t_before is not None
            assert t_after.task_id == t_before.task_id
            assert len(t_after.steps) == 2
            assert all(s.status == StepStatus.DONE for s in t_after.steps)
            vc.stop()

    assert "youtube" in panel.session_lbl.text().lower() or "brave" in panel.session_lbl.text().lower()
    assert panel.steps_list.count() == 2
    assert app is not None
