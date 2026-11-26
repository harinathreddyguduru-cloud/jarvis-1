"""End-to-end tests of JarvisAssistant orchestration, stop command, clarification, and tool verification."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

from config.settings import SettingsManager
from core.assistant import JarvisAssistant
from core.task_manager import TaskStatus


def test_stop_command_cancels_active_task(tmp_path: Path):
    sm = SettingsManager(user_config_path=tmp_path / "cfg.json")
    sm.set("app.data_dir", str(tmp_path / "data"), persist=False)
    assistant = JarvisAssistant(settings=sm)

    active = assistant.task_manager.create_task("Long running job")
    active.status = TaskStatus.RUNNING
    assistant.task_manager.update_task(active)

    res = assistant.handle_user_message("Jarvis stop")
    assert active.is_cancelled
    assert res.status == TaskStatus.COMPLETED
    assert "stopped" in res.final_response.lower()


def test_ambiguous_command_triggers_clarify_status(tmp_path: Path):
    sm = SettingsManager(user_config_path=tmp_path / "cfg.json")
    sm.set("app.data_dir", str(tmp_path / "data"), persist=False)
    assistant = JarvisAssistant(settings=sm)

    assistant.model_manager.resolve_model = MagicMock(return_value="qwen3:4b")
    assistant.model_manager.prepare_model = MagicMock()
    assistant.model_manager.client.chat = MagicMock(
        return_value='{"type": "clarify", "reply": "Ee file delete cheyyali? Exact filename cheppagalara?", "steps": []}'
    )

    task = assistant.handle_user_message("Adhi remove cheyyi")
    assert task.status == TaskStatus.WAITING_INPUT
    assert "name" in task.final_response.lower() or "filename" in task.final_response.lower()


def test_multi_step_plan_executes_real_tools_and_verifies(tmp_path: Path):
    sm = SettingsManager(user_config_path=tmp_path / "cfg.json")
    sm.set("app.data_dir", str(tmp_path / "data"), persist=False)
    assistant = JarvisAssistant(settings=sm)

    assistant.model_manager.resolve_model = MagicMock(return_value="qwen3:4b")
    assistant.model_manager.prepare_model = MagicMock()
    assistant.model_manager.client.chat = MagicMock(
        side_effect=[
            '{"type": "plan", "reply": "Sure, reminder save చేస్తున్నాను.", "steps": ['
            '{"title": "Save reminder", "tool": "reminder_add", "args": {"title": "Finish Python project", "due_text": "repu morning"}},'
            '{"title": "Check system info", "tool": "system_info", "args": {}}'
            ']}',
            "Reminder save చేశాను మరియు system status check చేశాను.",
        ]
    )

    task = assistant.handle_user_message("Repu morning reminder petti system info chudu")
    assert task.status == TaskStatus.COMPLETED
    assert len(task.steps) == 2
    assert all(s.status.value == "done" for s in task.steps)
    assert len(assistant.reminders.list_reminders("pending")) == 1
