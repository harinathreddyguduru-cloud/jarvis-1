"""Phase 2.5 regression & stabilization tests covering concurrency, lifecycle, OS safety, and fixes."""

from __future__ import annotations

import ctypes
import os
import threading
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PySide6.QtWidgets import QApplication

from automation.keyboard_mouse import _INPUT, _MOUSEINPUT, VK_MAP
from automation.system_apps import resolve_settings_section
from config.settings import SettingsManager, resolve_path_token
from core.assistant import JarvisAssistant
from core.context_budget import ContextBudgetManager, clip_text
from core.context_manager import ContextTracker
from core.gpu_manager import GpuManager, GpuSnapshot
from core.intent import parse_structured_intent
from core.permissions import TOOL_RISK_MAP, PermissionManager, RiskLevel
from core.task_manager import JarvisTask, TaskManager, TaskStatus
from memory.database import Database
from tools.file_manager import FileManagerTool
from tools.file_search import FileSearchTool
from tools.registry_manager import RegistryManager
from tools.reminders import parse_due_datetime
from ui.main_window import MainWindow
from ui.task_panel import TaskPanel
from voice.speech_recognition import SpeechRecognizer
from voice.voice_controller import VoiceController, VoiceState


def test_database_concurrent_connections_foreign_keys_and_index(tmp_path: Path):
    db = Database(tmp_path / "jarvis.db")
    with db.connect() as conn:
        fk = conn.execute("PRAGMA foreign_keys").fetchone()[0]
        assert fk == 1
        idxs = {row[1] for row in conn.execute("PRAGMA index_list('conversations')").fetchall()}
        assert "idx_conversations_session_id" in idxs

    errors: list[Exception] = []

    def _writer(worker_id: int) -> None:
        try:
            for i in range(10):
                with db.connect() as conn:
                    conn.execute(
                        "INSERT INTO conversations (session_id, role, content, created_at) VALUES (?, ?, ?, ?)",
                        (f"sess-{worker_id}", "user", f"msg-{i}", "2026-12-01T00:00:00"),
                    )
                    conn.execute(
                        "SELECT id FROM conversations WHERE session_id = ?",
                        (f"sess-{worker_id}",),
                    ).fetchall()
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=_writer, args=(w,)) for w in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5)
    assert errors == []
    with db.connect() as conn:
        assert len(conn.execute("SELECT id FROM conversations").fetchall()) == 40


def test_settings_atomic_save_and_case_insensitive_tokens(tmp_path: Path):
    cfg = tmp_path / "user_config.json"
    sm = SettingsManager(user_config_path=cfg)
    sm.set("voice.tts_enabled", False, persist=True)
    reloaded = SettingsManager(user_config_path=cfg)
    assert reloaded.get("voice.tts_enabled") is False
    assert resolve_path_token("Desktop") == resolve_path_token("desktop")
    assert resolve_path_token("videos").name.lower() == "videos"
    assert resolve_path_token("music").name.lower() == "music"


def test_gpu_manager_sticky_cpu_fallback_and_cpu_label_reporting(tmp_path: Path):
    sm = SettingsManager(user_config_path=tmp_path / "cfg.json")
    with patch.object(
        GpuManager,
        "probe_startup",
        lambda self: setattr(
            self,
            "_snapshot",
            GpuSnapshot(
                gpu_present=True,
                gpu_name="Fake RTX 3050",
                ollama_device="GPU",
                stt_device="GPU (CUDA)",
                ctranslate2_cuda_count=1,
                cublas_available=True,
            ),
        ),
    ):
        gm = GpuManager(sm)
    assert gm.should_use_gpu("ollama") is True
    gm.report_fallback("ollama", "OOM", "cuda malloc failed")
    assert gm.should_use_gpu("ollama") is False

    gm.report_gpu_success("ollama", "100% CPU")
    assert gm._snapshot.active_device == "CPU"


def test_task_manager_cancel_preserves_terminal_and_caps_history():
    tm = TaskManager()
    t_done = tm.create_task("done task")
    t_done.status = TaskStatus.COMPLETED
    t_done.cancel()
    assert t_done.is_cancelled is False
    assert t_done.status == TaskStatus.COMPLETED

    t_bg = tm.create_task("chat task", set_active=False)
    assert tm.get_active_task() is not None
    assert tm.get_active_task().task_id == t_done.task_id
    assert t_bg.task_id != t_done.task_id

    for idx in range(110):
        tm.create_task(f"task-{idx}")
    assert len(tm.list_recent(200)) <= 100


def test_context_budget_clip_small_and_hard_clamp():
    assert len(clip_text("abcdefghijklmnopqrstuvwxyz012345", 10)) <= 10
    cbm = ContextBudgetManager(max_context_tokens=1800, output_reserve=512)
    bp = cbm.build_messages(
        system_prompt="System " * 120,
        user_turn="Final question " * 30,
        working_memory_text="WM " * 100,
        recent_history=[{"role": "user", "content": "hello " * 60} for _ in range(8)],
    )
    assert bp.estimated_tokens <= bp.budget_limit


def test_permissions_protected_blocks_and_risk_map(tmp_path: Path):
    sm = SettingsManager(user_config_path=tmp_path / "cfg.json")
    pm = PermissionManager(sm)
    assert TOOL_RISK_MAP["open_item"] == RiskLevel.LOW
    assert TOOL_RISK_MAP["file_delete_candidates"] == RiskLevel.HIGH

    dec = pm.check_and_confirm("file_copy", "Copy to Windows", affected_paths=[r"C:\Windows\System32\evil.dll"])
    assert dec.approved is False
    assert "protected" in dec.reason.lower()


def test_intent_routing_regressions_phase25(tmp_path: Path):
    ctx = ContextTracker(Database(tmp_path / "ctx.db"))
    parsed_del = parse_structured_intent("test.py delete cheyyi", ctx)
    assert parsed_del.action == "delete_item"

    parsed_folder = parse_structured_intent("create a folder for this file", ctx)
    assert parsed_folder.action == "create_folder"

    # Non-level numbers must not be parsed as numeric volume % without %/preposition
    parsed_non_vol = parse_structured_intent("increase volume 2 times", ctx)
    assert parsed_non_vol.action == "system_setting_set"
    assert parsed_non_vol.steps[0].args["value"] == "up"

    parsed_vol = parse_structured_intent("set volume to 45%", ctx)
    assert parsed_vol.action == "system_setting_set"
    assert parsed_vol.steps[0].args["setting"] == "volume"
    assert parsed_vol.steps[0].args["value"] == "45"


def test_file_manager_dir_collision_and_folder_rename_move(tmp_path: Path):
    sm = SettingsManager(user_config_path=tmp_path / "cfg.json")
    sm.set("security.auto_approve_low_risk", True, persist=False)
    sm.set("security.confirm_medium_risk", False, persist=False)
    pm = PermissionManager(sm)
    fm = FileManagerTool(sm, pm)

    (tmp_path / "MyDir.txt").mkdir()
    res_coll = fm.create_file("MyDir.txt", location="current", current_dir=tmp_path)
    assert res_coll["ok"] is False
    assert "folder" in res_coll["message"].lower()

    (tmp_path / "MyDir").mkdir()
    ok_ren, _ = fm.rename_file(str(tmp_path / "MyDir"), "RenamedDir")
    assert ok_ren is True
    assert (tmp_path / "RenamedDir").is_dir()

    target_parent = tmp_path / "dest"
    target_parent.mkdir()
    ok_mv, _ = fm.move_file(str(tmp_path / "RenamedDir"), str(target_parent))
    assert ok_mv is True
    assert (target_parent / "RenamedDir").is_dir()


def test_file_search_decimal_not_treated_as_extension(tmp_path: Path):
    sm = SettingsManager(user_config_path=tmp_path / "cfg.json")
    pm = PermissionManager(sm)
    fs = FileSearchTool(sm, pm)
    f = tmp_path / "release 1.2 notes.txt"
    f.write_text("ok", encoding="utf-8")
    matches = fs.search(query="release 1.2", folder=str(tmp_path))
    assert any(m.path == str(f.resolve()) for m in matches)


def test_keyboard_mouse_input_struct_size_64bit():
    if ctypes.sizeof(ctypes.c_void_p) == 8:
        assert ctypes.sizeof(_INPUT) == 40
    assert ctypes.sizeof(_INPUT) >= ctypes.sizeof(_MOUSEINPUT)
    assert "enter" in VK_MAP and "win" in VK_MAP


def test_registry_rejects_invalid_value_type(tmp_path: Path):
    sm = SettingsManager(user_config_path=tmp_path / "cfg.json")
    sm.set("security.confirm_high_risk", False, persist=False)
    pm = PermissionManager(sm)
    reg = RegistryManager(sm, pm)
    res = reg.modify_value(r"HKCU\Software\JARVIS_Test", "Key", "Val", value_type="REG_BOGUS")
    assert res.ok is False
    assert "unsupported" in res.summary.lower()


def test_reminder_time_parsing_rejects_plain_counts():
    now = datetime(2026, 12, 1, 10, 0)
    dt_plain = parse_due_datetime("Buy 2 apples", now=now)
    assert dt_plain == datetime(2026, 12, 1, 11, 0)  # Default +1h, NOT 02:00!
    dt_explicit = parse_due_datetime("Call mom at 6 PM", now=now)
    assert dt_explicit.hour == 18 and dt_explicit.minute == 0


def test_system_apps_word_boundary_settings_match():
    assert resolve_settings_section("resound check") is None
    assert resolve_settings_section("open sound settings") == ("Sound Settings", "ms-settings:sound")


def test_main_window_clean_close_and_tts_state_sync(tmp_path: Path):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])

    sm = SettingsManager(user_config_path=tmp_path / "cfg.json")
    sm.set("app.data_dir", str(tmp_path / "data"), persist=False)
    sm.set("voice.tts_enabled", False, persist=False)
    assistant = JarvisAssistant(settings=sm)
    win = MainWindow(assistant=assistant)

    assert win.chat_panel.tts_btn.isChecked() is False
    assert "OFF" in win.chat_panel.tts_btn.text()

    win.close()
    assert win._closing is True
    assert not win._telemetry_timer.isActive()
    assert not win.dashboard._clock_timer.isActive()
    assert not win.dashboard.core_ring._timer.isActive()
    assert win.voice_controller._worker_thread is None
    assert app is not None


def test_voice_controller_muted_preserved_and_task_panel_history_updates(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("JARVIS_MUTE_CHIMES", "1")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])

    sm = SettingsManager(user_config_path=tmp_path / "cfg.json")
    sm.set("app.data_dir", str(tmp_path / "data"), persist=False)
    assistant = JarvisAssistant(settings=sm)
    vc = VoiceController(assistant)
    vc.start(start_mic_stream=False)
    vc.set_muted(True)
    assert vc.state == VoiceState.MUTED

    vc.go_to_sleep(speak_confirmation=False)
    assert vc.state == VoiceState.MUTED
    vc.resume_after_ptt(np.array([], dtype=np.float32))
    assert vc.state == VoiceState.MUTED
    vc.stop()

    sr = SpeechRecognizer(sm)
    bad = sr.transcribe(np.ones(4000, dtype=np.float32), sample_rate=0)
    assert bad.ok is False

    panel = TaskPanel()
    t = JarvisTask(user_request="Create test report")
    t.status = TaskStatus.FAILED
    panel.update_task(t)
    assert panel.history_list.count() == 1
    assert "Failed" in panel.history_list.item(0).text()

    t.status = TaskStatus.COMPLETED
    panel.update_task(t)
    assert panel.history_list.count() == 1
    assert "Completed" in panel.history_list.item(0).text()
    assert app is not None
