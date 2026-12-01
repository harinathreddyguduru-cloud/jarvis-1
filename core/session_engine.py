"""Continuous Computer Session Engine tracking real Windows state, active apps, browser & Explorer context."""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import psutil
import win32gui
import win32process

from automation.windows_control import list_visible_windows

logger = logging.getLogger("jarvis.session")

CONTINUATION_CUES_RE = re.compile(
    r"\b(it|this|that|these|those|the\s+first\s+one|first\s+(?:one|video|result|link|item|file)|"
    r"(?:1st|2nd|3rd|4th|5th|second|third|fourth|fifth)\s+(?:one|video|result|link|item|file)?|"
    r"previous\s+(?:file|folder|result|page)|folder\s+we\s+just|just\s+(?:created|opened|made)|"
    r"current\s+(?:page|folder|tab|app)|same\s+(?:app|application|window|folder|tab)|"
    r"go\s+back|back\b|continue|next\s+step|do\s+the\s+same|play\s+it|pause\s+it|"
    r"open\s+it|search\s+there|search\s+here|move\s+that|move\s+these|close\s+it|another\s+(?:one|video|trailer|search))\b",
    re.I,
)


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
    relation: str  # "continuation" | "same_app_task" | "new_task" | "cancel" | "clarify"
    active_app: str = ""
    active_site: str = ""
    active_folder: str = ""
    reason: str = ""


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
                    self.context.current_directory = Path(exp_folder)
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

    def classify_turn(self, user_text: str, active_task=None) -> TurnClassification:
        """Determine whether the user's message continues/modifies the active workflow or starts a new one."""
        low = user_text.strip().lower()
        st = self.state
        active_app = self.active_workflow_app or st.active_browser or (
            "explorer" if (st.explorer_hwnd or (active_task and getattr(active_task, "active_app", "") in ("explorer", "file_explorer"))) else self.context.last_app
        )
        if not active_app and active_task and getattr(active_task, "active_app", ""):
            active_app = active_task.active_app

        # Explicit follow-up / conversational pronoun / session navigation cues
        if CONTINUATION_CUES_RE.search(low):
            return TurnClassification(
                relation="continuation",
                active_app=active_app,
                active_site=st.browser_site or self.browser.active_site,
                active_folder=st.explorer_folder or (str(self.context.current_directory) if self.context.current_directory else ""),
                reason="Contextual reference or workflow continuation phrase detected.",
            )

        # Commands naturally continuing inside active File Explorer workflow (e.g. "Open Pictures", "Go to Downloads")
        last_step_tool = active_task.steps[-1].tool if (active_task and active_task.steps) else ""
        explorer_active = (
            active_app in ("explorer", "file_explorer")
            or bool(st.explorer_hwnd)
            or last_step_tool in ("folder_open", "explorer_back")
            or self.context.last_system_app == "file_explorer"
        )
        if explorer_active:
            if re.search(
                r"\b(pictures|photos|downloads|documents|desktop|music|videos|go\s+back|parent|up)\b",
                low,
            ) and not re.search(r"\b(brave|edge|youtube|google|browser|python|defender|bluetooth|wifi)\b", low):
                return TurnClassification(
                    relation="same_app_task",
                    active_app="explorer",
                    active_folder=st.explorer_folder or str(self.context.current_directory or ""),
                    reason="Folder navigation within active File Explorer session.",
                )

        # Commands continuing inside active browser/site session (e.g. "Search for X" while on YouTube)
        if active_app in ("brave", "edge") or st.active_browser:
            if re.search(r"\b(search|find|watch|play|look\s+up|open\s+.*video|go\s+to|navigate|google)\b", low) and not re.search(
                r"\b(file|files|folder|bluetooth|wifi|volume|brightness|restart|service)\b",
                low,
            ):
                return TurnClassification(
                    relation="same_app_task",
                    active_app=st.active_browser or active_app,
                    active_site=st.browser_site or self.browser.active_site,
                    reason=f"Web/search action within active {st.active_browser or active_app} session.",
                )

        # Recently executed task on an item -> follow-up operation on it (e.g. "Write Python code", "Open...")
        if active_task is not None and not re.search(
            r"\b(bluetooth|wifi|volume|brightness|defender|firewall|services|battery|restart|shut\s*down)\b",
            low,
        ):
            if re.search(r"\b(create\s+a|make\s+a|open\s+the|rename|move|delete|edit|run|write)\b", low) and (
                self.context.last_created_item or self.context.last_opened_item or self.context.current_directory
            ):
                return TurnClassification(
                    relation="same_app_task",
                    active_app=active_app,
                    active_folder=str(self.context.current_directory or ""),
                    reason="Follow-up action referencing recently touched workspace item.",
                )

        return TurnClassification(
            relation="new_task",
            active_app=active_app,
            active_site=st.browser_site,
            active_folder=st.explorer_folder,
            reason="Independent new user objective.",
        )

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
