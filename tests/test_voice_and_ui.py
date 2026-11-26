"""Tests for language handling, Windows TTS discovery, and PySide6 UI instantiation."""

from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtWidgets import QApplication

from config.settings import SettingsManager
from core.assistant import JarvisAssistant
from ui.main_window import MainWindow
from voice.language_handler import detect_language_style, split_by_script
from voice.speech_synthesis import SpeechSynthesizer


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


def test_ui_main_window_initializes_cleanly(tmp_path: Path):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    sm = SettingsManager(user_config_path=tmp_path / "cfg.json")
    sm.set("app.data_dir", str(tmp_path / "data"), persist=False)
    assistant = JarvisAssistant(settings=sm)
    win = MainWindow(assistant=assistant)
    assert "J.A.R.V.I.S." in win.windowTitle()
    win.close()
    assert app is not None
