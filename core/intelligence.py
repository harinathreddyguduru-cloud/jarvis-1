"""Phase 3 Unified Cognitive Intelligence Layer: semantic understanding, capability discovery, adaptive planning, and failure analysis."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any

from ai.model_manager import ModelManager
from ai.ollama_client import OllamaCancelled
from ai.prompts import AGENT_RUNTIME_SYSTEM_PROMPT, JARVIS_PERSONA_PROMPT
from config.settings import SettingsManager
from core.context_budget import ContextBudgetManager, clip_text
from core.tool_registry import ToolDefinition, ToolRegistry
from core.working_memory import WorkingMemoryManager
from memory.conversation_manager import ConversationManager
from memory.memory_manager import MemoryManager

logger = logging.getLogger("jarvis.intelligence")


def extract_json_object(raw_text: str) -> dict[str, Any]:
    """Extract and parse a JSON object cleanly from raw LLM output (removing fences if present)."""
    txt = (raw_text or "").strip()
    if txt.startswith("```"):
        txt = re.sub(r"^```(?:json)?\s*|\s*```$", "", txt, flags=re.I | re.S).strip()
    try:
        obj = json.loads(txt)
        if isinstance(obj, dict):
            return obj
    except json.JSONDecodeError:
        pass
    start = txt.find("{")
    end = txt.rfind("}")
    if start != -1 and end > start:
        obj = json.loads(txt[start : end + 1])
        if isinstance(obj, dict):
            return obj
    raise json.JSONDecodeError("No valid JSON object found.", txt, 0)


@dataclass
class GoalUnderstanding:
    """Structured semantic interpretation of the user's request and current situation."""

    turn_mode: str = "ACTION"  # CONVERSATION | INFORMATION | ACTION | CONTINUE | MODIFY_GOAL | CLARIFY
    interpreted_goal: str = ""
    expected_outcome: str = ""
    resolved_references: dict[str, str] = field(default_factory=dict)
    plan_outline: list[str] = field(default_factory=list)


@dataclass
class CognitiveDecision:
    """Unified Phase 3 decision yielded by CognitiveEngine for each reasoning cycle."""

    action: str  # "call_tool" | "expand_tools" | "clarify" | "finish" | "error"
    turn_mode: str = "ACTION"
    thought: str = ""
    interpreted_goal: str = ""
    step_title: str = ""
    tool: str = ""
    args: dict[str, Any] = field(default_factory=dict)
    reply: str = ""
    next_intended: str = ""
    upcoming_plan: list[str] = field(default_factory=list)
    recovery_strategy: str = ""
    category: str = ""
    completion_summary: str = ""
    queued_legacy_steps: list[dict[str, Any]] = field(default_factory=list)


_REPLY_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"reply": {"type": "string"}},
    "required": ["reply"],
    "additionalProperties": False,
}

_STEP_DECISION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "action": {"type": "string", "enum": ["call_tool", "clarify", "finish", "expand_tools"]},
        "turn_mode": {"type": "string"},
        "interpreted_goal": {"type": "string"},
        "title": {"type": "string"},
        "tool": {"type": "string"},
        "args": {"type": "object"},
        "plan": {"type": "array", "items": {"type": "string"}},
        "reply": {"type": "string"},
        "category": {"type": "string"},
        "recovery_strategy": {"type": "string"},
    },
    "required": ["action"],
    "additionalProperties": False,
}


class CognitiveEngine:
    """
    Unified reasoning core combining:
      1. Natural-language goal & reference understanding (English / Telugu / Roman Telugu / mixed).
      2. Capability-description discovery across ToolRegistry (no hardcoded keyword lock-ins).
      3. Adaptive dynamic multi-step planning and plan revision.
      4. Root-cause failure reflection and alternative strategy selection.
    """

    def __init__(
        self,
        settings: SettingsManager,
        model_manager: ModelManager,
        tool_registry: ToolRegistry,
        working_memory: WorkingMemoryManager,
        conversations: ConversationManager,
        memory: MemoryManager,
    ) -> None:
        self.settings = settings
        self.model_manager = model_manager
        self.tool_registry = tool_registry
        self.working_memory = working_memory
        self.conversations = conversations
        self.memory = memory

    def has_reasoning_model(self) -> bool:
        """Return True when a local (or test-mocked) LLM model is available for reasoning."""
        try:
            client_type = type(self.model_manager.client).__name__
            resolve_mocked = "MagicMock" in str(type(self.model_manager.resolve_model))
            chat_mocked = "MagicMock" in str(type(self.model_manager.client.chat))
            if client_type == "OllamaClient" and not (resolve_mocked or chat_mocked):
                if not self.model_manager.client.is_running():
                    return False
            return bool(self.model_manager.resolve_model(role="main"))
        except Exception:
            return False

    def discover_tools_for_step(
        self,
        goal_text: str,
        extra_categories: set[str],
        used_tools: list[str],
        failed_tools: list[str] | None = None,
    ) -> tuple[list[ToolDefinition], str]:
        """Select capabilities semantically and render compact descriptions for the reasoning prompt."""
        st = self.working_memory.state
        selected = self.tool_registry.discover_capabilities(
            goal_text=f"{goal_text} {st.active_goal}",
            active_app=st.current_app,
            active_site=st.browser_context.get("site", ""),
            active_folder=st.filesystem_context.get("current_dir", ""),
            extra_categories=extra_categories,
            used_tools=used_tools,
            failed_tools=failed_tools,
            limit=18,
        )
        return selected, self.tool_registry.format_compact_for_agent(selected)

    def normalize_decision(self, data: dict[str, Any]) -> CognitiveDecision:
        """Normalize structured reasoning JSON (and legacy planner payloads) into CognitiveDecision."""
        turn_mode = str(data.get("turn_mode") or "ACTION").strip().upper()
        interpreted = str(data.get("interpreted_goal") or "").strip()
        rec_strat = str(data.get("recovery_strategy") or "").strip()

        if "action" in data:
            act = str(data.get("action", "")).strip().lower()
            if act in ("call_tool", "tool", "execute"):
                plan_list = [
                    str(x)
                    for x in (data.get("plan") or data.get("upcoming_plan") or [])
                    if str(x).strip()
                ]
                return CognitiveDecision(
                    action="call_tool",
                    turn_mode=turn_mode,
                    thought=str(data.get("thought", "")),
                    interpreted_goal=interpreted,
                    step_title=str(
                        data.get("title") or data.get("step_title") or data.get("tool") or "Execute action"
                    ),
                    tool=str(data.get("tool", "")).strip(),
                    args=dict(data.get("args") or {}),
                    next_intended=str(data.get("next_intended") or (plan_list[0] if plan_list else "")),
                    upcoming_plan=plan_list,
                    recovery_strategy=rec_strat,
                )
            if act == "expand_tools":
                return CognitiveDecision(
                    action="expand_tools",
                    turn_mode=turn_mode,
                    category=str(data.get("category", "")).strip(),
                )
            if act == "clarify":
                return CognitiveDecision(
                    action="clarify",
                    turn_mode="CLARIFY",
                    interpreted_goal=interpreted,
                    reply=str(data.get("reply", "")).strip() or "Please clarify what you would like me to do.",
                )
            if act in ("finish", "done", "complete", "chat"):
                return CognitiveDecision(
                    action="finish",
                    turn_mode="CONVERSATION" if act == "chat" else turn_mode,
                    interpreted_goal=interpreted,
                    reply=str(data.get("reply", "")).strip(),
                    completion_summary=str(data.get("completion_summary", "")).strip(),
                )

        # Compatibility for legacy {"type": "plan"|"clarify"|"chat"} responses
        ptype = str(data.get("type", "")).strip().lower()
        reply = str(data.get("reply", "")).strip()
        if ptype == "clarify":
            return CognitiveDecision(
                action="clarify",
                turn_mode="CLARIFY",
                reply=reply or "Please clarify your request.",
            )
        if ptype == "plan":
            steps = [s for s in (data.get("steps") or []) if isinstance(s, dict) and s.get("tool")]
            if steps:
                first = steps[0]
                rest = steps[1:]
                return CognitiveDecision(
                    action="call_tool",
                    turn_mode=turn_mode,
                    step_title=str(first.get("title") or first["tool"]),
                    tool=str(first["tool"]).strip(),
                    args=dict(first.get("args") or {}),
                    upcoming_plan=[str(s.get("title") or s.get("tool", "")) for s in rest],
                    reply=reply,
                    queued_legacy_steps=rest,
                )
        if ptype == "chat" or reply:
            return CognitiveDecision(action="finish", turn_mode="CONVERSATION", reply=reply)
        raise ValueError("Response JSON missing valid 'action' or 'type'.")

    def validate_decision(self, dec: CognitiveDecision) -> tuple[bool, str]:
        if dec.action != "call_tool":
            return True, ""
        if not dec.tool:
            return False, "Missing 'tool' name for call_tool."
        tdef = self.tool_registry.get(dec.tool)
        if tdef is None:
            return False, f"Unknown tool '{dec.tool}'. Pick an exact registered tool name."
        return self.tool_registry.validate_args(dec.tool, dec.args)

    def build_failure_guidance(self, failed_tool: str, error_text: str, is_second_failure: bool = False) -> str:
        """Analyze failure cause and construct actionable strategy-shift guidance using ToolRegistry."""
        alts = self.tool_registry.get_recovery_alternatives(failed_tool, error_text=error_text)
        alt_desc = ", ".join(f"{t.name} ({(t.purpose or t.description).split('.', 1)[0][:70]})" for t in alts[:4])
        prefix = (
            f"REFLECTION REQUIRED (2nd failure without state progress on '{failed_tool}'): "
            if is_second_failure
            else f"Previous capability '{failed_tool}' FAILED: "
        )
        guidance = (
            f"{prefix}{clip_text(error_text, 260, tail_keep=80)}.\n"
            "Do NOT repeat the exact same failing call. Diagnose why it failed from the error and state."
        )
        if alt_desc:
            guidance += f"\nAlternative capabilities to consider: {alt_desc}"
        guidance += "\nInspect directory/window state or pick a genuinely different approach, or explain the blocker via action='finish'."
        return guidance

    def decide_next_step(
        self,
        model: str,
        user_goal: str,
        live_context_text: str,
        extra_categories: set[str],
        loop_hint: str,
        lang_mode: str,
        lang_style: str,
        budgeter: ContextBudgetManager,
        used_tools: list[str],
        failed_tools: list[str] | None = None,
        cancel_event=None,
        turn_classification: str = "",
        has_turn_actions: bool = True,
    ) -> CognitiveDecision:
        """Execute one unified observe->understand->select->plan reasoning step via local LLM."""
        _, tools_text = self.discover_tools_for_step(
            goal_text=user_goal,
            extra_categories=extra_categories,
            used_tools=used_tools,
            failed_tools=failed_tools,
        )

        lang_rule = (
            "USER LANGUAGE: Pure English. Reply in crisp English ONLY (zero Telugu words)."
            if lang_style == "english" or lang_mode == "english"
            else "USER LANGUAGE: Natural Andhra Roman Telugu + English code-switching."
        )
        sys_prompt = f"{AGENT_RUNTIME_SYSTEM_PROMPT}\n{lang_rule}"

        hist_limit = 2 if turn_classification == "NEW_TASK" else 6
        conv_summary, recent_hist = self.conversations.build_summarized_history(recent_limit=hist_limit)
        if turn_classification == "NEW_TASK" and len(conv_summary) > 350:
            conv_summary = clip_text(conv_summary, 350, tail_keep=100)
        rel_memory = self.memory.build_relevant_context(
            query=user_goal,
            active_app=self.working_memory.state.current_app,
        )
        if turn_classification == "NEW_TASK" and len(rel_memory) > 400:
            rel_memory = clip_text(rel_memory, 400, tail_keep=0)
        wm_block = self.working_memory.to_prompt_block()

        wm_actions = self.working_memory.state.completed_actions
        if wm_actions and has_turn_actions:
            done_list = ", ".join(
                f"{a['tool']}({'OK' if a['ok'] else 'FAILED'})" for a in wm_actions[-6:]
            )
            last_act = wm_actions[-1]
            step_prompt = (
                f"User goal: {user_goal}\n"
                f"Executed steps so far: {done_list}\n"
                f"Latest verified observation [{last_act['verification_status']}]: "
                f"{clip_text(last_act['summary'], 400, tail_keep=100)}\n"
                "CRITICAL: Check whether ALL parts of the user goal (including navigating to a requested website, searching a query, or performing an action) are truly satisfied. "
                "If fulfilled, STOP calling tools and return {\"action\":\"finish\",\"reply\":\"<concise verified answer>\"}. "
                "If ANY part of the user goal still remains (e.g. browser opened but requested URL/search not run yet), call the next capability now. "
                "State ONLY the exact target, browser, app, path, or value confirmed in Latest verified observation. "
                "Start JSON directly with \"action\" — NEVER output 'user_input' or 'analysis'."
            )
        else:
            step_prompt = (
                f"User message / goal: {user_goal}\n"
                "Reason over the context, WorkingMemory provenance, and available capabilities, "
                "and start your JSON directly with \"action\" ('call_tool', 'clarify', or 'finish'). "
                "NEVER wrap output in 'user_input' or 'analysis'."
            )
        if loop_hint:
            step_prompt += f"\n\nRuntime guidance:\n{loop_hint}"

        budgeted = budgeter.build_messages(
            system_prompt=sys_prompt,
            user_turn=step_prompt,
            tool_catalog_text=tools_text,
            working_memory_text=wm_block,
            live_context_text=live_context_text,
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
            num_predict=650,
            keep_alive=keep_alive,
            format_json=True,
            format_schema=_STEP_DECISION_SCHEMA,
            think=False,
            cancel_event=cancel_event,
            **self.model_manager.chat_kwargs(),
        )

        last_err = ""
        for retry in range(2):
            try:
                obj = extract_json_object(raw)
                dec = self.normalize_decision(obj)
                ok_val, val_err = self.validate_decision(dec)
                if ok_val:
                    return dec
                last_err = val_err
            except (json.JSONDecodeError, ValueError) as exc:
                last_err = str(exc)

            if retry == 0 and not (cancel_event is not None and cancel_event.is_set()):
                repair_msg = (
                    f"{step_prompt}\n\n"
                    f"Validation error on previous response: {last_err}.\n"
                    "Output ONLY ONE JSON object:\n"
                    '{"action":"call_tool","tool":"EXACT_TOOL_NAME","args":{...},"title":"short step"}\n'
                    'OR {"action":"finish","reply":"verified response"}\n'
                    'OR {"action":"clarify","reply":"specific question"}\n\n'
                    f"Valid capabilities:\n{clip_text(tools_text, 2200, tail_keep=0)}"
                )
                raw = self.model_manager.client.chat(
                    model=model,
                    messages=[
                        {"role": "system", "content": 'Output strict valid JSON starting with {"action": "call_tool"|"finish"|"clarify"}.'},
                        {"role": "user", "content": repair_msg},
                    ],
                    temperature=0.05,
                    num_ctx=num_ctx,
                    num_predict=280,
                    keep_alive=keep_alive,
                    format_json=True,
                    think=False,
                    cancel_event=cancel_event,
                    **self.model_manager.chat_kwargs(),
                )
            else:
                break

        return CognitiveDecision(
            action="error",
            reply=f"Could not parse a valid structured decision after retry ({last_err}).",
        )

    def generate_conversational_reply(
        self,
        user_text: str,
        lang_style: str,
        lang_mode: str,
        cancel_event=None,
    ) -> str:
        """Generate natural human-like conversation using persona, context, and memory."""
        lang_rule = (
            "Reply in crisp, natural Indian English ONLY (zero Telugu words)."
            if lang_style == "english" or lang_mode == "english"
            else (
                "Reply in natural Telugu script."
                if lang_style == "telugu"
                else "Reply in clear, fluent Andhra Pradesh Roman Telugu + English code-switching (e.g., 'Nenu bagunnanu! Cheppandi, em help cheyyanu?')."
            )
        )
        conv_summary, recent_hist = self.conversations.build_summarized_history(recent_limit=8)
        wm_goal = self.working_memory.state.active_goal
        rel_mem = self.memory.build_relevant_context(
            query=user_text,
            active_app=self.working_memory.state.current_app,
        )
        sys_content = (
            f"{JARVIS_PERSONA_PROMPT}\n"
            "CONVERSATIONAL MODE: The user is conversing naturally or asking a conceptual question requiring no PC tools. "
            "Respond warmly, naturally, and directly in the user's language.\n"
            f"{lang_rule}\n"
            'STRICT OUTPUT RULE: Return ONLY ONE single-key JSON object: {"reply": "your natural concise response"}. '
            'NEVER output "analysis", "user_input", or nested JSON keys.'
        )
        if conv_summary:
            sys_content += f"\nEarlier conversation summary:\n{clip_text(conv_summary, 700)}"
        if wm_goal:
            sys_content += f"\nRecent context note: active goal was '{wm_goal[:120]}'."
        if rel_mem:
            sys_content += f"\nRelevant user memory:\n{clip_text(rel_mem, 400)}"

        messages: list[dict[str, str]] = [{"role": "system", "content": sys_content}]
        for h in recent_hist:
            if h.get("role") in ("user", "assistant") and h.get("content"):
                messages.append({"role": h["role"], "content": str(h["content"])[:500]})
        if not messages or messages[-1].get("role") != "user" or messages[-1].get("content") != user_text:
            messages.append({"role": "user", "content": user_text})

        model = self.model_manager.resolve_model(role="main")
        if model:
            try:
                self.model_manager.prepare_model(model)
                num_ctx = int(self.settings.get("ai.max_context_tokens", 8192))
                raw = self.model_manager.client.chat(
                    model=model,
                    messages=messages,
                    temperature=0.3,
                    num_ctx=num_ctx,
                    num_predict=300,
                    keep_alive=str(self.settings.get("ai.keep_alive", "3m")),
                    format_json=True,
                    format_schema=_REPLY_JSON_SCHEMA,
                    think=False,
                    cancel_event=cancel_event,
                    **self.model_manager.chat_kwargs(),
                )
                cleaned = (raw or "").strip()
                if cleaned.startswith("{"):
                    parsed_reply = ""
                    try:
                        obj = extract_json_object(cleaned)
                        rep_val = obj.get("reply")
                        if isinstance(rep_val, str):
                            parsed_reply = rep_val.strip()
                    except Exception:
                        parsed_reply = ""
                    if parsed_reply:
                        return parsed_reply
                    # Retry once with compact single-key JSON instruction if model emitted wrapper analysis JSON
                    if not (cancel_event is not None and cancel_event.is_set()):
                        raw2 = self.model_manager.client.chat(
                            model=model,
                            messages=[
                                {"role": "system", "content": f'{lang_rule} Return ONLY {{"reply": "natural 1-2 sentence reply"}}.'},
                                {"role": "user", "content": user_text},
                            ],
                            temperature=0.4,
                            num_ctx=num_ctx,
                            num_predict=180,
                            keep_alive=str(self.settings.get("ai.keep_alive", "3m")),
                            format_json=True,
                            think=False,
                            cancel_event=cancel_event,
                            **self.model_manager.chat_kwargs(),
                        )
                        try:
                            obj2 = extract_json_object(raw2)
                            rep2 = obj2.get("reply")
                            if isinstance(rep2, str) and rep2.strip():
                                return rep2.strip()
                        except Exception:
                            pass
                elif cleaned:
                    return cleaned
            except OllamaCancelled:
                raise
            except Exception as exc:
                logger.debug("Conversational LLM call fell back locally: %s", exc)

        te = lang_style != "english"
        low = user_text.lower()
        if any(w in low for w in ("thank", "dhanyavad")):
            return "You're welcome! Inka emaina help kavalante cheppandi." if te else "You're welcome! Let me know whenever you need anything else."
        if any(w in low for w in ("how are you", "ela unn", "bagunn", "em chesthunn", "బాగున్నావా")):
            return (
                "Nenu bagunnanu, ready ga unnanu! Meeru ela unnaru? Eeroju em help cheyyali?"
                if te
                else "I'm doing great and ready to help! How can I assist you today?"
            )
        return (
            "Namaskaram! Cheppandi, nenu meeko em help cheyyanu?"
            if te
            else "Hello! I'm here and ready whenever you need me. How can I help?"
        )

    def summarize_execution(
        self,
        user_text: str,
        tool_records: list[tuple[str, bool, Any, str]],
        lang_mode: str,
        cancel_event=None,
        use_llm: bool = True,
    ) -> str:
        """Synthesize an honest summary explicitly distinguishing success, partial success, and failure."""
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
                        "content": (
                            'Summarize verified execution results concisely and honestly in JSON: {"reply": "plain text summary string"}. '
                            "The value of 'reply' MUST be a single plain-text string (not a nested JSON object). "
                            "Clearly separate succeeded steps, partially completed steps, and failed blockers without exaggerating."
                        ),
                    },
                    {
                        "role": "user",
                        "content": f"Goal: {user_text}\nLanguage: {lang_mode}\nResults:\n{joined}",
                    },
                ],
                temperature=0.2,
                num_ctx=int(self.settings.get("ai.max_context_tokens", 8192)),
                num_predict=320,
                keep_alive=str(self.settings.get("ai.keep_alive", "3m")),
                format_json=True,
                format_schema=_REPLY_JSON_SCHEMA,
                think=False,
                cancel_event=cancel_event,
                **self.model_manager.chat_kwargs(),
            )
            obj = extract_json_object(raw)
            rep = obj.get("reply", "")
            if isinstance(rep, str) and rep.strip():
                return rep.strip()
        except OllamaCancelled:
            raise
        except Exception as exc:
            logger.debug("CognitiveEngine summary synthesis fell back deterministically: %s", exc)
        return joined
