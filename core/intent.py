"""Structured intent, entity extraction, and context resolution for JARVIS."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from automation.system_apps import (
    resolve_settings_section,
    resolve_system_app,
)
from core.context_manager import ContextTracker
from voice.language_handler import detect_language_style

KNOWN_WEBSITES: dict[str, str] = {
    "youtube": "https://www.youtube.com",
    "yt": "https://www.youtube.com",
    "instagram": "https://www.instagram.com",
    "insta": "https://www.instagram.com",
    "gmail": "https://mail.google.com",
    "google": "https://www.google.com",
    "github": "https://github.com",
    "chatgpt": "https://chatgpt.com",
    "facebook": "https://www.facebook.com",
    "twitter": "https://x.com",
    "x": "https://x.com",
    "linkedin": "https://www.linkedin.com",
    "whatsapp": "https://web.whatsapp.com",
    "netflix": "https://www.netflix.com",
    "amazon": "https://www.amazon.in",
    "flipkart": "https://www.flipkart.com",
    "wikipedia": "https://www.wikipedia.org",
}

KNOWN_LOCATIONS = (
    "desktop", "documents", "document", "docs", "downloads", "download",
    "pictures", "photos", "videos", "music", "home", "projects", "workspace",
)

CONTEXT_PARENT_PHRASES = (
    "inside it", "inside that", "inside this", "in it", "in that",
    "in there", "over there", "there",
    "daantlo", "dantlo", "andulo", "daani lo", "dani lo", "loపల", "లొపల",
)


@dataclass
class IntentStep:
    title: str
    tool: str
    args: dict[str, Any] = field(default_factory=dict)


@dataclass
class IntentParseResult:
    handled: bool
    action: str = ""
    language_style: str = "english"
    steps: list[IntentStep] = field(default_factory=list)
    clarify_message: str = ""
    entities: dict[str, Any] = field(default_factory=dict)


def _strip_quotes(val: str) -> str:
    return val.strip().strip("'\"").strip(" .,!?;:")


def _extract_location(text: str) -> tuple[str, bool]:
    low = text.lower()
    if any(re.search(rf"\b{re.escape(p)}\b", low) for p in CONTEXT_PARENT_PHRASES):
        return "current", True
    # Pattern: "<loc> lo" (Telugu) or "on/in/to/at <loc>" (English)
    for loc in KNOWN_LOCATIONS:
        if re.search(rf"\b{re.escape(loc)}\s+lo\b", low) or re.search(
            rf"\b(?:on|in|inside|into|under|to|at)\s+(?:my\s+|the\s+)?{re.escape(loc)}\b", low
        ):
            return loc, True
    # Explicit drive path e.g. D:\MyFolder
    m_drive = re.search(r"\b([a-zA-Z]:\\[^\s'\"]+|~\\[^\s'\"]+)", text)
    if m_drive:
        return m_drive.group(1), True
    return "", False


def _clean_entity_name(raw: str) -> str:
    s = _strip_quotes(raw)
    # Remove trailing location/action noise
    s = re.sub(
        r"\b(?:on|in|inside|into|under|at)\s+(?:my\s+|the\s+)?(?:desktop|documents|docs|downloads|pictures|videos|music|workspace|projects|it|that)\b.*$",
        "",
        s,
        flags=re.I,
    )
    s = re.sub(r"\b(?:desktop|documents|docs|downloads|pictures|videos|music)\s+lo\b", "", s, flags=re.I)
    s = re.sub(r"\b(?:folder|directory|file)\b", "", s, flags=re.I)
    s = re.sub(r"\b(?:named|called|name|ani|peru|oka|new|a|the)\b", " ", s, flags=re.I)
    s = re.sub(r"\s+", " ", s).strip(" .,'\"")
    return s


def parse_structured_intent(
    user_text: str,
    context: ContextTracker,
    session=None,
    working_memory=None,
) -> IntentParseResult:
    """
    Context-aware NLU & session-continuity resolver for English & Andhra Telugu-English commands.
    Inspects active session state (Browser/Explorer/Workflow/ContextTracker/WorkingMemory) before routing tools.
    Falls back (`handled=False`) to the local Ollama planner for complex/open-ended queries.
    """
    raw = user_text.strip()
    low = raw.lower()
    lang_style = detect_language_style(raw)

    from core.session_engine import is_conversational_turn

    if is_conversational_turn(raw):
        return IntentParseResult(handled=False, action="chat", language_style=lang_style)

    def _resolve_ctx_or_wm(ref_target: str, expected_kind: str = "auto") -> tuple[str, str, str] | None:
        if context is not None:
            hit = context.resolve_reference(ref_target, expected_kind=expected_kind)
            if hit is not None:
                return hit.path, hit.name, hit.kind
        if working_memory is not None:
            wm_hit = working_memory.resolve_artifact_reference(ref_target, expected_kind=expected_kind)
            if wm_hit and wm_hit.get("path"):
                return str(wm_hit["path"]), str(wm_hit.get("name", "")), str(wm_hit.get("kind", expected_kind or "file"))
        return None

    # Strip leading wake word "Hey Jarvis," / "Jarvis," if present
    cleaned = re.sub(r"^\s*(?:(?:hey|ok|hi|hello)\s+)?jarvis\s*[,.:;\-]?\s*", "", raw, flags=re.I).strip()
    # Normalize common Whisper homophone "low" -> "lo" after known Telugu-mix location/browser words
    cleaned = re.sub(
        r"\b(desktop|documents|docs|downloads|pictures|videos|music|brave|edge|folder|file|it|that|this)\s+low\b",
        r"\1 lo",
        cleaned,
        flags=re.I,
    )
    clow = cleaned.lower()

    active_app = ""
    active_browser = ""
    active_site = ""
    active_folder = str(context.current_directory) if context.current_directory else ""
    if session is not None:
        st = session.state
        active_app = session.active_workflow_app or st.foreground_app
        active_browser = st.active_browser or session.browser.active_browser
        active_site = st.browser_site or session.browser.active_site
        if st.explorer_folder:
            active_folder = st.explorer_folder

    new_win_req = bool(re.search(r"\b(another|new|second|separate)\s+(?:file\s+explorer\s+|explorer\s+|browser\s+)?window\b", clow))
    new_tab_req = bool(re.search(r"\b(new|another|separate)\s+tab\b", clow))

    # -2. Contextual Session Navigation & Media Controls ("Go back", "Play it", "Pause it", "Close it")
    if re.search(r"^(?:go\s+back|back|previous\s+folder|previous\s+page|venakki\s*vellu)\s*[.!?]*$", clow):
        if active_app in ("brave", "edge") or (active_browser and active_app != "explorer"):
            return IntentParseResult(
                handled=True,
                action="browser_back",
                language_style=lang_style,
                steps=[IntentStep(title="Navigate back in browser", tool="browser_back", args={"browser": active_browser})],
            )
        return IntentParseResult(
            handled=True,
            action="explorer_back",
            language_style=lang_style,
            steps=[IntentStep(title="Navigate back in File Explorer", tool="explorer_back", args={})],
        )

    if re.search(r"^(?:play|resume)(?:\s+(?:it|that|the\s+video|video|song|music))?\s*[.!?]*$", clow):
        return IntentParseResult(
            handled=True,
            action="media_control",
            language_style=lang_style,
            steps=[IntentStep(title="Play active media", tool="media_control", args={"action": "play", "browser": active_browser})],
        )

    if re.search(r"^(?:pause)(?:\s+(?:it|that|the\s+video|video|song|music))?\s*[.!?]*$", clow):
        return IntentParseResult(
            handled=True,
            action="media_control",
            language_style=lang_style,
            steps=[IntentStep(title="Pause active media", tool="media_control", args={"action": "pause", "browser": active_browser})],
        )

    if re.search(r"^(?:close)\s+(?:it|that|this|the\s+window|current\s+window)\s*[.!?]*$", clow):
        target_title = session.state.foreground_title if (session and "jarvis" not in session.state.foreground_title.lower()) else ""
        return IntentParseResult(
            handled=True,
            action="window_manage",
            language_style=lang_style,
            steps=[IntentStep(title="Close active window", tool="window_manage", args={"action": "close", "title": target_title})],
        )

    # -1c. Browser result selection when no local clarification choices are pending ("Open the first one", "Open the first video")
    m_res_ord = re.search(
        r"\b(?:(1st|first|one|modati\w*)|(2nd|second|rend\w*)|(3rd|third|mud\w*)|(4th|fourth)|(5th|fifth))\b.*\b(?:one|video|result|link|hit)\b"
        r"|\b(?:open|play|select|click)\s+(?:the\s+)?(?:(1st|first)|(2nd|second)|(3rd|third)|(4th|fourth)|(5th|fifth))(?:\s+(?:one|video|result|link))?\s*[.!?]*$",
        clow,
    )
    if m_res_ord and not context.pending_choices and session is not None and session.browser.last_hits:
        idx_map = [1, 2, 3, 4, 5]
        chosen_idx = 1
        groups = [g for g in m_res_ord.groups()]
        for gi, gval in enumerate(groups):
            if gval:
                chosen_idx = idx_map[gi % 5]
                break
        return IntentParseResult(
            handled=True,
            action="browser_select_result",
            language_style=lang_style,
            steps=[
                IntentStep(
                    title=f"Open result #{chosen_idx} in active {active_browser or 'browser'} tab",
                    tool="browser_select_result",
                    args={"index": chosen_idx, "browser": active_browser, "new_tab": new_tab_req},
                )
            ],
        )

    # Compound multi-step or unfamiliar/complex agentic instructions -> delegate to iterative AgentRuntime!
    if re.search(
        r"\b(and\s+then|after\s+that|thereafter|step\s+by\s+step|powerpoint|presentation|"
        r"add\s+a\s+slide|export\s+it|fix\s+the\s+bug|debug\s+|troubleshoot\s+.+and)\b",
        clow,
    ):
        return IntentParseResult(handled=False, language_style=lang_style)
    # -1. Context-aware follow-up: "Summarize what you found" / "Summarize that"
    if re.search(r"\b(summarize|summary|tldr)\b", clow) and re.search(
        r"\b(what you found|found|results|that|it|search|news|article|page|cheppu)\b",
        clow,
    ):
        if context.last_search_content:
            return IntentParseResult(
                handled=True,
                action="summarize_last_search",
                language_style=lang_style,
                steps=[
                    IntentStep(
                        title=f"Summarize findings for '{context.last_search_query or 'recent search'}'",
                        tool="summarize_last_search",
                        args={},
                    )
                ],
                entities={"query": context.last_search_query},
            )

    # -1b. Context-aware coding inside active created/opened folder ("Write Python code for this project")
    if (
        re.search(r"\b(write|create|build|generate|make)\b", clow)
        and re.search(r"\b(python|script|code|program|app)\b", clow)
        and re.search(r"\b(this project|this folder|it|that|for it|in it|for this)\b", clow)
    ):
        active_folder = context.get_active_folder()
        if active_folder is not None:
            lang_name = "python" if "python" in clow or "script" in clow else "python"
            return IntentParseResult(
                handled=True,
                action="coding_create_and_run",
                language_style=lang_style,
                steps=[
                    IntentStep(
                        title=f"Write {lang_name} code in {active_folder.name}",
                        tool="coding_create_and_run",
                        args={
                            "project_name": active_folder.name,
                            "requirements": f"Create a clean, runnable Python project inside {active_folder.name} for: {cleaned}",
                            "language": lang_name,
                            "target_dir": active_folder.path,
                        },
                    )
                ],
                entities={"project_name": active_folder.name, "target_dir": active_folder.path},
            )

    # 0. Clarification Ordinal Selection ("2nd one", "Second one", "rendodi", "1")
    chosen = context.resolve_ordinal_choice(cleaned)
    if chosen is not None:
        context.clear_pending_choices()
        ckind = chosen.get("kind", "auto")
        if ckind == "system_app":
            return IntentParseResult(
                handled=True,
                action="system_app_open",
                language_style=lang_style,
                steps=[
                    IntentStep(
                        title=f"Open {chosen.get('name', 'System App')}",
                        tool="system_app_open",
                        args={"canonical_id": chosen.get("path", ""), "app_name": chosen.get("name", "")},
                    )
                ],
                entities=chosen,
            )
        return IntentParseResult(
            handled=True,
            action="open_item",
            language_style=lang_style,
            steps=[
                IntentStep(
                    title=f"Open {chosen.get('name', 'selected item')}",
                    tool="open_item",
                    args={"target": chosen.get("path", ""), "kind": ckind},
                )
            ],
            entities=chosen,
        )

    # 0b. Registry Modification Safety Guard (never confuse opening Regedit with editing keys)
    if re.search(r"\b(registry|regedit)\b", clow) and re.search(
        r"\b(modify|edit|change|add|create|set|delete|remove|update)\s+(?:a\s+|the\s+)?(?:registry|key|value|dword|string)\b",
        clow,
    ):
        return IntentParseResult(
            handled=True,
            action="clarify",
            language_style=lang_style,
            clarify_message=(
                "Registry modification carries system stability risk. Please share the exact Registry key path, "
                "value name, and desired data so I can show the risk, create a backup (.reg export), and ask for your explicit approval first."
            ),
        )

    # 0c. Explicit File Search BEFORE any application resolution ("Find settings.py in my JARVIS project", "Find the settings file")
    is_explicit_search = bool(re.search(r"\b(find|search|locate|ekkada undho|sambandhinchina|chudu)\b", clow))
    has_file_or_project_cue = bool(
        re.search(r"\b[a-zA-Z0-9_\-]+\.[a-zA-Z0-9]{1,6}\b", clow)
        or re.search(r"\b(file|files|folder|folders|project|album|document|documents|notes|panel)\b", clow)
    )
    if is_explicit_search and has_file_or_project_cue and not re.search(r"\b(brave|edge|web|google|internet|online)\b", clow):
        folder_scope = "jarvis_project" if re.search(r"\bjarvis\b", clow) else ""
        if not folder_scope:
            loc, _ = _extract_location(cleaned)
            folder_scope = loc if loc != "current" else ""
        return IntentParseResult(
            handled=True,
            action="file_search",
            language_style=lang_style,
            steps=[
                IntentStep(
                    title=f"Search files matching '{cleaned}'",
                    tool="file_search",
                    args={"query": cleaned, "folder": folder_scope},
                )
            ],
            entities={"query": cleaned, "folder": folder_scope},
        )

    # 0d. Explicit file/project-specific open ("Open settings.py", "Open the settings panel in my JARVIS application")
    m_ext_file = re.search(r"\b([a-zA-Z0-9_\-]+\.[a-zA-Z0-9]{1,6})\b", cleaned)
    if (
        (m_ext_file or re.search(r"\b(in my jarvis|jarvis project|jarvis application|settings panel)\b", clow))
        and re.search(r"\b(open|edit|show|view|launch|chey|cheyyi)\b", clow)
        and not re.search(r"\b(delete|remove|trash|erase|teeseyyi|rename|move|copy)\b", clow)
    ):
        target_name = m_ext_file.group(1) if m_ext_file else re.sub(
            r"\b(open|edit|show|view|in|my|the|jarvis|project|application|app|file|chey|cheyyi)\b",
            " ",
            cleaned,
            flags=re.I,
        )
        target_name = re.sub(r"\s+", " ", target_name).strip(" .,'\"")
        if target_name:
            return IntentParseResult(
                handled=True,
                action="open_item",
                language_style=lang_style,
                steps=[
                    IntentStep(
                        title=f"Locate and open '{target_name}'",
                        tool="open_item",
                        args={"target": target_name, "kind": "file"},
                    )
                ],
                entities={"target": target_name, "kind": "file"},
            )

    # 0e. Context-aware follow-ups: "Edit it" / Settings section ("System section open chey")
    if re.search(r"^\s*(?:edit|modify)\s+(?:it|that|this|idhi|adhi)\s*[.!?]*$", clow):
        resolved = _resolve_ctx_or_wm("it", expected_kind="file")
        if resolved:
            r_path, r_name, _ = resolved
            return IntentParseResult(
                handled=True,
                action="open_item",
                language_style=lang_style,
                steps=[
                    IntentStep(
                        title=f"Open '{r_name}' for editing",
                        tool="open_item",
                        args={"target": r_path, "kind": "file"},
                    )
                ],
                entities={"target": r_path, "name": r_name, "kind": "file"},
            )

    # 0d5. Direct Windows System Control & Diagnostics (changes state directly instead of only opening Settings!)
    # Bluetooth / Wi-Fi on/off
    m_radio = re.search(
        r"\b(bluetooth|wi-?fi|wifi)\b.*\b(on|off|enable|disable|connect|disconnect|toggle)\b"
        r"|\b(turn|switch|enable|disable)\b.*\b(bluetooth|wi-?fi|wifi)\b",
        clow,
    )
    if m_radio and not re.search(r"\b(settings\s+open|open\s+.*settings)\b", clow):
        target_radio = "bluetooth" if "bluetooth" in clow else "wifi"
        turn_on = "on" if re.search(r"\b(on|enable|connect)\b", clow) and not re.search(r"\b(off|disable|disconnect)\b", clow) else "off"
        return IntentParseResult(
            handled=True,
            action="system_setting_set",
            language_style=lang_style,
            steps=[
                IntentStep(
                    title=f"Turn {target_radio.title()} {turn_on}",
                    tool="system_setting_set",
                    args={"setting": target_radio, "value": turn_on},
                )
            ],
            entities={"setting": target_radio, "value": turn_on},
        )

    # Volume / Mute direct control
    if re.search(r"\b(volume|sound|audio|mute|unmute)\b", clow) and not re.search(r"\b(settings|mixer)\b.*\bopen\b", clow):
        if re.search(r"\b(unmute)\b", clow):
            return IntentParseResult(
                handled=True,
                action="system_setting_set",
                language_style=lang_style,
                steps=[IntentStep(title="Unmute system audio", tool="system_setting_set", args={"setting": "mute", "value": "off"})],
            )
        if re.search(r"\b(mute)\b", clow) and not re.search(r"\bmic\b", clow):
            return IntentParseResult(
                handled=True,
                action="system_setting_set",
                language_style=lang_style,
                steps=[IntentStep(title="Mute system audio", tool="system_setting_set", args={"setting": "mute", "value": "on"})],
            )
        m_vol = re.search(r"\b(\d{1,3})\s*%|\b(?:to|at|level|volume|sound)\s+(\d{1,3})\b(?!\s*times\b)", clow)
        if m_vol:
            raw_v = m_vol.group(1) or m_vol.group(2)
            v = str(max(0, min(100, int(raw_v))))
            return IntentParseResult(
                handled=True,
                action="system_setting_set",
                language_style=lang_style,
                steps=[IntentStep(title=f"Set volume to {v}%", tool="system_setting_set", args={"setting": "volume", "value": v})],
            )
        if re.search(r"\b(up|increase|penchu|raise|louder|high)\b", clow):
            return IntentParseResult(
                handled=True,
                action="system_setting_set",
                language_style=lang_style,
                steps=[IntentStep(title="Increase volume", tool="system_setting_set", args={"setting": "volume", "value": "up"})],
            )
        if re.search(r"\b(down|decrease|thagginchu|lower|quieter)\b", clow):
            return IntentParseResult(
                handled=True,
                action="system_setting_set",
                language_style=lang_style,
                steps=[IntentStep(title="Decrease volume", tool="system_setting_set", args={"setting": "volume", "value": "down"})],
            )
        if re.search(r"\b(check|what|current|get|level|status)\b", clow):
            return IntentParseResult(
                handled=True,
                action="system_setting_get",
                language_style=lang_style,
                steps=[IntentStep(title="Check system volume", tool="system_setting_get", args={"setting": "volume"})],
            )

    # Brightness direct control
    if re.search(r"\b(brightness)\b", clow):
        m_br = re.search(r"\b(\d{1,3})\s*%|\b(?:to|at|level|brightness)\s+(\d{1,3})\b(?!\s*times\b)", clow)
        if m_br:
            raw_b = m_br.group(1) or m_br.group(2)
            b = str(max(0, min(100, int(raw_b))))
            return IntentParseResult(
                handled=True,
                action="system_setting_set",
                language_style=lang_style,
                steps=[IntentStep(title=f"Set brightness to {b}%", tool="system_setting_set", args={"setting": "brightness", "value": b})],
            )
        if re.search(r"\b(up|increase|penchu|raise|high)\b", clow):
            return IntentParseResult(
                handled=True,
                action="system_setting_set",
                language_style=lang_style,
                steps=[IntentStep(title="Increase brightness", tool="system_setting_set", args={"setting": "brightness", "value": "up"})],
            )
        if re.search(r"\b(down|decrease|thagginchu|lower|dim)\b", clow):
            return IntentParseResult(
                handled=True,
                action="system_setting_set",
                language_style=lang_style,
                steps=[IntentStep(title="Decrease brightness", tool="system_setting_set", args={"setting": "brightness", "value": "down"})],
            )
        if re.search(r"\b(check|what|current|get)\b", clow):
            return IntentParseResult(
                handled=True,
                action="system_setting_get",
                language_style=lang_style,
                steps=[IntentStep(title="Check screen brightness", tool="system_setting_get", args={"setting": "brightness"})],
            )

    # Dark Mode / Light Mode / Night Light / Power Plan / DND
    if re.search(r"\b(dark\s+mode|light\s+mode|dark\s+theme|light\s+theme)\b", clow) and (
        re.search(r"\b(enable|disable|turn|switch|set|use|on|off|chey\w*|pettu)\b", clow)
        or not re.search(r"^(?:what|why|how|explain|define|tell\s+me)\b", clow)
    ):
        on = "dark" in clow
        return IntentParseResult(
            handled=True,
            action="system_setting_set",
            language_style=lang_style,
            steps=[IntentStep(title=f"Enable {'Dark' if on else 'Light'} Mode", tool="system_setting_set", args={"setting": "dark_mode", "value": "on" if on else "off"})],
        )
    if re.search(r"\bnight\s+light\b", clow) and re.search(r"\b(on|off|enable|disable|toggle)\b", clow):
        val = "off" if re.search(r"\b(off|disable)\b", clow) else "on"
        return IntentParseResult(
            handled=True,
            action="system_setting_set",
            language_style=lang_style,
            steps=[IntentStep(title=f"Turn Night Light {val}", tool="system_setting_set", args={"setting": "night_light", "value": val})],
        )
    if re.search(r"\b(power\s+plan|balanced|high\s+performance|power\s+saver)\b", clow) and re.search(r"\b(set|switch|change|use|enable|activate|check|what)\b", clow):
        if "high performance" in clow:
            return IntentParseResult(handled=True, action="system_setting_set", language_style=lang_style, steps=[IntentStep(title="Switch to High Performance power plan", tool="system_setting_set", args={"setting": "power_plan", "value": "high_performance"})])
        if "power saver" in clow:
            return IntentParseResult(handled=True, action="system_setting_set", language_style=lang_style, steps=[IntentStep(title="Switch to Power Saver plan", tool="system_setting_set", args={"setting": "power_plan", "value": "power_saver"})])
        if "balanced" in clow:
            return IntentParseResult(handled=True, action="system_setting_set", language_style=lang_style, steps=[IntentStep(title="Switch to Balanced power plan", tool="system_setting_set", args={"setting": "power_plan", "value": "balanced"})])
        return IntentParseResult(handled=True, action="system_setting_get", language_style=lang_style, steps=[IntentStep(title="Check active power plan", tool="system_setting_get", args={"setting": "power_plan"})])

    # Slow PC / Optimize / Make computer faster
    if re.search(r"\b(make\s+my\s+(?:pc|computer|laptop)\s+faster|why\s+(?:is\s+)?my\s+(?:pc|computer|laptop)\s+(?:so\s+)?slow|speed\s+up|optimize\s+(?:my\s+)?(?:pc|computer|laptop)|pc\s+slow)\b", clow):
        clean_it = bool(re.search(r"\b(faster|speed\s+up|optimize|clean)\b", clow))
        return IntentParseResult(
            handled=True,
            action="diagnose_slow_pc",
            language_style=lang_style,
            steps=[
                IntentStep(
                    title="Inspect CPU, RAM, startup apps & temp files",
                    tool="diagnose_slow_pc",
                    args={"apply_safe_cleanup": clean_it},
                )
            ],
        )

    # Network troubleshooting / Defender & Firewall status / Battery / Services / Startup / Software
    if re.search(r"\b(troubleshoot\s+network|internet\s+(?:not\s+working|issue|slow)|flush\s+dns|check\s+(?:my\s+)?(?:network|internet)\s*(?:connection|status)?)\b", clow):
        repair = bool(re.search(r"\b(flush|fix|repair|troubleshoot)\b", clow))
        return IntentParseResult(
            handled=True,
            action="network_diagnostics",
            language_style=lang_style,
            steps=[IntentStep(title="Run network & DNS diagnostics", tool="network_diagnostics", args={"repair": repair})],
        )
    if re.search(r"\b(defender|antivirus|firewall)\b", clow) and re.search(r"\b(check|status|enabled|running|inspect)\b", clow):
        return IntentParseResult(
            handled=True,
            action="security_status",
            language_style=lang_style,
            steps=[IntentStep(title="Check Windows Defender & Firewall status", tool="security_status", args={})],
        )
    if re.search(r"\b(startup\s+(?:apps|programs)|check\s+startup)\b", clow) and not re.search(r"\b(open|settings)\b", clow):
        return IntentParseResult(
            handled=True,
            action="startup_manage",
            language_style=lang_style,
            steps=[IntentStep(title="Inspect Windows startup programs", tool="startup_manage", args={"action": "list"})],
        )
    if re.search(r"\b(list|show|check)\s+(?:running\s+)?services\b", clow):
        return IntentParseResult(
            handled=True,
            action="service_manage",
            language_style=lang_style,
            steps=[IntentStep(title="List Windows services", tool="service_manage", args={"action": "list"})],
        )
    if re.search(r"\b(check\s+battery|battery\s+(?:level|percentage|status))\b", clow):
        return IntentParseResult(
            handled=True,
            action="system_setting_get",
            language_style=lang_style,
            steps=[IntentStep(title="Check battery status", tool="system_setting_get", args={"setting": "battery"})],
        )
    if re.search(r"\bcheck\s+(?:missing\s+|broken\s+)?drivers\b", clow):
        return IntentParseResult(
            handled=True,
            action="software_manage",
            language_style=lang_style,
            steps=[IntentStep(title="Inspect device driver status", tool="software_manage", args={"action": "drivers"})],
        )

    if context.last_system_app == "windows_settings" or re.search(r"\bsection\b", clow):
        sec = resolve_settings_section(cleaned)
        if sec is not None and re.search(r"\b(section|open|go to|chey|cheyyi|ki|loki|vellu|vellandi|chudu)\b", clow):
            sec_label, sec_uri = sec
            return IntentParseResult(
                handled=True,
                action="system_app_open",
                language_style=lang_style,
                steps=[
                    IntentStep(
                        title=f"Open {sec_label}",
                        tool="system_app_open",
                        args={
                            "canonical_id": "windows_settings",
                            "app_name": sec_label,
                            "uri_override": sec_uri,
                        },
                    )
                ],
                entities={"app_name": sec_label, "uri": sec_uri},
            )

    # 0f. Explicit Windows System Application Match (English + Telugu + Roman Telugu)
    # Recognize "Settings open chey", "Open File Explorer", "Open a new File Explorer window", etc.
    has_app_action_cue = bool(
        re.search(
            r"\b(open|launch|start|show|run|bring\s+up|chey\w*|chudali|chudu|vellandi|vellali|vellu|teeyyi)\b",
            clow,
        )
    )
    if has_app_action_cue and not re.search(
        r"\b(brave|edge|youtube|instagram|gmail|google|folder|file|create|make|delete|remove)\b",
        re.sub(r"\bfile\s+explorer\b", "", clow),
    ):
        candidate = re.sub(
            r"\b(open|launch|start|show|run|bring\s+up|cheyyava|cheyyandi|cheyyi|chey|chudali|chudu|vellandi|vellali|vellu|ki|loki|lopaliki|lo|teeyyi|please|a|an|the|my|new|another|window|app|application|for|me)\b",
            " ",
            cleaned,
            flags=re.I,
        )
        candidate = re.sub(r"\s+", " ", candidate).strip(" .,'\"?!")
        sys_entry = resolve_system_app(candidate)
        if sys_entry is not None:
            # Handle genuine ambiguity ONLY if user just worked with a project settings file and typed bare "open settings"
            if (
                sys_entry.canonical_id == "windows_settings"
                and candidate.lower() == "settings"
                and context.last_opened_item is not None
                and "settings" in context.last_opened_item.name.lower()
                and context.last_opened_item.kind == "file"
            ):
                proj_file = context.last_opened_item
                context.set_pending_choices(
                    [
                        {"name": "Windows Settings", "kind": "system_app", "path": "windows_settings"},
                        {"name": proj_file.name, "kind": "file", "path": proj_file.path},
                    ],
                    action="open",
                )
                return IntentParseResult(
                    handled=True,
                    action="clarify",
                    language_style=lang_style,
                    clarify_message=(
                        f"Windows Settings open చేయాలా, JARVIS project '{proj_file.name}' file open చేయాలా?\n"
                        f"1. Windows Settings\n2. {proj_file.name} ({proj_file.path})"
                    ),
                )

            return IntentParseResult(
                handled=True,
                action="system_app_open",
                language_style=lang_style,
                steps=[
                    IntentStep(
                        title=f"Open {sys_entry.display_name}",
                        tool="system_app_open",
                        args={"canonical_id": sys_entry.canonical_id, "app_name": sys_entry.display_name},
                    )
                ],
                entities={"canonical_id": sys_entry.canonical_id, "app_name": sys_entry.display_name},
            )

    # 1. Browser + Website / Search (session-aware: reuses active browser & active website context!)
    browser_match = re.search(r"\b(brave|edge|microsoft edge)\b", clow)
    browser_name = ""
    if browser_match:
        browser_name = "edge" if "edge" in browser_match.group(1) else "brave"
    elif active_browser:
        browser_name = active_browser

    explicit_site = ""
    for skey in ("youtube", "google", "github", "wikipedia", "amazon", "reddit", "stackoverflow", "bing"):
        if re.search(rf"\b{re.escape(skey)}\b", clow) and re.search(r"\b(search|find|look\s+up|watch)\b", clow):
            explicit_site = skey
            break

    is_web_search_cue = bool(re.search(r"\b(search|find news|latest news|look up|find another)\b", clow)) or (
        bool(re.search(r"\bfind\b", clow))
        and bool(browser_name or explicit_site or active_site)
        and not re.search(r"\b(file|files|folder|folders|project|downloads|desktop|documents|pc|computer|slow)\b", clow)
    )
    if is_web_search_cue and (
        browser_match
        or explicit_site
        or (active_site and active_browser)
        or re.search(r"\b(web|google|internet|online|news|ai news|movies|tutorials|trailer|video)\b", clow)
    ):
        if not re.search(r"\b(file|files|folder|folders|project|downloads|desktop|documents)\b", clow):
            q = re.sub(
                r"\b(brave|edge|microsoft edge|youtube|google|github|wikipedia|open chesi|open|cheyyi|chey|lo|in|on|at|search|find another|find|look up|for|please|another|there|here)\b",
                " ",
                clow,
            )
            q = re.sub(r"\s+", " ", q).strip(" .?!")
            # For "find another trailer", preserve "trailer" as the topic
            if not q and "trailer" in clow:
                q = "trailer"
            elif "another trailer" in clow and "trailer" not in q:
                q = f"{q} trailer".strip()
            if q:
                site_hint = explicit_site or ("" if not active_site else active_site)
                used_b = browser_name or "brave"
                target_label = site_hint.title() if site_hint else used_b.title()
                return IntentParseResult(
                    handled=True,
                    action="browser_search",
                    language_style=lang_style,
                    steps=[
                        IntentStep(
                            title=f"Search '{q}' on {target_label}",
                            tool="browser_search",
                            args={
                                "query": q,
                                "browser": used_b,
                                "site_hint": site_hint,
                                "new_tab": new_tab_req,
                                "summarize": True,
                            },
                        )
                    ],
                    entities={"query": q, "browser": used_b, "site_hint": site_hint},
                )

    # Opening a known website or URL in Brave / Edge: "Brave lo YouTube open cheyyi", "Open Brave and open YouTube", "Go to YouTube"
    if re.search(r"\b(open|launch|visit|go to|navigate|start|chudu|teeyyi)\b", clow):
        m_url = re.search(r"(https?://[^\s]+|\b[a-z0-9-]+\.(?:com|org|in|net|io|dev|ai)\b[^\s]*)", clow)
        if m_url:
            url = m_url.group(1)
            return IntentParseResult(
                handled=True,
                action="browser_open",
                language_style=lang_style,
                steps=[
                    IntentStep(
                        title=f"Open {url} in {(browser_name or 'Brave').title()}",
                        tool="browser_open",
                        args={"browser": browser_name or "brave", "url": url, "new_tab": new_tab_req, "new_window": new_win_req},
                    )
                ],
                entities={"url": url, "browser": browser_name or "brave"},
            )
        for site_key, site_url in KNOWN_WEBSITES.items():
            if re.search(rf"\b{re.escape(site_key)}\b", clow):
                return IntentParseResult(
                    handled=True,
                    action="browser_open",
                    language_style=lang_style,
                    steps=[
                        IntentStep(
                            title=f"Open {site_key.title()} in {(browser_name or 'Brave').title()}",
                            tool="browser_open",
                            args={"browser": browser_name or "brave", "url": site_url, "new_tab": new_tab_req, "new_window": new_win_req},
                        )
                    ],
                    entities={"site": site_key, "url": site_url, "browser": browser_name or "brave"},
                )

    # 2. Create Folder vs Create File (must never confuse file and folder!)
    clow_no_explorer = re.sub(r"\bfile\s+explorer\b", "", clow)
    is_explicit_create = bool(re.search(r"\b(create|make|tayaru\s*chey\w*|create\s*chey\w*)\b", clow))
    is_new_only = (
        bool(re.search(r"\bnew\b", clow))
        and not re.search(r"^(?:open|launch|start|show|go\s+to)\b", clow)
        and not re.search(r"\b(window|tab)\b", clow)
    )
    is_create = is_explicit_create or is_new_only
    has_folder_word = bool(re.search(r"\b(folder|directory|dir)\b", clow))
    has_file_word = bool(re.search(r"\b(file|document|text file|note)\b", clow_no_explorer))

    # Do not hijack coding project creation requests
    is_coding_project = bool(
        re.search(r"\b(python|javascript|html|css|web app|script|tracker|management system|code rayi|code)\b", clow)
        and re.search(r"\b(project|app|system|script|program|code)\b", clow)
    )

    if is_create and not is_coding_project and (has_folder_word or has_file_word):
        location, loc_explicit = _extract_location(cleaned)
        if has_folder_word and not has_file_word:
            target_kind = "folder"
        elif has_file_word and not has_folder_word:
            target_kind = "file"
        else:
            m_first_noun = re.search(r"\b(folder|directory|dir|file|document|text\s+file|note)\b", clow_no_explorer)
            target_kind = "folder" if (m_first_noun and m_first_noun.group(1) in ("folder", "directory", "dir")) else "file"

        invalid_names = {
            "create", "make", "new", "cheyyi", "chey", "cheyyandi", "pettu",
            "it", "that", "this", "there", "here", "idhi", "adhi", "inside", "folder", "directory",
            "dir", "file", "text", "document", "named", "called", "name", "a", "an", "the", "oka",
            "lo", "on", "in", "into", "at", "desktop", "documents", "downloads",
            "pictures", "videos", "music",
        }
        cleaned_nopunct = cleaned.strip(" .!?")
        name = ""
        for pat in (
            r"\b(?:named|called|name)\s+['\"]?([a-zA-Z0-9_.\- ]{1,60}?)['\"]?(?:\s+(?:on|in|inside|into|at|lo)\b|$)",
            r"['\"]([a-zA-Z0-9_.\- ]{1,60})['\"]\s+(?:folder|file)\b",
            r"(?:\b(?:desktop|documents|docs|downloads|pictures|videos|music|workspace|projects)\s+lo\s+|\b(?:on|in|inside|into|at)\s+(?:my\s+|the\s+)?(?:desktop|documents|docs|downloads|pictures|videos|music|workspace|projects)\s+)['\"]?([a-zA-Z0-9_.\- ]{1,60}?)['\"]?\s+(?:folder|directory|file)\s+(?:create|make)\b",
            r"\b([a-zA-Z0-9_.\-]{1,50})\s+(?:folder|directory|file)\s+(?:create|make)\b",
            r"\b(?:folder|directory|file)\s+(?:named|called)?\s*['\"]?([a-zA-Z0-9_.\-]{1,60})['\"]?",
        ):
            m = re.search(pat, cleaned_nopunct, flags=re.I)
            if m:
                candidate = _clean_entity_name(m.group(1))
                if candidate and candidate.lower() not in invalid_names:
                    name = candidate
                    break

        if not name:
            # Fallback token extraction removing known keywords & location
            stripped = re.sub(
                r"\b(create|make|new|a|an|the|oka|lo|on|in|inside|into|at|named|called|text file|text|document|folder|directory|file|cheyyi|chey|cheyyandi|pettu|please|inside it|inside that|in there|there|here|it|that|this)\b",
                " ",
                cleaned_nopunct,
                flags=re.I,
            )
            for loc in KNOWN_LOCATIONS:
                stripped = re.sub(rf"\b{re.escape(loc)}\b", " ", stripped, flags=re.I)
            name = re.sub(r"\s+", " ", stripped).strip(" .,'\"")

        if not name and target_kind == "file" and loc_explicit:
            # Handle natural follow-up like "Create a text file inside it." when no explicit name given
            name = "notes.txt"
        elif not name and target_kind == "folder" and loc_explicit:
            # Handle natural follow-up like "Create a folder there."
            name = "New Folder"

        if name:
            if target_kind == "folder":
                return IntentParseResult(
                    handled=True,
                    action="create_folder",
                    language_style=lang_style,
                    steps=[
                        IntentStep(
                            title=f"Create folder '{name}'",
                            tool="folder_create",
                            args={"name": name, "location": location, "location_explicit": loc_explicit},
                        )
                    ],
                    entities={"name": name, "location": location, "location_explicit": loc_explicit},
                )
            return IntentParseResult(
                handled=True,
                action="create_file",
                language_style=lang_style,
                steps=[
                    IntentStep(
                        title=f"Create file '{name}'",
                        tool="file_create",
                        args={"name": name, "location": location, "location_explicit": loc_explicit},
                    )
                ],
                entities={"name": name, "location": location, "location_explicit": loc_explicit},
            )

    # 3. Delete / Remove item (ALWAYS requires confirmation; resolve context + WorkingMemory)
    if re.search(r"\b(delete|remove|trash|erase|teeseyyi|teeyyi)\b", clow) and not re.search(
        r"\b(identify|scan|unnecessary|check|find)\b", clow
    ):
        target = re.sub(
            r"\b(delete|remove|trash|erase|teeseyyi|teeyyi|cheyyi|chey|cheyyandi|the|that|this|last|recent|latest|previous|folder|file|please)\b",
            " ",
            cleaned,
            flags=re.I,
        )
        target = re.sub(r"\s+", " ", target).strip(" .,'\"")
        expected_kind = "folder" if "folder" in clow else ("file" if "file" in clow else "auto")
        is_generic_ref = not target and bool(
            re.search(r"\b(it|that|this|idhi|adhi|daani|daanini|last|recent|latest|previous|that\s+file|that\s+folder|the\s+file|the\s+folder)\b", clow)
        )
        lookup_ref = target if target else ("it" if is_generic_ref else "")
        if lookup_ref:
            resolved = _resolve_ctx_or_wm(lookup_ref, expected_kind=expected_kind)
            if resolved:
                r_path, r_name, r_kind = resolved
                return IntentParseResult(
                    handled=True,
                    action="delete_item",
                    language_style=lang_style,
                    steps=[
                        IntentStep(
                            title=f"Move '{r_name}' to Recycle Bin",
                            tool="delete_item",
                            args={"target": r_path, "kind": r_kind},
                        )
                    ],
                    entities={"target": r_path, "name": r_name, "kind": r_kind},
                )
            if is_generic_ref or lookup_ref.lower() in ("it", "that", "this", "idhi", "adhi"):
                return IntentParseResult(
                    handled=True,
                    action="clarify",
                    language_style=lang_style,
                    clarify_message="Delete cheyyalsina file or folder name cheppagalara?",
                )
            return IntentParseResult(
                handled=True,
                action="delete_item",
                language_style=lang_style,
                steps=[
                    IntentStep(
                        title=f"Locate and delete '{lookup_ref}'",
                        tool="delete_item",
                        args={"target": lookup_ref, "kind": expected_kind},
                    )
                ],
                entities={"target": lookup_ref, "kind": expected_kind},
            )

    # 4. Rename / Move / Copy with context ("rename it to X", "move it to Documents")
    m_ren = re.search(r"\brename\s+(.+?)\s+(?:to|as)\s+['\"]?([^'\"]+)['\"]?$", cleaned, flags=re.I)
    if m_ren:
        src_ref = _clean_entity_name(m_ren.group(1)) or "it"
        new_name = _strip_quotes(m_ren.group(2))
        return IntentParseResult(
            handled=True,
            action="rename_item",
            language_style=lang_style,
            steps=[
                IntentStep(
                    title=f"Rename '{src_ref}' to '{new_name}'",
                    tool="rename_item",
                    args={"target": src_ref, "new_name": new_name},
                )
            ],
        )

    m_move = re.search(r"\b(move|copy)\s+(.+?)\s+(?:to|into|in)\s+(.+)$", cleaned, flags=re.I)
    if m_move:
        op = m_move.group(1).lower()
        src_ref = _clean_entity_name(m_move.group(2)) or "it"
        dst = _strip_quotes(m_move.group(3))
        tool_name = "move_item" if op == "move" else "copy_item"
        return IntentParseResult(
            handled=True,
            action=tool_name,
            language_style=lang_style,
            steps=[
                IntentStep(
                    title=f"{op.title()} '{src_ref}' to '{dst}'",
                    tool=tool_name,
                    args={"target": src_ref, "destination": dst},
                )
            ],
        )

    # 4b. Reliable Folder Inspection / File & Image Counting (recursive or non-recursive + WorkingMemory folder resolution)
    is_folder_inspect_cue = bool(
        re.search(r"\b(how\s+many|count|enni|enno|list|show|check|inspect|what(?:'s|\s+is|\s+are)?\s+(?:inside|in))\b", clow)
        and (
            re.search(r"\b(images?|photos?|pics?|pictures|files?|folders?|subfolders?|videos?|documents?)\b", clow)
            or re.search(r"\b(that\s+folder|this\s+folder|the\s+folder|current\s+folder|that\s+directory|inside\s+it|in\s+it|in\s+there)\b", clow)
            or bool(re.search(r"[a-zA-Z]:\\", cleaned))
        )
        and not re.search(r"\b(cleanup|unnecessary|duplicate|reminder|service|process|battery|defender|firewall|driver)\b", clow)
    )
    if is_folder_inspect_cue:
        recursive = not bool(
            re.search(r"\b(non[\s\-]?recursiv\w*|only\s+top|top[\s\-]?level|directly\s+in|without\s+subfolders?)\b", clow)
        )
        # Extract folder path: quoted Windows path -> unquoted Windows path -> known location -> WorkingMemory/Context folder
        folder_arg = ""
        m_quoted = re.search(r"['\"]([a-zA-Z]:\\[^'\"]+)['\"]", cleaned)
        m_unquoted = re.search(r"([a-zA-Z]:\\[^\s'\"?!,;]+)", cleaned)
        text_for_cat = cleaned.lower()
        if m_quoted:
            folder_arg = m_quoted.group(1).strip()
            text_for_cat = text_for_cat.replace(m_quoted.group(0).lower(), " ")
        elif m_unquoted:
            folder_arg = m_unquoted.group(1).rstrip(".,?!;:")
            text_for_cat = text_for_cat.replace(m_unquoted.group(1).lower(), " ")
        else:
            loc, loc_exp = _extract_location(cleaned)
            if loc == "current" or (
                not loc and re.search(r"\b(that\s+folder|this\s+folder|the\s+folder|current\s+folder|that\s+directory|inside\s+it|in\s+it|in\s+there)\b", clow)
            ):
                resolved_dir = _resolve_ctx_or_wm("that folder", expected_kind="folder")
                if resolved_dir:
                    folder_arg = resolved_dir[0]
            elif loc:
                folder_arg = loc
                text_for_cat = re.sub(rf"\b(?:in|inside|on|under|from|at)\s+(?:my\s+|the\s+)?{re.escape(loc)}\b", " ", text_for_cat)
                text_for_cat = re.sub(rf"\b{re.escape(loc)}\s+lo\b", " ", text_for_cat)
            else:
                # Bare known folder name ("Check Pictures", "Inspect Downloads")
                for known_loc in KNOWN_LOCATIONS:
                    if re.search(rf"\b{re.escape(known_loc)}\b", clow):
                        folder_arg = known_loc
                        text_for_cat = re.sub(rf"\b{re.escape(known_loc)}\b", " ", text_for_cat)
                        break

        category = ""
        if re.search(r"\b(images?|photos?|pics?|pictures)\b", text_for_cat):
            category = "images"
        elif re.search(r"\b(videos?|movies?)\b", text_for_cat):
            category = "videos"
        elif re.search(r"\b(audio|songs?|music)\b", text_for_cat):
            category = "audio"
        elif re.search(r"\b(documents?|docs?|pdfs?)\b", text_for_cat):
            category = "documents"

        if folder_arg or category:
            return IntentParseResult(
                handled=True,
                action="folder_inspect",
                language_style=lang_style,
                steps=[
                    IntentStep(
                        title=f"Inspect {category or 'files'} in '{folder_arg or 'current folder'}'",
                        tool="folder_inspect",
                        args={"folder": folder_arg, "category": category, "recursive": recursive},
                    )
                ],
                entities={"folder": folder_arg, "category": category, "recursive": recursive},
            )

    # 5. Open Item / Open Folder / Open File / Open App (using Context + WorkingMemory + Explorer session first!)
    is_open_cmd = bool(
        re.search(r"^(?:open|launch|start|show|go\s+to)\b|\b(?:open\s+chey\w*|chupinchu|chudali|vellandi|vellali)\b", clow)
    )
    if is_open_cmd and not (
        clow.startswith("show")
        and re.search(r"\b(how|why|what|joke|story|example|explain|meaning)\b", clow)
        and "file" not in clow
        and "folder" not in clow
    ):
        # Extract target after/before open keywords
        target = re.sub(
            r"\b(open|launch|start|show|go to|cheyyava|cheyyandi|cheyyi|chey|chupinchu|chudali|vellandi|vellali|ki|loki|please|another|new window|the)\b",
            " ",
            cleaned,
            flags=re.I,
        )
        target = re.sub(r"\s+", " ", target).strip(" .,'\"")
        expected_kind = "folder" if "folder" in clow else ("file" if "file" in clow else "auto")
        target_clean = _clean_entity_name(target) if expected_kind != "auto" else target

        # Pronoun / recent reference: "Open it", "Open that file", "Idhi open cheyyi", "Open the folder we just made"
        if (
            not target_clean
            or target_clean.lower() in ("it", "that", "this", "idhi", "adhi", "previous one", "last one", "last file", "recent file", "last folder", "recent folder")
            or any(p in clow for p in ("just created", "just made", "i created", "we created", "previous one", "that file", "that folder"))
        ):
            resolved = _resolve_ctx_or_wm("it", expected_kind=expected_kind)
            if resolved:
                r_path, r_name, r_kind = resolved
                return IntentParseResult(
                    handled=True,
                    action="open_item",
                    language_style=lang_style,
                    steps=[
                        IntentStep(
                            title=f"Open {r_kind} '{r_name}'",
                            tool="open_item",
                            args={"target": r_path, "kind": r_kind},
                        )
                    ],
                    entities={"target": r_path, "name": r_name, "kind": r_kind},
                )
            return IntentParseResult(
                handled=True,
                action="clarify",
                language_style=lang_style,
                clarify_message="Ee file or folder open cheyyalo exact name cheppagalara?",
            )

        # Check recent ContextTracker items & WorkingMemory FIRST (e.g., "Open Hari", "Open Projects", "Open Notes")
        ctx_matches = context.find_by_name(target_clean, expected_kind=expected_kind)
        if len(ctx_matches) == 1:
            it = ctx_matches[0]
            return IntentParseResult(
                handled=True,
                action="open_item",
                language_style=lang_style,
                steps=[
                    IntentStep(
                        title=f"Open {it.kind} '{it.name}'",
                        tool="open_item",
                        args={"target": it.path, "kind": it.kind},
                    )
                ],
                entities={"target": it.path, "name": it.name, "kind": it.kind},
            )
        if working_memory is not None:
            wm_named = working_memory.resolve_artifact_reference(target_clean, expected_kind=expected_kind)
            if wm_named and wm_named.get("path"):
                w_path = str(wm_named["path"])
                w_name = str(wm_named.get("name", ""))
                w_kind = str(wm_named.get("kind", "file"))
                return IntentParseResult(
                    handled=True,
                    action="open_item",
                    language_style=lang_style,
                    steps=[
                        IntentStep(
                            title=f"Open {w_kind} '{w_name}'",
                            tool="open_item",
                            args={"target": w_path, "kind": w_kind},
                        )
                    ],
                    entities={"target": w_path, "name": w_name, "kind": w_kind},
                )

        # Known folder shortcut like "Open Pictures", "Go to Downloads" (reuses active Explorer window!)
        if target_clean.lower() in KNOWN_LOCATIONS:
            return IntentParseResult(
                handled=True,
                action="folder_open",
                language_style=lang_style,
                steps=[
                    IntentStep(
                        title=f"Navigate Explorer to {target_clean.title()}",
                        tool="folder_open",
                        args={"path": target_clean.lower(), "new_window": new_win_req},
                    )
                ],
                entities={"target": target_clean, "new_window": new_win_req},
            )

        # Registered Windows system utility (e.g. "File Explorer", "explorer")
        sys_fallback = resolve_system_app(target_clean) if expected_kind == "auto" else None
        if sys_fallback is not None:
            return IntentParseResult(
                handled=True,
                action="system_app_open",
                language_style=lang_style,
                steps=[
                    IntentStep(
                        title=f"Open {sys_fallback.display_name}",
                        tool="system_app_open",
                        args={"canonical_id": sys_fallback.canonical_id, "app_name": sys_fallback.display_name},
                    )
                ],
                entities={"canonical_id": sys_fallback.canonical_id, "app_name": sys_fallback.display_name},
            )

        # If explicitly asking for a file or folder OR known app
        from automation.application_control import BUILTIN_APPS
        if target_clean.lower() in BUILTIN_APPS and expected_kind == "auto":
            return IntentParseResult(
                handled=True,
                action="app_open",
                language_style=lang_style,
                steps=[
                    IntentStep(
                        title=f"Open application '{target_clean}'",
                        tool="app_open",
                        args={"app_name": target_clean, "force_new": new_win_req},
                    )
                ],
                entities={"app_name": target_clean},
            )

        # Use smart open_item (checks context -> searches files/folders -> checks installed apps)
        if expected_kind != "auto" or len(target_clean.split()) <= 3:
            return IntentParseResult(
                handled=True,
                action="open_item",
                language_style=lang_style,
                steps=[
                    IntentStep(
                        title=f"Locate and open '{target_clean}'",
                        tool="open_item",
                        args={"target": target_clean, "kind": expected_kind},
                    )
                ],
                entities={"target": target_clean, "kind": expected_kind},
            )

    # 6. File Search: "Find the file related to my project" / "Ee folder/file search cheyyi"
    if re.search(r"\b(find|search|locate|ekkada undho|sambandhinchina)\b", clow) and re.search(
        r"\b(file|files|folder|folders|project|album|document|documents|notes)\b", clow
    ):
        loc, _ = _extract_location(cleaned)
        return IntentParseResult(
            handled=True,
            action="file_search",
            language_style=lang_style,
            steps=[
                IntentStep(
                    title=f"Search files matching '{cleaned}'",
                    tool="file_search",
                    args={"query": cleaned, "folder": loc if loc != "current" else ""},
                )
            ],
            entities={"query": cleaned, "folder": loc},
        )

    return IntentParseResult(handled=False, language_style=lang_style)
