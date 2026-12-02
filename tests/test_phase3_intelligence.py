"""Phase 3 behavioral tests: unified reasoning, capability discovery, provenance, plan revision, recovery, and continuity."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

from config.settings import SettingsManager
from core.assistant import JarvisAssistant
from core.gpu_manager import GpuManager, GpuSnapshot
from core.session_engine import is_conversational_turn
from core.task_manager import StepStatus, TaskStatus


def _make_phase3_assistant(tmp_path: Path) -> JarvisAssistant:
    sm = SettingsManager(user_config_path=tmp_path / "cfg.json")
    sm.set("app.data_dir", str(tmp_path / "data"), persist=False)
    sm.set("app.workspace_dir", str(tmp_path / "projects"), persist=False)
    sm.set("security.allowed_search_roots", [str(tmp_path)], persist=False)
    with patch.object(
        GpuManager,
        "probe_startup",
        lambda self: setattr(self, "_snapshot", GpuSnapshot(gpu_present=False, gpu_name="CPU Test")),
    ):
        return JarvisAssistant(settings=sm)


def test_indirect_and_unfamiliar_phrasings_bypass_regex_and_discover_capabilities(tmp_path: Path):
    a = _make_phase3_assistant(tmp_path)

    # Indirect / multilingual / problem statements must NOT be swallowed prematurely as CHAT
    indirect_inputs = [
        "My screen glare is hurting my eyes right now.",
        "This room is getting way too noisy from my speakers.",
        "ఈ ఫోల్డర్లో ఏముందో ఒకసారి చూడు.",
    ]
    for txt in indirect_inputs:
        assert is_conversational_turn(txt) is False

    # Capability discovery finds relevant domains on semantic/unfamiliar text & covers all domains on Telugu/low-signal text
    caps_slow = a.tool_registry.discover_capabilities("My laptop feels really sluggish and unresponsive")
    names_slow = {t.name for t in caps_slow}
    assert "diagnose_slow_pc" in names_slow
    assert "process_manage" in names_slow

    caps_telugu = a.tool_registry.discover_capabilities("ఈ గదిలో వెలుగు ఎక్కువైంది")
    cats_telugu = {t.category for t in caps_telugu}
    # Every domain remains represented so non-English requests never suffer keyword blindness
    assert len(cats_telugu) == len(a.tool_registry.list_categories())

    # When AI reasoning model is active, handle_user_message MUST bypass parse_structured_intent completely!
    with patch("core.assistant.parse_structured_intent", side_effect=AssertionError("Regex pre-router must NOT run when AI is active!")), \
         patch.object(a.model_manager, "resolve_model", return_value="qwen3:4b"), \
         patch.object(a.model_manager, "prepare_model"), \
         patch.object(
             a.model_manager.client,
             "chat",
             side_effect=[
                 json.dumps({
                     "action": "call_tool",
                     "turn_mode": "ACTION",
                     "interpreted_goal": "Check system resource load and running processes",
                     "title": "Check PC telemetry",
                     "tool": "system_info",
                     "args": {},
                     "plan": ["Report findings concisely"],
                 }),
                 json.dumps({
                     "action": "finish",
                     "reply": "Checked live system telemetry and confirmed CPU/RAM status.",
                 }),
             ],
         ):
        task = a.handle_user_message("Why does my computer feel unusually warm and heavy today?")
        assert task.status == TaskStatus.COMPLETED
        assert task.steps[0].tool == "system_info"
        assert "telemetry" in task.final_response.lower()


def test_working_memory_provenance_separates_created_opened_and_observed_items(tmp_path: Path):
    a = _make_phase3_assistant(tmp_path)
    created_doc = tmp_path / "jarvis_created.txt"
    existing_doc = tmp_path / "preexisting_unrelated.txt"
    created_doc.write_text("created by jarvis", encoding="utf-8")
    existing_doc.write_text("unrelated file", encoding="utf-8")

    # 1. JARVIS creates one file, then inspects a folder containing an unrelated existing file
    a.working_memory.record_file_artifact(str(created_doc), action="created", name=created_doc.name)
    a.working_memory.record_file_artifact(str(existing_doc), action="listed", name=existing_doc.name)

    # Resolving "what you just created" MUST return created_doc, NOT the later listed file!
    hit_created = a.working_memory.resolve_artifact_reference("what you just created")
    assert hit_created is not None
    assert Path(hit_created["path"]) == created_doc
    assert hit_created["provenance"] == "created_by_jarvis"

    # Resolving "the previous one" resolves distinct earlier item cleanly
    hit_prev = a.working_memory.resolve_artifact_reference("the previous one", expected_kind="file")
    assert hit_prev is not None
    assert Path(hit_prev["path"]) == created_doc

    # Prompt block clearly distinguishes JARVIS-created artifacts from observed existing items
    block = a.working_memory.to_prompt_block()
    assert "Files created/opened/modified by JARVIS" in block
    assert "Other existing files observed in directory" in block
    assert "created_by_jarvis" in block
    assert "observed_existing" in block


def test_conversation_to_action_goal_correction_and_dynamic_plan_revision(tmp_path: Path):
    a = _make_phase3_assistant(tmp_path)
    docs_dir = tmp_path / "DocsTarget"
    docs_dir.mkdir()

    # Step 1: Casual conversation triggers 0 tools and preserves clean history
    with patch.object(a.model_manager, "resolve_model", return_value="qwen3:4b"), \
         patch.object(a.model_manager, "prepare_model"), \
         patch.object(a.model_manager.client, "chat", return_value="I am doing well! Tell me what we should work on."):
        t_chat = a.handle_user_message("Hi Jarvis, how are you?")
        assert t_chat.classification == "CHAT"
        assert t_chat.steps == []

    # Step 2: Natural unfamiliar multi-step goal -> action creates folder
    with patch.object(a.model_manager, "resolve_model", return_value="qwen3:4b"), \
         patch.object(a.model_manager, "prepare_model"), \
         patch.object(
             a.model_manager.client,
             "chat",
             side_effect=[
                 json.dumps({
                     "action": "call_tool",
                     "turn_mode": "ACTION",
                     "title": "Create StudyNotes folder",
                     "tool": "folder_create",
                     "args": {"name": "StudyNotes", "location": str(tmp_path)},
                     "plan": ["Create summary file inside StudyNotes"],
                 }),
                 json.dumps({"action": "finish", "reply": "Created StudyNotes folder cleanly."}),
             ],
         ):
        t_action = a.handle_user_message("Set up a workspace folder for my solar research notes.")
        assert t_action.status == TaskStatus.COMPLETED
        assert (tmp_path / "StudyNotes").is_dir()

    # Step 3: User corrects/modifies ongoing goal -> TURN_CLASSIFIER classifies MODIFY_GOAL -> adapts plan
    with patch.object(a.model_manager, "resolve_model", return_value="qwen3:4b"), \
         patch.object(a.model_manager, "prepare_model"), \
         patch.object(
             a.model_manager.client,
             "chat",
             side_effect=[
                 json.dumps({
                     "classification": "MODIFY_GOAL",
                     "updated_goal": f"Use {docs_dir} instead and create markdown outline there",
                     "reason": "User redirected destination folder and file type",
                 }),
                 json.dumps({
                     "action": "call_tool",
                     "turn_mode": "MODIFY_GOAL",
                     "interpreted_goal": f"Create solar_outline.md inside {docs_dir}",
                     "title": "Create solar_outline.md in DocsTarget",
                     "tool": "file_create",
                     "args": {"name": "solar_outline.md", "location": str(docs_dir), "content": "# Solar Notes\n"},
                     "plan": ["Verify markdown file created"],
                 }),
                 json.dumps({
                     "action": "finish",
                     "reply": f"Updated goal and created solar_outline.md inside {docs_dir}.",
                 }),
             ],
         ):
        t_mod = a.handle_user_message("Actually put a markdown outline inside DocsTarget instead.")
        assert t_mod.classification == "MODIFY_GOAL"
        assert (docs_dir / "solar_outline.md").is_file()
        assert a.working_memory.state.active_constraints


def test_ambiguous_reference_and_strategy_shift_failure_recovery(tmp_path: Path):
    a = _make_phase3_assistant(tmp_path)
    real_folder = tmp_path / "Budget2026"
    real_folder.mkdir()
    (real_folder / "plan.txt").write_text("draft", encoding="utf-8")

    # 1. Failure -> CognitiveEngine inspects directory / searches with alternative tool instead of repeating
    seen_prompts: list[str] = []

    def _recovery_chat(**kwargs):
        msgs = kwargs.get("messages", [])
        user_turn = msgs[-1]["content"] if msgs else ""
        seen_prompts.append(user_turn)
        idx = len(seen_prompts)
        if idx == 1:
            return json.dumps({
                "action": "call_tool",
                "title": "Open wrong path directly",
                "tool": "folder_open",
                "args": {"path": str(tmp_path / "BudgetWrongName")},
            })
        if idx == 2:
            # Failure guidance must name alternatives (folder_inspect/file_search) without repeating dead call
            assert "folder_inspect" in user_turn or "file_search" in user_turn
            return json.dumps({
                "action": "call_tool",
                "title": "Inspect parent folder to discover actual name",
                "tool": "folder_inspect",
                "args": {"folder": str(tmp_path), "recursive": False},
                "recovery_strategy": "Inspect parent directory after exact path failed",
            })
        if idx == 3:
            # Mixes 1 failed + 1 succeeded -> finishes with explicit partial distinction
            return json.dumps({
                "action": "finish",
                "reply": "Direct path failed, so I inspected the directory and located Budget2026.",
            })
        return json.dumps({"action": "clarify", "reply": "Which specific file should I act on?"})

    with patch.object(a.model_manager, "resolve_model", return_value="qwen3:4b"), \
         patch.object(a.model_manager, "prepare_model"), \
         patch.object(a.model_manager.client, "chat", side_effect=_recovery_chat):
        t_rec = a.handle_user_message("Open that budget folder wherever it is saved.")
        assert t_rec.status == TaskStatus.COMPLETED
        assert t_rec.current_action == "Partially completed"
        assert t_rec.steps[0].status == StepStatus.FAILED
        assert t_rec.steps[1].status == StepStatus.DONE
        assert "Inspect parent directory" in t_rec.steps[1].recovery_note

        # 2. Ambiguous instruction after clearing artifacts -> CLARIFY (`WAITING_INPUT`)
        t_clar = a.handle_user_message("Remove the thing from earlier.")
        assert t_clar.status == TaskStatus.WAITING_INPUT


def test_cross_session_goal_and_artifact_continuity(tmp_path: Path):
    a1 = _make_phase3_assistant(tmp_path)
    note = tmp_path / "session_note.txt"
    note.write_text("persisted note", encoding="utf-8")
    a1.working_memory.start_new_goal("g1", "Create session note")
    a1.working_memory.record_file_artifact(str(note), action="created", name=note.name)
    a1.working_memory.record_goal_outcome("g1", "Create session note", "Completed", f"Created {note}")

    # Restart fresh assistant pointing to exact same SQLite database
    a2 = _make_phase3_assistant(tmp_path)
    assert a2.working_memory.state.active_goal == "Create session note"
    assert a2.working_memory.state.goal_history
    assert a2.working_memory.state.goal_history[0]["status"] == "Completed"
    resolved = a2.working_memory.resolve_artifact_reference("what you just created")
    assert resolved is not None
    assert Path(resolved["path"]) == note


def test_phase3_performance_stability_and_verification_repairs(tmp_path: Path):
    import os
    from PySide6.QtWidgets import QApplication
    import automation.windows_control as win_ctrl
    from automation.browser_control import BrowserActionResult
    from core.task_manager import TaskStep
    from core.verification import ActionVerificationStatus, verify_tool_outcome
    from ui.task_panel import TaskPanel

    a = _make_phase3_assistant(tmp_path)

    # 1. Conversational mode passes structured _REPLY_JSON_SCHEMA and extracts JSON reply cleanly
    seen_chat_kwargs: list[dict] = []

    def _capture_chat(**kwargs):
        seen_chat_kwargs.append(kwargs)
        return '{"reply": "Nenu bagunnanu! Cheppandi, em help cheyyanu?"}'

    with patch.object(a.model_manager, "resolve_model", return_value="qwen3:4b"), \
         patch.object(a.model_manager, "prepare_model"), \
         patch.object(a.model_manager.client, "chat", side_effect=_capture_chat):
        rep = a.cognitive.generate_conversational_reply("Hi Jarvis, ela unnav?", "telugu_english_mix", "telugu_english_mix")
        assert rep == "Nenu bagunnanu! Cheppandi, em help cheyyanu?"
        assert seen_chat_kwargs and seen_chat_kwargs[0].get("format_schema") is not None
        assert seen_chat_kwargs[0].get("num_ctx") == int(a.settings.get("ai.max_context_tokens", 8192))

    # 2. _classify_with_llm uses the exact same num_ctx as CognitiveEngine (no 4096 vs 8192 KV thrash)
    seen_cls_kwargs: list[dict] = []

    def _cls_chat(**kwargs):
        seen_cls_kwargs.append(kwargs)
        return '{"classification": "NEW_TASK", "updated_goal": "Check system volume", "reason": "OS query"}'

    t_prev = a.task_manager.create_task("Open browser")
    t_prev.steps.append(TaskStep(index=0, title="Open", tool="browser_open", status=StepStatus.DONE))
    t_prev.status = TaskStatus.COMPLETED
    a.working_memory.start_new_goal(t_prev.task_id, "Open browser")
    with patch.object(a.model_manager, "resolve_model", return_value="qwen3:4b"), \
         patch.object(a.model_manager.client, "chat", side_effect=_cls_chat):
        cls_res = a.session.classify_turn(
            "What is my current speaker volume?",
            active_task=t_prev,
            working_memory=a.working_memory,
            model_manager=a.model_manager,
        )
        assert cls_res.classification == "NEW_TASK"
        assert seen_cls_kwargs and seen_cls_kwargs[0].get("num_ctx") == int(a.settings.get("ai.max_context_tokens", 8192))

    # 3. Browser isolation: requesting Edge while Brave is open must NOT silently focus/reuse Brave
    with patch.object(
        a.browser,
        "find_browser_window",
        side_effect=lambda b="": None if b.strip().lower() == "edge" else ("brave", 12345, "Google - Brave"),
    ):
        obs_edge = a.browser.observe_live_state(preferred_browser="edge", inspect_uia=False, allow_fallback=False)
        assert obs_edge["open"] is False

    # 4. Verification catches browser mismatch, missing requested destination domain, and accepts OS reads
    bad_browser = verify_tool_outcome(
        "browser_open",
        {"browser": "brave"},
        True,
        "Focused Brave",
        data=BrowserActionResult(ok=True, browser="brave", title="Google"),
        verification_text="Focused existing Brave window",
        goal_text="edge open cheyyi",
    )
    assert bad_browser.status == ActionVerificationStatus.FAILED

    missing_site = verify_tool_outcome(
        "browser_open",
        {"browser": "edge", "url": ""},
        True,
        "Launched Edge",
        data=BrowserActionResult(ok=True, browser="edge", final_url="", title="Edge"),
        verification_text="Launched Edge cleanly",
        goal_text="youtube.com open cheyyi Edge lo",
    )
    assert missing_site.status == ActionVerificationStatus.FAILED

    vol_ok = verify_tool_outcome(
        "system_setting_get",
        {"setting": "audio"},
        True,
        "System volume is 16% (unmuted).",
        verification_text="System volume is 16% (unmuted).",
    )
    assert vol_ok.status == ActionVerificationStatus.VERIFIED

    # 5. list_visible_windows survives transient Win32 EnumWindows exceptions gracefully
    with patch.object(win_ctrl.win32gui, "EnumWindows", side_effect=OSError(158, "segment unlocked")):
        assert win_ctrl.list_visible_windows() == []

    # 6. Follow-up CONTINUE turn does NOT short-circuit on prior turn's completed observation & updates TaskPanel goal cleanly
    observed_follow_prompts: list[str] = []

    def _followup_chat(**kwargs):
        msgs = kwargs.get("messages", [])
        sys_txt = msgs[0]["content"] if msgs else ""
        observed_follow_prompts.append(sys_txt)
        n = len(observed_follow_prompts)
        if n == 1:
            return '{"classification":"CONTINUE","updated_goal":"Inspect workspace folder","reason":"follow-up"}'
        if n == 2:
            assert "CRITICAL: Check whether ALL parts" not in sys_txt
            return json.dumps({
                "action": "call_tool",
                "title": "Inspect workspace directory",
                "tool": "folder_inspect",
                "args": {"folder": str(tmp_path), "recursive": False},
            })
        return json.dumps({"action": "finish", "reply": "Inspected workspace folder cleanly."})

    with patch.object(a.model_manager, "resolve_model", return_value="qwen3:4b"), \
         patch.object(a.model_manager, "prepare_model"), \
         patch.object(a.model_manager.client, "chat", side_effect=_followup_chat):
        t_follow = a.handle_user_message("Check what is inside this folder next.")
        assert t_follow.task_id == t_prev.task_id
        assert t_follow.user_request == "Inspect workspace folder"
        assert any(s.tool == "folder_inspect" for s in t_follow.steps)

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        _app = QApplication.instance() or QApplication([])
        panel = TaskPanel()
        panel.update_task(t_follow)
        assert "Inspect workspace folder" in panel.request_lbl.text()
        assert panel.error_lbl.isHidden()
