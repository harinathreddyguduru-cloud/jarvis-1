"""Structured intent, entity extraction, and context resolution for JARVIS."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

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
    if any(p in low for p in CONTEXT_PARENT_PHRASES):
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


def parse_structured_intent(user_text: str, context: ContextTracker) -> IntentParseResult:
    """
    Deterministic high-precision NLU parser for clear/contextual English & Andhra Telugu-English commands.
    Falls back (`handled=False`) to the local Ollama planner for complex, conversational, or coding queries.
    """
    raw = user_text.strip()
    low = raw.lower()
    lang_style = detect_language_style(raw)

    # Strip leading wake word "Jarvis," if present
    cleaned = re.sub(r"^\s*jarvis\s*[,:-]?\s*", "", raw, flags=re.I).strip()
    clow = cleaned.lower()

    # 1. Browser + Website / Search (never confuse browser and website!)
    browser_match = re.search(r"\b(brave|edge|microsoft edge)\b", clow)
    browser_name = ""
    if browser_match:
        browser_name = "edge" if "edge" in browser_match.group(1) else "brave"

    # Explicit search inside browser: "Brave lo X search cheyyi" / "search X in Brave"
    if re.search(r"\b(search|find news|latest news|look up)\b", clow) and (
        browser_name or re.search(r"\b(web|google|internet|online|news|ai news|movies|tutorials)\b", clow)
    ):
        # Exclude local file searches
        if not re.search(r"\b(file|files|folder|folders|project|downloads|desktop|documents)\b", clow):
            q = re.sub(r"\b(brave|edge|microsoft edge|open chesi|open|cheyyi|chey|lo|in|on|search|for|please)\b", " ", clow)
            q = re.sub(r"\s+", " ", q).strip(" .?!")
            if q:
                return IntentParseResult(
                    handled=True,
                    action="browser_search",
                    language_style=lang_style,
                    steps=[
                        IntentStep(
                            title=f"Search '{q}' in {(browser_name or 'Brave').title()}",
                            tool="browser_search",
                            args={"query": q, "browser": browser_name or "brave", "summarize": True},
                        )
                    ],
                    entities={"query": q, "browser": browser_name or "brave"},
                )

    # Opening a known website or URL in Brave / Edge: "Brave lo YouTube open cheyyi", "Open Instagram in Brave"
    if re.search(r"\b(open|launch|visit|go to|start|chudu|teeyyi)\b", clow):
        # Check URL first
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
                        args={"browser": browser_name or "brave", "url": url},
                    )
                ],
                entities={"url": url, "browser": browser_name or "brave"},
            )
        # Check known site keyword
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
                            args={"browser": browser_name or "brave", "url": site_url},
                        )
                    ],
                    entities={"site": site_key, "url": site_url, "browser": browser_name or "brave"},
                )

    # 2. Create Folder vs Create File (must never confuse file and folder!)
    is_create = bool(re.search(r"\b(create|make|new|tayaru\s*chey\w*|create\s*chey\w*)\b", clow))
    has_folder_word = bool(re.search(r"\b(folder|directory|dir)\b", clow))
    has_file_word = bool(re.search(r"\b(file|document|text file|note)\b", clow))

    # Do not hijack coding project creation requests
    is_coding_project = bool(
        re.search(r"\b(python|javascript|html|css|web app|script|tracker|management system|code rayi|code)\b", clow)
        and re.search(r"\b(project|app|system|script|program|code)\b", clow)
    )

    if is_create and not is_coding_project and (has_folder_word or has_file_word):
        location, loc_explicit = _extract_location(cleaned)
        target_kind = "folder" if has_folder_word and not has_file_word else "file"

        invalid_names = {
            "create", "make", "new", "cheyyi", "chey", "cheyyandi", "pettu",
            "it", "that", "this", "idhi", "adhi", "inside", "folder", "directory",
            "dir", "file", "named", "called", "name", "a", "an", "the", "oka",
            "lo", "on", "in", "into", "at", "desktop", "documents", "downloads",
            "pictures", "videos", "music",
        }
        cleaned_nopunct = cleaned.strip(" .!?")
        name = ""
        for pat in (
            r"\b(?:named|called|name)\s+['\"]?([a-zA-Z0-9_.\- ]{1,60}?)['\"]?(?:\s+(?:on|in|inside|into|at|lo)\b|$)",
            r"['\"]([a-zA-Z0-9_.\- ]{1,60})['\"]\s+(?:folder|file)\b",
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
                r"\b(create|make|new|a|an|the|oka|lo|on|in|inside|into|at|named|called|folder|directory|file|cheyyi|chey|cheyyandi|pettu|please|inside it|inside that|it|that|this)\b",
                " ",
                cleaned_nopunct,
                flags=re.I,
            )
            for loc in KNOWN_LOCATIONS:
                stripped = re.sub(rf"\b{re.escape(loc)}\b", " ", stripped, flags=re.I)
            name = re.sub(r"\s+", " ", stripped).strip(" .,'\"")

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

    # 3. Delete / Remove item (ALWAYS requires confirmation; resolve context for pronouns/names)
    if re.search(r"\b(delete|remove|trash|erase|teeseyyi|teeyyi)\b", clow) and not re.search(
        r"\b(identify|scan|unnecessary|check|find)\b", clow
    ):
        target = re.sub(
            r"\b(delete|remove|trash|erase|teeseyyi|teeyyi|cheyyi|chey|cheyyandi|the|that|this|folder|file|please)\b",
            " ",
            cleaned,
            flags=re.I,
        )
        target = re.sub(r"\s+", " ", target).strip(" .,'\"")
        expected_kind = "folder" if "folder" in clow else ("file" if "file" in clow else "auto")
        if not target and re.search(r"\b(it|that|this|idhi|adhi)\b", clow):
            target = "it"
        if target:
            resolved = context.resolve_reference(target, expected_kind=expected_kind)
            if resolved:
                return IntentParseResult(
                    handled=True,
                    action="delete_item",
                    language_style=lang_style,
                    steps=[
                        IntentStep(
                            title=f"Move '{resolved.name}' to Recycle Bin",
                            tool="delete_item",
                            args={"target": resolved.path, "kind": resolved.kind},
                        )
                    ],
                    entities={"target": resolved.path, "name": resolved.name, "kind": resolved.kind},
                )
            if target.lower() in ("it", "that", "this", "idhi", "adhi"):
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
                        title=f"Locate and delete '{target}'",
                        tool="delete_item",
                        args={"target": target, "kind": expected_kind},
                    )
                ],
                entities={"target": target, "kind": expected_kind},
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

    # 5. Open Item / Open Folder / Open File / Open App (using Context first!)
    if re.search(r"^(?:open|launch|start|show)\b|\b(?:open\s+chey\w*|chupinchu)\b", clow):
        # Extract target after/before open keywords
        target = re.sub(
            r"\b(open|launch|start|show|cheyyi|chey|chupinchu|please|the)\b",
            " ",
            cleaned,
            flags=re.I,
        )
        target = re.sub(r"\s+", " ", target).strip(" .,'\"")
        expected_kind = "folder" if "folder" in clow else ("file" if "file" in clow else "auto")
        target_clean = _clean_entity_name(target) if expected_kind != "auto" else target

        # Pronoun reference: "Open it", "Idhi open cheyyi", "Open the folder we just made"
        if (
            not target_clean
            or target_clean.lower() in ("it", "that", "this", "idhi", "adhi", "previous one", "last one")
            or any(p in clow for p in ("just created", "just made", "i created", "we created", "previous one"))
        ):
            resolved = context.resolve_reference("it", expected_kind=expected_kind)
            if resolved:
                return IntentParseResult(
                    handled=True,
                    action="open_item",
                    language_style=lang_style,
                    steps=[
                        IntentStep(
                            title=f"Open {resolved.kind} '{resolved.name}'",
                            tool="open_item",
                            args={"target": resolved.path, "kind": resolved.kind},
                        )
                    ],
                    entities={"target": resolved.path, "name": resolved.name, "kind": resolved.kind},
                )
            return IntentParseResult(
                handled=True,
                action="clarify",
                language_style=lang_style,
                clarify_message="Ee file or folder open cheyyalo exact name cheppagalara?",
            )

        # Check recent ContextTracker items FIRST (e.g., "Open Hari", "Open Projects", "Open Notes")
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

        # Known folder shortcut like "Open Desktop", "Open Downloads"
        if target_clean.lower() in KNOWN_LOCATIONS:
            return IntentParseResult(
                handled=True,
                action="folder_open",
                language_style=lang_style,
                steps=[
                    IntentStep(
                        title=f"Open {target_clean.title()} folder",
                        tool="folder_open",
                        args={"path": target_clean.lower()},
                    )
                ],
                entities={"target": target_clean},
            )

        # If explicitly asking for a file or folder (e.g. "Open Hari folder") OR known app vs item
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
                        args={"app_name": target_clean},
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
