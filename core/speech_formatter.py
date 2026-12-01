"""Separates concise, natural spoken TTS output from detailed on-screen UI output."""

from __future__ import annotations

import re
from typing import Any

from core.task_manager import JarvisTask, StepStatus

PATH_RE = re.compile(r"[A-Za-z]:\\[^\s\n'\"]+")
PID_RE = re.compile(r"\bPID\s*\d+\b", re.I)


def wants_detailed_speech(user_text: str) -> bool:
    low = user_text.lower()
    return any(
        phrase in low
        for phrase in (
            "explain the full process",
            "full explanation",
            "tell me the full path",
            "full path cheppu",
            "read the full",
            "speak the full",
            "in detail",
        )
    )


def _strip_technical_noise(text: str) -> str:
    cleaned = PATH_RE.sub("", text)
    cleaned = PID_RE.sub("", cleaned)
    cleaned = re.sub(r"https?://\S+", "", cleaned)
    cleaned = re.sub(r"```[\s\S]*?```", "", cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    return cleaned


def _use_telugu_mix(language_style: str) -> bool:
    return language_style in ("telugu", "telugu_english_mix", "roman_telugu_mix")


def format_spoken_response(
    user_text: str,
    task: JarvisTask,
    tool_results: list[tuple[str, bool, Any, str]],
    language_style: str = "english",
) -> str:
    """
    Generate a short, natural, human-friendly TTS sentence.
    Never reads raw file paths, PIDs, stack traces, or long logs aloud unless requested.
    """
    if wants_detailed_speech(user_text):
        if "full path" in user_text.lower():
            for _, ok, data, _ in tool_results:
                if ok and isinstance(data, dict) and data.get("path"):
                    return f"The full path is {data['path']}."
        return task.final_response[:500]

    te = _use_telugu_mix(language_style)

    # Deterministic, crisp spoken templates for tool actions
    if tool_results:
        last_tool, last_ok, last_data, last_summary = tool_results[-1]

        if last_tool == "folder_create":
            name = last_data.get("name", "folder") if isinstance(last_data, dict) else "folder"
            loc = last_data.get("location_label", "") if isinstance(last_data, dict) else ""
            if last_ok:
                if isinstance(last_data, dict) and last_data.get("already_exists"):
                    return (
                        f"{loc} lo {name} folder already undi."
                        if te
                        else f"The {name} folder already exists in {loc}."
                    )
                if loc:
                    return (
                        f"{loc} lo {name} folder create చేశాను."
                        if te
                        else f"Created the {name} folder in {loc}."
                    )
                return f"{name} folder create చేశాను." if te else f"Created the {name} folder."
            return (
                f"{name} folder create అవ్వలేదు. Screen meeda details చూపించాను."
                if te
                else f"Could not create the {name} folder. Check the screen for details."
            )

        if last_tool == "file_create":
            name = last_data.get("name", "file") if isinstance(last_data, dict) else "file"
            loc = last_data.get("location_label", "") if isinstance(last_data, dict) else ""
            if last_ok:
                if loc:
                    return (
                        f"{loc} lo {name} file create చేశాను."
                        if te
                        else f"Created {name} in {loc}."
                    )
                return f"{name} file create చేశాను." if te else f"Created {name}."
            return (
                f"{name} file create అవ్వలేదు. Screen meeda details చూపించాను."
                if te
                else f"Could not create {name}. Check the screen for details."
            )

        if last_tool in ("open_item", "folder_open", "file_open"):
            if last_ok:
                name = ""
                kind = ""
                if isinstance(last_data, dict):
                    name = last_data.get("name", "")
                    kind = last_data.get("kind", "")
                if name:
                    return (
                        f"{name} {kind} open చేశాను.".strip()
                        if te
                        else f"Opened {name}."
                    )
                return "Open చేశాను." if te else "Opened it."
            if isinstance(last_data, dict) and last_data.get("multiple"):
                return (
                    "Multiple matches కనిపించాయి. Screen meeda options లో ఏది open చేయాలో select cheyyandi."
                    if te
                    else "I found multiple matches. Please check the screen and tell me which one to open."
                )
            return (
                "Adhi open చెయ్యలేకపోయాను. Screen meeda details చూపించాను."
                if te
                else "I could not open that. Please check the screen for details."
            )

        if last_tool == "delete_item" or last_tool == "file_delete_candidates":
            if last_ok:
                return (
                    "Approved items Recycle Bin ki move చేశాను."
                    if te
                    else "Moved the approved items to the Recycle Bin."
                )
            return (
                "Delete action cancel ayyindi లేదా complete కాలేదు."
                if te
                else "The delete action was cancelled or could not be completed."
            )

        if last_tool == "rename_item":
            return (
                "Rename complete చేశాను." if last_ok else "Rename కాలేదు."
            ) if te else ("Renamed it successfully." if last_ok else "Could not rename it.")

        if last_tool in ("move_item", "copy_item"):
            verb = "Copy" if last_tool == "copy_item" else "Move"
            return (
                f"{verb} complete చేశాను." if last_ok else f"{verb} కాలేదు."
            ) if te else (f"{verb} completed." if last_ok else f"Could not {verb.lower()} it.")

        if last_tool == "browser_open":
            browser = getattr(last_data, "browser", "browser").title() if last_data else "Browser"
            if last_ok:
                return f"{browser} open చేశాను." if te else f"Opened it in {browser}."
            return f"{browser} open అవ్వలేదు." if te else f"Could not open {browser}."

        if last_tool == "browser_search":
            if last_ok:
                return (
                    "Search complete. Important results screen meeda చూపిస్తున్నాను."
                    if te
                    else "Search complete. I have displayed the verified results on screen."
                )
            return (
                "Web search complete అవ్వలేదు. Internet connection check cheyyandi."
                if te
                else "The web search failed. Please check the screen details."
            )

        if last_tool == "summarize_last_search":
            clean = _strip_technical_noise(task.final_response)
            sentences = re.split(r"(?<=[.!?])\s+", clean)
            concise = " ".join(sentences[:3]).strip()
            if len(concise) > 260:
                concise = concise[:257].rsplit(" ", 1)[0] + "..."
            return concise or ("Recent search results ఏమీ లేవు." if te else "I couldn't find recent results to summarize.")

        if last_tool == "file_search":
            count = len(last_data) if isinstance(last_data, list) else 0
            if count == 0:
                return (
                    "Matching files ఏవీ కనిపించలేదు."
                    if te
                    else "I did not find any matching files."
                )
            return (
                f"{count} matching items కనిపించాయి. Screen meeda paths చూపిస్తున్నాను."
                if te
                else f"I found {count} matching items and listed them on screen."
            )

        if last_tool == "folder_inspect":
            count = last_data.get("total_count", 0) if isinstance(last_data, dict) else 0
            if not last_ok:
                return (
                    "Aa folder inspect cheyyalekapoyanu. Screen meeda error chudandi."
                    if te
                    else "I could not inspect that folder. Check the screen for details."
                )
            cat_lbl = str(last_data.get("category") or "files") if isinstance(last_data, dict) else "files"
            return (
                f"Aa folder lo {count} {cat_lbl} కనిపించాయి. Details screen meeda చూపిస్తున్నాను."
                if te
                else f"Found {count} matching {cat_lbl} in that folder and listed them on screen."
            )

        if last_tool == "file_analyze_cleanup":
            return (
                "Folder scan complete. Delete candidates list screen meeda చూపిస్తున్నాను."
                if te
                else "Folder scan complete. I listed the cleanup candidates on screen."
            )

        if last_tool == "system_app_open":
            display = last_data.get("display_name", "System app") if isinstance(last_data, dict) else "System app"
            if last_ok:
                return f"{display} open చేశాను." if te else f"Opened {display}."
            return (
                f"{display} open అవ్వలేదు. Launch error వచ్చింది."
                if te
                else f"Could not open {display}. A launch error occurred."
            )

        if last_tool == "app_open":
            if last_ok:
                return "App open చేశాను." if te else "Opened the application."
            return (
                "Aa application PC lo కనిపించలేదు."
                if te
                else "I could not find that application on this PC."
            )

        if last_tool == "coding_create_and_run":
            if last_ok:
                return (
                    "Project create చేసి run చేశాను. Tests అన్నీ pass అయ్యాయి."
                    if te
                    else "I created, tested, and ran the project successfully."
                )
            return (
                "Project లో కొన్ని errors వచ్చాయి. Details screen meeda చూపిస్తున్నాను."
                if te
                else "The project hit errors during testing. Check the screen for details."
            )

        if last_tool == "system_info":
            return (
                "System health details screen meeda చూపిస్తున్నాను."
                if te
                else "I have displayed your system health details on screen."
            )

        if last_tool in ("system_setting_set", "system_setting_get"):
            clean = _strip_technical_noise(last_summary)
            return clean[:200] if clean else ("Settings update చేశాను." if te else "Setting updated.")

        if last_tool == "diagnose_slow_pc":
            if isinstance(last_data, dict) and last_data.get("cleaned_mb", 0) > 0:
                return (
                    f"PC scan చేసి {last_data['cleaned_mb']} MB temporary files clean చేశాను. Full report screen meeda ఉంది."
                    if te
                    else f"Diagnosed your PC and cleaned {last_data['cleaned_mb']} MB of stale temp files. Check the screen for the full breakdown."
                )
            return (
                "System performance diagnostics complete. Details screen meeda చూపిస్తున్నాను."
                if te
                else "System performance diagnostics complete. Check the screen for the top CPU, RAM, and startup findings."
            )

        if last_tool in (
            "browser_select_result", "browser_back", "explorer_back", "media_control",
            "network_diagnostics", "security_status", "firewall_control",
            "service_manage", "process_manage", "startup_manage",
            "software_manage", "env_var_manage",
            "registry_read", "registry_search", "registry_modify", "registry_rollback",
            "uia_inspect", "uia_click", "uia_set_text", "window_manage", "keyboard_mouse",
        ):
            first_line = _strip_technical_noise(last_summary.splitlines()[0] if last_summary else "")
            if last_ok:
                return first_line[:200] if first_line else ("Action complete చేశాను." if te else "Completed.")
            return first_line[:200] if first_line else ("Action complete కాలేదు. Screen check cheyyandi." if te else "Could not complete that action. Check the screen for details.")

    # Conversational / clarification fallback: strip paths/URLs and keep brief
    clean = _strip_technical_noise(task.final_response)
    sentences = re.split(r"(?<=[.!?])\s+", clean)
    concise = " ".join(sentences[:2]).strip()
    if len(concise) > 220:
        concise = concise[:217].rsplit(" ", 1)[0] + "..."
    return concise or ("Done." if not te else "Complete చేశాను.")
