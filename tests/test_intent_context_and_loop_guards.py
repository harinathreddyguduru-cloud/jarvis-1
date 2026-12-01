"""Tests for conversational vs action routing, File Explorer vs file creation, WorkingMemory follow-up resolution, folder inspection, and loop-detection guards."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

from automation.application_control import AppLaunchResult
from config.settings import SettingsManager
from core.assistant import JarvisAssistant
from core.permissions import PermissionDecision
from core.task_manager import TaskStatus
from core.verification import VerificationResult, VerificationState


def _make_assistant(tmp_path: Path) -> JarvisAssistant:
    sm = SettingsManager(user_config_path=tmp_path / "cfg.json")
    sm.set("app.data_dir", str(tmp_path / "data"), persist=False)
    sm.set("app.workspace_dir", str(tmp_path / "projects"), persist=False)
    sm.set("security.allowed_search_roots", [str(tmp_path)], persist=False)
    return JarvisAssistant(settings=sm)


def test_conversational_english_and_telugu_mix_trigger_zero_tools(tmp_path: Path):
    a = _make_assistant(tmp_path)

    # Even with active browser/explorer context and mocked LLM, pure chat must NEVER execute tools
    a.session.state.active_browser = "brave"
    a.session.state.browser_site = "youtube"

    chat_prompts = [
        "Hi Jarvis, how are you?",
        "What is dark mode?",
        "Explain Python recursion.",
        "Jarvis, ela unnav? Bagunnava?",
        "Python ante enti? Explain cheyyi.",
        "Thank you ra, nuvvu super!",
        "నీ పేరు ఏమిటి?",
    ]

    with patch.object(a.router, "execute", side_effect=AssertionError("Tools must NOT run on chat!")), patch.object(
        a.model_manager, "resolve_model", return_value="qwen3:4b"
    ), patch.object(a.model_manager, "prepare_model"), patch.object(
        a.model_manager.client, "chat", return_value="I am doing well! Happy to help anytime."
    ):
        for prompt in chat_prompts:
            task = a.handle_user_message(prompt)
            assert task.classification == "CHAT", f"Expected CHAT for '{prompt}', got {task.classification}"
            assert task.status == TaskStatus.COMPLETED
            assert task.steps == [], f"Unexpected tool steps for '{prompt}': {task.steps}"
            assert task.final_response


def test_file_explorer_launch_never_creates_explorer_txt(tmp_path: Path):
    a = _make_assistant(tmp_path)
    fake_desktop = tmp_path / "Desktop"
    fake_desktop.mkdir()

    launched: list[tuple[str, str]] = []

    def _fake_open_system_app(entry, uri_override="", display_override=""):
        launched.append((entry.canonical_id, entry.target))
        ver = VerificationResult(ok=True, state=VerificationState.COMPLETED, message="Launched File Explorer", evidence={})
        return AppLaunchResult(ok=True, message="Launched File Explorer", verification=ver, target=entry.target)

    with patch("tools.locations.get_known_folder", return_value=fake_desktop), patch(
        "tools.file_manager.get_known_folder", return_value=fake_desktop
    ), patch.object(a.apps, "open_system_app", side_effect=_fake_open_system_app):
        for cmd in (
            "Open File Explorer.",
            "Open a new File Explorer window.",
            "Launch File Explorer.",
            "File Explorer open cheyyi.",
        ):
            launched.clear()
            t = a.handle_user_message(cmd)
            assert t.status == TaskStatus.COMPLETED, f"Failed on '{cmd}': {t.final_response}"
            assert launched == [("file_explorer", "explorer.exe")], f"Wrong launch for '{cmd}': {launched}"
            assert not (fake_desktop / "explorer.txt").exists()
            assert not (fake_desktop / "Explorer.txt").exists()

    # Also verify router refuses misrouted file_create(name="explorer") when active goal is opening File Explorer
    a.working_memory.start_new_goal("t_exp", "Open File Explorer")
    guard_res = a.router.execute("file_create", {"name": "explorer", "location": str(fake_desktop)})
    assert guard_res.ok is False
    assert "File Explorer" in guard_res.summary
    assert not (fake_desktop / "explorer.txt").exists()


def test_working_memory_artifacts_and_followup_delete_and_folder_inspect(tmp_path: Path):
    a = _make_assistant(tmp_path)
    pics = tmp_path / "Pictures"
    sub = pics / "Trip"
    sub.mkdir(parents=True)
    (pics / "one.png").write_bytes(b"png1")
    (pics / "two.jpg").write_bytes(b"jpg2")
    (sub / "three.webp").write_bytes(b"webp3")
    (pics / "notes.txt").write_text("hello", encoding="utf-8")

    report = tmp_path / "Projects" / "budget_summary.txt"
    report.parent.mkdir(parents=True)
    report.write_text("Q1 budget", encoding="utf-8")

    # 1. Count images recursively vs non-recursively via pathlib
    t_rec = a.handle_user_message(f"How many images are in {pics}?")
    assert t_rec.status == TaskStatus.COMPLETED
    assert t_rec.steps[-1].tool == "folder_inspect"
    assert "Total matching files: 3" in t_rec.final_response
    assert "three.webp" in t_rec.final_response

    t_nonrec = a.handle_user_message(f"Count images in {pics} non-recursively.")
    assert t_nonrec.status == TaskStatus.COMPLETED
    assert "Total matching files: 2" in t_nonrec.final_response

    # WorkingMemoryManager recorded the inspected folder & listed files with timestamps
    assert any(Path(d["path"]) == pics.resolve() and d.get("timestamp") for d in a.working_memory.state.recent_folders)
    assert any(f.get("action") == "listed" and f.get("timestamp") for f in a.working_memory.state.recent_files)

    # 2. Follow-up "Check that folder." resolves against WorkingMemoryManager even if ContextTracker is cleared
    a.context.clear()
    t_check = a.handle_user_message("Check that folder.")
    assert t_check.status == TaskStatus.COMPLETED
    assert t_check.steps[-1].tool == "folder_inspect"
    assert str(pics.resolve()) in t_check.final_response
    assert "notes.txt" in t_check.final_response

    # 3. Follow-up deletion ("Delete that file." / "Delete it.") resolves recent file history in WorkingMemoryManager
    a.working_memory.record_file_artifact(str(report), action="created", name=report.name)
    a.context.clear()
    a.permissions.set_confirmation_callback(lambda _req: PermissionDecision(approved=True, reason="Approved delete"))

    with patch("tools.file_manager.send2trash", side_effect=lambda p: Path(p).unlink()):
        t_del = a.handle_user_message("Delete that file.")
        assert t_del.status == TaskStatus.COMPLETED
        assert t_del.steps[-1].tool == "delete_item"
        assert str(report.resolve()) in str(t_del.steps[-1].args.get("target", ""))
        assert not report.exists()

        # Re-attempting "Delete it." after removal must NOT fall back to older listed folder; clarifies instead
        t_missing = a.handle_user_message("Delete it.")
        assert t_missing.status == TaskStatus.WAITING_INPUT


def test_duplicate_action_and_repeated_failure_loop_termination(tmp_path: Path):
    # Case A: Exact duplicate tool call with normalized identical arguments -> 1 reflection hint retry -> clean stop
    a = _make_assistant(tmp_path / "dup")
    a.settings.set("ai.max_agent_iterations", 8, persist=False)

    prompts_seen: list[str] = []

    def _dup_chat(**kwargs):
        msgs = kwargs.get("messages", [])
        prompts_seen.append(msgs[-1]["content"] if msgs else "")
        return json.dumps({
            "action": "call_tool",
            "title": "Search for nonexistent report",
            "tool": "file_search",
            "args": {"query": "nonexistent_report_xyz"},
        })

    with patch.object(a.model_manager, "resolve_model", return_value="qwen3:4b"), patch.object(
        a.model_manager, "prepare_model"
    ), patch.object(a.model_manager.client, "chat", side_effect=_dup_chat):
        task = a.handle_user_message("Troubleshoot and locate nonexistent_report_xyz step by step.")
        assert len(task.steps) == 1
        assert task.iteration_count == 3  # step 1 run, iter 2 blocked + reflection retry, iter 3 stopped cleanly
        assert any("SELF-CORRECTION REQUIRED" in p for p in prompts_seen)
        assert "Blocked repeated call" in task.final_response
        assert any(entry[2] == "BLOCKED" for entry in a.agent_runtime.last_action_history)

    # Case B: Failing twice on same goal without state progress -> reflection hint -> stops cleanly if still failing
    a2 = _make_assistant(tmp_path / "fail2")
    a2.settings.set("ai.max_agent_iterations", 8, persist=False)
    missing1 = str(tmp_path / "fail2" / "missing_one.txt")
    missing2 = str(tmp_path / "fail2" / "missing_two.txt")
    missing3 = str(tmp_path / "fail2" / "missing_three.txt")

    fail_calls = 0

    def _failing_chat(**kwargs):
        nonlocal fail_calls
        fail_calls += 1
        target = (missing1, missing2, missing3)[min(fail_calls - 1, 2)]
        return json.dumps({
            "action": "call_tool",
            "title": f"Open {Path(target).name}",
            "tool": "file_open",
            "args": {"path": target},
        })

    with patch.object(a2.model_manager, "resolve_model", return_value="qwen3:4b"), patch.object(
        a2.model_manager, "prepare_model"
    ), patch.object(a2.model_manager.client, "chat", side_effect=_failing_chat):
        t_fail = a2.handle_user_message("Troubleshoot missing report files step by step.")
        assert t_fail.status == TaskStatus.FAILED
        assert len(t_fail.steps) == 3  # 2 no-progress failures -> 1 reflection retry -> 3rd failure stops cleanly
        assert "repeated failures without state progress" in t_fail.final_response.lower()
        assert t_fail.error
