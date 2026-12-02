"""Main JARVIS assistant orchestrator tying AI planning, tools, memory, and voice together."""

from __future__ import annotations

import logging
import re
from typing import Callable

from ai.coding_agent import AutonomousCodingAgent
from ai.model_manager import ModelManager
from ai.ollama_client import OllamaCancelled
from ai.prompts import JARVIS_PERSONA_PROMPT
from automation.application_control import ApplicationController
from automation.browser_control import BrowserController
from config.settings import SettingsManager
from core.agent_runtime import AgentRuntime
from core.context_manager import ContextTracker
from core.gpu_manager import GpuManager
from core.intent import parse_structured_intent
from core.logger import log_action
from core.permissions import PermissionManager
from core.planner import TaskPlanner
from core.router import ToolRouter
from core.session_engine import ContinuousSessionEngine
from core.speech_formatter import format_spoken_response
from core.task_manager import JarvisTask, StepStatus, TaskManager, TaskStatus
from core.tool_registry import ToolRegistry
from core.verification import verify_tool_outcome
from core.working_memory import WorkingMemoryManager
from memory.conversation_manager import ConversationManager
from memory.database import Database
from memory.memory_manager import MemoryManager
from tools.file_manager import FileManagerTool
from tools.file_search import FileSearchTool
from tools.reminders import ReminderManager
from voice.language_handler import detect_language_style
from voice.microphone import MicrophoneRecorder
from voice.speech_recognition import SpeechRecognizer
from voice.speech_synthesis import SpeechSynthesizer

logger = logging.getLogger("jarvis.assistant")

STOP_RE = re.compile(
    r"^\s*(?:(?:hey|ok|hi|hello)\s+)?jarvis\s*,?\s*(?:stop|cancel(?:\s+that)?|abort|aapu)\s*[!.]*\s*$"
    r"|^\s*(?:stop|cancel(?:\s+that)?|abort|aapu)\s*[!.]*\s*$",
    re.I,
)


class JarvisAssistant:
    """High-level coordinator for JARVIS desktop operations."""

    def __init__(self, settings: SettingsManager | None = None) -> None:
        self.settings = settings or SettingsManager()
        self.gpu_manager = GpuManager(self.settings)
        self.db = Database(self.settings.get_data_dir() / "jarvis.db")
        self.memory = MemoryManager(self.db)
        self.conversations = ConversationManager(self.db)
        self.context = ContextTracker(self.db)
        self.reminders = ReminderManager(self.db)
        self.permissions = PermissionManager(self.settings)
        self.task_manager = TaskManager()
        self.tool_registry = ToolRegistry()

        self.model_manager = ModelManager(self.settings, gpu_manager=self.gpu_manager)
        self.planner = TaskPlanner(self.model_manager, tool_registry=self.tool_registry)

        self.apps = ApplicationController(self.settings, self.permissions)
        self.browser = BrowserController(self.settings, self.permissions)
        self.file_search = FileSearchTool(self.settings, self.permissions)
        self.file_manager = FileManagerTool(self.settings, self.permissions)
        self.coding_agent = AutonomousCodingAgent(self.settings, self.model_manager, self.permissions)

        self.session = ContinuousSessionEngine(self.context, self.apps.explorer, self.browser)
        self.working_memory = WorkingMemoryManager(self.db)
        self.router = ToolRouter(
            settings=self.settings,
            permissions=self.permissions,
            memory=self.memory,
            reminders=self.reminders,
            apps=self.apps,
            browser=self.browser,
            file_search=self.file_search,
            file_manager=self.file_manager,
            coding_agent=self.coding_agent,
            context=self.context,
            tool_registry=self.tool_registry,
            working_memory=self.working_memory,
        )
        self.agent_runtime = AgentRuntime(
            settings=self.settings,
            model_manager=self.model_manager,
            tool_registry=self.tool_registry,
            router=self.router,
            session=self.session,
            working_memory=self.working_memory,
            task_manager=self.task_manager,
            conversations=self.conversations,
            memory=self.memory,
        )
        self.cognitive = self.agent_runtime.cognitive

        self.microphone = MicrophoneRecorder()
        self.stt = SpeechRecognizer(self.settings, gpu_manager=self.gpu_manager)
        self.tts = SpeechSynthesizer(self.settings, gpu_manager=self.gpu_manager)

    def handle_user_message(
        self,
        user_text: str,
        status_cb: Callable[[str], None] | None = None,
    ) -> JarvisTask:
        text = user_text.strip()
        if STOP_RE.match(text):
            cancelled = self.task_manager.cancel_active_task()
            self.tts.stop_speaking()
            lang_style = detect_language_style(text)
            te = lang_style != "english"
            task = self.task_manager.create_task(text, set_active=False)
            task.classification = "CANCEL"
            task.status = TaskStatus.COMPLETED
            task.current_action = "Cancelled"
            task.final_response = (
                f"Active task '{cancelled.user_request}' stopped safely."
                if cancelled
                else ("Currently running tasks ఏమీ లేవు." if te else "There are no active tasks running right now.")
            )
            task.spoken_response = (
                ("Task stop చేశాను." if cancelled else "Running tasks ఏమీ లేవు.")
                if te
                else ("Stopped the active task." if cancelled else "Nothing is running right now.")
            )
            self.working_memory.update_plan(status="Cancelled", current_step="Stopped", next_intended="", upcoming_plan=[])
            self.task_manager.update_task(task)
            self.conversations.add_message("assistant", task.final_response, language=lang_style)
            return task

        lang_style = detect_language_style(text)
        self.conversations.add_message("user", text, language=lang_style)

        # Observe REAL Windows session state & sync WorkingMemory before classifying turn
        live_state = self.session.refresh_from_os(inspect_browser_uia=True)
        self.working_memory.sync_environment(live_state, self.context, self.browser)
        existing_task = self.task_manager.get_active_task()
        conv_summary, _ = self.conversations.build_summarized_history(recent_limit=6)
        turn = self.session.classify_turn(
            text,
            active_task=existing_task,
            working_memory=self.working_memory,
            conversation_summary=conv_summary,
            model_manager=self.model_manager,
        )

        if turn.classification == "CANCEL":
            cancelled = self.task_manager.cancel_active_task()
            self.tts.stop_speaking()
            te = lang_style != "english"
            task = self.task_manager.create_task(text, set_active=False)
            task.classification = "CANCEL"
            task.status = TaskStatus.COMPLETED
            task.final_response = (
                f"Active task '{cancelled.user_request}' stopped safely."
                if cancelled
                else ("Currently running tasks ఏమీ లేవు." if te else "There are no active tasks running right now.")
            )
            task.spoken_response = (
                ("Task stop చేశాను." if cancelled else "Running tasks ఏమీ లేవు.")
                if te
                else ("Stopped the active task." if cancelled else "Nothing is running right now.")
            )
            self.working_memory.update_plan(status="Cancelled", current_step="Stopped", next_intended="", upcoming_plan=[])
            self.task_manager.update_task(task)
            self.conversations.add_message("assistant", task.final_response, language=lang_style)
            return task

        lang_mode = str(self.settings.get("voice.language_mode", "telugu_english_mix"))

        if turn.classification == "CHAT":
            chat_task = self.task_manager.create_task(text, set_active=False)
            chat_task.status = TaskStatus.UNDERSTANDING
            chat_task.classification = "CHAT"
            chat_task.active_app = turn.active_app or live_state.foreground_app
            chat_task.active_session = " | ".join(b for b in (live_state.browser_site, live_state.explorer_folder) if b)
            self.task_manager.update_task(chat_task)
            return self.agent_runtime.run_conversational(
                task=chat_task,
                user_text=text,
                lang_style=lang_style,
                lang_mode=lang_mode,
                status_cb=status_cb,
            )

        can_continue_task = (
            existing_task is not None
            and turn.classification in ("CONTINUE", "MODIFY_GOAL")
            and not existing_task.is_cancelled
            and existing_task.status not in (
                TaskStatus.CANCELLED,
                TaskStatus.EXECUTING,
                TaskStatus.VERIFYING,
                TaskStatus.RECOVERING,
            )
            and len(existing_task.steps) > 0
        )

        if can_continue_task:
            task = existing_task
            task.status = TaskStatus.UNDERSTANDING
            task.classification = turn.classification
            task.error = ""
            task.final_response = ""
            task.spoken_response = ""
            task.user_request = (turn.updated_goal or text).strip() or text
            if turn.active_app:
                task.active_app = turn.active_app
            session_bits = [b for b in (turn.active_site, turn.active_folder) if b]
            task.active_session = " | ".join(session_bits) or task.active_session
            self.working_memory.continue_or_modify_goal(
                text,
                modify=(turn.classification == "MODIFY_GOAL"),
                updated_goal=turn.updated_goal,
            )
        else:
            task = self.task_manager.create_task(text)
            task.status = TaskStatus.UNDERSTANDING
            task.classification = turn.classification
            task.active_app = turn.active_app or live_state.foreground_app
            task.active_session = " | ".join(b for b in (live_state.browser_site, live_state.explorer_folder) if b)
            self.working_memory.start_new_goal(task.task_id, turn.updated_goal or text, preserve_env=True)
        self.task_manager.update_task(task)
        if status_cb:
            status_cb("Understanding request...")

        # Phase 3 Unified Reasoning Path: whenever local AI reasoning is active, route directly
        # through CognitiveEngine + AgentRuntime with ZERO keyword/regex command interception.
        if self.cognitive.has_reasoning_model():
            return self.agent_runtime.run(
                task=task,
                user_text=text,
                lang_style=lang_style,
                lang_mode=lang_mode,
                status_cb=status_cb,
            )

        # Offline deterministic fallback (used ONLY when local Ollama is unreachable)
        intent = parse_structured_intent(
            text,
            self.context,
            session=self.session,
            working_memory=self.working_memory,
        )
        if intent.handled and intent.action == "clarify":
            task.status = TaskStatus.WAITING_INPUT
            task.final_response = intent.clarify_message
            task.spoken_response = intent.clarify_message
            self.working_memory.update_plan(status=TaskStatus.WAITING_INPUT.value)
            self.task_manager.update_task(task)
            self.conversations.add_message("assistant", task.final_response, language=lang_style)
            return task

        if not intent.handled or not intent.steps:
            return self.agent_runtime.run(
                task=task,
                user_text=text,
                lang_style=lang_style,
                lang_mode=lang_mode,
                status_cb=status_cb,
            )

        from core.planner import PlanDecision, PlannedStep

        used_structured_intent = True
        decision = PlanDecision(
            plan_type="plan",
            reply="",
            steps=[PlannedStep(title=s.title, tool=s.tool, args=s.args) for s in intent.steps],
            model_used="",
        )

        # Continuous Multi-Step Execution (appends follow-up steps without restarting completed ones!)
        from core.task_manager import TaskStep

        max_steps = int(self.settings.get("security.max_task_steps", 12))
        start_idx = len(task.steps) if can_continue_task else 0
        if can_continue_task:
            if len(task.steps) + len(decision.steps) > max_steps:
                # Trim oldest completed steps if long continuous session hits max_steps cap
                keep = max(0, max_steps - len(decision.steps))
                task.steps = task.steps[-keep:] if keep else []
                for re_i, existing_s in enumerate(task.steps):
                    existing_s.index = re_i
                start_idx = len(task.steps)
            for off, s in enumerate(decision.steps[:max_steps]):
                task.steps.append(TaskStep(index=start_idx + off, title=s.title, tool=s.tool, args=s.args))
        else:
            task.steps = [
                TaskStep(index=i, title=s.title, tool=s.tool, args=s.args)
                for i, s in enumerate(decision.steps[:max_steps])
            ]
        task.status = TaskStatus.RUNNING
        self.task_manager.update_task(task)

        step_outputs: list[str] = []
        tool_records: list[tuple[str, bool, object, str]] = []
        any_failed = False

        for idx in range(start_idx, len(task.steps)):
            step = task.steps[idx]
            if task.is_cancelled:
                step.status = StepStatus.SKIPPED
                task.status = TaskStatus.CANCELLED
                task.final_response = "Task cancelled as requested."
                task.spoken_response = "Task cancel చేశాను." if lang_style != "english" else "Task cancelled."
                self.task_manager.update_task(task)
                self.conversations.add_message("assistant", task.final_response, language=lang_style)
                return task

            task.current_step_index = idx
            task.current_tool = step.tool
            tdef = self.tool_registry.get(step.tool)
            if tdef and tdef.requires_confirmation:
                task.authorization_required = True
                task.authorization_note = f"Requires {tdef.risk_level.value} authorization ({step.tool})"
            task.status = TaskStatus.EXECUTING
            step.status = StepStatus.RUNNING
            self.task_manager.update_task(task)
            if status_cb:
                status_cb(f"Executing {idx + 1}/{len(task.steps)}: {step.title}")

            res = self.router.execute(step.tool, step.args, progress_cb=status_cb)

            task.status = TaskStatus.VERIFYING
            self.task_manager.update_task(task)

            # Bounded Error Recovery if tool failed (never loops infinitely!)
            if not res.ok and not task.is_cancelled:
                rec_step = self._choose_fallback_step(step, res.summary, decision.model_used)
                if rec_step is not None:
                    task.status = TaskStatus.RECOVERING
                    step.status = StepStatus.RECOVERING
                    task.current_tool = rec_step.tool
                    self.task_manager.update_task(task)
                    if status_cb:
                        status_cb(f"Recovering via {rec_step.tool}...")
                    rec_res = self.router.execute(rec_step.tool, rec_step.args, progress_cb=status_cb)
                    if rec_res.ok:
                        step.recovery_note = f"Recovered via {rec_step.tool}"
                        res = rec_res

            step.result = res.summary
            ver = verify_tool_outcome(
                tool_name=step.tool,
                args=step.args,
                ok=res.ok,
                summary=res.summary,
                data=res.data,
                verification_text=res.verification,
            )
            step.verification_status = ver.status.value
            step.verification = f"[{ver.status.value}] {ver.message}"
            self.working_memory.record_action(
                tool=step.tool,
                args=step.args,
                ok=res.ok,
                summary=res.summary,
                verification_status=ver.status.value,
                verification_detail=ver.message,
                data=res.data,
            )
            tool_records.append((step.tool, res.ok, res.data, res.summary))
            if res.ok:
                step.status = StepStatus.DONE
            else:
                step.status = StepStatus.FAILED
                step.error = res.summary
                any_failed = True
            self.task_manager.update_task(task)
            step_outputs.append(res.summary if used_structured_intent else f"Step {idx + 1} ({step.title}) [{'OK' if res.ok else 'FAILED'}]:\n{res.summary}")

        if task.is_cancelled:
            task.status = TaskStatus.CANCELLED
            task.final_response = "Task stopped safely."
            task.spoken_response = "Task stop చేశాను." if lang_style != "english" else "Task stopped safely."
            self.task_manager.update_task(task)
            return task

        # Synthesize detailed visual response & separate concise spoken response
        if used_structured_intent and len(tool_records) == 1 and tool_records[0][0] in (
            "folder_create", "file_create", "open_item", "folder_open", "file_open",
            "delete_item", "rename_item", "move_item", "copy_item", "browser_open",
            "app_open", "system_app_open", "file_search",
            "system_setting_get", "system_setting_set", "diagnose_slow_pc",
            "network_diagnostics", "security_status", "firewall_control",
            "service_manage", "process_manage", "startup_manage", "software_manage",
            "env_var_manage", "registry_read", "registry_search", "registry_modify",
            "registry_rollback", "uia_inspect", "uia_click", "uia_set_text",
            "window_manage", "keyboard_mouse",
            "browser_select_result", "browser_back", "media_control", "explorer_back",
        ):
            final_reply = "\n\n".join(step_outputs)
        else:
            synth_model = decision.model_used or self.model_manager.resolve_model("main") or ""
            final_reply = self._synthesize_response(text, step_outputs, synth_model, lang_mode)

        # Refresh session metadata after execution so UI/followup always reflects current state
        post_state = self.session.refresh_from_os(inspect_browser_uia=False)
        self.working_memory.sync_environment(post_state, self.context, self.browser)
        task.active_app = self.session.active_workflow_app or post_state.foreground_app or task.active_app
        task.active_session = " | ".join(
            b for b in (post_state.browser_site or self.browser.active_site, post_state.explorer_folder or self.apps.explorer.last_folder) if b
        ) or task.active_session
        task.current_tool = ""
        all_failed = bool(tool_records) and not any(ok for _, ok, _, _ in tool_records)
        task.status = TaskStatus.FAILED if (all_failed or (any_failed and len(step_outputs) == 1)) else TaskStatus.COMPLETED
        task.current_action = "Completed" if task.status == TaskStatus.COMPLETED else "Failed"
        task.final_response = final_reply
        task.spoken_response = format_spoken_response(text, task, tool_records, lang_style)
        self.working_memory.update_plan(
            status=task.status.value,
            current_step=task.steps[-1].title if task.steps else task.current_action,
            next_intended="",
            upcoming_plan=[],
        )
        self.task_manager.update_task(task)
        self.conversations.add_message("assistant", final_reply, language=lang_style)
        self.memory.record_task(task.task_id, text, task.status.value, final_reply[:300])
        log_action("task_complete", task.status.value, {"task_id": task.task_id, "steps": len(task.steps)})
        return task

    def _choose_fallback_step(self, failed_step, error_text: str, model: str):
        """Select a safe alternative strategy when a tool step fails."""
        from core.planner import PlannedStep

        tool = failed_step.tool
        args = failed_step.args or {}
        if tool == "system_setting_set":
            setting = str(args.get("setting", "")).lower()
            uri_map = {
                "bluetooth": ("Bluetooth Settings", "ms-settings:bluetooth"),
                "wifi": ("Wi-Fi Settings", "ms-settings:network-wifi"),
                "night_light": ("Night Light Settings", "ms-settings:nightlight"),
                "display_resolution": ("Display Settings", "ms-settings:display"),
            }
            if setting in uri_map and "settings" not in error_text.lower():
                label, uri = uri_map[setting]
                return PlannedStep(
                    title=f"Open {label} fallback",
                    tool="system_app_open",
                    args={"canonical_id": "windows_settings", "app_name": label, "uri_override": uri},
                )
        if model:
            return self.planner.recover_step(
                user_text=failed_step.title,
                failed_tool=tool,
                failed_args=args,
                error_text=error_text,
                context_summary=self.context.to_prompt_summary(),
            )
        return None

    def _synthesize_response(
        self,
        user_text: str,
        step_outputs: list[str],
        model: str,
        lang_mode: str,
    ) -> str:
        joined = "\n\n".join(step_outputs)
        if not model:
            return joined

        lang_style = detect_language_style(user_text)
        lang_hint = "English only (zero Telugu words)" if lang_style == "english" else lang_mode
        prompt = (
            f"User request: {user_text}\n\n"
            f"Verified tool execution results:\n{joined}\n\n"
            "Write a clear, helpful 2-3 sentence summary based strictly on the verified tool results above. "
            "If the user spoke English, respond in crisp natural English ONLY. If they spoke Roman Telugu + English, respond in natural Andhra Roman Telugu + English. "
            "MUST include the actual titles, counts, or error details from above—never reply with just 'checking...'. "
            "Do NOT claim success if any step failed.\n"
            'Return STRICT JSON ONLY: {"reply": "your informative response"}'
        )
        try:
            raw = self.model_manager.client.chat(
                model=model,
                messages=[
                    {"role": "system", "content": JARVIS_PERSONA_PROMPT + f"\nLanguage style for this reply: {lang_hint}"},
                    {"role": "user", "content": prompt},
                ],
                temperature=0.25,
                num_ctx=int(self.settings.get("ai.max_context_tokens", 8192)),
                keep_alive=str(self.settings.get("ai.keep_alive", "3m")),
                format_json=True,
                think=False,
                **self.model_manager.chat_kwargs(),
            )
            import json
            data = json.loads(raw)
            if isinstance(data, dict) and isinstance(data.get("reply"), str) and data["reply"].strip():
                reply = data["reply"].strip()
                if len(reply) < 35 and len(joined) > 60:
                    return f"{reply}\n\n{joined}"
                return reply
            return joined
        except OllamaCancelled:
            raise
        except Exception as exc:
            logger.debug("Response synthesis fell back to tool output: %s", exc)
            return joined
