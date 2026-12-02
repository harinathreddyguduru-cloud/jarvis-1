"""Main JARVIS PySide6 desktop window orchestrating threads, permissions, and panels."""

from __future__ import annotations

import os
import threading
from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QMainWindow,
    QMessageBox,
    QTabWidget,
    QWidget,
)

from core.assistant import STOP_RE, JarvisAssistant
from core.permissions import PermissionDecision, PermissionRequest
from core.task_manager import JarvisTask, TaskStatus
from tools.reminders import Reminder, ReminderWatcher, send_windows_notification
from tools.system_info import get_system_snapshot
from ui.chat_panel import ChatPanel
from ui.dashboard import DashboardPanel
from ui.settings_panel import SettingsPanel
from ui.styles import JARVIS_QSS
from ui.task_panel import TaskPanel
from voice.voice_controller import VoiceController, VoiceState


class UiBridge(QObject):
    """Thread-safe signal bridge from background workers to Qt GUI thread."""

    task_updated = Signal(object)
    user_message = Signal(str)
    assistant_reply = Signal(str, str)
    system_notice = Signal(str)
    mic_level = Signal(float)
    waveform_bars = Signal(list)
    listen_state = Signal(str, bool, str)
    mic_status = Signal(str)
    recognized_text = Signal(str)
    stt_ready = Signal(str)
    ai_status_ready = Signal(bool, object, list)
    voices_ready = Signal(list)
    pull_progress = Signal(str, float)
    telemetry_ready = Signal(object)
    reminder_due = Signal(object)
    permission_prompt = Signal(object, object)


class MainWindow(QMainWindow):
    """Primary futuristic desktop window for JARVIS."""

    def __init__(self, assistant: JarvisAssistant | None = None) -> None:
        super().__init__()
        self.assistant = assistant or JarvisAssistant()
        self.setWindowTitle("J.A.R.V.I.S. — Local Windows AI Assistant")
        self.resize(1280, 780)
        self.setMinimumSize(1020, 640)
        self.setStyleSheet(JARVIS_QSS)

        self.bridge = UiBridge()
        self._busy = False
        self._closing = False
        self._telemetry_inflight = threading.Lock()

        # Central layout
        central = QWidget()
        self.setCentralWidget(central)
        main_layout = QHBoxLayout(central)
        main_layout.setContentsMargins(10, 10, 10, 10)
        main_layout.setSpacing(10)

        # Left Dashboard
        self.dashboard = DashboardPanel()
        main_layout.addWidget(self.dashboard)

        # Center Tabbed Area (Chat + Settings)
        self.tabs = QTabWidget()
        self.chat_panel = ChatPanel()
        self.settings_panel = SettingsPanel(self.assistant.settings, self.assistant.memory)
        self.tabs.addTab(self.chat_panel, "Assistant")
        self.tabs.addTab(self.settings_panel, "Settings & Memory")
        main_layout.addWidget(self.tabs, stretch=2)

        # Right Task & Reminders Panel
        self.task_panel = TaskPanel()
        self.task_panel.setMinimumWidth(310)
        self.task_panel.setMaximumWidth(390)
        main_layout.addWidget(self.task_panel, stretch=1)

        # Wire signals
        self._connect_signals()

        # Wire permission & backend callbacks cleanly (stored for deterministic closeEvent cleanup)
        self._task_cb = lambda t: None if self._closing else self.bridge.task_updated.emit(t)
        self._mic_level_cb = lambda lvl: None if self._closing else self.bridge.mic_level.emit(lvl)
        self._mic_wave_cb = lambda bars: None if self._closing else self.bridge.waveform_bars.emit(bars)
        self._gpu_notice_cb = lambda msg: None if self._closing else self.bridge.system_notice.emit(msg)
        self._tts_err_cb = lambda msg: None if self._closing else self.bridge.system_notice.emit(msg)

        self.assistant.permissions.set_confirmation_callback(self._request_permission_from_worker)
        self.assistant.task_manager.subscribe(self._task_cb)
        self.assistant.microphone.level_callback = self._mic_level_cb
        self.assistant.microphone.waveform_callback = self._mic_wave_cb
        self.assistant.gpu_manager.subscribe_notices(self._gpu_notice_cb)
        self.assistant.tts.error_callback = self._tts_err_cb

        # Background reminder watcher & hands-free voice loop controller
        self.reminder_watcher = ReminderWatcher(
            self.assistant.reminders,
            on_due=lambda rem: self.bridge.reminder_due.emit(rem),
            interval_sec=int(self.assistant.settings.get("reminders.check_interval_sec", 15)),
        )
        self.reminder_watcher.start()

        self.voice_controller = VoiceController(self.assistant)
        self.voice_controller.on_state_change = lambda _st, lbl, act, col: None if self._closing else self.bridge.listen_state.emit(lbl, act, col)
        self.voice_controller.on_mic_status = lambda s: None if self._closing else self.bridge.mic_status.emit(s)
        self.voice_controller.on_recognized_text = lambda t: None if self._closing else self.bridge.recognized_text.emit(t)
        self.voice_controller.on_user_message = lambda t: None if self._closing else self.bridge.user_message.emit(t)
        self.voice_controller.on_assistant_reply = lambda d, sp: None if self._closing else self.bridge.assistant_reply.emit(d, sp)
        self.voice_controller.on_system_notice = lambda m: None if self._closing else self.bridge.system_notice.emit(m)

        # Sync toolbar toggles with persisted settings without triggering side effects
        self.chat_panel.hands_free_btn.blockSignals(True)
        self.chat_panel.hands_free_btn.setChecked(self.voice_controller.hands_free_enabled)
        self.chat_panel.hands_free_btn.setText("Hands-Free: ON" if self.voice_controller.hands_free_enabled else "Hands-Free: OFF")
        self.chat_panel.hands_free_btn.blockSignals(False)

        tts_on = bool(self.assistant.settings.get("voice.tts_enabled", True))
        self.chat_panel.tts_btn.blockSignals(True)
        self.chat_panel.tts_btn.setChecked(tts_on)
        self.chat_panel.tts_btn.setText("Voice Output: ON" if tts_on else "Voice Output: OFF")
        self.chat_panel.tts_btn.blockSignals(False)

        self.voice_controller.start(start_mic_stream=(os.environ.get("QT_QPA_PLATFORM") != "offscreen"))

        # Telemetry refresh timer (every 5s to keep CPU overhead negligible during LLM inference)
        self._telemetry_timer = QTimer(self)
        self._telemetry_timer.timeout.connect(self._refresh_telemetry_async)
        self._telemetry_timer.start(5000)

        # Initial load
        self.task_panel.load_history(self.assistant.memory.get_recent_tasks(limit=15))
        self._refresh_telemetry_async()
        self._refresh_ai_and_voices_async()
        self._refresh_reminders_ui()
        self.chat_panel.append_message(
            "assistant",
            "Namaskaram! Nenu JARVIS. Local AI, voice, Brave/Edge browser automation, files, coding, mariyu reminders kosam ready ga unnanu. Cheppandi, em cheyyali?",
        )

    def _connect_signals(self) -> None:
        self.bridge.task_updated.connect(self._on_task_updated)
        self.bridge.user_message.connect(lambda msg: self.chat_panel.append_message("user", msg))
        self.bridge.assistant_reply.connect(self._on_assistant_reply)
        self.bridge.system_notice.connect(lambda msg: self.chat_panel.append_message("system", msg))
        self.bridge.mic_level.connect(self.dashboard.set_mic_level)
        self.bridge.waveform_bars.connect(self.dashboard.set_waveform_bars)
        self.bridge.listen_state.connect(self._on_listen_state_changed)
        self.bridge.mic_status.connect(self.dashboard.set_mic_status)
        self.bridge.recognized_text.connect(self.dashboard.set_recognized_text)
        self.bridge.stt_ready.connect(self._on_stt_text)
        self.bridge.ai_status_ready.connect(self._on_ai_status)
        self.bridge.pull_progress.connect(self.settings_panel.set_pull_progress)
        self.bridge.telemetry_ready.connect(self.dashboard.update_telemetry)
        self.bridge.reminder_due.connect(self._on_reminder_due)
        self.bridge.permission_prompt.connect(self._show_permission_dialog)

        self.chat_panel.send_message.connect(self._submit_user_command)
        self.dashboard.quick_command.connect(self._submit_user_command)
        self.chat_panel.ptt_pressed.connect(self._start_ptt)
        self.chat_panel.ptt_released.connect(self._stop_ptt)
        self.chat_panel.listen_once_clicked.connect(self._listen_single_utterance)
        self.chat_panel.hands_free_toggled.connect(self._toggle_hands_free)
        self.chat_panel.mute_toggled.connect(self._toggle_mute)
        self.chat_panel.tts_toggled.connect(lambda on: self.assistant.settings.set("voice.tts_enabled", on))
        self.chat_panel.stop_speaking_clicked.connect(self.assistant.tts.stop_speaking)
        self.chat_panel.clear_clicked.connect(self._clear_chat)

        self.task_panel.stop_task_clicked.connect(self._stop_active_task)
        self.task_panel.add_reminder_requested.connect(self._add_reminder_ui)
        self.task_panel.complete_reminder_requested.connect(self._complete_reminder_ui)
        self.task_panel.delete_reminder_requested.connect(self._delete_reminder_ui)

        self.settings_panel.refresh_models_btn.clicked.connect(self._refresh_ai_and_voices_async)
        self.settings_panel.pull_model_requested.connect(self._pull_model_async)
        self.settings_panel.test_voice_requested.connect(self._test_voice_async)
        self.settings_panel.settings_changed.connect(self._on_settings_saved)
        self.settings_panel.retry_gpu_requested.connect(self._retry_gpu_async)

    def _request_permission_from_worker(self, req: PermissionRequest) -> PermissionDecision:
        if self._closing:
            return PermissionDecision(approved=False, reason="Application closing.")
        active_task = self.assistant.task_manager.get_active_task()
        if active_task is not None:
            active_task.status = TaskStatus.WAITING_AUTHORIZATION
            active_task.authorization_required = True
            active_task.authorization_note = f"Waiting for {req.risk_level.value} authorization ({req.action_name})"
            self.assistant.task_manager.update_task(active_task)
        evt = threading.Event()
        holder: dict[str, PermissionDecision] = {}
        self.bridge.permission_prompt.emit(req, (evt, holder))
        evt.wait(timeout=180)
        dec = holder.get("decision", PermissionDecision(approved=False, reason="Confirmation timed out."))
        if active_task is not None:
            active_task.authorization_note = "Authorized by user" if dec.approved else "Denied by user"
            active_task.status = TaskStatus.EXECUTING if dec.approved else TaskStatus.RECOVERING
            self.assistant.task_manager.update_task(active_task)
        return dec

    def _show_permission_dialog(self, req: PermissionRequest, sync_pair: tuple) -> None:
        evt, holder = sync_pair
        if self._closing:
            holder["decision"] = PermissionDecision(approved=False, reason="Application closing.")
            evt.set()
            return
        paths_txt = "\n".join(req.affected_paths[:8])
        if len(req.affected_paths) > 8:
            paths_txt += f"\n... and {len(req.affected_paths) - 8} more"
        body = f"Risk Level: {req.risk_level.value}\nAction: {req.action_name}\n\n{req.summary}"
        if paths_txt:
            body += f"\n\nAffected Paths:\n{paths_txt}"

        ans = QMessageBox.question(
            self,
            f"JARVIS Permission Required [{req.risk_level.value}]",
            body,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        approved = ans == QMessageBox.StandardButton.Yes
        holder["decision"] = PermissionDecision(
            approved=approved,
            reason="Approved by user." if approved else "Denied by user.",
        )
        evt.set()

    def _on_listen_state_changed(self, text: str, active: bool, color: str) -> None:
        self.dashboard.set_listening_status(text, active, color)
        self.chat_panel.set_voice_banner(f"Voice State: {text}", color)

    def _submit_user_command(self, text: str) -> None:
        if STOP_RE.match(text.strip()):
            self.assistant.task_manager.cancel_active_task()
            self.assistant.tts.stop_speaking()
            self.chat_panel.append_message("user", text)
            self.chat_panel.append_message("assistant", "Stopped safely.")
            return
        if self.voice_controller.state in (VoiceState.EXECUTING, VoiceState.PROCESSING):
            self.chat_panel.append_message("system", "A task is currently running. Click STOP TASK or type 'Jarvis stop' to cancel it.")
            return
        self.assistant.tts.stop_speaking()
        self.voice_controller.submit_text_command(text, speak_reply=True)

    def _on_task_updated(self, task: JarvisTask) -> None:
        self.task_panel.update_task(task)
        self.dashboard.set_task_status(task.status.value)
        if task.status.value in ("Completed", "Failed", "Cancelled") and task.classification != "CHAT":
            self._refresh_reminders_ui()
            self.settings_panel.refresh_memories()

    def _on_assistant_reply(self, display_reply: str, _spoken_reply: str) -> None:
        # VoiceController handles TTS playback with echo-gated barge-in monitoring.
        if display_reply:
            self.chat_panel.append_message("assistant", display_reply)

    def _stop_active_task(self) -> None:
        self.assistant.task_manager.cancel_active_task()
        self.assistant.tts.stop_speaking()
        self.chat_panel.append_message("system", "Stop signal sent to active task and voice output.")

    def _clear_chat(self) -> None:
        self.assistant.conversations.clear_session()
        self.chat_panel.clear_messages()

    def _toggle_hands_free(self, enabled: bool) -> None:
        self.voice_controller.set_hands_free(enabled)

    def _toggle_mute(self, muted: bool) -> None:
        self.voice_controller.set_muted(muted)

    def _start_ptt(self) -> None:
        if self.assistant.microphone.muted:
            self.chat_panel.append_message("system", "Microphone is muted.")
            return
        self.voice_controller.pause_for_ptt()
        self.assistant.microphone.start_recording()

    def _stop_ptt(self) -> None:
        audio = self.assistant.microphone.stop_recording()
        self.voice_controller.resume_after_ptt(audio)

    def _listen_single_utterance(self) -> None:
        self.voice_controller.trigger_manual_listen()

    def _on_stt_text(self, text: str) -> None:
        self._submit_user_command(text)

    def _refresh_telemetry_async(self) -> None:
        if self._closing or not self._telemetry_inflight.acquire(blocking=False):
            return

        def _job():
            try:
                if self._closing:
                    return
                snap = get_system_snapshot(gpu_manager=self.assistant.gpu_manager)
                if not self._closing:
                    self.bridge.telemetry_ready.emit(snap)
            except Exception:
                pass
            finally:
                self._telemetry_inflight.release()

        threading.Thread(target=_job, daemon=True, name="TelemetryRefresh").start()

    def _on_settings_saved(self) -> None:
        self.assistant.stt.reset_for_gpu_retry()
        self.voice_controller.reload_settings()
        self.chat_panel.hands_free_btn.blockSignals(True)
        self.chat_panel.hands_free_btn.setChecked(self.voice_controller.hands_free_enabled)
        self.chat_panel.hands_free_btn.setText(
            "Hands-Free: ON" if self.voice_controller.hands_free_enabled else "Hands-Free: OFF"
        )
        self.chat_panel.hands_free_btn.blockSignals(False)

        def _probe_and_refresh():
            if self._closing:
                return
            self.assistant.gpu_manager.probe_startup()
            self._refresh_telemetry_async()
            self._refresh_ai_and_voices_async()

        threading.Thread(target=_probe_and_refresh, daemon=True, name="SettingsProbe").start()

    def _retry_gpu_async(self) -> None:
        def _job():
            self.assistant.stt.reset_for_gpu_retry()
            gs = self.assistant.gpu_manager.retry_gpu()
            self.bridge.system_notice.emit(
                f"GPU check: {gs.gpu_name} | Status: {gs.status.value} | LLM: {gs.ollama_device} | STT: {gs.stt_device}"
            )
            self._refresh_telemetry_async()

        threading.Thread(target=_job, daemon=True).start()

    def _refresh_ai_and_voices_async(self) -> None:
        def _job():
            status = self.assistant.model_manager.check_status()
            active = self.assistant.model_manager.resolve_model("main")
            self.bridge.ai_status_ready.emit(status["running"], active, status["installed_models"])

        threading.Thread(target=_job, daemon=True).start()

    def _on_ai_status(self, running: bool, active_model: object, installed: list) -> None:
        self.dashboard.set_ai_status(running, str(active_model) if active_model else None)
        self.settings_panel.populate_installed_models(installed)

    def _pull_model_async(self, model_name: str) -> None:
        def _job():
            try:
                self.bridge.pull_progress.emit(f"Pulling {model_name}...", 5.0)
                for evt in self.assistant.model_manager.client.pull_model(model_name):
                    if evt.get("error"):
                        raise RuntimeError(str(evt["error"]))
                    total = evt.get("total", 0) or 0
                    comp = evt.get("completed", 0) or 0
                    pct = (comp / total * 100.0) if total > 0 else 0.0
                    self.bridge.pull_progress.emit(evt.get("status", "Downloading..."), pct)
                self.bridge.pull_progress.emit(f"Installed {model_name} successfully!", 100.0)
                self._refresh_ai_and_voices_async()
            except Exception as exc:
                self.bridge.pull_progress.emit(f"Pull failed: {exc}", 0.0)

        threading.Thread(target=_job, daemon=True, name="OllamaModelPull").start()

    def _test_voice_async(self) -> None:
        sample = "Hello! Sure, Downloads folder scan చేస్తున్నాను. Everything is verified and ready."
        self.chat_panel.append_message("assistant", f"[Voice Test - te-IN-MohanNeural] {sample}")
        self.assistant.tts.speak(sample, blocking=False)

    def _refresh_reminders_ui(self) -> None:
        items = self.assistant.reminders.list_reminders("pending")
        self.task_panel.refresh_reminders(items)

    def _add_reminder_ui(self, title: str, due_text: str) -> None:
        ok, _, msg = self.assistant.reminders.add_reminder(title, due_text)
        self.chat_panel.append_message("system", msg)
        if ok:
            self._refresh_reminders_ui()

    def _complete_reminder_ui(self, rid: int) -> None:
        if self.assistant.reminders.complete_reminder(rid):
            self._refresh_reminders_ui()

    def _delete_reminder_ui(self, rid: int) -> None:
        if self.assistant.reminders.delete_reminder(rid):
            self._refresh_reminders_ui()

    def _on_reminder_due(self, rem: Reminder) -> None:
        msg = f"Reminder Due: {rem.title} (Scheduled: {rem.due_at})"
        self.chat_panel.append_message("system", msg)
        self._refresh_reminders_ui()
        if self.assistant.settings.get("reminders.windows_toast", True):
            send_windows_notification("JARVIS Reminder", rem.title)
        if self.assistant.settings.get("reminders.voice_announcement", True):
            self.assistant.tts.speak(f"Reminder alert: {rem.title}", blocking=False)

    def closeEvent(self, event) -> None:
        self._closing = True
        if self._telemetry_timer.isActive():
            self._telemetry_timer.stop()
        self.dashboard.stop_timers()

        self.assistant.task_manager.unsubscribe(self._task_cb)
        self.assistant.gpu_manager.unsubscribe_notices(self._gpu_notice_cb)
        self.assistant.microphone.level_callback = None
        self.assistant.microphone.waveform_callback = None
        self.assistant.tts.error_callback = None
        self.voice_controller.on_state_change = None
        self.voice_controller.on_mic_status = None
        self.voice_controller.on_recognized_text = None
        self.voice_controller.on_user_message = None
        self.voice_controller.on_assistant_reply = None
        self.voice_controller.on_system_notice = None

        self.reminder_watcher.stop()
        self.voice_controller.stop()
        try:
            self.assistant.tts.stop_speaking()
        except Exception:
            pass
        try:
            self.assistant.browser.close()
        except Exception:
            pass
        super().closeEvent(event)
