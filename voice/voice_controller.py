"""Hands-free Google Assistant / Gemini Live voice loop controller for JARVIS."""

from __future__ import annotations

import logging
import os
import re
import threading
import time
from collections import deque
from difflib import SequenceMatcher
from enum import Enum
from typing import Callable

import numpy as np

from core.assistant import STOP_RE, JarvisAssistant
from voice.chimes import play_chime
from voice.language_handler import detect_language_style
from voice.vad import UtteranceAccumulator, VoiceActivityDetector
from voice.wake_word import WakeHit, WakeWordListener

logger = logging.getLogger("jarvis.voice_loop")

SLEEP_CMD_RE = re.compile(
    r"^\s*(?:(?:hey|ok|hi|hello)\s+)?jarvis\b[,.:;\-\s]*(?:go\s+to\s+sleep|sleep(?:\s+now)?|nidra\s*po|bye|stand\s*by)\s*[!.]*\s*$"
    r"|^\s*(?:go\s+to\s+sleep|sleep(?:\s+now)?|nidra\s*po|good\s+night\s+jarvis|bye\s+jarvis)\s*[!.]*\s*$",
    re.I,
)
STOP_SPEAKING_RE = re.compile(
    r"^\s*(?:(?:hey|ok)\s+)?(?:jarvis\b[,.:;\-\s]*)?(?:stop\s+(?:speaking|talking)|be\s+quiet|quiet|silence|shut\s+up|matladaku)\s*[!.]*\s*$",
    re.I,
)
WAKE_ONLY_RE = re.compile(
    r"^\s*(?:(?:hey|ok|hi|hello)\s+)?jarvis\s*[!.]*\s*$|^\s*wake\s+up\s*[!.]*\s*$",
    re.I,
)


class VoiceState(str, Enum):
    SLEEPING = "Sleeping"
    WAKE_DETECTED = "Wake word detected"
    LISTENING = "Listening"
    PROCESSING = "Processing"
    EXECUTING = "Executing task"
    SPEAKING = "Speaking"
    INTERRUPTED = "Interrupted"
    ERROR = "Error"
    MUTED = "Muted"


STATE_COLORS: dict[VoiceState, str] = {
    VoiceState.SLEEPING: "#64748B",
    VoiceState.WAKE_DETECTED: "#10B981",
    VoiceState.LISTENING: "#34D399",
    VoiceState.PROCESSING: "#38BDF8",
    VoiceState.EXECUTING: "#22D3EE",
    VoiceState.SPEAKING: "#818CF8",
    VoiceState.INTERRUPTED: "#F59E0B",
    VoiceState.ERROR: "#F87171",
    VoiceState.MUTED: "#FBBF24",
}

STATE_DISPLAY: dict[VoiceState, str] = {
    VoiceState.SLEEPING: "Sleeping — waiting for wake word",
    VoiceState.WAKE_DETECTED: "Wake word detected",
    VoiceState.LISTENING: "Listening",
    VoiceState.PROCESSING: "Processing",
    VoiceState.EXECUTING: "Executing task",
    VoiceState.SPEAKING: "Speaking",
    VoiceState.INTERRUPTED: "Interrupted",
    VoiceState.ERROR: "Error",
    VoiceState.MUTED: "Muted",
}


class VoiceController:
    """
    Coordinates the full hands-free voice loop on a single shared microphone stream:
      Sleeping (Wake Word) -> Wake Detected -> Listening (VAD) -> Processing (STT + AI)
      -> Executing Task -> Speaking (Echo-Gated Barge-In) -> Follow-Up Listening -> Sleeping.
    """

    def __init__(self, assistant: JarvisAssistant) -> None:
        self.assistant = assistant
        self.wake_detector = WakeWordListener(
            settings=assistant.settings,
            recognizer=assistant.stt,
            on_wake=self._on_wake_hit,
        )
        self.speech_vad = VoiceActivityDetector(
            sample_rate=16000,
            energy_threshold=float(assistant.settings.get("voice.silence_threshold", 0.015)),
        )

        self._lock = threading.RLock()
        self._stop_evt = threading.Event()
        self._worker_thread: threading.Thread | None = None
        self._work_evt = threading.Event()

        self._state = VoiceState.SLEEPING
        self._hands_free_enabled = bool(
            assistant.settings.get("voice.hands_free_enabled", True)
            and assistant.settings.get("voice.wake_word_enabled", True)
        )
        self._started = False
        self._listen_mode: str = "wake"  # "wake" | "follow_up" | "manual" | "interrupted"
        self._no_speech_retries = 0
        self._accumulator: UtteranceAccumulator | None = None
        self._pending_wake_trailing_cmd: str = ""
        self._pending_audio: np.ndarray | None = None
        self._pending_texts: deque[tuple[str, bool]] = deque()
        self._pending_reply_spoken: str = ""

        # Anti-echo & barge-in tracking
        self._speaking_started_ts = 0.0
        self._echo_guard_until_ts = 0.0
        self._barge_in_streak = 0
        self._barge_in_ring: deque[np.ndarray] = deque(maxlen=16)

        # Duplicate execution prevention
        self._last_cmd_norm = ""
        self._last_cmd_ts = 0.0

        # Callbacks wired to UI / tests
        self.on_state_change: Callable[[VoiceState, str, bool, str], None] | None = None
        self.on_recognized_text: Callable[[str], None] | None = None
        self.on_user_message: Callable[[str], None] | None = None
        self.on_assistant_reply: Callable[[str, str], None] | None = None
        self.on_system_notice: Callable[[str], None] | None = None
        self.on_mic_status: Callable[[str], None] | None = None

    @property
    def state(self) -> VoiceState:
        with self._lock:
            return self._state

    @property
    def hands_free_enabled(self) -> bool:
        return self._hands_free_enabled

    def _emit_state(self, state: VoiceState, custom_label: str = "") -> None:
        with self._lock:
            self._state = state
            mic_desc = self._describe_mic_status()
        label = custom_label or (
            "Idle (Hands-Free Off)"
            if state == VoiceState.SLEEPING and not self._hands_free_enabled
            else STATE_DISPLAY.get(state, state.value)
        )
        color = STATE_COLORS.get(state, "#22D3EE")
        active = state in (
            VoiceState.WAKE_DETECTED,
            VoiceState.LISTENING,
            VoiceState.PROCESSING,
            VoiceState.EXECUTING,
            VoiceState.SPEAKING,
            VoiceState.INTERRUPTED,
        )
        if self.on_state_change:
            try:
                self.on_state_change(state, label, active, color)
            except Exception:
                pass
        if self.on_mic_status:
            try:
                self.on_mic_status(mic_desc)
            except Exception:
                pass

    def _idle_or_muted_state(self) -> None:
        if self.assistant.microphone.muted:
            self._emit_state(VoiceState.MUTED)
        else:
            self._emit_state(VoiceState.SLEEPING)

    def _describe_mic_status(self) -> str:
        mic = self.assistant.microphone
        if mic.muted:
            return "Mic: MUTED"
        if mic.device_error:
            return "Mic: Unavailable (Retrying)"
        if self._state == VoiceState.LISTENING:
            return "Mic: Active (Listening)"
        if self._state == VoiceState.SPEAKING:
            return "Mic: Guarded (Barge-In Ready)"
        if self._hands_free_enabled:
            return "Mic: Standby (Wake Word)"
        return "Mic: Ready (Manual)"

    def start(self, start_mic_stream: bool = True) -> None:
        if self._started:
            return
        self._started = True
        self._stop_evt.clear()
        self.assistant.microphone.error_callback = self._on_mic_error
        self.assistant.microphone.recovery_callback = self._on_mic_recovered
        self.assistant.microphone.subscribe_frames(self._on_audio_frame)
        if start_mic_stream:
            self.assistant.microphone.start_shared_stream()

        self._worker_thread = threading.Thread(
            target=self._worker_loop,
            daemon=True,
            name="VoiceControllerWorker",
        )
        self._worker_thread.start()

        self._idle_or_muted_state()

    def stop(self) -> None:
        self._stop_evt.set()
        self._work_evt.set()
        self.wake_detector.stop()
        self.assistant.tts.stop_speaking()
        self.assistant.microphone.error_callback = None
        self.assistant.microphone.recovery_callback = None
        self.assistant.microphone.unsubscribe_frames(self._on_audio_frame)
        self.assistant.microphone.stop_shared_stream()
        t = self._worker_thread
        if t and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=2.0)
        self._worker_thread = None
        self._started = False

    def _on_mic_error(self, msg: str) -> None:
        if self.on_system_notice:
            self.on_system_notice(f"Audio device warning: {msg}")
        self._emit_state(VoiceState.ERROR, f"Error — {msg[:48]}")

    def _on_mic_recovered(self) -> None:
        if self.on_system_notice:
            self.on_system_notice("Microphone reconnected.")
        self._idle_or_muted_state()

    def set_muted(self, muted: bool) -> None:
        self.assistant.microphone.set_muted(muted)
        self.wake_detector.paused = muted or not self._hands_free_enabled
        if muted:
            self.assistant.tts.stop_speaking()
            with self._lock:
                self._accumulator = None
                self._pending_audio = None
            self._emit_state(VoiceState.MUTED)
        else:
            self._emit_state(VoiceState.SLEEPING)

    def set_hands_free(self, enabled: bool) -> None:
        self._hands_free_enabled = enabled
        self.assistant.settings.set("voice.hands_free_enabled", enabled, persist=False)
        self.assistant.settings.set("voice.wake_word_enabled", enabled, persist=False)
        self.wake_detector.paused = not enabled or self.assistant.microphone.muted
        if not self.assistant.microphone.muted:
            self._emit_state(
                VoiceState.SLEEPING,
                STATE_DISPLAY[VoiceState.SLEEPING] if enabled else "Idle (Hands-Free Off)",
            )

    def reload_settings(self) -> None:
        self._hands_free_enabled = bool(
            self.assistant.settings.get("voice.hands_free_enabled", True)
            and self.assistant.settings.get("voice.wake_word_enabled", True)
        )
        with self._lock:
            self.speech_vad.energy_threshold = float(
                self.assistant.settings.get("voice.silence_threshold", 0.015)
            )
        self.wake_detector.paused = not self._hands_free_enabled or self.assistant.microphone.muted

    def go_to_sleep(self, speak_confirmation: bool = True, lang_style: str = "english") -> None:
        with self._lock:
            self._accumulator = None
            self._pending_audio = None
            self._listen_mode = "wake"
            self._no_speech_retries = 0
        self.wake_detector.reset_buffers()
        if speak_confirmation and self.assistant.settings.get("voice.tts_enabled", True):
            te = lang_style != "english"
            msg = (
                "Sleep mode ki veltunnanu. Avasaramaithe Hey JARVIS anandi."
                if te
                else "Going to sleep. Say Hey JARVIS when you need me."
            )
            self._speak_blocking_quiet(msg)
        if self.assistant.settings.get("voice.chimes_enabled", True):
            play_chime("sleep", volume=float(self.assistant.settings.get("voice.volume", 0.9)))
        self._idle_or_muted_state()

    def _speak_blocking_quiet(self, text: str) -> None:
        """Speak short confirmation in-line cleanly without enabling barge-in to re-loop to listening."""
        if not text.strip():
            return
        self._emit_state(VoiceState.SPEAKING)
        self._speaking_started_ts = time.monotonic()
        self.assistant.tts.speak(text, blocking=True)
        self._echo_guard_until_ts = time.monotonic() + 0.35

    def trigger_manual_listen(self) -> None:
        """Triggered by manual Listen button in UI as a backup control."""
        if self.assistant.microphone.muted:
            if self.on_system_notice:
                self.on_system_notice("Microphone is muted.")
            return
        self.assistant.tts.stop_speaking()
        self._begin_listening(mode="manual")

    def pause_for_ptt(self) -> None:
        self.wake_detector.paused = True
        self.assistant.tts.stop_speaking()
        with self._lock:
            self._accumulator = None
        self._emit_state(VoiceState.LISTENING, "Listening (Push-to-Talk)...")

    def resume_after_ptt(self, audio: np.ndarray) -> None:
        self.wake_detector.paused = not self._hands_free_enabled or self.assistant.microphone.muted
        if audio.size == 0:
            self._idle_or_muted_state()
            return
        with self._lock:
            self._pending_audio = audio
            self._listen_mode = "manual"
        self._work_evt.set()

    def submit_text_command(self, text: str, speak_reply: bool = True) -> None:
        """Process typed/quick-action command cleanly through the same assistant pipeline."""
        cleaned = text.strip()
        if not cleaned:
            return
        with self._lock:
            self._pending_texts.append((cleaned, speak_reply))
        self._work_evt.set()

    def _begin_listening(
        self,
        mode: str = "wake",
        seed_frames: list[np.ndarray] | None = None,
        already_speaking: bool = False,
    ) -> None:
        with self._lock:
            self._listen_mode = mode
            follow_sec = float(self.assistant.settings.get("voice.follow_up_timeout_sec", 8.0))
            timeout_sec = 5.5 if mode in ("wake", "manual", "interrupted") else follow_sec
            sil_sec = float(self.assistant.settings.get("voice.silence_duration_sec", 1.25))
            self.speech_vad.reset_state()
            acc = UtteranceAccumulator(
                sample_rate=16000,
                frame_samples=512,
                silence_duration_sec=sil_sec,
                no_speech_timeout_sec=timeout_sec,
                max_duration_sec=18.0,
            )
            if seed_frames:
                acc.seed_preroll(seed_frames, already_speaking=already_speaking)
            self._accumulator = acc
        self._emit_state(VoiceState.LISTENING)

    def _on_wake_hit(self, hit: WakeHit) -> None:
        if self.state != VoiceState.SLEEPING or self.assistant.microphone.muted:
            return
        logger.info("Wake hit: %s (score=%.3f inline=%r)", hit.wake_type, hit.score, hit.inline_command)
        self._no_speech_retries = 0
        self._emit_state(VoiceState.WAKE_DETECTED)
        chime_played = False
        if (
            self.assistant.settings.get("voice.chimes_enabled", True)
            and os.environ.get("QT_QPA_PLATFORM") != "offscreen"
            and os.environ.get("JARVIS_MUTE_CHIMES") != "1"
        ):
            play_chime("wake", volume=float(self.assistant.settings.get("voice.volume", 0.9)))
            chime_played = True

        if hit.inline_command and len(hit.inline_command.split()) >= 2:
            with self._lock:
                self._pending_texts.append((hit.inline_command.strip(), True))
                self._listen_mode = "wake"
            self._work_evt.set()
            return

        if chime_played:
            self._echo_guard_until_ts = time.monotonic() + 0.12
        self._begin_listening(mode="wake")

    def process_external_frame(self, frame_512: np.ndarray) -> None:
        """Public frame injection entrypoint for shared mic pump and automated tests."""
        self._on_audio_frame(frame_512)

    def _on_audio_frame(self, frame_512: np.ndarray) -> None:
        if self._stop_evt.is_set() or self.assistant.microphone.muted:
            return

        now = time.monotonic()
        if now < self._echo_guard_until_ts:
            return

        state = self.state

        # 1. Sleeping -> Wake Word Detection ONLY (CPU)
        if state == VoiceState.SLEEPING:
            if self._hands_free_enabled and not self.wake_detector.paused:
                hit = self.wake_detector.process_frame(frame_512, async_burst=True)
                if hit is not None:
                    self._on_wake_hit(hit)
            return

        # 2. Listening -> VAD Utterance Capture (CPU)
        if state == VoiceState.LISTENING:
            with self._lock:
                acc = self._accumulator
                if acc is None:
                    return
                is_sp, _, _ = self.speech_vad.process_frame(frame_512)
                done = acc.feed(frame_512, is_sp)
                if done:
                    audio = acc.audio()
                    self._accumulator = None
                    self._pending_audio = audio
            if done:
                self._work_evt.set()
            return

        # 3. Speaking -> Echo-Safe Barge-In Interruption Detection
        if state == VoiceState.SPEAKING:
            sens = str(self.assistant.settings.get("voice.barge_in_sensitivity", "balanced")).lower()
            if sens == "off":
                return
            # Allow 280ms speaker startup settlement before checking barge-in
            if now - self._speaking_started_ts < 0.28:
                return

            with self._lock:
                self._barge_in_ring.append(frame_512.copy())
                is_sp, prob, rms = self.speech_vad.process_frame(frame_512)
                noise_floor = self.speech_vad.noise_floor
            tts_rms = float(self.assistant.tts.current_output_rms)

            if sens == "high":
                min_rms, min_prob, need_frames = max(0.032, tts_rms * 1.45 + noise_floor), 0.60, 6
            elif sens == "low":
                min_rms, min_prob, need_frames = max(0.085, tts_rms * 2.8 + noise_floor), 0.78, 11
            else:  # balanced
                min_rms, min_prob, need_frames = max(0.052, tts_rms * 2.1 + noise_floor), 0.68, 8

            triggered = False
            seed: list[np.ndarray] = []
            with self._lock:
                if is_sp and prob >= min_prob and rms >= min_rms:
                    self._barge_in_streak += 1
                    if self._barge_in_streak >= need_frames:
                        self._barge_in_streak = 0
                        triggered = True
                        seed = list(self._barge_in_ring)
                        self._barge_in_ring.clear()
                else:
                    self._barge_in_streak = max(0, self._barge_in_streak - 1)

            if triggered:
                logger.info("Barge-in triggered (rms=%.3f tts_rms=%.3f prob=%.2f).", rms, tts_rms, prob)
                self.assistant.tts.stop_speaking()
                self._emit_state(VoiceState.INTERRUPTED)
                if self.on_system_notice:
                    self.on_system_notice("Interrupted speech — listening to your new command...")
                self._begin_listening(mode="interrupted", seed_frames=seed, already_speaking=True)
            return

        # 4. Executing / Processing -> Lightweight ONNX Wake-Word Interrupt (so "Hey JARVIS" mid-task cancels fast)
        if state in (VoiceState.EXECUTING, VoiceState.PROCESSING) and self._hands_free_enabled:
            oww = getattr(self.wake_detector, "oww", None)
            if oww is not None and getattr(oww, "available", False):
                score = oww.feed_audio(frame_512)
                thresh = float(self.assistant.settings.get("voice.wake_word_threshold", 0.48))
                if score >= max(0.55, thresh):
                    logger.info("Voice wake interrupt triggered during %s (score=%.3f).", state.value, score)
                    oww.reset()
                    self.assistant.task_manager.cancel_active_task()
                    self.assistant.tts.stop_speaking()
                    self._emit_state(VoiceState.INTERRUPTED)
                    if self.on_system_notice:
                        self.on_system_notice("Interrupted active task by voice — listening...")
                    self._begin_listening(mode="interrupted")

    def _looks_like_self_echo(self, transcript: str) -> bool:
        spoken = (self.assistant.tts.last_spoken_text or "").strip().lower()
        t = transcript.strip().lower()
        if not spoken or not t:
            return False
        if time.monotonic() - self.assistant.tts.last_spoken_end_ts > 2.5 and not self.assistant.tts.is_speaking:
            return False
        if len(t) >= 8 and (t in spoken or SequenceMatcher(None, t, spoken).ratio() >= 0.72):
            return True
        return False

    def _is_duplicate_command(self, text: str) -> bool:
        norm = re.sub(r"[^a-z0-9\u0c00-\u0c7f]+", " ", text.lower()).strip()
        if not norm:
            return True
        now = time.monotonic()
        with self._lock:
            if norm == self._last_cmd_norm and (now - self._last_cmd_ts) < 2.2:
                return True
            self._last_cmd_norm = norm
            self._last_cmd_ts = now
        return False

    def handle_recognized_text(self, raw_text: str, from_voice: bool = True, speak_reply: bool = True) -> bool:
        """Process transcribed or typed command cleanly through intent, execution, and continuous speech."""
        text = raw_text.strip()
        if not text:
            return False
        with self._lock:
            self._accumulator = None

        if from_voice and self._looks_like_self_echo(text):
            logger.info("Ignored self-echo transcript: %r", text)
            if self._hands_free_enabled and self._listen_mode == "follow_up" and not self.assistant.microphone.muted:
                self._begin_listening(mode="follow_up")
            else:
                self._idle_or_muted_state()
            return False

        # Emit user-visible recognized transcript
        if from_voice and self.on_recognized_text:
            self.on_recognized_text(text)

        # Strip wake prefix if the user included it ("Hey JARVIS, open Brave")
        _, stripped = WakeWordListener.matches_wake_phrase(
            text, str(self.assistant.settings.get("voice.wake_word", "jarvis"))
        )
        effective = stripped if stripped else text

        if from_voice and WAKE_ONLY_RE.match(text):
            lang_style = detect_language_style(text)
            ack = "Cheppandi, vintunnanu." if lang_style != "english" else "Yes, I'm listening."
            self._speak_and_continue(ack, from_voice=True)
            return True

        if STOP_SPEAKING_RE.match(effective):
            self.assistant.tts.stop_speaking()
            if self.on_system_notice:
                self.on_system_notice("Speech stopped.")
            if from_voice and self._hands_free_enabled and not self.assistant.microphone.muted:
                self._begin_listening(mode="follow_up")
            else:
                self._idle_or_muted_state()
            return True

        if SLEEP_CMD_RE.match(text) or SLEEP_CMD_RE.match(effective):
            if self.on_user_message:
                self.on_user_message(text)
            lang_style = detect_language_style(text)
            self.go_to_sleep(speak_confirmation=True, lang_style=lang_style)
            return True

        if self._is_duplicate_command(effective):
            logger.debug("Suppressed rapid duplicate command: %r", effective)
            return False

        if self.on_user_message:
            self.on_user_message(effective)

        self._emit_state(VoiceState.EXECUTING)
        try:
            task = self.assistant.handle_user_message(
                effective,
                status_cb=lambda s: (
                    None
                    if self._stop_evt.is_set()
                    or self.state in (VoiceState.INTERRUPTED, VoiceState.LISTENING, VoiceState.MUTED)
                    else self._emit_state(VoiceState.EXECUTING, f"Executing task — {s[:36]}")
                ),
            )
            display_reply = task.final_response
            spoken_reply = task.spoken_response or task.final_response
        except Exception as exc:
            logger.exception("Voice command execution error")
            if self._stop_evt.is_set() or self.state in (VoiceState.INTERRUPTED, VoiceState.LISTENING, VoiceState.MUTED):
                return False
            self._emit_state(VoiceState.ERROR, f"Error — {str(exc)[:40]}")
            if self.on_system_notice:
                self.on_system_notice(f"Task error: {exc}")
            if self.assistant.settings.get("voice.chimes_enabled", True):
                play_chime("error", volume=float(self.assistant.settings.get("voice.volume", 0.9)))
            time.sleep(0.5)
            if from_voice and self._hands_free_enabled and not self.assistant.microphone.muted:
                self._begin_listening(mode="follow_up")
            else:
                self._idle_or_muted_state()
            return False

        if self._stop_evt.is_set() or self.state in (VoiceState.INTERRUPTED, VoiceState.LISTENING):
            return False

        if self.on_assistant_reply:
            self.on_assistant_reply(display_reply, spoken_reply)

        if STOP_RE.match(effective) and not from_voice:
            self._idle_or_muted_state()
            return True

        if not speak_reply:
            self._idle_or_muted_state()
            return True

        self._speak_and_continue(spoken_reply, from_voice=from_voice)
        return True

    def _speak_and_continue(self, spoken_reply: str, from_voice: bool) -> None:
        if spoken_reply and self.assistant.settings.get("voice.tts_enabled", True) and not self._stop_evt.is_set():
            with self._lock:
                self._accumulator = None
                self._barge_in_streak = 0
                self._barge_in_ring.clear()
                self._speaking_started_ts = time.monotonic()
            self._emit_state(VoiceState.SPEAKING)
            self.assistant.tts.speak(spoken_reply, blocking=True)

            # If barge-in interrupted TTS and switched directly to LISTENING, don't set echo guard or overwrite state!
            with self._lock:
                if (
                    self._accumulator is not None
                    or self._state in (VoiceState.INTERRUPTED, VoiceState.LISTENING, VoiceState.MUTED)
                    or self._stop_evt.is_set()
                ):
                    return
            self._echo_guard_until_ts = time.monotonic() + 0.35

        continuous = bool(self.assistant.settings.get("voice.continuous_listening", True))
        if from_voice and self._hands_free_enabled and continuous and not self.assistant.microphone.muted:
            self._begin_listening(mode="follow_up")
        else:
            self._idle_or_muted_state()

    def _worker_loop(self) -> None:
        while not self._stop_evt.is_set():
            self._work_evt.wait(timeout=0.3)
            self._work_evt.clear()
            if self._stop_evt.is_set():
                break

            while not self._stop_evt.is_set():
                with self._lock:
                    text_item = self._pending_texts.popleft() if self._pending_texts else None
                    audio = None if text_item is not None else self._pending_audio
                    if text_item is None:
                        self._pending_audio = None
                    mode = self._listen_mode

                if text_item is not None:
                    text, speak_reply = text_item
                    self.handle_recognized_text(
                        text,
                        from_voice=(mode == "wake"),
                        speak_reply=speak_reply,
                    )
                    continue

                if audio is None:
                    break

                # Silent / no-speech handling
                if audio.size == 0:
                    if mode in ("wake", "manual") and self._no_speech_retries == 0:
                        self._no_speech_retries += 1
                        msg = "I didn't hear you. Try again."
                        if self.on_system_notice:
                            self.on_system_notice(msg)
                        self._speak_blocking_quiet(msg)
                        if not self.assistant.microphone.muted and not self._stop_evt.is_set():
                            self._begin_listening(mode="follow_up")
                    else:
                        self._idle_or_muted_state()
                    continue

                # Transcribe captured speech with Whisper (RTX 3050 CUDA / auto CPU fallback)
                self._emit_state(VoiceState.PROCESSING)
                res = self.assistant.stt.transcribe(audio, sample_rate=16000)
                if self._stop_evt.is_set() or self.state in (VoiceState.INTERRUPTED, VoiceState.LISTENING, VoiceState.MUTED):
                    continue
                if not res.ok or not res.text.strip():
                    if mode in ("wake", "manual") and self._no_speech_retries == 0:
                        self._no_speech_retries += 1
                        msg = "I didn't hear you. Try again."
                        if self.on_system_notice:
                            self.on_system_notice(msg)
                        self._speak_blocking_quiet(msg)
                        if not self.assistant.microphone.muted and not self._stop_evt.is_set():
                            self._begin_listening(mode="follow_up")
                    else:
                        if res.error and "too short" not in res.error.lower() and "silent" not in res.error.lower():
                            self._emit_state(VoiceState.ERROR, f"Error — {res.error[:40]}")
                            if self.on_system_notice:
                                self.on_system_notice(f"Voice recognition: {res.error}")
                            time.sleep(0.4)
                        self._idle_or_muted_state()
                    continue

                self._no_speech_retries = 0
                self.handle_recognized_text(res.text.strip(), from_voice=True)
