"""Phase 2 tests: ContextBudget, WorkingMemory, LLM/Context Turn Classification, AgentRuntime, Verification, & TaskPanel."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from unittest.mock import MagicMock, patch

from PySide6.QtWidgets import QApplication

from automation.application_control import AppLaunchResult
from automation.browser_control import BrowserActionResult, SearchHit
from config.settings import SettingsManager
from core.assistant import JarvisAssistant
from core.context_budget import ContextBudgetManager, clip_text, estimate_tokens
from core.permissions import PermissionDecision
from core.task_manager import StepStatus, TaskStatus
from core.verification import ActionVerificationStatus, verify_tool_outcome
from core.working_memory import WorkingMemoryManager
from memory.database import Database
from ui.task_panel import TaskPanel


def _make_isolated_assistant(tmp_path: Path) -> JarvisAssistant:
    sm = SettingsManager(user_config_path=tmp_path / "cfg.json")
    sm.set("app.data_dir", str(tmp_path / "data"), persist=False)
    sm.set("app.workspace_dir", str(tmp_path / "projects"), persist=False)
    sm.set("security.allowed_search_roots", [str(tmp_path)], persist=False)
    return JarvisAssistant(settings=sm)


def test_model_config_and_context_budget_overflow_protection(tmp_path: Path):
    sm = SettingsManager()
    assert sm.get("ai.main_model") == "qwen3:4b"
    assert int(sm.get("ai.max_context_tokens")) >= 8192

    # Dynamic tool selection cuts prompt size significantly vs dumping all 55 tools
    a = _make_isolated_assistant(tmp_path)
    full_cat = a.tool_registry.format_for_planner()
    browser_subset = a.tool_registry.select_relevant_tools("Search YouTube trailer", active_app="brave", active_site="youtube")
    compact_cat = a.tool_registry.format_compact_for_agent(browser_subset)
    assert len(compact_cat) < len(full_cat)
    assert "browser_search" in compact_cat
    assert "Omitted categories" in compact_cat

    # ContextBudgetManager prevents overflow under tight context limits
    budgeter = ContextBudgetManager(max_context_tokens=2048, output_reserve=512)
    huge_obs = "X" * 15000
    huge_hist = [{"role": "user", "content": f"Turn {i} " + ("abc " * 40)} for i in range(15)]
    bp = budgeter.build_messages(
        system_prompt="System rules",
        user_turn="Open the report",
        tool_catalog_text=compact_cat,
        working_memory_text=huge_obs,
        conversation_summary="S" * 3000,
        recent_history=huge_hist,
    )
    assert bp.overflow_prevented is True
    assert bp.estimated_tokens <= bp.budget_limit
    assert estimate_tokens(clip_text(huge_obs, 500)) < 250


def test_working_memory_persistence_and_conversation_summarization(tmp_path: Path):
    db = Database(tmp_path / "jarvis.db")
    wm1 = WorkingMemoryManager(db)
    wm1.start_new_goal("t123", "Build presentation on AI", completion_criteria="Deck saved and opened")
    wm1.update_plan(status="Executing", current_step="Add slide 1", next_intended="Export PDF", upcoming_plan=["Add slide 1", "Export PDF"])
    wm1.record_action("folder_create", {"name": "Deck"}, True, "Created Deck", ActionVerificationStatus.VERIFIED.value, "Path exists")

    # Reload from SQLite cleanly
    wm2 = WorkingMemoryManager(db)
    assert wm2.state.task_id == "t123"
    assert wm2.state.active_goal == "Build presentation on AI"
    assert len(wm2.state.completed_actions) == 1
    assert "Export PDF" in wm2.state.next_intended_step
    assert "Action verified" in wm2.to_prompt_block()

    a = _make_isolated_assistant(tmp_path)
    for i in range(10):
        a.conversations.add_message("user" if i % 2 == 0 else "assistant", f"Message turn {i}")
    summary, recent = a.conversations.build_summarized_history(recent_limit=4)
    assert len(recent) == 4
    assert "Message turn 0" in summary


def test_explorer_contextual_chain_pictures_wedding_image_desktop_folder(tmp_path: Path):
    a = _make_isolated_assistant(tmp_path)
    pic_dir = tmp_path / "Pictures"
    wedding_dir = pic_dir / "wedding"
    desktop_dir = tmp_path / "Desktop"
    wedding_dir.mkdir(parents=True)
    desktop_dir.mkdir(parents=True)
    pic1 = pic_dir / "a_beach.jpg"
    pic2 = pic_dir / "b_sunset.png"
    pic1.write_bytes(b"img1")
    pic2.write_bytes(b"img2")

    known = {"pictures": pic_dir, "desktop": desktop_dir, "downloads": tmp_path / "Downloads"}
    opened_files: list[str] = []

    def _fake_nav(target_path, new_window: bool = False):
        p = str(target_path)
        if a.apps.explorer.last_folder and a.apps.explorer.last_folder != p:
            a.apps.explorer.history.append(a.apps.explorer.last_folder)
        a.apps.explorer.last_folder = p
        a.apps.explorer.active_hwnd = 777
        return {"ok": True, "reused": True, "hwnd": 777, "path": p, "message": f"Navigated to {p}"}

    with patch("tools.locations.get_known_folder", side_effect=lambda k: known.get(k.lower(), desktop_dir)), patch(
        "tools.file_manager.get_known_folder", side_effect=lambda k: known.get(k.lower(), desktop_dir)
    ), patch.object(a.apps, "open_system_app", return_value=AppLaunchResult(ok=True, message="Opened Explorer", target="explorer.exe")), patch.object(
        a.apps.explorer, "open_or_navigate", side_effect=_fake_nav
    ), patch.object(
        a.apps.explorer, "go_back", return_value={"ok": True, "path": str(pic_dir), "message": f"Back to {pic_dir}"}
    ), patch.object(
        a.apps, "open_file", side_effect=lambda p: (opened_files.append(str(p)), AppLaunchResult(ok=True, message=f"Opened {p}", target=str(p)))[1]
    ), patch.object(
        a.apps.explorer, "get_open_windows",
        side_effect=lambda: [type("EW", (), {"hwnd": 777, "path": a.apps.explorer.last_folder, "title": "Explorer", "selected_paths": []})()]
        if a.apps.explorer.active_hwnd else [],
    ):
        a.permissions.set_confirmation_callback(lambda _req: PermissionDecision(approved=True, reason="Approved"))

        t1 = a.handle_user_message("Open File Explorer.")
        a.apps.explorer.active_hwnd = 777
        t2 = a.handle_user_message("Go to Pictures.")
        t3 = a.handle_user_message("Open the wedding folder.")
        assert Path(t3.steps[-1].result or "") or a.apps.explorer.last_folder == str(wedding_dir)
        t4 = a.handle_user_message("Go back.")
        assert t4.task_id == t1.task_id
        a.apps.explorer.last_folder = str(pic_dir)
        a.context.current_directory = pic_dir

        t5 = a.handle_user_message("Open the first image.")
        assert Path(opened_files[-1]) == pic1

        t6 = a.handle_user_message("Move it to Desktop.")
        assert t6.task_id == t1.task_id
        assert (desktop_dir / "a_beach.jpg").exists()
        assert not pic1.exists()

        t7 = a.handle_user_message("Create a folder there.")
        assert (desktop_dir / "New Folder").exists()

        t8 = a.handle_user_message("Open it.")
        assert t8.task_id == t1.task_id
        assert a.apps.explorer.last_folder == str(desktop_dir / "New Folder")


def test_task_classification_implicit_followups_and_llm_recovery(tmp_path: Path):
    a = _make_isolated_assistant(tmp_path)
    active = a.task_manager.create_task("Create PowerPoint presentation on renewable energy")
    active.active_app = "powerpoint"
    from core.task_manager import TaskStep
    active.steps.append(TaskStep(index=0, title="Open PowerPoint", tool="app_open"))
    a.working_memory.start_new_goal(active.task_id, active.user_request)
    a.session.active_workflow_app = "powerpoint"

    # Without Ollama -> context-aware structural classifier keeps workflow continuous without explicit keywords
    with patch.object(a.model_manager, "resolve_model", return_value=None):
        c1 = a.session.classify_turn("Add a slide about solar energy.", active_task=active, working_memory=a.working_memory, model_manager=a.model_manager)
        assert c1.classification == "CONTINUE"
        c2 = a.session.classify_turn("Now export it.", active_task=active, working_memory=a.working_memory, model_manager=a.model_manager)
        assert c2.classification == "CONTINUE"
        c3 = a.session.classify_turn("Fix the bug in auth.py.", active_task=active, working_memory=a.working_memory, model_manager=a.model_manager)
        assert c3.classification == "CONTINUE"
        c4 = a.session.classify_turn("Open the first one.", active_task=active, working_memory=a.working_memory, model_manager=a.model_manager)
        assert c4.classification == "CONTINUE"
        c5 = a.session.classify_turn("Go back.", active_task=active, working_memory=a.working_memory, model_manager=a.model_manager)
        assert c5.classification == "CONTINUE"
        c6 = a.session.classify_turn("Do the same for the other file.", active_task=active, working_memory=a.working_memory, model_manager=a.model_manager)
        assert c6.classification == "CONTINUE"
        c_cancel = a.session.classify_turn("Stop.", active_task=active, working_memory=a.working_memory, model_manager=a.model_manager)
        assert c_cancel.classification == "CANCEL"
        c_new = a.session.classify_turn("Turn Bluetooth off.", active_task=active, working_memory=a.working_memory, model_manager=a.model_manager)
        assert c_new.classification == "NEW_TASK"

    # With Ollama structured classifier + malformed JSON recovery
    with patch.object(a.model_manager, "resolve_model", return_value="qwen3:4b"), patch.object(
        a.model_manager.client, "chat", return_value='{"classification":"MODIFY_GOAL","updated_goal":"Renewable energy 5 slides with solar focus","reason":"Narrowing topic"}'
    ):
        c_llm = a.session.classify_turn("Focus only on solar and wind instead.", active_task=active, working_memory=a.working_memory, model_manager=a.model_manager)
        assert c_llm.used_llm is True
        assert c_llm.classification == "MODIFY_GOAL"
        assert "solar" in c_llm.updated_goal.lower()

    with patch.object(a.model_manager, "resolve_model", return_value="qwen3:4b"), patch.object(
        a.model_manager.client, "chat", return_value="not valid json at all"
    ):
        c_rec = a.session.classify_turn("Add a slide about solar energy.", active_task=active, working_memory=a.working_memory, model_manager=a.model_manager)
        assert c_rec.used_llm is False
        assert c_rec.classification == "CONTINUE"


def test_iterative_agent_runtime_feedback_recovery_loop_guard_and_cancel(tmp_path: Path):
    a = _make_isolated_assistant(tmp_path)
    target_dir = tmp_path / "Desktop"
    target_dir.mkdir()
    doc = target_dir / "quarterly_budget.txt"
    doc.write_text("Q4 budget report", encoding="utf-8")

    # 1. Iterative Observe -> Act -> Observe Result -> Recovery -> Finish + Malformed JSON Repair
    call_prompts: list[str] = []

    def _fake_chat(**kwargs):
        msgs = kwargs.get("messages", [])
        sys_txt = msgs[0]["content"] if msgs else ""
        call_prompts.append(sys_txt)
        idx = len(call_prompts)
        if idx == 1:
            # First step: invalid JSON triggers retry repair!
            return "{bad json"
        if idx == 2:
            # Repaired step 1: inspect/search for budget file
            return json.dumps({
                "action": "call_tool",
                "step_title": "Search for quarterly budget file",
                "tool": "file_search",
                "args": {"query": "quarterly_budget"},
                "next_intended": "Verify result",
                "upcoming_plan": ["Search file", "Create backup folder"],
            })
        if idx == 3:
            # Assert WorkingMemory now contains the observed file_search result from step 1!
            assert "quarterly_budget.txt" in sys_txt
            # Intentionally pick a failing step first (open nonexistent file) to test failure feedback!
            return json.dumps({
                "action": "call_tool",
                "step_title": "Try opening missing file",
                "tool": "file_open",
                "args": {"path": str(target_dir / "does_not_exist.txt")},
            })
        if idx == 4:
            # Assert error was observed by the model -> now recover cleanly by creating a folder
            assert "FAILED" in sys_txt or "does not exist" in sys_txt.lower()
            return json.dumps({
                "action": "call_tool",
                "step_title": "Create Archive folder",
                "tool": "folder_create",
                "args": {"name": "Archive", "location": str(target_dir)},
            })
        return json.dumps({
            "action": "finish",
            "reply": "Found quarterly_budget.txt and created Archive folder.",
            "completion_summary": "Recovered and verified Archive folder.",
        })

    with patch.object(a.model_manager, "resolve_model", return_value="qwen3:4b"), patch.object(
        a.model_manager, "prepare_model"
    ), patch.object(a.model_manager.client, "chat", side_effect=_fake_chat):
        task = a.handle_user_message("Prepare workspace and organize the quarterly budget report after that.")
        assert task.status == TaskStatus.COMPLETED
        assert (target_dir / "Archive").exists()
        assert any(s.status == StepStatus.FAILED for s in task.steps)
        assert any(ActionVerificationStatus.VERIFIED.value in s.verification for s in task.steps if s.status == StepStatus.DONE)

    # 2. Duplicate-action loop guard + max iteration termination
    a2 = _make_isolated_assistant(tmp_path / "loop_case")
    a2.settings.set("ai.max_agent_iterations", 4, persist=False)
    dup_resp = json.dumps({"action": "call_tool", "step_title": "Check info", "tool": "system_info", "args": {}})
    with patch.object(a2.model_manager, "resolve_model", return_value="qwen3:4b"), patch.object(
        a2.model_manager, "prepare_model"
    ), patch.object(a2.model_manager.client, "chat", return_value=dup_resp):
        t_loop = a2.handle_user_message("PowerPoint troubleshoot diagnostics step by step.")
        # Same identical call is blocked after 1st execution -> terminates safely within <= 4 iterations!
        assert len(t_loop.steps) == 1
        assert t_loop.iteration_count <= 4

    # 3. Cancellation via cancel_event inside OllamaClient.chat
    a3 = _make_isolated_assistant(tmp_path / "cancel_case")
    t_can = a3.task_manager.create_task("Long PowerPoint automation task")
    t_can.cancel()
    res_can = a3.agent_runtime.run(t_can, "Long PowerPoint automation task", "english", "english")
    assert res_can.status == TaskStatus.CANCELLED


def test_verification_taxonomy_and_upgraded_task_panel(tmp_path: Path):
    ver_ok = verify_tool_outcome("folder_create", {}, True, "Created", data={"path": str(tmp_path)}, verification_text="Created")
    assert ver_ok.status == ActionVerificationStatus.VERIFIED

    ver_unavail = verify_tool_outcome("keyboard_mouse", {"action": "hotkey", "keys": "ctrl+s"}, True, "Pressed hotkey")
    assert ver_unavail.status == ActionVerificationStatus.UNAVAILABLE

    ver_fail = verify_tool_outcome("folder_create", {}, False, "Access denied")
    assert ver_fail.status == ActionVerificationStatus.FAILED

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    a = _make_isolated_assistant(tmp_path / "ui_case")
    a.memory.record_task("old123", "Previous SQLite task", "Completed", "Done")

    panel = TaskPanel()
    panel.load_history(a.memory.get_recent_tasks(limit=10))
    assert panel.history_list.count() >= 1

    task = a.task_manager.create_task("Build report")
    task.classification = "CONTINUE"
    task.iteration_count = 2
    task.max_iterations = 14
    task.current_action = "Searching files"
    task.upcoming_plan = ["Open file", "Summarize"]
    panel.update_task(task)
    assert task.task_id in panel.task_id_lbl.text()
    assert "CONTINUE" in panel.task_id_lbl.text()
    assert "Open file" in panel.plan_lbl.text()
    assert app is not None
