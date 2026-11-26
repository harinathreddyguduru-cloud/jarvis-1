"""Main JARVIS PySide6 desktop window orchestrating threads, permissions, and panels."""

from __future__ import annotations

import threading
from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QMainWindow,
    QMessageBox,
    QTabWidget,
    QWidget,
)

from core.assistant import JarvisAssistant
from core.permissions import PermissionDecision, PermissionRequest
from core.task_manager import JarvisTask
from tools.reminders import Reminder, ReminderWatcher, send_windows_notification
from tools.system_info import get_system_snapshot
from ui.chat_panel import ChatPanel
from ui.dashboard import DashboardPanel
from ui.settings_panel import SettingsPanel
from ui.styles import JARVIS_QSS
from ui.task_panel import TaskPanel
from voice.wake_word import WakeWordListener


class UiBridge(QObject):
    """Thread-safe signal bridge from background workers to Qt GUI thread."""

    task_updated = Signal(object)
    assistant_reply = Signal(str, str)
    system_notice = Signal(str)
    mic_level = Signal(float)
    listen_state = Signal(str, bool, str)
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

        # Wire permission callback safely to UI thread
        self.assistant.permissions.set_confirmation_callback(self._request_permission_from_worker)
        self.assistant.task_manager.subscribe(lambda t: self.bridge.task_updated.emit(t))
        self.assistant.microphone.level_callback = lambda lvl: self.bridge.mic_level.emit(lvl)

        # Background reminder watcher & wake-word listener
        self.reminder_watcher = ReminderWatcher(
            self.assistant.reminders,
            on_due=lambda rem: self.bridge.reminder_due.emit(rem),
            interval_sec=int(self.assistant.settings.get("reminders.check_interval_sec", 15)),
        )
        self.reminder_watcher.start()

        self.wake_listener = WakeWordListener(
            self.assistant.settings,
            self.assistant.stt,
            on_wake=self._on_wake_word_triggered,
        )
        self.wake_listener.start()

        # Telemetry refresh timer (every 3s)
        self._telemetry_timer = QTimer(self)
        self._telemetry_timer.timeout.connect(self._refresh_telemetry_async)
        self._telemetry_timer.start(3000)

        # Initial load
        self._refresh_telemetry_async()
        self._refresh_ai_and_voices_async()
        self._refresh_reminders_ui()
        self.chat_panel.append_message(
            "assistant",
            "Namaskaram! Nenu JARVIS. Local AI, voice, Brave/Edge browser automation, files, coding, mariyu reminders kosam ready ga unnanu. Cheppandi, em cheyyali?",
        )

    def _connect_signals(self) -> None:
        self.bridge.task_updated.connect(self._on_task_updated)
        self.bridge.assistant_reply.connect(self._on_assistant_reply)
        self.bridge.system_notice.connect(lambda msg: self.chat_panel.append_message("system", msg))
        self.bridge.mic_level.connect(self.dashboard.set_mic_level)
        self.bridge.listen_state.connect(self.dashboard.set_listening_status)
        self.bridge.stt_ready.connect(self._on_stt_text)
        self.bridge.ai_status_ready.connect(self._on_ai_status)
        self.bridge.voices_ready.connect(self.settings_panel.populate_windows_voices)
        self.bridge.pull_progress.connect(self.settings_panel.set_pull_progress)
        self.bridge.telemetry_ready.connect(self.dashboard.update_telemetry)
        self.bridge.reminder_due.connect(self._on_reminder_due)
        self.bridge.permission_prompt.connect(self._show_permission_dialog)

        self.chat_panel.send_message.connect(self._submit_user_command)
        self.dashboard.quick_command.connect(self._submit_user_command)
        self.chat_panel.ptt_pressed.connect(self._start_ptt)
        self.chat_panel.ptt_released.connect(self._stop_ptt)
        self.chat_panel.listen_once_clicked.connect(self._listen_single_utterance)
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
        self.settings_panel.download_piper_requested.connect(self._download_piper_async)
        self.settings_panel.test_voice_requested.connect(self._test_voice_async)
        self.settings_panel.settings_changed.connect(self._refresh_ai_and_voices_async)

    def _request_permission_from_worker(self, req: PermissionRequest) -> PermissionDecision:
        evt = threading.Event()
        holder: dict[str, PermissionDecision] = {}
        self.bridge.permission_prompt.emit(req, (evt, holder))
        evt.wait(timeout=180)
        return holder.get("decision", PermissionDecision(approved=False, reason="Confirmation timed out."))

    def _show_permission_dialog(self, req: PermissionRequest, sync_pair: tuple) -> None:
        evt, holder = sync_pair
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

    def _submit_user_command(self, text: str) -> None:
        if self._busy and text.strip().lower() not in ("stop", "jarvis stop", "cancel"):
            self.chat_panel.append_message("system", "A task is currently running. Click STOP TASK or type 'Jarvis stop' to cancel it.")
            return

        self.chat_panel.append_message("user", text)
        self._busy = True
        self.dashboard.set_listening_status("Processing...", True, "#38BDF8")

        def _worker():
            try:
                task = self.assistant.handle_user_message(
                    text, status_cb=lambda s: self.bridge.listen_state.emit(s, True, "#22D3EE")
                )
                spoken = task.spoken_response or task.final_response
                self.bridge.assistant_reply.emit(task.final_response, spoken)
            finally:
                self._busy = False
                self.bridge.listen_state.emit("Idle", False, "#22D3EE")

        threading.Thread(target=_worker, daemon=True).start()

    def _on_task_updated(self, task: JarvisTask) -> None:
        self.task_panel.update_task(task)
        self.dashboard.set_task_status(task.status.value)
        if task.status.value in ("Completed", "Failed", "Cancelled"):
            self._refresh_reminders_ui()
            self.settings_panel.refresh_memories()

    def _on_assistant_reply(self, display_reply: str, spoken_reply: str) -> None:
        if display_reply:
            self.chat_panel.append_message("assistant", display_reply)
        if spoken_reply:
            self.assistant.tts.speak(spoken_reply, blocking=False)

    def _stop_active_task(self) -> None:
        self.assistant.task_manager.cancel_active_task()
        self.assistant.tts.stop_speaking()
        self.chat_panel.append_message("system", "Stop signal sent to active task and voice output.")

    def _clear_chat(self) -> None:
        self.assistant.conversations.clear_session()
        self.chat_panel.clear_messages()

    def _toggle_mute(self, muted: bool) -> None:
        self.assistant.microphone.set_muted(muted)
        self.wake_listener.paused = muted
        self.dashboard.set_listening_status("Muted" if muted else "Idle", False, "#FBBF24" if muted else "#22D3EE")

    def _start_ptt(self) -> None:
        if self.assistant.microphone.muted:
            self.chat_panel.append_message("system", "Microphone is muted.")
            return
        self.wake_listener.paused = True
        self.assistant.tts.stop_speaking()
        if self.assistant.microphone.start_recording():
            self.dashboard.set_listening_status("Listening (PTT)...", True, "#34D399")

    def _stop_ptt(self) -> None:
        audio = self.assistant.microphone.stop_recording()
        self.wake_listener.paused = self.assistant.microphone.muted
        if audio.size == 0:
            self.dashboard.set_listening_status("Idle", False, "#22D3EE")
            return
        self.dashboard.set_listening_status("Transcribing...", True, "#38BDF8")

        def _stt_job():
            res = self.assistant.stt.transcribe(audio)
            if res.ok:
                self.bridge.stt_ready.emit(res.text)
            else:
                self.bridge.system_notice.emit(f"Voice recognition: {res.error}")
                self.bridge.listen_state.emit("Idle", False, "#22D3EE")

        threading.Thread(target=_stt_job, daemon=True).start()

    def _listen_single_utterance(self) -> None:
        if self.assistant.microphone.muted:
            self.chat_panel.append_message("system", "Microphone is muted.")
            return
        self.wake_listener.paused = True
        self.assistant.tts.stop_speaking()
        self.dashboard.set_listening_status("Listening...", True, "#34D399")

        def _job():
            try:
                audio = self.assistant.microphone.record_utterance(
                    max_seconds=10.0,
                    silence_threshold=float(self.assistant.settings.get("voice.silence_threshold", 0.015)),
                    silence_duration=float(self.assistant.settings.get("voice.silence_duration_sec", 1.2)),
                )
                if audio.size == 0:
                    self.bridge.system_notice.emit("No speech detected.")
                    return
                self.bridge.listen_state.emit("Transcribing...", True, "#38BDF8")
                res = self.assistant.stt.transcribe(audio)
                if res.ok:
                    self.bridge.stt_ready.emit(res.text)
                else:
                    self.bridge.system_notice.emit(f"Voice recognition: {res.error}")
            finally:
                self.wake_listener.paused = self.assistant.microphone.muted
                self.bridge.listen_state.emit("Idle", False, "#22D3EE")

        threading.Thread(target=_job, daemon=True).start()

    def _on_wake_word_triggered(self) -> None:
        self.bridge.system_notice.emit("Wake word detected! Listening for your command...")
        self._listen_single_utterance()

    def _on_stt_text(self, text: str) -> None:
        self._submit_user_command(text)

    def _refresh_telemetry_async(self) -> None:
        def _job():
            try:
                snap = get_system_snapshot()
                self.bridge.telemetry_ready.emit(snap)
            except Exception:
                pass

        threading.Thread(target=_job, daemon=True).start()

    def _refresh_ai_and_voices_async(self) -> None:
        def _job():
            status = self.assistant.model_manager.check_status()
            active = self.assistant.model_manager.resolve_model("main")
            self.bridge.ai_status_ready.emit(status["running"], active, status["installed_models"])
            voices = self.assistant.tts.list_windows_voices()
            self.bridge.voices_ready.emit(voices)

        threading.Thread(target=_job, daemon=True).start()

    def _on_ai_status(self, running: bool, active_model: object, installed: list) -> None:
        self.dashboard.set_ai_status(running, str(active_model) if active_model else None)
        self.settings_panel.populate_installed_models(installed)

    def _pull_model_async(self, model_name: str) -> None:
        def _job():
            try:
                self.bridge.pull_progress.emit(f"Pulling {model_name}...", 5.0)
                for evt in self.assistant.model_manager.client.pull_model(model_name):
                    total = evt.get("total", 0) or 0
                    comp = evt.get("completed", 0) or 0
                    pct = (comp / total * 100.0) if total > 0 else 0.0
                    self.bridge.pull_progress.emit(evt.get("status", "Downloading..."), pct)
                self.bridge.pull_progress.emit(f"Installed {model_name} successfully!", 100.0)
                self._refresh_ai_and_voices_async()
            except Exception as exc:
                self.bridge.pull_progress.emit(f"Pull failed: {exc}", 0.0)

        threading.Thread(target=_job, daemon=True).start()

    def _download_piper_async(self, voice_name: str) -> None:
        def _job():
            self.bridge.system_notice.emit(f"Downloading Piper Telugu voice '{voice_name}' (~60 MB)...")
            path = self.assistant.tts.ensure_piper_voice(voice_name)
            if path:
                self.bridge.system_notice.emit(f"Piper voice '{voice_name}' ready at {path}")
            else:
                self.bridge.system_notice.emit(f"Failed to download Piper voice '{voice_name}'.")

        threading.Thread(target=_job, daemon=True).start()

    def _test_voice_async(self) -> None:
        sample = "Sure, Downloads folder scan చేస్తున్నాను. Unnecessary files verify చేసి మీకు list చూపిస్తాను."
        self.chat_panel.append_message("assistant", f"[Voice Test] {sample}")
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
        self.reminder_watcher.stop()
        self.wake_listener.stop()
        self.assistant.tts.stop_speaking()
        super().closeEvent(event)
