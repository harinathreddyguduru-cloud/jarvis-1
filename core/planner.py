"""AI task planner converting natural Telugu-English requests into structured tool plans."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any

from ai.model_manager import ModelManager
from ai.ollama_client import OllamaError
from ai.prompts import PLANNER_SYSTEM_PROMPT
from core.tool_registry import ToolRegistry

logger = logging.getLogger("jarvis.planner")


@dataclass
class PlannedStep:
    title: str
    tool: str
    args: dict[str, Any] = field(default_factory=dict)


@dataclass
class PlanDecision:
    plan_type: str  # "chat" | "clarify" | "plan" | "error"
    reply: str
    steps: list[PlannedStep] = field(default_factory=list)
    model_used: str = ""


def _parse_json_object(raw: str) -> dict[str, Any]:
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1 and end > start:
        text = text[start : end + 1]
    return json.loads(text)


class TaskPlanner:
    """Uses local Ollama model to produce validated, structured execution plans."""

    def __init__(self, model_manager: ModelManager, tool_registry: ToolRegistry | None = None) -> None:
        self.model_manager = model_manager
        self.tool_registry = tool_registry or ToolRegistry()

    def plan(
        self,
        user_text: str,
        conversation_history: list[dict[str, str]],
        memory_context: str = "",
        language_mode: str = "telugu_english_mix",
    ) -> PlanDecision:
        model = self.model_manager.resolve_model(role="main")
        if not model:
            return PlanDecision(
                plan_type="error",
                reply=(
                    "Ollama lo local AI model ఇంకా install కాలేదు. "
                    "Settings -> AI Models లో 'qwen3:4b' (~2.33 GB) pull చేశాక నేను intelligent planning & conversation చేయగలను."
                ),
            )

        self.model_manager.prepare_model(model)

        from voice.language_handler import detect_language_style
        detected_style = detect_language_style(user_text)

        tools_catalog = self.tool_registry.format_for_planner()
        sys_content = PLANNER_SYSTEM_PROMPT + f"\n\nREGISTERED TOOLS & ARGUMENTS:\n{tools_catalog}\n"
        if language_mode == "english" or detected_style == "english":
            # Strip Telugu-example bias for small local models when user explicitly spoke pure English
            sys_content = sys_content.split("PLANNING EXAMPLES:")[0] + (
                'PLANNING EXAMPLES:\n'
                '- User: "Jarvis, how are you?" -> {"type":"chat","reply":"I\'m doing great and ready to assist you. How can I help today?","steps":[]}\n'
                '- User: "Turn Bluetooth off." -> {"type":"plan","reply":"Turning Bluetooth off.","steps":[{"title":"Turn Bluetooth off","tool":"system_setting_set","args":{"setting":"bluetooth","value":"off"}}]}\n'
                '- User: "Find why my computer is slow." -> {"type":"plan","reply":"Inspecting CPU, RAM, startup apps, and temporary storage.","steps":[{"title":"Diagnose PC speed","tool":"diagnose_slow_pc","args":{"apply_safe_cleanup":false}}]}\n'
                '- User: "Search for the latest AI news." -> {"type":"plan","reply":"Searching for the latest AI news in Brave.","steps":[{"title":"Search latest AI news in Brave","tool":"browser_search","args":{"query":"latest AI news","browser":"brave","summarize":true}}]}\n'
                f"\nREGISTERED TOOLS & ARGUMENTS:\n{tools_catalog}\n"
                "\nCRITICAL LANGUAGE RULE: The user spoke PURE ENGLISH. Reply strictly in clear, natural English with ZERO Telugu words."
            )
        elif language_mode == "telugu":
            sys_content += "\nUSER LANGUAGE FOR THIS TURN: Respond naturally in Telugu with English technical words."
        else:
            sys_content += "\nUSER LANGUAGE FOR THIS TURN: Respond naturally in polite Andhra Pradesh Telugu + English code-switching."

        if memory_context:
            sys_content += f"\n\nRELEVANT LOCAL CONTEXT:\n{memory_context}"

        messages: list[dict[str, str]] = [{"role": "system", "content": sys_content}]
        for turn in conversation_history[-8:]:
            role = turn.get("role", "user")
            if role in ("user", "assistant"):
                messages.append({"role": role, "content": turn.get("content", "")})
        messages.append({"role": "user", "content": user_text})

        try:
            raw = self.model_manager.client.chat(
                model=model,
                messages=messages,
                temperature=float(self.model_manager.settings.get("ai.temperature", 0.3)),
                num_ctx=int(self.model_manager.settings.get("ai.max_context_tokens", 4096)),
                keep_alive=str(self.model_manager.settings.get("ai.keep_alive", "3m")),
                format_json=True,
                think=False,
                **self.model_manager.chat_kwargs(),
            )
            data = _parse_json_object(raw)
        except OllamaError as exc:
            return PlanDecision(
                plan_type="error",
                reply=f"Ollama connection error: {exc}. Ollama running lo undo ledho check cheyyandi.",
                model_used=model,
            )
        except (json.JSONDecodeError, ValueError) as exc:
            logger.warning("Planner JSON parse fallback: %s | raw=%s", exc, raw[:300])
            clean_reply = raw.strip()
            if clean_reply.startswith("{"):
                clean_reply = "Sorry, mee request clear ga artham kaaledu. Konchem detail ga cheppagalara?"
            return PlanDecision(
                plan_type="chat",
                reply=clean_reply or "Sorry, mee request clear ga artham kaaledu. Konchem detail ga cheppagalara?",
                model_used=model,
            )

        ptype = str(data.get("type", "chat")).lower()
        if ptype not in ("chat", "clarify", "plan"):
            ptype = "chat"
        reply = str(data.get("reply", "")).strip()
        steps: list[PlannedStep] = []
        if ptype == "plan":
            for item in data.get("steps", []) or []:
                if isinstance(item, dict) and item.get("tool"):
                    steps.append(
                        PlannedStep(
                            title=str(item.get("title") or item["tool"]),
                            tool=str(item["tool"]).strip(),
                            args=dict(item.get("args") or {}),
                        )
                    )
            if not steps:
                ptype = "chat"

        if not reply and ptype in ("chat", "clarify"):
            reply = "Cheppandi, nenu ela help cheyyagalanu? Please clarify your request."

        # Guard against small models claiming to check reminders/tasks without emitting the tool step
        low_req = user_text.lower()
        if ptype in ("chat", "clarify") and not steps and any(w in low_req for w in ("tasks", "reminders", "reminder")) and any(
            w in low_req for w in ("what", "em", "enti", "list", "ivala", "today", "pending", "complete")
        ):
            ptype = "plan"
            steps = [PlannedStep(title="List pending reminders", tool="reminder_list", args={"filter": "pending"})]

        return PlanDecision(plan_type=ptype, reply=reply, steps=steps, model_used=model)

    def recover_step(
        self,
        user_text: str,
        failed_tool: str,
        failed_args: dict[str, Any],
        error_text: str,
        context_summary: str = "",
    ) -> PlannedStep | None:
        """Ask local Ollama to propose one concrete alternative tool step after a step failure."""
        model = self.model_manager.resolve_model(role="main")
        if not model:
            return None
        tools_catalog = self.tool_registry.format_for_planner()
        prompt = (
            f"Original goal: {user_text}\n"
            f"Failed step tool: {failed_tool} args={json.dumps(failed_args)}\n"
            f"Observed error: {error_text[:400]}\n"
            + (f"Context:\n{context_summary}\n" if context_summary else "")
            + f"\nAvailable registered tools:\n{tools_catalog}\n\n"
            "Choose ONE alternative tool step to recover and achieve the user's goal using a different method "
            "(for example: UI Automation fallback, Windows Settings URI, software lookup, or file search). "
            'If no valid recovery exists, return {"recoverable": false}.\n'
            'Return STRICT JSON ONLY: {"recoverable": true, "title": "...", "tool": "...", "args": {...}}'
        )
        try:
            raw = self.model_manager.client.chat(
                model=model,
                messages=[
                    {"role": "system", "content": "You are an autonomous Windows recovery planner. Output strict JSON only."},
                    {"role": "user", "content": prompt},
                ],
                temperature=0.15,
                num_ctx=int(self.model_manager.settings.get("ai.max_context_tokens", 3072)),
                keep_alive=str(self.model_manager.settings.get("ai.keep_alive", "3m")),
                format_json=True,
                think=False,
                **self.model_manager.chat_kwargs(),
            )
            obj = _parse_json_object(raw)
            if obj.get("recoverable") and obj.get("tool") and str(obj["tool"]).strip() != failed_tool:
                tool_name = str(obj["tool"]).strip()
                if self.tool_registry.get(tool_name) is not None:
                    return PlannedStep(
                        title=str(obj.get("title") or f"Recover via {tool_name}"),
                        tool=tool_name,
                        args=dict(obj.get("args") or {}),
                    )
        except Exception as exc:
            logger.debug("Recovery planner skipped: %s", exc)
        return None
