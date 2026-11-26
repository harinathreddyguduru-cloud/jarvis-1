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

    def __init__(self, model_manager: ModelManager) -> None:
        self.model_manager = model_manager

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

        sys_content = PLANNER_SYSTEM_PROMPT
        if language_mode == "english" or detected_style == "english":
            sys_content += "\nUSER LANGUAGE FOR THIS TURN: Respond in clear, polite Indian English."
        elif language_mode == "telugu":
            sys_content += "\nUSER LANGUAGE FOR THIS TURN: Respond naturally in Telugu with English technical words."
        else:
            sys_content += "\nUSER LANGUAGE FOR THIS TURN: Respond in natural Andhra Pradesh Telugu + English code-switching."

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
