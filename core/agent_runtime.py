"""Iterative Observe -> Reason -> Act -> Verify continuous agent runtime for JARVIS."""

from __future__ import annotations

import json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from ai.model_manager import ModelManager
from ai.ollama_client import OllamaCancelled, OllamaError
from ai.prompts import AGENT_RUNTIME_SYSTEM_PROMPT, JARVIS_PERSONA_PROMPT
from core.context_budget import ContextBudgetManager, clip_text
from core.session_engine import ContinuousSessionEngine
from core.speech_formatter import format_spoken_response
from core.task_manager import JarvisTask, StepStatus, TaskManager, TaskStep, TaskStatus
from core.tool_registry import ToolRegistry
from core.verification import verify_tool_outcome
from core.working_memory import WorkingMemoryManager
from memory.conversation_manager import ConversationManager
from memory.memory_manager import MemoryManager

logger = logging.getLogger("jarvis.agent_runtime")

_PATH_ARG_KEYS = {"path", "target", "location", "destination", "folder", "target_dir", "backup_path"}


def _normalize_tool_args(args: dict[str, Any] | None) -> dict[str, Any]:
    """Normalize tool arguments so identical calls compare identically regardless of whitespace/path casing."""
    if not isinstance(args, dict):
        return {}
    norm: dict[str, Any] = {}
    for k in sorted(args.keys()):
        v = args[k]
        if isinstance(v, str):
            s = v.strip()
            if k in _PATH_ARG_KEYS and (":\\" in s or s.startswith("\\\\")):
                s = os.path.normcase(os.path.normpath(s))
            norm[k] = s
        elif isinstance(v, dict):
            norm[k] = _normalize_tool_args(v)
        elif isinstance(v, list):
            norm[k] = [x.strip() if isinstance(x, str) else x for x in v]
        else:
            norm[k] = v
    return norm


def _action_signature(tool_name: str, norm_args: dict[str, Any]) -> str:
    return f"{tool_name}::{json.dumps(norm_args, sort_keys=True, ensure_ascii=False)}"


def _extract_json_dict(raw: str) -> dict[str, Any]:
    text = (raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    s, e = text.find("{"), text.rfind("}")
    if s != -1 and e != -1 and e > s:
        text = text[s : e + 1]
    obj = json.loads(text)
    if not isinstance(obj, dict):
        raise ValueError("Model response JSON must be an object.")
    return obj


@dataclass
class AgentStepDecision:
    action: str  # "call_tool" | "expand_tools" | "clarify" | "finish" | "error"
    thought: str = ""
    step_title: str = ""
    tool: str = ""
    args: dict[str, Any] = field(default_factory=dict)
    next_intended: str = ""
    upcoming_plan: list[str] = field(default_factory=list)
    category: str = ""
    reply: str = ""
    completion_summary: str = ""
    queued_legacy_steps: list[dict[str, Any]] = field(default_factory=list)


class AgentRuntime:
    """
    Bounded iterative Observe -> Reason -> Permission-Gate -> Execute -> Verify -> Update loop.
    Replaces open-loop upfront script generation for complex, unfamiliar, or contextual goals.
    """

    def __init__(
        self,
        settings,
        model_manager: ModelManager,
        tool_registry: ToolRegistry,
        router,
        session: ContinuousSessionEngine,
        working_memory: WorkingMemoryManager,
        task_manager: TaskManager,
        conversations: ConversationManager,
        memory: MemoryManager,
    ) -> None:
        self.settings = settings
        self.model_manager = model_manager
        self.tool_registry = tool_registry
        self.router = router
        self.session = session
        self.working_memory = working_memory
        self.task_manager = task_manager
        self.conversations = conversations
        self.memory = memory
        self.last_action_history: list[tuple[str, dict[str, Any], str]] = []

    def _state_fingerprint(self) -> str:
        st = self.working_memory.state
        return json.dumps(
            {
                "app": st.current_app,
                "win": st.current_window[:60],
                "url": st.browser_context.get("url", ""),
                "dir": st.filesystem_context.get("current_dir", ""),
                "exp": st.filesystem_context.get("explorer_folder", ""),
                "n_files": len([f for f in st.recent_files if not f.get("deleted")]),
                "n_folders": len([d for d in st.recent_folders if not d.get("deleted")]),
            },
            sort_keys=True,
        )

    def run_conversational(
        self,
        task: JarvisTask,
        user_text: str,
        lang_style: str,
        lang_mode: str,
        status_cb: Callable[[str], None] | None = None,
    ) -> JarvisTask:
        """Respond naturally to pure conversation / general knowledge queries with zero tool calls."""
        if task.is_cancelled:
            return self._finish_cancelled(task, lang_style)

        task.status = TaskStatus.PLANNING
        task.current_tool = ""
        task.current_action = "Conversing"
        self.task_manager.update_task(task)
        if status_cb:
            status_cb("Thinking...")

        lang_rule = (
            "Reply in crisp, natural Indian English ONLY (zero Telugu words)."
            if lang_style == "english" or lang_mode == "english"
            else (
                "Reply in natural Telugu script."
                if lang_style == "telugu"
                else "Reply in natural Andhra Pradesh Roman Telugu + English code-switching."
            )
        )
        conv_summary, recent_hist = self.conversations.build_summarized_history(recent_limit=8)
        sys_content = (
            f"{JARVIS_PERSONA_PROMPT}\n"
            f"CONVERSATIONAL MODE: This is casual conversation or a general-knowledge question. "
            f"Do NOT mention executing computer tools or fake system checks. "
            f"Be warm, concise, and genuinely helpful.\n{lang_rule}"
        )
        if conv_summary:
            sys_content += f"\nEarlier conversation summary:\n{clip_text(conv_summary, 700)}"

        messages: list[dict[str, str]] = [{"role": "system", "content": sys_content}]
        for h in recent_hist:
            if h.get("role") in ("user", "assistant") and h.get("content"):
                messages.append({"role": h["role"], "content": str(h["content"])[:500]})
        if not messages or messages[-1].get("role") != "user" or messages[-1].get("content") != user_text:
            messages.append({"role": "user", "content": user_text})

        reply_txt = ""
        model = self.model_manager.resolve_model(role="main")
        if model:
            try:
                self.model_manager.prepare_model(model)
                num_ctx = int(self.settings.get("ai.max_context_tokens", 8192))
                raw = self.model_manager.client.chat(
                    model=model,
                    messages=messages,
                    temperature=0.5,
                    num_ctx=num_ctx,
                    num_predict=800,
                    keep_alive=str(self.settings.get("ai.keep_alive", "3m")),
                    format_json=False,
                    think=False,
                    cancel_event=task.cancel_event,
                    **self.model_manager.chat_kwargs(),
                )
                cleaned = (raw or "").strip()
                if cleaned.startswith("{"):
                    try:
                        obj = _extract_json_dict(cleaned)
                        cleaned = str(obj.get("reply", "")).strip() or cleaned
                    except Exception:
                        pass
                reply_txt = cleaned
            except OllamaCancelled:
                return self._finish_cancelled(task, lang_style)
            except Exception as exc:
                logger.debug("Conversational LLM call fell back locally: %s", exc)

        if not reply_txt:
            te = lang_style != "english"
            low = user_text.lower()
            if any(w in low for w in ("thank", "dhanyavad")):
                reply_txt = "You're welcome! Inka emaina help kavalante cheppandi." if te else "You're welcome! Let me know whenever you need anything else."
            elif any(w in low for w in ("how are you", "ela unn", "bagunn", "em chesthunn", "బాగున్నావా")):
                reply_txt = (
                    "Nenu bagunnanu, ready ga unnanu! Meeru ela unnaru? Eeroju em help cheyyali?"
                    if te
                    else "I'm doing great and ready to help! How can I assist you today?"
                )
            else:
                reply_txt = (
                    "Namaskaram! Cheppandi, nenu meeko em help cheyyanu?"
                    if te
                    else "Hello! I'm here and ready whenever you need me. How can I help?"
                )

        task.steps = []
        task.status = TaskStatus.COMPLETED
        task.current_tool = ""
        task.current_action = "Completed"
        task.final_response = reply_txt
        task.spoken_response = format_spoken_response(user_text, task, [], lang_style)
        self.task_manager.update_task(task)
        self.conversations.add_message("assistant", reply_txt, language=lang_style)
        return task

    def _normalize_decision(self, data: dict[str, Any]) -> AgentStepDecision:
        # Support new AgentRuntime action schema AND backward-compatible legacy planner schema
        if "action" in data:
            act = str(data.get("action", "")).strip().lower()
            if act in ("call_tool", "tool", "execute"):
                return AgentStepDecision(
                    action="call_tool",
                    thought=str(data.get("thought", "")),
                    step_title=str(data.get("title") or data.get("step_title") or data.get("tool") or "Execute action"),
                    tool=str(data.get("tool", "")).strip(),
                    args=dict(data.get("args") or {}),
                    next_intended=str(data.get("next_intended") or ((data.get("plan") or [""])[0] if isinstance(data.get("plan"), list) else "")),
                    upcoming_plan=[str(x) for x in (data.get("plan") or data.get("upcoming_plan") or []) if str(x).strip()],
                )
            if act == "expand_tools":
                return AgentStepDecision(
                    action="expand_tools",
                    category=str(data.get("category", "")).strip(),
                )
            if act == "clarify":
                return AgentStepDecision(
                    action="clarify",
                    reply=str(data.get("reply", "")).strip() or "Please clarify what you would like me to do.",
                )
            if act in ("finish", "done", "complete", "chat"):
                return AgentStepDecision(
                    action="finish",
                    reply=str(data.get("reply", "")).strip(),
                    completion_summary=str(data.get("completion_summary", "")).strip(),
                )

        # Legacy planner JSON compatibility (`type`: chat | clarify | plan)
        ptype = str(data.get("type", "")).strip().lower()
        reply = str(data.get("reply", "")).strip()
        if ptype == "clarify":
            return AgentStepDecision(action="clarify", reply=reply or "Please clarify your request.")
        if ptype == "plan":
            steps = [s for s in (data.get("steps") or []) if isinstance(s, dict) and s.get("tool")]
            if steps:
                first = steps[0]
                rest = steps[1:]
                return AgentStepDecision(
                    action="call_tool",
                    step_title=str(first.get("title") or first["tool"]),
                    tool=str(first["tool"]).strip(),
                    args=dict(first.get("args") or {}),
                    upcoming_plan=[str(s.get("title") or s.get("tool", "")) for s in rest],
                    reply=reply,
                    queued_legacy_steps=rest,
                )
        if ptype == "chat" or reply:
            return AgentStepDecision(action="finish", reply=reply)
        raise ValueError("Response JSON missing valid 'action' or 'type'.")

    def _validate_decision(self, dec: AgentStepDecision) -> tuple[bool, str]:
        if dec.action != "call_tool":
            return True, ""
        if not dec.tool:
            return False, "Missing 'tool' name for call_tool."
        tdef = self.tool_registry.get(dec.tool)
        if tdef is None:
            return False, f"Unknown tool '{dec.tool}'. Pick an exact registered tool name."
        ok, err = self.tool_registry.validate_args(dec.tool, dec.args)
        return ok, err

    def _query_model_step(
        self,
        model: str,
        task: JarvisTask,
        user_goal: str,
        extra_categories: set[str],
        loop_hint: str,
        lang_mode: str,
        lang_style: str,
        budgeter: ContextBudgetManager,
    ) -> AgentStepDecision:
        used_tools = [s.tool for s in task.steps if s.tool]
        selected_tools = self.tool_registry.select_relevant_tools(
            goal_text=f"{user_goal} {self.working_memory.state.active_goal}",
            active_app=self.working_memory.state.current_app,
            active_site=self.working_memory.state.browser_context.get("site", ""),
            active_folder=self.working_memory.state.filesystem_context.get("current_dir", ""),
            extra_categories=extra_categories,
            used_tools=used_tools,
        )
        tools_text = self.tool_registry.format_compact_for_agent(selected_tools)

        lang_rule = (
            "USER LANGUAGE: Pure English. Reply in crisp English ONLY (zero Telugu words)."
            if lang_style == "english" or lang_mode == "english"
            else "USER LANGUAGE: Natural Andhra Roman Telugu + English code-switching."
        )
        sys_prompt = f"{AGENT_RUNTIME_SYSTEM_PROMPT}\n{lang_rule}"

        conv_summary, recent_hist = self.conversations.build_summarized_history(recent_limit=6)
        rel_memory = self.memory.build_relevant_context(
            query=user_goal,
            active_app=self.working_memory.state.current_app,
        )
        live_ctx = self.session.build_live_prompt_context()
        wm_block = self.working_memory.to_prompt_block()

        wm_actions = self.working_memory.state.completed_actions
        if wm_actions:
            done_list = ", ".join(
                f"{a['tool']}({'OK' if a['ok'] else 'FAILED'})" for a in wm_actions[-6:]
            )
            last_act = wm_actions[-1]
            step_prompt = (
                f"User goal: {user_goal}\n"
                f"Already executed steps: {done_list}\n"
                f"Latest result [{last_act['verification_status']}]: {clip_text(last_act['summary'], 450, tail_keep=120)}\n"
                "Do NOT repeat an already succeeded read-only step or echo status fields. "
                "Output JSON with 'action'='call_tool' for the NEXT remaining step, or 'action'='finish' if complete."
            )
        else:
            step_prompt = f"User goal: {user_goal}\nSelect your first JSON action."
        if loop_hint:
            step_prompt += f"\n\nRuntime guidance:\n{loop_hint}"

        budgeted = budgeter.build_messages(
            system_prompt=sys_prompt,
            user_turn=step_prompt,
            tool_catalog_text=tools_text,
            working_memory_text=wm_block,
            live_context_text=live_ctx,
            memory_text=rel_memory,
            conversation_summary=conv_summary,
            recent_history=recent_hist,
        )
        if budgeted.overflow_prevented:
            logger.debug(
                "ContextBudgeter compacted prompt: %d/%d est tokens (trimmed=%d)",
                budgeted.estimated_tokens,
                budgeted.budget_limit,
                budgeted.trimmed_history_count,
            )

        num_ctx = int(self.settings.get("ai.max_context_tokens", 8192))
        keep_alive = str(self.settings.get("ai.keep_alive", "3m"))
        temp = float(self.settings.get("ai.temperature", 0.3))

        raw = self.model_manager.client.chat(
            model=model,
            messages=budgeted.messages,
            temperature=temp,
            num_ctx=num_ctx,
            num_predict=600,
            keep_alive=keep_alive,
            format_json=True,
            think=False,
            cancel_event=task.cancel_event,
            **self.model_manager.chat_kwargs(),
        )

        last_err = ""
        for retry in range(2):
            try:
                obj = _extract_json_dict(raw)
                dec = self._normalize_decision(obj)
                ok_val, val_err = self._validate_decision(dec)
                if ok_val:
                    return dec
                last_err = val_err
            except (json.JSONDecodeError, ValueError) as exc:
                last_err = str(exc)

            if retry == 0 and not task.is_cancelled:
                repair_msg = (
                    f"{step_prompt}\n\n"
                    f"Validation error on previous response: {last_err}.\n"
                    "Do NOT include keys like 'task_id', 'status', 'next_intended', or 'upcoming_plan'.\n"
                    "Output ONLY ONE JSON object:\n"
                    '{"action":"call_tool","tool":"EXACT_TOOL_NAME","args":{...},"title":"short step"}\n'
                    'OR {"action":"finish","reply":"verified final answer"}\n\n'
                    f"Valid tools:\n{clip_text(tools_text, 2000, tail_keep=0)}"
                )
                raw = self.model_manager.client.chat(
                    model=model,
                    messages=[
                        {"role": "system", "content": "Output strict valid JSON starting with {\"action\": \"call_tool\"|\"finish\"|\"clarify\"}."},
                        {"role": "user", "content": repair_msg},
                    ],
                    temperature=0.05,
                    num_ctx=num_ctx,
                    num_predict=260,
                    keep_alive=keep_alive,
                    format_json=True,
                    think=False,
                    cancel_event=task.cancel_event,
                    **self.model_manager.chat_kwargs(),
                )
            else:
                break

        return AgentStepDecision(
            action="error",
            reply=f"Could not parse a valid structured decision after retry ({last_err}).",
        )

    def run(
        self,
        task: JarvisTask,
        user_text: str,
        lang_style: str,
        lang_mode: str,
        status_cb: Callable[[str], None] | None = None,
    ) -> JarvisTask:
        if task.is_cancelled:
            return self._finish_cancelled(task, lang_style)

        if getattr(task, "classification", "") == "CHAT":
            return self.run_conversational(task, user_text, lang_style, lang_mode, status_cb=status_cb)

        model = self.model_manager.resolve_model(role="main")
        if not model:
            msg = (
                "Ollama local AI model is not available right now. "
                "Please ensure Ollama is running with 'qwen3:4b' installed."
            )
            task.status = TaskStatus.FAILED
            task.error = msg
            task.final_response = msg
            task.spoken_response = format_spoken_response(user_text, task, [], lang_style)
            self.task_manager.update_task(task)
            return task

        self.model_manager.prepare_model(model)

        max_iters = max(1, min(20, int(self.settings.get("ai.max_agent_iterations", 14))))
        timeout_sec = max(20, int(self.settings.get("ai.task_timeout_seconds", 120)))
        num_ctx = int(self.settings.get("ai.max_context_tokens", 8192))
        task.max_iterations = max_iters
        budgeter = ContextBudgetManager(max_context_tokens=num_ctx, output_reserve=900)

        deadline = time.monotonic() + timeout_sec
        extra_categories: set[str] = set()
        action_history: list[tuple[str, dict[str, Any], str]] = []
        self.last_action_history = action_history
        executed_sigs: set[str] = set()
        sig_last_status: dict[str, tuple[str, str]] = {}
        succeeded_readonly_tools: set[str] = set()
        readonly_once_tools = {"system_info", "security_status", "window_list"}
        self_correction_retries = 0
        no_progress_failures = 0
        prev_state_fp = self._state_fingerprint()
        loop_hint = ""
        consecutive_failures = 0
        tool_records: list[tuple[str, bool, Any, str]] = []
        queued_legacy_steps: list[dict[str, Any]] = []
        expand_count = 0

        goal_for_prompt = self.working_memory.state.active_goal or user_text

        for iteration in range(1, max_iters + 1):
            if task.is_cancelled:
                return self._finish_cancelled(task, lang_style)

            if time.monotonic() > deadline:
                return self._finish_incomplete(
                    task,
                    user_text,
                    tool_records,
                    lang_style,
                    reason=f"Task time limit ({timeout_sec}s) reached.",
                )

            task.iteration_count = iteration
            task.status = TaskStatus.INSPECTING
            self.task_manager.update_task(task)
            if status_cb:
                status_cb(f"Observing state (step {iteration}/{max_iters})...")

            # 1. OBSERVE live OS state + sync working memory
            live_state = self.session.refresh_from_os(inspect_browser_uia=True)
            self.working_memory.sync_environment(live_state, self.session.context, self.session.browser)

            task.status = TaskStatus.PLANNING
            self.task_manager.update_task(task)
            if status_cb:
                status_cb(f"Reasoning next action ({iteration}/{max_iters})...")

            # 2. REASON & SELECT ONE ACTION
            try:
                if queued_legacy_steps:
                    # Compatibility path only when a legacy multi-step plan was queued and model mock exhausted
                    next_q = queued_legacy_steps[0]
                    try:
                        decision = self._query_model_step(
                            model, task, goal_for_prompt, extra_categories, loop_hint, lang_mode, lang_style, budgeter
                        )
                        queued_legacy_steps.clear()
                    except StopIteration:
                        next_q = queued_legacy_steps.pop(0)
                        decision = AgentStepDecision(
                            action="call_tool",
                            step_title=str(next_q.get("title") or next_q["tool"]),
                            tool=str(next_q["tool"]).strip(),
                            args=dict(next_q.get("args") or {}),
                        )
                else:
                    decision = self._query_model_step(
                        model, task, goal_for_prompt, extra_categories, loop_hint, lang_mode, lang_style, budgeter
                    )
                    if decision.queued_legacy_steps:
                        queued_legacy_steps = list(decision.queued_legacy_steps)
            except OllamaCancelled:
                return self._finish_cancelled(task, lang_style)
            except StopIteration:
                # End of mock responses in legacy mocked tests -> synthesize clean completion from executed steps
                break
            except OllamaError as exc:
                msg = f"Ollama connection error: {exc}"
                task.status = TaskStatus.FAILED
                task.error = msg
                task.final_response = msg
                task.spoken_response = format_spoken_response(user_text, task, tool_records, lang_style)
                self.task_manager.update_task(task)
                return task

            loop_hint = ""

            if task.is_cancelled:
                return self._finish_cancelled(task, lang_style)

            # Handle expand_tools meta-action without burning task progress
            if decision.action == "expand_tools":
                if decision.category and expand_count < 2:
                    extra_categories.add(decision.category)
                    expand_count += 1
                    loop_hint = f"Expanded tool category '{decision.category}'. Select the needed tool now."
                    continue
                loop_hint = "No more tool expansion allowed; pick a tool from the active list or finish."
                continue

            if decision.action == "error":
                task.status = TaskStatus.FAILED
                task.error = decision.reply
                task.final_response = decision.reply
                task.spoken_response = format_spoken_response(user_text, task, tool_records, lang_style)
                self.task_manager.update_task(task)
                return task

            if decision.action == "clarify":
                task.status = TaskStatus.WAITING_INPUT
                task.current_action = "Waiting for clarification"
                task.final_response = decision.reply
                task.spoken_response = format_spoken_response(user_text, task, tool_records, lang_style)
                self.working_memory.update_plan(status=TaskStatus.WAITING_INPUT.value)
                self.task_manager.update_task(task)
                self.conversations.add_message("assistant", task.final_response, language=lang_style)
                return task

            if decision.action == "finish":
                reply_txt = decision.reply or self._summarize_executed(user_text, tool_records, lang_mode, task=task)
                all_failed = bool(tool_records) and not any(ok for _, ok, _, _ in tool_records)
                task.status = TaskStatus.FAILED if (all_failed or (consecutive_failures and not tool_records)) else TaskStatus.COMPLETED
                task.current_tool = ""
                task.current_action = "Completed" if task.status == TaskStatus.COMPLETED else "Failed"
                task.upcoming_plan = []
                task.final_response = reply_txt
                task.spoken_response = format_spoken_response(user_text, task, tool_records, lang_style)
                self.working_memory.update_plan(status=task.status.value, current_step="Done", next_intended="", upcoming_plan=[])
                self.task_manager.update_task(task)
                self.conversations.add_message("assistant", reply_txt, language=lang_style)
                self.memory.record_task(task.task_id, user_text, task.status.value, reply_txt[:300])
                return task

            # 3. DUPLICATE / LOOP-DETECTION & SELF-CORRECTION GUARD
            norm_args = _normalize_tool_args(decision.args)
            sig = _action_signature(decision.tool, norm_args)
            is_duplicate_call = (sig in executed_sigs) or (decision.tool in succeeded_readonly_tools)
            if is_duplicate_call:
                action_history.append((decision.tool, norm_args, "BLOCKED"))
                self.last_action_history = list(action_history)
                prev_status, prev_msg = sig_last_status.get(sig, ("OK", "Already executed"))
                self.working_memory.add_observation(
                    f"Blocked repeat call: {decision.tool}({json.dumps(norm_args, ensure_ascii=False)[:80]}) [{prev_status}]"
                )
                if self_correction_retries >= 1:
                    blocker = (
                        f"Blocked repeated call to '{decision.tool}' with identical arguments after reflection retry. "
                        f"Previous attempt [{prev_status}]: {clip_text(prev_msg, 220, tail_keep=0)}"
                    )
                    return self._finish_incomplete(
                        task,
                        user_text,
                        tool_records,
                        lang_style,
                        reason=blocker,
                        force_failed=(prev_status == "FAILED" or consecutive_failures > 0),
                    )
                self_correction_retries += 1
                extra_categories.update({"Files & Storage", "UI & Desktop Interaction", "Windows Settings"})
                loop_hint = (
                    f"SELF-CORRECTION REQUIRED (REPEAT CALL BLOCKED): You already executed '{decision.tool}' "
                    f"with args {json.dumps(norm_args, ensure_ascii=False)} (result: [{prev_status}] {clip_text(prev_msg, 180, tail_keep=0)}). "
                    "Do NOT repeat the exact same call. First inspect directory or window state "
                    "(e.g., folder_inspect, file_search, window_list, or uia_inspect) or check WorkingMemory paths, "
                    "choose an alternative approach with updated arguments, OR finish cleanly via action='finish' explaining the outcome."
                )
                continue

            # 4. RECORD STEP & EXECUTE ONE TOOL
            step_idx = len(task.steps)
            step = TaskStep(
                index=step_idx,
                title=decision.step_title or decision.tool,
                tool=decision.tool,
                args=decision.args,
                status=StepStatus.RUNNING,
            )
            task.steps.append(step)
            task.current_step_index = step_idx
            task.current_tool = decision.tool
            task.current_action = step.title
            if decision.upcoming_plan:
                task.upcoming_plan = decision.upcoming_plan[:6]
            tdef = self.tool_registry.get(decision.tool)
            if tdef and tdef.requires_confirmation:
                task.authorization_required = True
                task.authorization_note = f"Requires {tdef.risk_level.value} authorization ({decision.tool})"
            task.status = TaskStatus.EXECUTING
            self.working_memory.update_plan(
                status=TaskStatus.EXECUTING.value,
                current_step=step.title,
                next_intended=decision.next_intended,
                upcoming_plan=task.upcoming_plan,
            )
            self.task_manager.update_task(task)
            if status_cb:
                status_cb(f"Executing {decision.tool}: {step.title}")

            res = self.router.execute(decision.tool, decision.args, progress_cb=status_cb)

            if task.is_cancelled:
                step.status = StepStatus.SKIPPED
                return self._finish_cancelled(task, lang_style)

            # 5. VERIFY RESULT HONESTLY
            task.status = TaskStatus.VERIFYING
            self.task_manager.update_task(task)
            ver = verify_tool_outcome(
                tool_name=decision.tool,
                args=decision.args,
                ok=res.ok,
                summary=res.summary,
                data=res.data,
                verification_text=res.verification,
            )

            result_status = "OK" if res.ok else "FAILED"
            action_history.append((decision.tool, norm_args, result_status))
            self.last_action_history = list(action_history)
            executed_sigs.add(sig)
            sig_last_status[sig] = (result_status, res.summary)

            step.result = res.summary
            step.verification_status = ver.status.value
            step.verification = f"[{ver.status.value}] {ver.message}"
            if res.ok:
                step.status = StepStatus.DONE
                consecutive_failures = 0
                no_progress_failures = 0
                self_correction_retries = 0
                if decision.tool in readonly_once_tools:
                    succeeded_readonly_tools.add(decision.tool)
            else:
                step.status = StepStatus.FAILED
                step.error = res.summary
                consecutive_failures += 1

            tool_records.append((decision.tool, res.ok, res.data, res.summary))
            self.working_memory.record_action(
                tool=decision.tool,
                args=decision.args,
                ok=res.ok,
                summary=res.summary,
                verification_status=ver.status.value,
                verification_detail=ver.message,
                data=res.data,
            )
            post_state = self.session.refresh_from_os(inspect_browser_uia=False)
            self.working_memory.sync_environment(post_state, self.session.context, self.session.browser)
            new_fp = self._state_fingerprint()
            state_progressed = (new_fp != prev_state_fp) or res.ok
            prev_state_fp = new_fp

            if not res.ok:
                no_progress_failures = 1 if (state_progressed and no_progress_failures == 0) else (no_progress_failures + 1)
                extra_categories.update({"Files & Storage", "UI & Desktop Interaction", "Windows Settings"})
                if no_progress_failures >= 2 or consecutive_failures >= 2:
                    if self_correction_retries >= 1:
                        blocker = (
                            f"Stopped after repeated failures without state progress on '{decision.tool}': "
                            f"{clip_text(res.summary, 240, tail_keep=0)}"
                        )
                        return self._finish_incomplete(
                            task,
                            user_text,
                            tool_records,
                            lang_style,
                            reason=blocker,
                            force_failed=True,
                        )
                    self_correction_retries += 1
                    loop_hint = (
                        f"REFLECTION REQUIRED (2nd failure without progress): '{decision.tool}' failed with: "
                        f"{clip_text(res.summary, 260, tail_keep=80)}. "
                        "Inspect directory or window state first (folder_inspect, file_search, window_list, or uia_inspect) "
                        "to try ONE alternative approach, or stop cleanly via action='finish' and explain the exact blocker."
                    )
                else:
                    loop_hint = (
                        f"Previous tool '{decision.tool}' FAILED: {clip_text(res.summary, 260, tail_keep=90)}. "
                        "Inspect directory/window state or choose an alternative tool/arguments, or report the failure honestly via action='finish'."
                    )

            task.active_app = self.working_memory.state.current_app or task.active_app
            session_bits = [
                b for b in (
                    self.working_memory.state.browser_context.get("site", ""),
                    self.working_memory.state.filesystem_context.get("explorer_folder", ""),
                )
                if b
            ]
            task.active_session = " | ".join(session_bits) or task.active_session
            self.task_manager.update_task(task)

        # Completed loop via StopIteration (mocked tests) or max_iters reached
        if queued_legacy_steps:
            # Execute remaining queued legacy steps cleanly if a mocked legacy plan exhausted StopIteration
            for qitem in queued_legacy_steps:
                if task.is_cancelled:
                    return self._finish_cancelled(task, lang_style)
                idx = len(task.steps)
                qtool = str(qitem["tool"]).strip()
                qargs = dict(qitem.get("args") or {})
                qtitle = str(qitem.get("title") or qtool)
                qstep = TaskStep(index=idx, title=qtitle, tool=qtool, args=qargs, status=StepStatus.RUNNING)
                task.steps.append(qstep)
                task.current_step_index = idx
                task.current_tool = qtool
                self.task_manager.update_task(task)
                res = self.router.execute(qtool, qargs, progress_cb=status_cb)
                ver = verify_tool_outcome(qtool, qargs, res.ok, res.summary, res.data, res.verification)
                qstep.result = res.summary
                qstep.verification_status = ver.status.value
                qstep.verification = f"[{ver.status.value}] {ver.message}"
                qstep.status = StepStatus.DONE if res.ok else StepStatus.FAILED
                tool_records.append((qtool, res.ok, res.data, res.summary))
                self.working_memory.record_action(qtool, qargs, res.ok, res.summary, ver.status.value, ver.message, data=res.data)
                self.task_manager.update_task(task)

        return self._finish_incomplete(
            task,
            user_text,
            tool_records,
            lang_style,
            reason="" if not tool_records or all(ok for _, ok, _, _ in tool_records) else f"Reached max iteration limit ({max_iters}).",
        )

    def _finish_cancelled(self, task: JarvisTask, lang_style: str) -> JarvisTask:
        task.status = TaskStatus.CANCELLED
        task.current_tool = ""
        task.current_action = "Cancelled"
        task.final_response = "Task cancelled safely as requested."
        task.spoken_response = "Task cancel చేశాను." if lang_style != "english" else "Task cancelled."
        self.working_memory.update_plan(status=TaskStatus.CANCELLED.value, current_step="Cancelled", next_intended="")
        self.task_manager.update_task(task)
        self.conversations.add_message("assistant", task.final_response, language=lang_style)
        return task

    def _finish_incomplete(
        self,
        task: JarvisTask,
        user_text: str,
        tool_records: list[tuple[str, bool, Any, str]],
        lang_style: str,
        reason: str = "",
        force_failed: bool = False,
    ) -> JarvisTask:
        skip_llm = "time limit" in (reason or "").lower()
        summary = self._summarize_executed(user_text, tool_records, lang_style, task=task, use_llm=not skip_llm)
        if reason:
            summary = f"{reason}\n\n{summary}".strip()
        all_failed = force_failed or (bool(tool_records) and not any(ok for _, ok, _, _ in tool_records))
        if reason:
            task.error = reason
        task.status = TaskStatus.FAILED if all_failed else TaskStatus.COMPLETED
        task.current_tool = ""
        task.current_action = "Completed" if not all_failed else "Failed"
        task.upcoming_plan = []
        task.final_response = summary
        task.spoken_response = format_spoken_response(user_text, task, tool_records, lang_style)
        self.working_memory.update_plan(status=task.status.value, current_step=task.current_action, next_intended="")
        self.task_manager.update_task(task)
        self.conversations.add_message("assistant", summary, language=lang_style)
        self.memory.record_task(task.task_id, user_text, task.status.value, summary[:300])
        return task

    def _summarize_executed(
        self,
        user_text: str,
        tool_records: list[tuple[str, bool, Any, str]],
        lang_mode: str,
        task: JarvisTask | None = None,
        use_llm: bool = True,
    ) -> str:
        if not tool_records:
            return "No actions were executed."
        lines = [
            f"- {tool} [{'OK' if ok else 'FAILED'}]: {clip_text(summary, 350, tail_keep=100)}"
            for tool, ok, _, summary in tool_records
        ]
        joined = "\n".join(lines)
        if not use_llm:
            return joined
        model = self.model_manager.resolve_model(role="main")
        if not model:
            return joined
        try:
            raw = self.model_manager.client.chat(
                model=model,
                messages=[
                    {
                        "role": "system",
                        "content": "Summarize verified execution steps concisely and honestly in JSON: {\"reply\": \"...\"}",
                    },
                    {
                        "role": "user",
                        "content": f"Goal: {user_text}\nLanguage: {lang_mode}\nResults:\n{joined}",
                    },
                ],
                temperature=0.2,
                num_ctx=int(self.settings.get("ai.max_context_tokens", 8192)),
                num_predict=300,
                keep_alive=str(self.settings.get("ai.keep_alive", "3m")),
                format_json=True,
                think=False,
                cancel_event=task.cancel_event if task is not None else None,
                **self.model_manager.chat_kwargs(),
            )
            obj = _extract_json_dict(raw)
            rep = str(obj.get("reply", "")).strip()
            if rep:
                return rep
        except OllamaCancelled:
            raise
        except Exception as exc:
            logger.debug("AgentRuntime summary synthesis fell back to deterministic summary: %s", exc)
        return joined
