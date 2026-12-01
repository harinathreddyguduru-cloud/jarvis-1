"""Tests for permanent Telugu-English voice consolidation, language handling, and PySide6 UI."""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PySide6.QtWidgets import QApplication

from config.settings import SettingsManager
from core.assistant import JarvisAssistant
from ui.main_window import MainWindow
from ui.settings_panel import SettingsPanel
from voice.language_handler import detect_language_style, split_by_script
from voice.speech_synthesis import PERMANENT_TTS_ENGINE, PERMANENT_VOICE_ID, SpeechSynthesizer


def test_telugu_english_language_handler():
    assert detect_language_style("Brave lo latest movies search cheyyi") == "roman_telugu_mix"
    assert detect_language_style("Downloads folder scan చేస్తున్నాను.") == "telugu_english_mix"
    assert detect_language_style("How are you today?") == "english"

    chunks = split_by_script("Sure, Downloads folder scan చేస్తున్నాను. Unnecessary files చూపిస్తాను.")
    assert chunks[0][0] == "en"
    assert chunks[1][0] == "te"
    assert chunks[2][0] == "en"
    assert chunks[3][0] == "te"


def test_windows_voices_discovered(tmp_path: Path):
    sm = SettingsManager(user_config_path=tmp_path / "cfg.json")
    voices = SpeechSynthesizer.list_windows_voices()
    assert isinstance(voices, list)


def test_permanent_voice_locked_and_no_old_english_fallback(tmp_path: Path):
    cfg_path = tmp_path / "user_config.json"
    sm = SettingsManager(user_config_path=cfg_path)
    # Inject stale legacy old-voice keys to verify enforcement strips & ignores them
    sm.set("voice.english_voice", "Microsoft Ravi - English (India)", persist=True)
    sm.set("voice.edge_english_voice", "en-IN-PrabhatNeural", persist=True)
    sm.set("voice.tts_engine", "windows_sapi", persist=True)

    tts = SpeechSynthesizer(sm)
    assert tts.get_active_voice() == PERMANENT_VOICE_ID == "te-IN-MohanNeural"
    assert sm.get("voice.primary_voice") == "te-IN-MohanNeural"
    assert sm.get("voice.tts_engine") == PERMANENT_TTS_ENGINE == "edge_tts"
    assert "english_voice" not in sm.data["voice"]
    assert "edge_english_voice" not in sm.data["voice"]

    # Every speech category (English, Telugu, Mixed) must invoke ONLY te-IN-MohanNeural
    seen_voices: list[str] = []

    def _fake_edge(text: str, voice: str, rate: float, volume: float) -> bool:
        seen_voices.append(voice)
        return True

    with patch.object(tts, "_speak_edge_tts", side_effect=_fake_edge):
        tts.speak("Task completed successfully. Settings updated.", blocking=True)
        tts.speak("నమస్కారం, మీ టాస్క్ పూర్తయింది.", blocking=True)
        tts.speak("Sure, Downloads folder scan చేస్తున్నాను.", blocking=True)
        tts.speak("I could not open that file.", blocking=True)
        tts.speak("Reminder alert: Meeting at 5 PM", blocking=True)

    assert len(seen_voices) == 5
    assert all(v == "te-IN-MohanNeural" for v in seen_voices)
    assert tts.last_voice_used == "te-IN-MohanNeural"

    # When primary Edge-TTS fails, report error clearly and NEVER switch to another voice
    notices: list[str] = []
    tts.error_callback = notices.append
    with patch.object(tts, "_speak_edge_tts", return_value=False):
        tts.speak("Testing failure handling", blocking=True)
    assert tts.last_error
    assert "te-IN-MohanNeural" in tts.last_error
    assert notices and notices[0] == tts.last_error


def test_ui_main_window_and_simplified_voice_settings_persist(tmp_path: Path):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    cfg_path = tmp_path / "user_config.json"
    sm = SettingsManager(user_config_path=cfg_path)
    sm.set("app.data_dir", str(tmp_path / "data"), persist=False)
    assistant = JarvisAssistant(settings=sm)
    win = MainWindow(assistant=assistant)
    assert "J.A.R.V.I.S." in win.windowTitle()

    # Competing English/Piper voice dropdowns must be removed from SettingsPanel
    assert not hasattr(win.settings_panel, "en_voice_cb")
    assert not hasattr(win.settings_panel, "te_voice_cb")
    assert not hasattr(win.settings_panel, "tts_engine_cb")
    assert "te-IN-MohanNeural" in win.settings_panel.permanent_voice_lbl.text()

    with patch("PySide6.QtWidgets.QMessageBox.information"):
        win.settings_panel.save_settings()

    # Reload fresh SettingsManager simulating app restart
    sm_reloaded = SettingsManager(user_config_path=cfg_path)
    assert sm_reloaded.get("voice.primary_voice") == "te-IN-MohanNeural"
    assert sm_reloaded.get("voice.tts_engine") == "edge_tts"
    assert "english_voice" not in sm_reloaded.data["voice"]
    assert "edge_english_voice" not in sm_reloaded.data["voice"]

    win.close()
    assert app is not None
