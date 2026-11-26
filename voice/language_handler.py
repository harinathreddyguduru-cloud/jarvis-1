"""Telugu, Roman-Telugu, and English language detection and TTS script segmentation."""

from __future__ import annotations

import re

TELUGU_RANGE_RE = re.compile(r"[\u0c00-\u0c7f]")
ROMAN_TELUGU_HINTS = {
    "cheyyi", "chey", "cheppu", "chudu", "unnayo", "unnayi", "undi", "ledu",
    "naku", "naaku", "neeku", "repu", "ivala", "eppudu", "ikkada", "akkada",
    "adhi", "idhi", "enti", "em", "ela", "aipoinda", "chupinchu", "lo", "ki",
    "nundi", "kosam", "chesi", "unte", "cheyyadaniki", "sambandhinchina",
}


def detect_language_style(text: str) -> str:
    has_te = bool(TELUGU_RANGE_RE.search(text))
    tokens = set(re.findall(r"[a-zA-Z]+", text.lower()))
    has_roman_te = bool(tokens & ROMAN_TELUGU_HINTS)
    has_en = bool(tokens - ROMAN_TELUGU_HINTS)

    if has_te and has_en:
        return "telugu_english_mix"
    if has_te:
        return "telugu"
    if has_roman_te:
        return "roman_telugu_mix"
    return "english"


def split_by_script(text: str) -> list[tuple[str, str]]:
    """Split text into ('te', segment) and ('en', segment) chunks for multi-voice offline TTS."""
    tokens = re.findall(r"[\u0c00-\u0c7f]+(?:\s+[\u0c00-\u0c7f]+)*|[^\u0c00-\u0c7f]+", text)
    segments: list[tuple[str, str]] = []
    for tok in tokens:
        cleaned = tok.strip()
        if not cleaned:
            continue
        # Skip pure punctuation-only tokens by attaching them or ignoring
        if not re.search(r"[a-zA-Z0-9\u0c00-\u0c7f]", cleaned):
            continue
        lang = "te" if TELUGU_RANGE_RE.search(cleaned) else "en"
        if segments and segments[-1][0] == lang:
            segments[-1] = (lang, f"{segments[-1][1]} {cleaned}")
        else:
            segments.append((lang, cleaned))
    return segments
