"""Functional Settings, Model Manager, Voice Config, Security, and Memory UI panel."""

from __future__ import annotations

import winreg
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from ai.model_manager import RECOMMENDED_MODELS
from config.settings import PROJECT_ROOT, SettingsManager
from memory.memory_manager import MemoryManager
from voice.speech_synthesis import PERMANENT_TTS_ENGINE, PERMANENT_VOICE_ID, PERMANENT_VOICE_LABEL


class SettingsPanel(QScrollArea):
    """Comprehensive settings and local memory management panel."""

    settings_changed = Signal()
    pull_model_requested = Signal(str)
    test_voice_requested = Signal()
    retry_gpu_requested = Signal()

    def __init__(
        self,
        settings: SettingsManager,
        memory: MemoryManager,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.settings = settings
        self.memory = memory
        self.setWidgetResizable(True)

        container = QWidget()
        self.setWidget(container)
        root = QVBoxLayout(container)
        root.setSpacing(12)

        # 1. AI Model Settings
        ai_grp = QGroupBox("Local AI Models (Ollama)")
        ai_form = QFormLayout(ai_grp)
        self.main_model_cb = QComboBox()
        self.main_model_cb.setEditable(True)
        self.coding_model_cb = QComboBox()
        self.coding_model_cb.setEditable(True)
        self.fallback_model_cb = QComboBox()
        self.fallback_model_cb.setEditable(True)

        self.compute_device_cb = QComboBox()
        self.compute_device_cb.addItem("Auto (Prefer RTX GPU, CPU fallback)", "auto")
        self.compute_device_cb.addItem("GPU Preferred (with CPU fallback)", "gpu")
        self.compute_device_cb.addItem("CPU Only", "cpu")

        self.stt_device_cb = QComboBox()
        self.stt_device_cb.addItem("Auto (CUDA GPU if ready, else CPU)", "auto")
        self.stt_device_cb.addItem("CUDA GPU", "cuda")
        self.stt_device_cb.addItem("CPU Only", "cpu")

        dev_row = QHBoxLayout()
        dev_row.addWidget(self.compute_device_cb, stretch=1)
        self.retry_gpu_btn = QPushButton("Retry GPU")
        self.retry_gpu_btn.clicked.connect(self.retry_gpu_requested.emit)
        dev_row.addWidget(self.retry_gpu_btn)

        self.pull_target_cb = QComboBox()
        for rec in RECOMMENDED_MODELS:
            self.pull_target_cb.addItem(f"{rec.name} (~{rec.approx_size_gb:.2f} GB) - {rec.role}", rec.name)

        pull_row = QHBoxLayout()
        self.pull_btn = QPushButton("Download Selected Model")
        self.pull_btn.setObjectName("PrimaryBtn")
        self.pull_btn.clicked.connect(self._on_pull_clicked)
        self.refresh_models_btn = QPushButton("Refresh")
        pull_row.addWidget(self.pull_target_cb, stretch=1)
        pull_row.addWidget(self.pull_btn)
        pull_row.addWidget(self.refresh_models_btn)

        self.pull_progress = QProgressBar()
        self.pull_progress.setRange(0, 100)
        self.pull_progress.setValue(0)
        self.pull_status_lbl = QLabel("Ready.")
        self.pull_status_lbl.setObjectName("MutedLabel")

        ai_form.addRow("Main Model:", self.main_model_cb)
        ai_form.addRow("Coding Model:", self.coding_model_cb)
        ai_form.addRow("Fallback Model:", self.fallback_model_cb)
        ai_form.addRow("AI Acceleration:", dev_row)
        ai_form.addRow("STT Device:", self.stt_device_cb)
        ai_form.addRow("Install Model:", pull_row)
        ai_form.addRow("Download Status:", self.pull_progress)
        ai_form.addRow("", self.pull_status_lbl)
        root.addWidget(ai_grp)

        # 2. Voice & Language Settings
        v_grp = QGroupBox("Voice & Telugu-English Preferences")
        v_form = QFormLayout(v_grp)

        self.lang_mode_cb = QComboBox()
        self.lang_mode_cb.addItem("Telugu + English Mix (Natural AP)", "telugu_english_mix")
        self.lang_mode_cb.addItem("English (India)", "english")
        self.lang_mode_cb.addItem("Telugu", "telugu")

        self.permanent_voice_lbl = QLabel(f"{PERMANENT_VOICE_LABEL} — Permanent Single Voice")
        self.permanent_voice_lbl.setStyleSheet("color: #22D3EE; font-weight: 700;")
        self.permanent_voice_lbl.setToolTip("All English, Telugu, and mixed JARVIS speech uses this locked voice permanently.")

        self.speed_spin = QDoubleSpinBox()
        self.speed_spin.setRange(0.6, 1.8)
        self.speed_spin.setSingleStep(0.1)

        self.vol_slider = QSlider(Qt.Orientation.Horizontal)
        self.vol_slider.setRange(0, 100)

        self.ptt_chk = QCheckBox("Push-to-Talk button active (Hold button to speak)")
        self.wake_chk = QCheckBox("Enable Hands-Free Wake Word ('Hey JARVIS' / 'JARVIS')")
        self.bare_wake_chk = QCheckBox("Also wake on bare 'JARVIS' (isolated short utterance)")
        self.continuous_chk = QCheckBox("Continuous conversation follow-up listening after answers")
        self.chimes_chk = QCheckBox("Play subtle wake / sleep sound chimes")
        self.wake_word_edit = QLineEdit()

        self.followup_spin = QDoubleSpinBox()
        self.followup_spin.setRange(2.0, 20.0)
        self.followup_spin.setSingleStep(1.0)
        self.followup_spin.setSuffix(" s")

        self.silence_spin = QDoubleSpinBox()
        self.silence_spin.setRange(0.6, 3.0)
        self.silence_spin.setSingleStep(0.1)
        self.silence_spin.setSuffix(" s")

        self.barge_in_cb = QComboBox()
        self.barge_in_cb.addItem("Balanced (Recommended)", "balanced")
        self.barge_in_cb.addItem("High (Easy interrupt while JARVIS speaks)", "high")
        self.barge_in_cb.addItem("Low (Strict anti-echo protection)", "low")
        self.barge_in_cb.addItem("Off (No voice barge-in)", "off")

        test_voice_btn = QPushButton("Test JARVIS Voice (Telugu + English)")
        test_voice_btn.clicked.connect(self.test_voice_requested.emit)

        v_form.addRow("Language Style:", self.lang_mode_cb)
        v_form.addRow("JARVIS Voice:", self.permanent_voice_lbl)
        v_form.addRow("Speech Speed:", self.speed_spin)
        v_form.addRow("Volume:", self.vol_slider)
        v_form.addRow("", self.ptt_chk)
        v_form.addRow("", self.wake_chk)
        v_form.addRow("", self.bare_wake_chk)
        v_form.addRow("", self.continuous_chk)
        v_form.addRow("", self.chimes_chk)
        v_form.addRow("Wake Word:", self.wake_word_edit)
        v_form.addRow("Follow-Up Window:", self.followup_spin)
        v_form.addRow("VAD Pause Hangover:", self.silence_spin)
        v_form.addRow("Interruption Sensitivity:", self.barge_in_cb)
        v_form.addRow("", test_voice_btn)
        root.addWidget(v_grp)

        # 3. Browser, Startup & Security
        s_grp = QGroupBox("Browser, Security & Windows Startup")
        s_form = QFormLayout(s_grp)
        self.browser_cb = QComboBox()
        self.browser_cb.addItem("Brave Browser (Preferred)", "brave")
        self.browser_cb.addItem("Microsoft Edge", "edge")

        self.default_loc_cb = QComboBox()
        self.default_loc_cb.addItem("Desktop (Windows / OneDrive)", "desktop")
        self.default_loc_cb.addItem("JARVIS Workspace (projects/)", "projects")
        self.default_loc_cb.addItem("Documents", "documents")
        self.default_loc_cb.addItem("Downloads", "downloads")

        self.auto_low_chk = QCheckBox("Auto-approve LOW risk actions (search, open apps, read files)")
        self.confirm_med_chk = QCheckBox("Ask permission for MEDIUM risk actions (install deps, move files, close apps)")
        self.confirm_high_chk = QCheckBox("Always require explicit approval for HIGH risk actions (delete, overwrite, forms)")
        self.startup_chk = QCheckBox("Launch JARVIS automatically on Windows sign-in")

        s_form.addRow("Default Browser:", self.browser_cb)
        s_form.addRow("Default Creation Location:", self.default_loc_cb)
        s_form.addRow("", self.auto_low_chk)
        s_form.addRow("", self.confirm_med_chk)
        s_form.addRow("", self.confirm_high_chk)
        s_form.addRow("", self.startup_chk)
        root.addWidget(s_grp)

        save_btn = QPushButton("Save All Settings")
        save_btn.setObjectName("PrimaryBtn")
        save_btn.clicked.connect(self.save_settings)
        root.addWidget(save_btn)

        # 4. Local Memory Manager
        m_grp = QGroupBox("Local Memory Management (SQLite)")
        m_lay = QVBoxLayout(m_grp)
        search_row = QHBoxLayout()
        self.mem_search_edit = QLineEdit()
        self.mem_search_edit.setPlaceholderText("Search saved memories...")
        self.mem_search_edit.returnPressed.connect(self.refresh_memories)
        mem_search_btn = QPushButton("Search")
        mem_search_btn.clicked.connect(self.refresh_memories)
        search_row.addWidget(self.mem_search_edit, stretch=1)
        search_row.addWidget(mem_search_btn)
        m_lay.addLayout(search_row)

        self.mem_list = QListWidget()
        self.mem_list.setMinimumHeight(140)
        m_lay.addWidget(self.mem_list)

        add_mem_row = QHBoxLayout()
        self.new_mem_edit = QLineEdit()
        self.new_mem_edit.setPlaceholderText("Add a new fact or preference to remember...")
        self.new_mem_edit.returnPressed.connect(self._add_memory)
        add_mem_btn = QPushButton("Add Memory")
        add_mem_btn.clicked.connect(self._add_memory)
        del_mem_btn = QPushButton("Delete Selected")
        del_mem_btn.setObjectName("DangerBtn")
        del_mem_btn.clicked.connect(self._delete_memory)
        add_mem_row.addWidget(self.new_mem_edit, stretch=1)
        add_mem_row.addWidget(add_mem_btn)
        add_mem_row.addWidget(del_mem_btn)
        m_lay.addLayout(add_mem_row)
        root.addWidget(m_grp)
        root.addStretch(1)

        self.load_settings()
        self.refresh_memories()

    def populate_installed_models(self, installed: list[str]) -> None:
        defaults = ["qwen3:4b", "qwen2.5-coder:3b"]
        choices = list(dict.fromkeys([*installed, *defaults]))
        for cb, key in (
            (self.main_model_cb, "ai.main_model"),
            (self.coding_model_cb, "ai.coding_model"),
            (self.fallback_model_cb, "ai.fallback_model"),
        ):
            saved = str(self.settings.get(key, "") or "")
            existing_text = cb.currentText().strip()
            # Keep user's unsaved combo edit if they changed it away from saved value
            target_text = existing_text if (existing_text and existing_text != saved) else saved
            cb.clear()
            cb.addItems(choices)
            if target_text:
                cb.setCurrentText(target_text)

    def load_settings(self) -> None:
        self.main_model_cb.setCurrentText(self.settings.get("ai.main_model", "qwen3:4b"))
        self.coding_model_cb.setCurrentText(self.settings.get("ai.coding_model", "qwen2.5-coder:3b"))
        self.fallback_model_cb.setCurrentText(self.settings.get("ai.fallback_model", "qwen2.5-coder:3b"))
        self._select_data(self.compute_device_cb, self.settings.get("ai.compute_device", "auto"))
        self._select_data(self.stt_device_cb, self.settings.get("voice.stt_device", "auto"))

        self._select_data(self.lang_mode_cb, self.settings.get("voice.language_mode", "telugu_english_mix"))
        self.permanent_voice_lbl.setText(f"{PERMANENT_VOICE_LABEL} — Permanent Single Voice")
        self.speed_spin.setValue(float(self.settings.get("voice.speech_rate", 1.0)))
        self.vol_slider.setValue(int(float(self.settings.get("voice.volume", 0.9)) * 100))
        self.ptt_chk.setChecked(bool(self.settings.get("voice.push_to_talk", True)))
        self.wake_chk.setChecked(bool(self.settings.get("voice.wake_word_enabled", True)))
        self.bare_wake_chk.setChecked(bool(self.settings.get("voice.bare_wake_enabled", True)))
        self.continuous_chk.setChecked(bool(self.settings.get("voice.continuous_listening", True)))
        self.chimes_chk.setChecked(bool(self.settings.get("voice.chimes_enabled", True)))
        self.wake_word_edit.setText(str(self.settings.get("voice.wake_word", "jarvis")))
        self.followup_spin.setValue(float(self.settings.get("voice.follow_up_timeout_sec", 8.0)))
        self.silence_spin.setValue(float(self.settings.get("voice.silence_duration_sec", 1.25)))
        self._select_data(self.barge_in_cb, str(self.settings.get("voice.barge_in_sensitivity", "balanced")))

        self._select_data(self.browser_cb, self.settings.get("browser.preferred", "brave"))
        self._select_data(self.default_loc_cb, self.settings.get("app.default_creation_location", "desktop"))
        self.auto_low_chk.setChecked(bool(self.settings.get("security.auto_approve_low_risk", True)))
        self.confirm_med_chk.setChecked(bool(self.settings.get("security.confirm_medium_risk", True)))
        self.confirm_high_chk.setChecked(bool(self.settings.get("security.confirm_high_risk", True)))
        self.startup_chk.setChecked(bool(self.settings.get("app.auto_start_windows", False)))

    @staticmethod
    def _select_data(cb: QComboBox, value: str) -> None:
        idx = cb.findData(value)
        if idx >= 0:
            cb.setCurrentIndex(idx)

    def save_settings(self) -> None:
        main_m = self.main_model_cb.currentText().strip() or str(self.settings.get("ai.main_model", "qwen3:4b"))
        coding_m = self.coding_model_cb.currentText().strip() or str(self.settings.get("ai.coding_model", "qwen2.5-coder:3b"))
        fallback_m = self.fallback_model_cb.currentText().strip() or str(self.settings.get("ai.fallback_model", "qwen2.5-coder:3b"))
        self.settings.set("ai.main_model", main_m, persist=False)
        self.settings.set("ai.coding_model", coding_m, persist=False)
        self.settings.set("ai.fallback_model", fallback_m, persist=False)
        self.main_model_cb.setCurrentText(main_m)
        self.coding_model_cb.setCurrentText(coding_m)
        self.fallback_model_cb.setCurrentText(fallback_m)
        self.settings.set("ai.compute_device", self.compute_device_cb.currentData(), persist=False)
        self.settings.set("voice.stt_device", self.stt_device_cb.currentData(), persist=False)

        self.settings.set("voice.language_mode", self.lang_mode_cb.currentData(), persist=False)
        voice_section = self.settings.data.get("voice")
        if isinstance(voice_section, dict):
            for old_key in ("english_voice", "edge_english_voice", "telugu_voice", "edge_telugu_voice"):
                voice_section.pop(old_key, None)
        self.settings.set("voice.tts_engine", PERMANENT_TTS_ENGINE, persist=False)
        self.settings.set("voice.primary_voice", PERMANENT_VOICE_ID, persist=False)
        self.settings.set("voice.voice_display_name", PERMANENT_VOICE_LABEL, persist=False)
        self.settings.set("voice.speech_rate", round(self.speed_spin.value(), 2), persist=False)
        self.settings.set("voice.volume", round(self.vol_slider.value() / 100.0, 2), persist=False)
        self.settings.set("voice.push_to_talk", self.ptt_chk.isChecked(), persist=False)
        self.settings.set("voice.wake_word_enabled", self.wake_chk.isChecked(), persist=False)
        self.settings.set("voice.hands_free_enabled", self.wake_chk.isChecked(), persist=False)
        self.settings.set("voice.bare_wake_enabled", self.bare_wake_chk.isChecked(), persist=False)
        self.settings.set("voice.continuous_listening", self.continuous_chk.isChecked(), persist=False)
        self.settings.set("voice.chimes_enabled", self.chimes_chk.isChecked(), persist=False)
        self.settings.set("voice.wake_word", self.wake_word_edit.text().strip().lower() or "jarvis", persist=False)
        self.settings.set("voice.follow_up_timeout_sec", round(self.followup_spin.value(), 1), persist=False)
        self.settings.set("voice.silence_duration_sec", round(self.silence_spin.value(), 2), persist=False)
        self.settings.set("voice.barge_in_sensitivity", self.barge_in_cb.currentData(), persist=False)

        self.settings.set("browser.preferred", self.browser_cb.currentData(), persist=False)
        self.settings.set("app.default_creation_location", self.default_loc_cb.currentData(), persist=False)
        self.settings.set("security.auto_approve_low_risk", self.auto_low_chk.isChecked(), persist=False)
        self.settings.set("security.confirm_medium_risk", self.confirm_med_chk.isChecked(), persist=False)
        self.settings.set("security.confirm_high_risk", self.confirm_high_chk.isChecked(), persist=False)
        self.settings.set("app.auto_start_windows", self.startup_chk.isChecked(), persist=False)
        self.settings.save()

        startup_err = self._apply_windows_startup(self.startup_chk.isChecked())
        self.settings_changed.emit()
        if startup_err:
            QMessageBox.information(
                self,
                "JARVIS Settings",
                f"Settings saved successfully.\n\nNote: Windows startup registration could not be updated: {startup_err}",
            )
        else:
            QMessageBox.information(self, "JARVIS Settings", "Settings saved successfully.")

    @staticmethod
    def _apply_windows_startup(enable: bool) -> str:
        run_key = r"Software\Microsoft\Windows\CurrentVersion\Run"
        bat_path = (PROJECT_ROOT / "launch_jarvis.bat").resolve()
        try:
            if not enable:
                try:
                    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, run_key, 0, winreg.KEY_QUERY_VALUE) as rkey:
                        winreg.QueryValueEx(rkey, "JARVIS_Assistant")
                except FileNotFoundError:
                    return ""
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, run_key, 0, winreg.KEY_SET_VALUE) as key:
                if enable:
                    winreg.SetValueEx(key, "JARVIS_Assistant", 0, winreg.REG_SZ, f'"{bat_path}"')
                else:
                    try:
                        winreg.DeleteValue(key, "JARVIS_Assistant")
                    except FileNotFoundError:
                        pass
            return ""
        except OSError as exc:
            return str(exc)

    def _on_pull_clicked(self) -> None:
        model_name = self.pull_target_cb.currentData()
        rec = next((r for r in RECOMMENDED_MODELS if r.name == model_name), None)
        size_note = f" (~{rec.approx_size_gb:.2f} GB)" if rec else ""
        reply = QMessageBox.question(
            self,
            "Download Local AI Model",
            f"Download '{model_name}'{size_note} via local Ollama?\n\nThis is 100% free and runs offline once downloaded.",
        )
        if reply == QMessageBox.StandardButton.Yes:
            self.pull_btn.setEnabled(False)
            self.pull_model_requested.emit(model_name)

    def set_pull_progress(self, status: str, pct: float) -> None:
        self.pull_progress.setValue(max(0, min(100, int(pct))))
        self.pull_status_lbl.setText(status)
        low = status.lower()
        if pct >= 100.0 or "failed" in low or "error" in low or "cancel" in low:
            self.pull_btn.setEnabled(True)

    def refresh_memories(self) -> None:
        self.mem_list.clear()
        items = self.memory.search_memories(query=self.mem_search_edit.text(), limit=50)
        for m in items:
            it = QListWidgetItem(f"#{m.id} [{m.category}] {m.content}")
            it.setData(256, m.id)
            self.mem_list.addItem(it)

    def _add_memory(self) -> None:
        txt = self.new_mem_edit.text().strip()
        if not txt:
            return
        sensitive_ok = False
        if self.memory.looks_sensitive(txt):
            ans = QMessageBox.question(
                self,
                "Sensitive Memory Check",
                "This note looks like it may contain sensitive information. Are you sure you want to store it locally?",
            )
            if ans != QMessageBox.StandardButton.Yes:
                return
            sensitive_ok = True
        ok, _, msg = self.memory.add_memory(txt, category="user_note", sensitive_confirmed=sensitive_ok)
        if ok:
            self.new_mem_edit.clear()
            self.refresh_memories()
        else:
            QMessageBox.warning(self, "Memory", msg)

    def _delete_memory(self) -> None:
        item = self.mem_list.currentItem()
        if not item:
            return
        ans = QMessageBox.question(
            self,
            "Delete Memory",
            f"Delete selected local memory?\n\n{item.text()}",
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        mid = int(item.data(256))
        if self.memory.delete_memory(mid):
            self.refresh_memories()
