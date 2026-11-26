"""Main JARVIS assistant orchestrator tying AI planning, tools, memory, and voice together."""

from __future__ import annotations

import logging
import re
from typing import Callable

from ai.coding_agent import AutonomousCodingAgent
from ai.model_manager import ModelManager
from ai.prompts import JARVIS_PERSONA_PROMPT
from automation.application_control import ApplicationController
from automation.browser_control import BrowserController
from config.settings import SettingsManager
from core.context_manager import ContextTracker
from core.intent import parse_structured_intent
from core.logger import log_action
from core.permissions import PermissionManager
from core.planner import TaskPlanner
from core.router import ToolRouter
from core.speech_formatter import format_spoken_response
from core.task_manager import JarvisTask, StepStatus, TaskManager, TaskStatus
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

STOP_RE = re.compile(r"^\s*(?:jarvis\s*,?\s*)?(?:stop|cancel|abort|aapu)\s*[!.]*\s*$", re.I)


class JarvisAssistant:
    """High-level coordinator for JARVIS desktop operations."""

    def __init__(self, settings: SettingsManager | None = None) -> None:
        self.settings = settings or SettingsManager()
        self.db = Database(self.settings.get_data_dir() / "jarvis.db")
        self.memory = MemoryManager(self.db)
        self.conversations = ConversationManager(self.db)
        self.context = ContextTracker(self.db)
        self.reminders = ReminderManager(self.db)
        self.permissions = PermissionManager(self.settings)
        self.task_manager = TaskManager()

        self.model_manager = ModelManager(self.settings)
        self.planner = TaskPlanner(self.model_manager)

        self.apps = ApplicationController(self.settings, self.permissions)
        self.browser = BrowserController(self.settings, self.permissions)
        self.file_search = FileSearchTool(self.settings, self.permissions)
        self.file_manager = FileManagerTool(self.settings, self.permissions)
        self.coding_agent = AutonomousCodingAgent(self.settings, self.model_manager, self.permissions)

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
        )

        self.microphone = MicrophoneRecorder()
        self.stt = SpeechRecognizer(self.settings)
        self.tts = SpeechSynthesizer(self.settings)

    def handle_user_message(
        self,
        user_text: str,
        status_cb: Callable[[str], None] | None = None,
    ) -> JarvisTask:
        text = user_text.strip()
        if STOP_RE.match(text):
            cancelled = self.task_manager.cancel_active_task()
            self.tts.stop_speaking()
            task = self.task_manager.create_task(text)
            task.status = TaskStatus.COMPLETED
            task.final_response = (
                f"Active task '{cancelled.user_request}' stopped safely."
                if cancelled
                else "Currently running tasks ఏమీ లేవు."
            )
            task.spoken_response = "Task stop చేశాను." if cancelled else "Running tasks ఏమీ లేవు."
            self.task_manager.update_task(task)
            return task

        lang_style = detect_language_style(text)
        self.conversations.add_message("user", text, language=lang_style)

        task = self.task_manager.create_task(text)
        task.status = TaskStatus.PLANNING
        self.task_manager.update_task(task)
        if status_cb:
            status_cb("Understanding request...")

        lang_mode = str(self.settings.get("voice.language_mode", "telugu_english_mix"))

        # Stage 1: Structured Intent & Context Resolution
        intent = parse_structured_intent(text, self.context)
        if intent.handled and intent.action == "clarify":
            task.status = TaskStatus.WAITING_INPUT
            task.final_response = intent.clarify_message
            task.spoken_response = intent.clarify_message
            self.task_manager.update_task(task)
            self.conversations.add_message("assistant", task.final_response, language=lang_style)
            return task

        from core.planner import PlanDecision, PlannedStep

        used_structured_intent = False
        if intent.handled and intent.steps:
            used_structured_intent = True
            decision = PlanDecision(
                plan_type="plan",
                reply="",
                steps=[PlannedStep(title=s.title, tool=s.tool, args=s.args) for s in intent.steps],
                model_used="",
            )
        else:
            history = self.conversations.get_recent_messages(limit=10)
            mem_ctx = self.memory.build_context_snippet()
            ctx_summary = self.context.to_prompt_summary()
            combined_ctx = "\n\n".join(part for part in (mem_ctx, f"ACTIVE SESSION CONTEXT:\n{ctx_summary}" if ctx_summary else "") if part)

            decision = self.planner.plan(
                user_text=text,
                conversation_history=history,
                memory_context=combined_ctx,
                language_mode=lang_mode,
            )

        if decision.plan_type == "error":
            task.status = TaskStatus.FAILED
            task.error = decision.reply
            task.final_response = decision.reply
            task.spoken_response = format_spoken_response(text, task, [], lang_style)
            self.task_manager.update_task(task)
            self.conversations.add_message("assistant", decision.reply, language=lang_style)
            self.memory.record_task(task.task_id, text, task.status.value, decision.reply)
            return task

        if decision.plan_type == "clarify":
            task.status = TaskStatus.WAITING_INPUT
            task.final_response = decision.reply
            task.spoken_response = format_spoken_response(text, task, [], lang_style)
            self.task_manager.update_task(task)
            self.conversations.add_message("assistant", decision.reply, language=lang_style)
            return task

        if decision.plan_type == "chat":
            task.status = TaskStatus.COMPLETED
            task.final_response = decision.reply
            task.spoken_response = format_spoken_response(text, task, [], lang_style)
            self.task_manager.update_task(task)
            self.conversations.add_message("assistant", decision.reply, language=lang_style)
            self.memory.record_task(task.task_id, text, task.status.value, decision.reply)
            return task

        # Multi-step execution
        from core.task_manager import TaskStep

        max_steps = int(self.settings.get("security.max_task_steps", 12))
        task.steps = [
            TaskStep(index=i, title=s.title, tool=s.tool, args=s.args)
            for i, s in enumerate(decision.steps[:max_steps])
        ]
        task.status = TaskStatus.RUNNING
        self.task_manager.update_task(task)

        step_outputs: list[str] = []
        tool_records: list[tuple[str, bool, object, str]] = []
        any_failed = False

        for idx, step in enumerate(task.steps):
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
            step.status = StepStatus.RUNNING
            self.task_manager.update_task(task)
            if status_cb:
                status_cb(f"Step {idx + 1}/{len(task.steps)}: {step.title}")

            res = self.router.execute(step.tool, step.args, progress_cb=status_cb)
            step.result = res.summary
            step.verification = res.verification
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
            "delete_item", "rename_item", "move_item", "copy_item", "browser_open", "app_open", "file_search",
        ):
            final_reply = "\n\n".join(step_outputs)
        else:
            final_reply = self._synthesize_response(text, step_outputs, decision.model_used, lang_mode)

        task.current_tool = ""
        task.status = TaskStatus.FAILED if (any_failed and len(step_outputs) == 1) else TaskStatus.COMPLETED
        task.final_response = final_reply
        task.spoken_response = format_spoken_response(text, task, tool_records, lang_style)
        self.task_manager.update_task(task)
        self.conversations.add_message("assistant", final_reply, language=lang_style)
        self.memory.record_task(task.task_id, text, task.status.value, final_reply[:300])
        log_action("task_complete", task.status.value, {"task_id": task.task_id, "steps": len(task.steps)})
        return task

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

        prompt = (
            f"User request: {user_text}\n\n"
            f"Verified tool execution results:\n{joined}\n\n"
            "Write a clear, helpful 2-4 sentence summary based strictly on the verified tool results above. "
            "Match the user's script: if they wrote in English use Indian English; if they wrote in Roman Telugu use natural Andhra Roman Telugu + English (in Latin letters); use Telugu Unicode only if they wrote in Telugu Unicode. "
            "MUST include the actual titles, file paths, counts, or error details from above—never reply with just 'checking...'. "
            "Do NOT claim success if any step failed.\n"
            'Return STRICT JSON ONLY: {"reply": "your informative response"}'
        )
        try:
            raw = self.model_manager.client.chat(
                model=model,
                messages=[
                    {"role": "system", "content": JARVIS_PERSONA_PROMPT + f"\nLanguage mode: {lang_mode}"},
                    {"role": "user", "content": prompt},
                ],
                temperature=0.25,
                num_ctx=int(self.settings.get("ai.max_context_tokens", 3072)),
                keep_alive=str(self.settings.get("ai.keep_alive", "3m")),
                format_json=True,
                think=False,
            )
            import json
            data = json.loads(raw)
            if isinstance(data, dict) and isinstance(data.get("reply"), str) and data["reply"].strip():
                reply = data["reply"].strip()
                if len(reply) < 35 and len(joined) > 60:
                    return f"{reply}\n\n{joined}"
                return reply
            return joined
        except Exception:
            return joined
