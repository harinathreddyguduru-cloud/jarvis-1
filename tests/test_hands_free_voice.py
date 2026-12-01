"""Tests for JARVIS hands-free voice loop, Silero VAD, OpenWakeWord, barge-in, context, and UI."""

from __future__ import annotations

import os
import time
import wave
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PySide6.QtWidgets import QApplication

from config.settings import SettingsManager
from core.assistant import JarvisAssistant
from core.intent import parse_structured_intent
from ui.main_window import MainWindow
from voice.vad import UtteranceAccumulator, VoiceActivityDetector, compute_waveform_bars
from voice.voice_controller import VoiceController, VoiceState
from voice.wake_word import OpenWakeWordOnnx, WakeWordListener


def test_silero_vad_and_waveform_and_utterance_segmenter():
    vad = VoiceActivityDetector(sample_rate=16000)
    # Silence must not trigger speech
    silent = np.zeros(512, dtype=np.float32)
    is_sp, prob, rms = vad.process_frame(silent)
    assert is_sp is False
    assert rms == 0.0
    assert compute_waveform_bars(silent, 16) == [0.0] * 16

    # Brief pause mid-sentence must NOT split an utterance prematurely
    acc = UtteranceAccumulator(
        sample_rate=16000,
        frame_samples=512,
        silence_duration_sec=0.8,
        min_speech_sec=0.15,
        no_speech_timeout_sec=3.0,
    )
    speech_blk = (np.sin(np.linspace(0, 20 * np.pi, 512)) * 0.15).astype(np.float32)
    bars = compute_waveform_bars(speech_blk, 16)
    assert len(bars) == 16
    assert max(bars) > 0.0

    # 8 speech frames (~256ms) -> 10 silent frames (~320ms pause) -> 8 speech frames -> 26 silent frames (~830ms done)
    for _ in range(8):
        assert acc.feed(speech_blk, True) is False
    for _ in range(10):
        assert acc.feed(silent, False) is False
    assert acc.started is True
    for _ in range(8):
        assert acc.feed(speech_blk, True) is False
    done = False
    for _ in range(28):
        if acc.feed(silent, False):
            done = True
            break
    assert done is True
    assert acc.audio().size > 0


def test_openwakeword_onnx_triggers_only_on_hey_jarvis_when_models_present():
    oww = OpenWakeWordOnnx()
    if not oww.available:
        return  # Gracefully skipped if optional ONNX files were removed

    # 2 seconds of silence + flat tone must NOT trigger Hey JARVIS
    silence = np.zeros(16000 * 2, dtype=np.float32)
    score_sil = oww.feed_audio(silence)
    assert score_sil < 0.25

    ok_match, trailing = WakeWordListener.matches_wake_phrase("Hey Jarvis, open Brave.")
    assert ok_match is True
    assert trailing == "open Brave"

    ok_bare, trailing_bare = WakeWordListener.matches_wake_phrase("Jarvis")
    assert ok_bare is True
    assert trailing_bare == ""


def test_telugu_low_homophone_search_summary_and_coding_project_context(tmp_path: Path):
    sm = SettingsManager(user_config_path=tmp_path / "cfg.json")
    sm.set("app.data_dir", str(tmp_path / "data"), persist=False)
    sm.set("app.workspace_dir", str(tmp_path / "projects"), persist=False)
    assistant = JarvisAssistant(settings=sm)

    # Whisper sometimes transcribes Roman-Telugu "lo" as "low" and multi-word name before "folder create"
    parsed = parse_structured_intent("Hey Jarvis, Desktop low project X folder create cheyyi.", assistant.context)
    assert parsed.handled is True
    assert parsed.action == "create_folder"
    assert parsed.steps[0].args["location"] == "desktop"
    assert parsed.steps[0].args["name"].lower() == "project x"

    # Record an active folder and verify follow-up coding targets it cleanly
    proj_dir = tmp_path / "Project X"
    proj_dir.mkdir(parents=True, exist_ok=True)
    assistant.context.record_item("Project X", "folder", str(proj_dir), "created", location_label="Desktop")
    code_intent = parse_structured_intent("Write Python code for this project.", assistant.context)
    assert code_intent.handled is True
    assert code_intent.action == "coding_create_and_run"
    assert code_intent.steps[0].args["target_dir"] == str(proj_dir)

    # Record search content and verify "Summarize what you found." routes cleanly
    assistant.context.record_search_content("latest AI news", "1. OpenAI and Google released faster local tools.")
    sum_intent = parse_structured_intent("Summarize what you found.", assistant.context)
    assert sum_intent.handled is True
    assert sum_intent.action == "summarize_last_search"


def test_complete_hands_free_voice_lifecycle_and_barge_in_and_sleep(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("JARVIS_MUTE_CHIMES", "1")
    sm = SettingsManager(user_config_path=tmp_path / "cfg.json")
    sm.set("app.data_dir", str(tmp_path / "data"), persist=False)
    sm.set("app.workspace_dir", str(tmp_path / "projects"), persist=False)
    sm.set("voice.hands_free_enabled", True, persist=False)
    sm.set("voice.wake_word_enabled", True, persist=False)
    sm.set("voice.tts_enabled", True, persist=False)
    sm.set("voice.continuous_listening", True, persist=False)
    sm.set("voice.barge_in_sensitivity", "balanced", persist=False)

    assistant = JarvisAssistant(settings=sm)
    ctrl = VoiceController(assistant)
    states: list[VoiceState] = []
    spoken_log: list[str] = []
    recognized_log: list[str] = []

    ctrl.on_state_change = lambda st, _lbl, _act, _col: states.append(st)
    ctrl.on_recognized_text = recognized_log.append

    def _fake_speak(text: str, blocking: bool = True) -> None:
        spoken_log.append(text)
        assistant.tts.last_spoken_text = text
        assistant.tts.last_spoken_end_ts = time.monotonic()

    with patch.object(assistant.tts, "speak", side_effect=_fake_speak):
        ctrl.start(start_mic_stream=False)
        assert ctrl.state == VoiceState.SLEEPING

        # 1. Wake word detected -> enters LISTENING
        from voice.wake_word import WakeHit
        ctrl._on_wake_hit(WakeHit(wake_type="hey_jarvis", score=0.98))
        assert VoiceState.WAKE_DETECTED in states
        assert ctrl.state == VoiceState.LISTENING

        # 2. Spoken command creates folder -> responds concisely -> stays in continuous LISTENING
        proj_dir = tmp_path / "workspace_folder"
        with patch.object(
            assistant.file_manager,
            "create_folder",
            return_value={
                "ok": True,
                "name": "Project X",
                "path": str(proj_dir),
                "location_label": "Desktop",
                "message": "Created Project X",
            },
        ):
            ctrl.handle_recognized_text("Create a folder on my Desktop called Project X.", from_voice=True)

        assert "Create a folder on my Desktop called Project X." in recognized_log
        assert any("Project X" in s for s in spoken_log)
        assert ctrl.state == VoiceState.LISTENING  # Automatically listens for follow-up!

        # 3. Self-echo of JARVIS's own speech is ignored safely
        last_spoken = spoken_log[-1]
        assert ctrl.handle_recognized_text(last_spoken, from_voice=True) is False

        # 4. Barge-in during SPEAKING stops TTS and switches to INTERRUPTED -> LISTENING
        ctrl._state = VoiceState.SPEAKING
        ctrl._speaking_started_ts = time.monotonic() - 1.0
        ctrl._echo_guard_until_ts = 0.0
        assistant.tts.current_output_rms = 0.01
        loud_voice = (np.sin(np.linspace(0, 14 * np.pi, 512)) * 0.25).astype(np.float32)
        with patch.object(ctrl.speech_vad, "process_frame", return_value=(True, 0.92, 0.18)), patch.object(
            assistant.tts, "stop_speaking"
        ) as stop_mock:
            for _ in range(9):
                ctrl.process_external_frame(loud_voice)
            stop_mock.assert_called()
            assert VoiceState.INTERRUPTED in states
            assert ctrl.state == VoiceState.LISTENING

        # 5. Say "Go to sleep" -> returns cleanly to SLEEPING
        ctrl.handle_recognized_text("Go to sleep.", from_voice=True)
        assert ctrl.state == VoiceState.SLEEPING
        assert any("Going to sleep" in s for s in spoken_log)

        ctrl.stop()


def test_ui_voice_status_and_waveform_controls(tmp_path: Path):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    sm = SettingsManager(user_config_path=tmp_path / "cfg.json")
    sm.set("app.data_dir", str(tmp_path / "data"), persist=False)
    assistant = JarvisAssistant(settings=sm)
    win = MainWindow(assistant=assistant)

    win.dashboard.set_waveform_bars([0.1, 0.5, 0.9, 0.3] * 4)
    win.dashboard.set_recognized_text("Hey JARVIS, open Brave.")
    win.dashboard.set_mic_status("Mic: Active (Listening)")
    assert "Hey JARVIS, open Brave." in win.dashboard.heard_lbl.text()
    assert "Active (Listening)" in win.dashboard.mic_status_lbl.text()
    assert hasattr(win.chat_panel, "hands_free_btn")

    win.close()
    assert app is not None
