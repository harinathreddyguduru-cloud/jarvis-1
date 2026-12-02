"""Token budgeting, observation clipping, and prompt overflow protection for local LLMs."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


def estimate_tokens(text: str) -> int:
    """Conservative local token estimate (~3.4 chars/token) safe for Qwen BPE + Telugu/English."""
    if not text:
        return 0
    return max(1, int(len(text) / 3.4) + 2)


def clip_text(text: str, max_chars: int = 1800, tail_keep: int = 400) -> str:
    """Trim verbose tool outputs while keeping both leading summary and trailing errors."""
    s = (text or "").strip()
    if max_chars <= 0:
        return ""
    if len(s) <= max_chars:
        return s
    if max_chars <= 24:
        return s[:max_chars]
    if tail_keep > 0 and max_chars > tail_keep + 60:
        head = max_chars - tail_keep - 28
        return f"{s[:head]}\n... [trimmed {len(s) - max_chars} chars] ...\n{s[-tail_keep:]}"
    return s[: max_chars - 20] + "\n... [truncated]"


@dataclass
class BudgetedPrompt:
    messages: list[dict[str, str]]
    estimated_tokens: int
    budget_limit: int
    trimmed_history_count: int = 0
    overflow_prevented: bool = False


class ContextBudgetManager:
    """Fits system prompt, dynamic tools, working memory, and history safely inside `num_ctx`."""

    def __init__(self, max_context_tokens: int = 8192, output_reserve: int = 1024) -> None:
        self.max_context_tokens = max(2048, int(max_context_tokens))
        self.output_reserve = max(512, min(2048, int(output_reserve)))
        self.safety_margin = 256

    @property
    def input_budget(self) -> int:
        return max(1024, self.max_context_tokens - self.output_reserve - self.safety_margin)

    def build_messages(
        self,
        system_prompt: str,
        user_turn: str,
        tool_catalog_text: str = "",
        working_memory_text: str = "",
        live_context_text: str = "",
        memory_text: str = "",
        conversation_summary: str = "",
        recent_history: list[dict[str, Any]] | None = None,
    ) -> BudgetedPrompt:
        budget = self.input_budget
        overflow_prevented = False

        # Trim auxiliary context blocks gracefully before touching system rules or user turn
        wm_txt = clip_text(working_memory_text, 2200, tail_keep=600)
        live_txt = clip_text(live_context_text, 1400, tail_keep=200)
        mem_txt = clip_text(memory_text, 900, tail_keep=0)
        sum_txt = clip_text(conversation_summary, 900, tail_keep=300)
        tools_txt = clip_text(tool_catalog_text, 4200, tail_keep=0)

        def _assemble_system() -> str:
            sections = [system_prompt.strip()]
            if tools_txt:
                sections.append(f"ACTIVE TOOLS FOR THIS STEP:\n{tools_txt}")
            if wm_txt:
                sections.append(f"EXECUTION CONTEXT (narrative summary only — do NOT echo this format):\n{wm_txt}")
            if live_txt:
                sections.append(f"LIVE WINDOWS / SESSION STATE:\n{live_txt}")
            if mem_txt:
                sections.append(f"RELEVANT MEMORIES & PREFERENCES:\n{mem_txt}")
            if sum_txt:
                sections.append(f"EARLIER CONVERSATION SUMMARY:\n{sum_txt}")
            return "\n\n".join(sections)

        sys_msg = _assemble_system()
        base_tokens = estimate_tokens(sys_msg) + estimate_tokens(user_turn) + 12

        # If static/context blocks exceed 78% of input budget, progressively compact optional blocks
        if base_tokens > int(budget * 0.78):
            overflow_prevented = True
            mem_txt = clip_text(mem_txt, 400, tail_keep=0)
            sum_txt = clip_text(sum_txt, 450, tail_keep=150)
            live_txt = clip_text(live_txt, 800, tail_keep=0)
            wm_txt = clip_text(wm_txt, 1400, tail_keep=400)
            sys_msg = _assemble_system()
            base_tokens = estimate_tokens(sys_msg) + estimate_tokens(user_turn) + 12

        if base_tokens > budget - 160:
            overflow_prevented = True
            tools_txt = clip_text(tools_txt, 2200, tail_keep=0)
            wm_txt = clip_text(wm_txt, 900, tail_keep=300)
            sys_msg = _assemble_system()
            base_tokens = estimate_tokens(sys_msg) + estimate_tokens(user_turn) + 12

        if base_tokens > budget:
            overflow_prevented = True
            avail_chars = max(120, int((budget - estimate_tokens(user_turn) - 16) * 3.4))
            sys_msg = clip_text(sys_msg, avail_chars, tail_keep=0)
            base_tokens = estimate_tokens(sys_msg) + estimate_tokens(user_turn) + 12

        # Fit as many newest conversation turns as budget allows
        hist = list(recent_history or [])
        kept_history: list[dict[str, str]] = []
        used = base_tokens
        trimmed_count = 0

        for turn in reversed(hist):
            role = str(turn.get("role", "user"))
            if role not in ("user", "assistant"):
                continue
            content = clip_text(str(turn.get("content", "")), 500, tail_keep=120)
            cost = estimate_tokens(content) + 6
            if used + cost <= budget:
                kept_history.append({"role": role, "content": content})
                used += cost
            else:
                trimmed_count += 1
                overflow_prevented = True

        kept_history.reverse()
        messages = [{"role": "system", "content": sys_msg}]
        messages.extend(kept_history)
        messages.append({"role": "user", "content": user_turn})

        return BudgetedPrompt(
            messages=messages,
            estimated_tokens=used,
            budget_limit=budget,
            trimmed_history_count=trimmed_count,
            overflow_prevented=overflow_prevented,
        )
