"""Continuous Computer Session Engine tracking real Windows state, active apps, browser & Explorer context."""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import psutil
import win32gui
import win32process

from ai.prompts import TURN_CLASSIFIER_PROMPT
from automation.windows_control import list_visible_windows

logger = logging.getLogger("jarvis.session")

VALID_TURN_CLASSES = ("CHAT", "CONTINUE", "MODIFY_GOAL", "INTERRUPT", "CANCEL", "NEW_TASK", "CLARIFY")

_RELATION_MAP = {
    "CHAT": "chat",
    "CONTINUE": "continuation",
    "MODIFY_GOAL": "continuation",
    "INTERRUPT": "interrupt",
    "CANCEL": "cancel",
    "NEW_TASK": "new_task",
    "CLARIFY": "clarify",
}

_PURE_CHAT_GREETING_RE = re.compile(
    r"^(?:"
    r"(?:hi|hello|hey|hii+|heyy+|yo|hola|namaskaram|namaste|vanakkam|morning|evening|afternoon)"
    r"|good\s+(?:morning|afternoon|evening|night)"
    r"|(?:how\s+are\s+you|how\s+r\s+u|how\s+you\s+doing|how\s+is\s+it\s+going|what'?s\s+up|wassup)"
    r"|(?:ela\s+unn(?:av|avu|aru)|bagunn(?:ava|ara)|em\s+chesthunn(?:av|aru)|em\s+sangathi|baagunnava)"
    r"|(?:who\s+are\s+you|what\s+(?:is\s+your\s+name|can\s+you\s+do)|nee\s+peru\s+enti|nuvvu\s+evaru)"
    r"|(?:thank(?:\s+you|\s*s)|dhanyavadalu|thanks\s+a\s+lot|thank\s+you\s+(?:so\s+much|bro|ra|andi))"
    r"|(?:nuvvu\s+super|you\s+are\s+(?:awesome|great|the\s+best))"
    r"|(?:ok(?:ay)?|cool|nice|great|awesome|super|super\s+ra|good\s+job|well\s+done|got\s+it|bye|good\s*bye|see\s+you)"
    r"|(?:tell\s+me\s+(?:a\s+)?joke|(?:oka\s+)?joke\s+chepp(?:u|andi))"
    r"|(?:నమస్కారం|బాగున్నావా|బాగున్నారా|నీ\s+పేరు\s+ఏమిటి|ధన్యవాదాలు|ఏం\s+చేస్తున్నావు)"
    r")(?:\s+(?:ra|andi|bro|sir|mate|today|now))*"
    r"(?:[,.\s!?]+(?:bagunn(?:ava|ara)|ela\s+unn(?:av|avu|aru)|nuvvu\s+super|thank(?:\s+you|\s*s)|ra|andi|bro))*"
    r"\s*[!.,?]*$",
    re.I,
)

_CONCEPTUAL_QUESTION_RE = re.compile(
    r"^(?:what\s+(?:is|are|was|were)|who\s+(?:is|are|was|were)|why\s+(?:is|are|do|does|did)"
    r"|how\s+(?:does|do|did|is|to|many\s+(?:planets|states|days|hours|continents|bones|colors))"
    r"|explain|define|describe|tell\s+me\s+about|can\s+you\s+explain|difference\s+between|meaning\s+of)\b"
    r"|\b(?:ante\s+enti|ante\s+emiti|gurinchi\s+(?:cheppu|cheppandi|explain)|ela\s+work\s+avtundi|enduku\s+avtundi)\b"
    r"|(?:అంటే\s+ఏమిటి|గురించి\s+చెప్పు|ఏమిటి\s*\?*)$",
    re.I,
)

_ACTION_OR_SYSTEM_CUE_RE = re.compile(
    r"\b(open|launch|start|close|kill|stop|cancel|abort|create|make|build|generate|write|"
    r"delete|remove|trash|erase|rename|move|copy|search|find|locate|browse|visit|navigate|"
    r"click|type|press|scroll|play|pause|resume|install|uninstall|enable|disable|toggle|"
    r"turn\s+on|turn\s+off|switch|set|change|increase|decrease|optimize|speed\s+up|troubleshoot|"
    r"diagnose|flush|scan|clean|organize|check|inspect|list|count|run|execute|test|fix|debug|"
    r"export|summarize|remind|remember|save|capture|screenshot|focus|minimize|maximize|restore|"
    r"snap|go\s+back|go\s+to|select|edit|modify|add|insert|append|"
    r"teeseyyi|teeyyi|pettu|chudu|chudali|chupinchu|vellu|vellandi|vellali|rayi|"
    r"penchu|thagginchu|aapu|modatidi|rendodi|mudodi|ekkada|enno|enni|tayaru|"
    r"file|files|folder|folders|directory|dir|desktop|documents|downloads|pictures|photos|"
    r"images|videos|music|explorer|brave|edge|chrome|browser|youtube|instagram|gmail|"
    r"github|whatsapp|google|url|website|tab|window|windows|settings|control\s+panel|"
    r"task\s+manager|device\s+manager|regedit|registry|terminal|powershell|cmd|notepad|"
    r"calculator|bluetooth|wi-?fi|volume|brightness|battery|cpu|ram|gpu|vram|disk|"
    r"storage|network|dns|firewall|defender|antivirus|service|services|process|processes|"
    r"startup|driver|drivers|reminder|reminders|todo|task|tasks|pc|computer|laptop|screen|"
    r"slide|powerpoint|vscode)\b"
    r"|[A-Za-z]:\\"
    r"|\b[a-zA-Z0-9_\-]+\.(?:py|txt|json|pdf|docx?|xlsx?|pptx?|png|jpe?g|webp|mp4|mkv|zip|exe|bat|ps1|md|csv)\b",
    re.I,
)

_LOCAL_OR_IMPERATIVE_IN_QUESTION_RE = re.compile(
    r"\b(my|na|naa|nenu|ivala|repu|this\s+pc|this\s+computer|this\s+folder|that\s+folder|that\s+file|"
    r"the\s+folder|the\s+file|current|running|installed|pending|desktop|documents|downloads|pictures|"
    r"photos|images|videos|files|folders|battery|cpu|ram|gpu|vram|disk|volume|brightness|bluetooth|wi-?fi|"
    r"internet|network|slow|fix|troubleshoot|error|crash|"
    r"firewall|defender|services|processes|reminders|open|launch|create|make|delete|remove|count|list|"
    r"how\s+many\s+(?:images|photos|pictures|files|folders|videos|items)|enno|enni|search\s+(?:on|in)|"
    r"brave|edge|youtube|explorer)\b"
    r"|[A-Za-z]:\\"
    r"|\b[a-zA-Z0-9_\-]+\.[a-zA-Z0-9]{1,6}\b",
    re.I,
)

CONTINUATION_CUES_RE = re.compile(
    r"\b(it|this|that|these|those|the\s+first\s+one|first\s+(?:one|video|result|link|item|file)|"
    r"(?:1st|2nd|3rd|4th|5th|second|third|fourth|fifth)\s+(?:one|video|result|link|item|file)?|"
    r"previous\s+(?:file|folder|result|page)|folder\s+we\s+just|just\s+(?:created|opened|made)|"
    r"current\s+(?:page|folder|tab|app)|same\s+(?:app|application|window|folder|tab)|"
    r"go\s+back|back\b|continue|next\s+step|do\s+the\s+same|play\s+it|pause\s+it|"
    r"open\s+it|search\s+there|search\s+here|move\s+that|move\s+these|close\s+it|another\s+(?:one|video|trailer|search))\b",
    re.I,
)


def is_conversational_turn(user_text: str) -> bool:
    """
    Return True ONLY when the utterance is purely conversational (greeting, small talk,
    acknowledgement, or general knowledge question) requiring zero computer/file/app tools.
    """
    raw = (user_text or "").strip()
    if not raw:
        return True
    cleaned = re.sub(r"^\s*(?:(?:hey|ok|hi|hello)\s+)?jarvis\s*[,.:;\-]?\s*", "", raw, flags=re.I).strip()
    if not cleaned:
        return True
    cleaned_no_name = re.sub(r"\bjarvis\b", "", cleaned, flags=re.I)
    cleaned_no_name = re.sub(r"\s+", " ", cleaned_no_name).strip(" ,.:;!?-")
    if not cleaned_no_name:
        return True

    if _PURE_CHAT_GREETING_RE.match(cleaned_no_name) or _PURE_CHAT_GREETING_RE.match(cleaned):
        return True

    if _CONCEPTUAL_QUESTION_RE.search(cleaned_no_name) and not _LOCAL_OR_IMPERATIVE_IN_QUESTION_RE.search(cleaned_no_name):
        return True

    # Subtle or indirect inputs flow to CognitiveEngine rather than keyword guesses.
    return False


@dataclass
class LiveWindowSession:
    app_id: str  # "brave" | "edge" | "explorer" | "vscode" | "notepad" | etc.
    process_name: str
    hwnd: int
    title: str
    state: str = "open"  # "foreground" | "open" | "minimized"
    url: str = ""
    site: str = ""
    folder: str = ""


@dataclass
class TurnClassification:
    relation: str  # backward-compatible: "continuation" | "same_app_task" | "new_task" | "cancel" | "clarify" | "interrupt"
    classification: str = "NEW_TASK"  # "CONTINUE" | "MODIFY_GOAL" | "INTERRUPT" | "CANCEL" | "NEW_TASK" | "CLARIFY"
    updated_goal: str = ""
    active_app: str = ""
    active_site: str = ""
    active_folder: str = ""
    reason: str = ""
    used_llm: bool = False


@dataclass
class LiveSystemState:
    foreground_app: str = ""
    foreground_title: str = ""
    foreground_hwnd: int = 0
    sessions: dict[str, LiveWindowSession] = field(default_factory=dict)
    explorer_folder: str = ""
    explorer_hwnd: int = 0
    explorer_selected: list[str] = field(default_factory=list)
    active_browser: str = ""
    browser_title: str = ""
    browser_url: str = ""
    browser_site: str = ""
    browser_tabs: list[str] = field(default_factory=list)
    observed_at: float = 0.0


def _identify_app_from_process(proc_name: str, title: str = "") -> str:
    p = (proc_name or "").lower()
    t = (title or "").lower()
    if "brave" in p:
        return "brave"
    if "msedge" in p:
        return "edge"
    if "chrome" in p:
        return "chrome"
    if "explorer" in p:
        return "explorer"
    if "code" in p:
        return "vscode"
    if "notepad" in p:
        return "notepad"
    if "calc" in p:
        return "calculator"
    if "windowsterminal" in p or "wt.exe" in p:
        return "terminal"
    if "powershell" in p:
        return "powershell"
    if "systemsettings" in p:
        return "windows_settings"
    return p.removesuffix(".exe") or t[:24]


class ContinuousSessionEngine:
    """
    Observes the live Windows desktop (foreground app, visible windows, File Explorer COM state,
    active Browser window/site/URL/tabs) and combines it with persistent ContextTracker state.
    """

    def __init__(self, context_tracker, explorer_ctrl, browser_ctrl) -> None:
        self.context = context_tracker
        self.explorer = explorer_ctrl
        self.browser = browser_ctrl
        self.state = LiveSystemState()
        self.active_workflow_app: str = ""
        self.last_turn_goal: str = ""
        self._last_observed_explorer_folder: str = ""

    def refresh_from_os(self, inspect_browser_uia: bool = True) -> LiveSystemState:
        """Sample actual Windows foreground window, running visible sessions, Explorer, and Browser state."""
        fg_hwnd = 0
        fg_proc = ""
        fg_title = ""
        try:
            fg_hwnd = int(win32gui.GetForegroundWindow() or 0)
            if fg_hwnd:
                fg_title = win32gui.GetWindowText(fg_hwnd).strip()
                _, pid = win32process.GetWindowThreadProcessId(fg_hwnd)
                if pid:
                    fg_proc = psutil.Process(pid).name()
        except Exception:
            pass

        fg_app = _identify_app_from_process(fg_proc, fg_title)
        sessions: dict[str, LiveWindowSession] = {}

        # Enumerate visible windows cleanly with process identity
        try:
            for w in list_visible_windows():
                w_proc = ""
                try:
                    _, pid = win32process.GetWindowThreadProcessId(w.hwnd)
                    if pid:
                        w_proc = psutil.Process(pid).name()
                except Exception:
                    pass
                app_id = _identify_app_from_process(w_proc, w.title)
                if not app_id or "jarvis" in w.title.lower():
                    continue
                is_fg = (w.hwnd == fg_hwnd)
                is_min = bool(win32gui.IsIconic(w.hwnd)) if w.hwnd else False
                st = "foreground" if is_fg else ("minimized" if is_min else "open")
                # Keep foreground or first visible session per app_id
                if app_id not in sessions or is_fg:
                    sessions[app_id] = LiveWindowSession(
                        app_id=app_id,
                        process_name=w_proc,
                        hwnd=w.hwnd,
                        title=w.title,
                        state=st,
                    )
        except Exception as exc:
            logger.debug("Visible window scan error: %s", exc)

        # Observe File Explorer COM state
        exp_folder = self.explorer.last_folder
        exp_hwnd = self.explorer.active_hwnd
        exp_sel: list[str] = []
        try:
            exp_wins = self.explorer.get_open_windows()
            if exp_wins:
                exp_hwnd = exp_wins[0].hwnd
                exp_folder = exp_wins[0].path or exp_folder
                exp_sel = exp_wins[0].selected_paths
                if "explorer" in sessions and exp_folder:
                    sessions["explorer"].folder = exp_folder
                if exp_folder and Path(exp_folder).exists():
                    if self.context.current_directory is None or exp_folder != self._last_observed_explorer_folder:
                        self.context.current_directory = Path(exp_folder)
                    self._last_observed_explorer_folder = exp_folder
            elif "explorer" not in sessions and self.explorer.active_hwnd:
                # User closed Explorer manually — clear stale HWND!
                self.explorer.active_hwnd = 0
        except Exception:
            pass

        # Observe live Browser window/tab/site (works even if user launched Brave/Edge manually!)
        b_name = ""
        b_title = ""
        b_url = ""
        b_site = ""
        b_tabs: list[str] = []
        try:
            pref = "edge" if ("edge" in sessions and "brave" not in sessions) else ("brave" if "brave" in sessions else "")
            if not pref and fg_app in ("brave", "edge"):
                pref = fg_app
            obs = self.browser.observe_live_state(
                preferred_browser=pref,
                inspect_uia=inspect_browser_uia and (bool(pref) or "brave" in sessions or "edge" in sessions),
            )
            if obs.get("open"):
                b_name = obs["browser"]
                b_title = obs.get("title", "")
                b_url = obs.get("url", "")
                b_site = obs.get("site", "")
                b_tabs = obs.get("tabs", [])
                if b_name in sessions:
                    sessions[b_name].url = b_url
                    sessions[b_name].site = b_site
                if b_site:
                    self.context.last_browser = b_name
                if b_url:
                    self.context.last_url = b_url
            else:
                # If browser window isn't open anymore, keep last_browser only as preference if needed
                b_name = ""
        except Exception as exc:
            logger.debug("Browser observation skipped: %s", exc)

        # Avoid overriding active_workflow_app with JARVIS's own GUI window
        if fg_app and "jarvis" not in fg_title.lower() and fg_app not in ("python", "pythonw"):
            self.active_workflow_app = fg_app
        elif b_name:
            self.active_workflow_app = b_name
        elif exp_hwnd and "explorer" in sessions:
            self.active_workflow_app = "explorer"

        self.state = LiveSystemState(
            foreground_app=fg_app,
            foreground_title=fg_title,
            foreground_hwnd=fg_hwnd,
            sessions=sessions,
            explorer_folder=exp_folder,
            explorer_hwnd=exp_hwnd,
            explorer_selected=exp_sel,
            active_browser=b_name,
            browser_title=b_title,
            browser_url=b_url,
            browser_site=b_site,
            browser_tabs=b_tabs,
            observed_at=time.monotonic(),
        )
        return self.state

    def classify_turn(
        self,
        user_text: str,
        active_task=None,
        working_memory=None,
        conversation_summary: str = "",
        model_manager=None,
    ) -> TurnClassification:
        """
        Context-aware turn classifier using live OS state, active goal, working memory,
        conversation summary, and structured LLM classification (with validated heuristic recovery).
        """
        low = user_text.strip().lower()
        st = self.state
        wm_goal = getattr(getattr(working_memory, "state", None), "active_goal", "") if working_memory else ""
        active_app = (
            self.active_workflow_app
            or st.active_browser
            or ("explorer" if st.explorer_hwnd else "")
            or (getattr(active_task, "active_app", "") if active_task else "")
            or self.context.last_app
        )
        active_site = st.browser_site or self.browser.active_site
        active_folder = st.explorer_folder or (str(self.context.current_directory) if self.context.current_directory else "")

        # 1. Unmistakable stop/cancel command
        if re.match(r"^\s*(?:(?:hey|ok|hi|hello)\s+)?jarvis\s*,?\s*(?:stop|cancel(?:\s+that)?|abort|aapu)\s*[!.]*$|^\s*(?:stop|cancel(?:\s+that)?|abort|aapu)\s*[!.]*$", low):
            return TurnClassification(
                relation="cancel",
                classification="CANCEL",
                updated_goal=wm_goal,
                active_app=active_app,
                active_site=active_site,
                active_folder=active_folder,
                reason="Explicit cancellation request.",
            )

        # 2. Pending clarification ordinal selection (e.g. "2nd one", "first one")
        if getattr(self.context, "pending_choices", None) and self.context.resolve_ordinal_choice(user_text):
            return TurnClassification(
                relation="continuation",
                classification="CONTINUE",
                updated_goal=wm_goal or user_text,
                active_app=active_app,
                active_site=active_site,
                active_folder=active_folder,
                reason="User selected one of the pending choices.",
            )

        # 2b. Unambiguous pure greeting / general conceptual Q&A -> CHAT without tools
        if is_conversational_turn(user_text):
            return TurnClassification(
                relation="chat",
                classification="CHAT",
                updated_goal="",
                active_app=active_app,
                active_site=active_site,
                active_folder=active_folder,
                reason="Pure conversation or general knowledge query requiring no computer tools.",
            )

        has_active_workflow = bool(active_task and active_task.steps) or bool(wm_goal)

        # 3. Reasoning-first turn classification when local LLM is active & workflow exists
        if has_active_workflow:
            llm_result = self._classify_with_llm(
                user_text=user_text,
                active_task=active_task,
                working_memory=working_memory,
                conversation_summary=conversation_summary,
                active_app=active_app,
                active_site=active_site,
                active_folder=active_folder,
                model_manager=model_manager,
            )
            if llm_result is not None:
                return llm_result

        if not has_active_workflow:
            return TurnClassification(
                relation="new_task",
                classification="NEW_TASK",
                updated_goal=user_text.strip(),
                active_app=active_app,
                active_site=active_site,
                active_folder=active_folder,
                reason="No prior active workflow; routing to CognitiveEngine / AgentRuntime.",
            )

        # 4. Offline continuity fallbacks (used ONLY when Ollama is offline or returned invalid JSON)
        if CONTINUATION_CUES_RE.search(low):
            return TurnClassification(
                relation="continuation",
                classification="CONTINUE",
                updated_goal=wm_goal or user_text,
                active_app=active_app,
                active_site=active_site,
                active_folder=active_folder,
                reason="Offline contextual reference continuity.",
            )

        last_step_tool = active_task.steps[-1].tool if (active_task and active_task.steps) else ""
        explorer_active = (
            active_app in ("explorer", "file_explorer")
            or bool(st.explorer_hwnd)
            or last_step_tool in ("folder_open", "explorer_back")
            or self.context.last_system_app == "file_explorer"
        )
        if explorer_active and re.search(
            r"\b(pictures|photos|downloads|documents|desktop|music|videos|folder|go\s+back|parent|up)\b",
            low,
        ) and not re.search(r"\b(brave|edge|youtube|google|browser|python|defender|bluetooth|wifi)\b", low):
            return TurnClassification(
                relation="same_app_task",
                classification="CONTINUE",
                updated_goal=wm_goal or user_text,
                active_app="explorer",
                active_folder=active_folder,
                reason="Offline Explorer folder continuity.",
            )

        if (active_app in ("brave", "edge") or st.active_browser) and re.search(
            r"\b(search|find|watch|play|look\s+up|open\s+.*video|go\s+to|navigate|google|scroll|click)\b",
            low,
        ) and not re.search(r"\b(file|files|folder|resume|document|my\s+\w+|bluetooth|wifi|volume|brightness|restart|service)\b", low):
            return TurnClassification(
                relation="same_app_task",
                classification="CONTINUE",
                updated_goal=wm_goal or user_text,
                active_app=st.active_browser or active_app,
                active_site=active_site,
                reason=f"Offline browser continuity in {st.active_browser or active_app}.",
            )

        if re.search(r"\b(open|launch|start|run|chey\w*|vellandi|vellali|chudali)\b", low):
            from automation.system_apps import resolve_system_app
            cand_sys = re.sub(
                r"\b(open|launch|start|run|cheyyava|cheyyandi|cheyyi|chey|chudali|vellandi|vellali|ki|loki|please|the|my)\b",
                " ",
                low,
            )
            cand_sys = re.sub(r"\s+", " ", cand_sys).strip(" .,'\"?!")
            sys_hit = resolve_system_app(cand_sys)
            if sys_hit is not None and sys_hit.canonical_id != active_app:
                return TurnClassification(
                    relation="new_task",
                    classification="NEW_TASK",
                    updated_goal=user_text.strip(),
                    active_app=sys_hit.canonical_id,
                    active_site=active_site,
                    active_folder=active_folder,
                    reason=f"Offline explicit launch of distinct Windows tool '{sys_hit.display_name}'.",
                )

        if re.search(r"\b(bluetooth|wifi|wi-fi|volume|brightness|defender|firewall|restart|shut\s*down)\b", low):
            return TurnClassification(
                relation="new_task",
                classification="NEW_TASK",
                updated_goal=user_text.strip(),
                active_app=active_app,
                active_site=active_site,
                active_folder=active_folder,
                reason="Independent OS setting or system control command.",
            )

        if re.search(r"^(?:hi|hello|hey|namaskaram|good\s+(?:morning|evening)|how\s+are\s+you|who\s+are\s+you)\b", low):
            return TurnClassification(
                relation="chat",
                classification="CHAT",
                updated_goal="",
                active_app=active_app,
                active_site=active_site,
                active_folder=active_folder,
                reason="Standalone conversational greeting.",
            )

        # Action verbs without unrelated domain switches naturally continue/modify an active workflow
        # (e.g. "Add a slide about solar energy", "Now export it", "Fix the bug in auth.py")
        if re.search(
            r"\b(add|insert|export|save|fix|update|edit|modify|change|rename|move|copy|delete|open|run|test|"
            r"create|make|write|append|format|sort|filter|download|upload|click|type|select|scroll|install|show|check)\b",
            low,
        ):
            cls = "MODIFY_GOAL" if re.search(r"\b(instead|change|actually|make\s+it|rather|switch|modify)\b", low) else "CONTINUE"
            return TurnClassification(
                relation=_RELATION_MAP[cls],
                classification=cls,
                updated_goal=f"{wm_goal} -> {user_text.strip()}".strip(" ->") if wm_goal else user_text.strip(),
                active_app=active_app,
                active_site=active_site,
                active_folder=active_folder,
                reason="Context-aware action command continuing active task/application workflow.",
            )

        return TurnClassification(
            relation="new_task",
            classification="NEW_TASK",
            updated_goal=user_text.strip(),
            active_app=active_app,
            active_site=active_site,
            active_folder=active_folder,
            reason="Independent user objective.",
        )

    def _classify_with_llm(
        self,
        user_text: str,
        active_task,
        working_memory,
        conversation_summary: str,
        active_app: str,
        active_site: str,
        active_folder: str,
        model_manager,
    ) -> TurnClassification | None:
        if model_manager is None:
            return None
        try:
            # Skip slow HTTP retries if real client isn't reachable (while allowing mocked resolve_model/chat in tests)
            client_type = type(model_manager.client).__name__
            if client_type == "OllamaClient" and "MagicMock" not in str(type(model_manager.resolve_model)):
                if not model_manager.client.is_running():
                    return None
            model = model_manager.resolve_model(role="main")
        except Exception:
            return None
        if not model:
            return None

        wm_state = getattr(working_memory, "state", None) if working_memory else None
        active_goal = getattr(wm_state, "active_goal", "") or (active_task.user_request if active_task else "")
        exec_status = active_task.status.value if active_task else (getattr(wm_state, "status", "") or "Idle")
        recent_acts = ""
        if wm_state and getattr(wm_state, "completed_actions", None):
            recent_acts = "; ".join(f"{a['tool']}({a['ok']})" for a in wm_state.completed_actions[-4:])
        elif active_task and active_task.steps:
            recent_acts = "; ".join(f"{s.tool}({s.status.value})" for s in active_task.steps[-4:])

        wm_files = ""
        if wm_state and getattr(wm_state, "recent_files", None):
            wm_files = "; ".join(
                f"{f.get('name')} ({f.get('provenance', f.get('action'))})"
                for f in wm_state.recent_files[:3] if not f.get("deleted")
            )
        ctx_block = (
            f"Active goal: {active_goal or '(none)'}\n"
            f"Execution state: {exec_status}\n"
            f"Recent actions: {recent_acts or '(none)'}\n"
            + (f"Tracked artifacts: {wm_files}\n" if wm_files else "")
            + f"Current app/window: {active_app or 'Desktop'} | title='{self.state.foreground_title[:60]}'\n"
            f"Browser context: site={active_site or 'none'} url={self.state.browser_url[:80]}\n"
            f"Filesystem/Explorer folder: {active_folder or 'none'}\n"
            + (f"Conversation summary:\n{conversation_summary[:500]}\n" if conversation_summary else "")
            + f"\nLatest user message: {user_text}"
        )
        try:
            raw = model_manager.client.chat(
                model=model,
                messages=[
                    {"role": "system", "content": TURN_CLASSIFIER_PROMPT},
                    {"role": "user", "content": ctx_block},
                ],
                temperature=0.1,
                num_ctx=int(model_manager.settings.get("ai.max_context_tokens", 8192)),
                num_predict=140,
                keep_alive=str(model_manager.settings.get("ai.keep_alive", "3m")),
                format_json=True,
                think=False,
                **model_manager.chat_kwargs(),
            )
            text = raw.strip()
            s, e = text.find("{"), text.rfind("}")
            if s != -1 and e > s:
                text = text[s : e + 1]
            obj = json.loads(text)
            cls = str(obj.get("classification", "")).strip().upper()
            if cls in VALID_TURN_CLASSES:
                updated_goal = str(obj.get("updated_goal") or "").strip()
                reason = str(obj.get("reason") or "LLM structured turn classification.").strip()
                return TurnClassification(
                    relation=_RELATION_MAP[cls],
                    classification=cls,
                    updated_goal=updated_goal or (active_goal if cls in ("CONTINUE", "MODIFY_GOAL") else user_text.strip()),
                    active_app=active_app,
                    active_site=active_site,
                    active_folder=active_folder,
                    reason=reason,
                    used_llm=True,
                )
        except Exception as exc:
            logger.debug("LLM turn classification fell back to structural heuristics: %s", exc)
        return None

    def build_live_prompt_context(self) -> str:
        """Produce structured live OS + session state block for Ollama planning."""
        st = self.state
        parts: list[str] = []
        if st.foreground_title:
            parts.append(f"- Foreground Windows App: {st.foreground_app} ('{st.foreground_title[:80]}')")
        if st.sessions:
            open_list = ", ".join(f"{k}[{v.state}]" for k, v in list(st.sessions.items())[:8])
            parts.append(f"- Currently Open Application Sessions: {open_list}")
        if st.active_browser or self.browser.active_browser:
            b = st.active_browser or self.browser.active_browser
            site = st.browser_site or self.browser.active_site or "web"
            url = st.browser_url or self.browser.active_url
            title = st.browser_title or self.browser.active_title
            tabs_str = ", ".join(st.browser_tabs[:5])
            parts.append(f"- Active Browser Session: {b.title()} | Site: {site} | Tab: '{title[:70]}' | URL: {url}")
            if tabs_str:
                parts.append(f"- Visible Browser Tabs: {tabs_str}")
        if st.explorer_folder or self.explorer.last_folder:
            ef = st.explorer_folder or self.explorer.last_folder
            parts.append(f"- Active File Explorer Folder: {ef} (HWND={st.explorer_hwnd})")
            if st.explorer_selected:
                parts.append(f"- File Explorer Selected Items: {', '.join(st.explorer_selected[:5])}")
        if self.browser.last_hits:
            hit_lines = "; ".join(f"#{i}: {h.title[:50]}" for i, h in enumerate(self.browser.last_hits[:5], 1))
            parts.append(f"- Recent Browser Search Results: {hit_lines}")

        ctx_txt = self.context.to_prompt_summary()
        if ctx_txt:
            parts.append(ctx_txt)
        return "\n".join(parts)
