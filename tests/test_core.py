"""Tests for config, permissions, verification, SQLite memory, and reminders."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from config.settings import SettingsManager
from core.permissions import PermissionDecision, PermissionManager, RiskLevel
from core.task_manager import TaskManager, TaskStatus
from core.verification import verify_command_exit, verify_file_exists, verify_file_removed
from memory.conversation_manager import ConversationManager
from memory.database import Database
from memory.memory_manager import MemoryManager
from tools.reminders import ReminderManager, parse_due_datetime


def test_settings_and_paths(tmp_path: Path):
    user_cfg = tmp_path / "user_config.json"
    sm = SettingsManager(user_config_path=user_cfg)
    assert sm.get("browser.preferred") == "brave"
    sm.set("browser.preferred", "edge")
    sm2 = SettingsManager(user_config_path=user_cfg)
    assert sm2.get("browser.preferred") == "edge"


def test_permissions_risk_and_system_block(tmp_path: Path):
    sm = SettingsManager(user_config_path=tmp_path / "u.json")
    pm = PermissionManager(sm)

    # Low risk auto-approved
    d_low = pm.check_and_confirm("web_search", "Search AI news")
    assert d_low.approved

    # High risk denied without callback
    d_high = pm.check_and_confirm("file_delete", "Delete temp file", affected_paths=[str(tmp_path / "a.tmp")])
    assert not d_high.approved

    # Protected Windows folder always blocked
    d_sys = pm.check_and_confirm("file_delete", "Delete sys", affected_paths=[r"C:\Windows\System32\notepad.exe"])
    assert not d_sys.approved
    assert "Blocked protected system path" in d_sys.reason

    # Callback approval works for non-system paths
    pm.set_confirmation_callback(lambda req: PermissionDecision(approved=(req.risk_level == RiskLevel.MEDIUM)))
    assert pm.check_and_confirm("file_move", "Move file", affected_paths=[str(tmp_path / "a.txt")]).approved
    assert not pm.check_and_confirm("file_delete", "Delete file", affected_paths=[str(tmp_path / "a.txt")]).approved


def test_verification_helpers(tmp_path: Path):
    f = tmp_path / "sample.txt"
    assert not verify_file_exists(f).ok
    f.write_text("hello jarvis", encoding="utf-8")
    assert verify_file_exists(f, min_bytes=5).ok
    f.unlink()
    assert verify_file_removed(f).ok
    assert verify_command_exit(0).ok
    assert not verify_command_exit(1, "", "boom").ok


def test_memory_and_sensitive_guard(tmp_path: Path):
    db = Database(tmp_path / "jarvis_test.db")
    mem = MemoryManager(db)
    conv = ConversationManager(db)

    # Sensitive text rejected unless confirmed
    ok, _, msg = mem.add_memory("My bank password is 1234", category="secret")
    assert not ok
    assert "sensitive" in msg.lower()

    ok2, mid, _ = mem.add_memory("User prefers Brave browser", category="preference", tags="browser")
    assert ok2 and mid is not None
    found = mem.search_memories("Brave")
    assert len(found) == 1
    assert mem.update_memory(mid, "User strongly prefers Brave browser")
    assert "strongly" in mem.search_memories("Brave")[0].content
    assert mem.delete_memory(mid)
    assert len(mem.search_memories("Brave")) == 0

    conv.add_message("user", "Brave open cheyyi", language="roman_telugu_mix")
    conv.add_message("assistant", "Sure, Brave open చేస్తున్నాను.", language="telugu_english_mix")
    assert len(conv.get_recent_messages()) == 2


def test_reminders_and_telugu_time_parsing(tmp_path: Path):
    db = Database(tmp_path / "rem.db")
    rm = ReminderManager(db)

    base = datetime(2026, 11, 26, 10, 0)
    dt_repu = parse_due_datetime("repu morning", now=base)
    assert dt_repu.day == 27 and dt_repu.hour == 9

    dt_pm = parse_due_datetime("at 6 PM", now=base)
    assert dt_pm.day == 26 and dt_pm.hour == 18

    ok, rem, _ = rm.add_reminder("Finish JARVIS project", "2020-01-01 09:00")
    assert ok and rem is not None
    due = rm.pop_due_reminders(now=datetime(2026, 11, 26, 10, 0))
    assert len(due) == 1 and due[0].id == rem.id
    assert rm.complete_reminder(rem.id)
    assert len(rm.list_reminders("completed")) == 1


def test_task_manager_cancellation():
    tm = TaskManager()
    t = tm.create_task("Long task")
    t.status = TaskStatus.RUNNING
    tm.update_task(t)
    cancelled = tm.cancel_active_task()
    assert cancelled is not None and cancelled.is_cancelled
    assert cancelled.status == TaskStatus.CANCELLED
