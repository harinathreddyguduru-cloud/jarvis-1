"""Left-side JARVIS status dashboard with core ring, live waveform, telemetry, and quick actions."""

from __future__ import annotations

from datetime import datetime
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)


class CorePulseWidget(QWidget):
    """Lightweight arc-reactor indicator; animates only when active to save CPU."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(92, 92)
        self._angle = 0
        self._active = False
        self._state_color = QColor("#22D3EE")
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)

    def set_state(self, active: bool, color: str = "#22D3EE") -> None:
        self._active = active
        self._state_color = QColor(color)
        if active and not self._timer.isActive():
            self._timer.start(60)
        elif not active and self._timer.isActive():
            self._timer.stop()
        self.update()

    def _tick(self) -> None:
        self._angle = (self._angle + 12) % 360
        self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        cx, cy = self.width() // 2, self.height() // 2

        pen_outer = QPen(self._state_color, 3)
        painter.setPen(pen_outer)
        painter.drawArc(8, 8, self.width() - 16, self.height() - 16, self._angle * 16, 240 * 16)

        pen_inner = QPen(QColor("#0891B2"), 2)
        painter.setPen(pen_inner)
        painter.drawArc(20, 20, self.width() - 40, self.height() - 40, -self._angle * 16, 200 * 16)

        painter.setBrush(self._state_color if self._active else QColor("#164E63"))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(cx - 10, cy - 10, 20, 20)


class AudioWaveformWidget(QWidget):
    """Real-time 16-bar microphone & voice activity waveform indicator."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(38)
        self._bars: list[float] = [0.05] * 16
        self._color = QColor("#22D3EE")
        self._muted = False

    def set_bars(self, bars: list[float]) -> None:
        if self._muted and max(self._bars, default=0.0) <= 0.0:
            return
        if not bars:
            self._bars = [0.0] * 16
        else:
            padded = list(bars[:16])
            while len(padded) < 16:
                padded.append(0.0)
            # Smooth exponential decay for pleasing visual motion
            self._bars = [
                max(float(new), prev * 0.55)
                for new, prev in zip(padded, self._bars)
            ]
        self.update()

    def set_accent_color(self, color: str, muted: bool = False) -> None:
        self._color = QColor(color)
        self._muted = muted
        self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        w = self.width()
        h = self.height()

        painter.setBrush(QColor("#080D18"))
        painter.setPen(QPen(QColor("#1E293B"), 1))
        painter.drawRoundedRect(0, 0, w - 1, h - 1, 6, 6)

        n = len(self._bars)
        pad_x = 8
        usable_w = max(1, w - 2 * pad_x)
        slot_w = usable_w / max(1, n)
        bar_w = max(3, int(slot_w * 0.62))
        mid_y = h / 2.0

        bar_color = QColor("#475569") if self._muted else self._color
        painter.setBrush(bar_color)
        painter.setPen(Qt.PenStyle.NoPen)

        for i, val in enumerate(self._bars):
            amp = 0.06 if self._muted else max(0.08, min(1.0, float(val)))
            bh = max(4.0, amp * (h - 10))
            bx = int(pad_x + i * slot_w + (slot_w - bar_w) / 2)
            by = int(mid_y - bh / 2)
            painter.drawRoundedRect(bx, by, bar_w, int(bh), 2, 2)


class DashboardPanel(QFrame):
    """Displays live JARVIS identity, Voice/AI/Hardware telemetry, waveform, and quick tools."""

    quick_command = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Card")
        self.setMinimumWidth(275)
        self.setMaximumWidth(335)

        layout = QVBoxLayout(self)
        layout.setSpacing(9)

        # Header + Pulse
        top_row = QHBoxLayout()
        self.core_ring = CorePulseWidget()
        top_row.addWidget(self.core_ring)

        title_col = QVBoxLayout()
        self.title_lbl = QLabel("J.A.R.V.I.S.")
        self.title_lbl.setObjectName("TitleLabel")
        self.sub_lbl = QLabel("Local Windows AI")
        self.sub_lbl.setObjectName("MutedLabel")
        self.clock_lbl = QLabel("--:--:--")
        self.clock_lbl.setStyleSheet("font-size: 11pt; font-weight: 600; color: #94A3B8;")
        title_col.addWidget(self.title_lbl)
        title_col.addWidget(self.sub_lbl)
        title_col.addWidget(self.clock_lbl)
        top_row.addLayout(title_col)
        layout.addLayout(top_row)

        # Voice & Assistant Status Group
        status_grp = QGroupBox("Voice & Assistant Status")
        s_lay = QVBoxLayout(status_grp)
        s_lay.setSpacing(5)
        self.ai_status_lbl = QLabel("AI: Checking...")
        self.model_lbl = QLabel("Model: --")
        self.model_lbl.setObjectName("MutedLabel")
        self.ai_task_lbl = QLabel("AI Task: Idle")
        self.ai_device_lbl = QLabel("AI Device: --")
        self.ai_device_lbl.setWordWrap(True)
        self.listen_lbl = QLabel("Voice: Sleeping — waiting for wake word")
        self.listen_lbl.setWordWrap(True)
        self.listen_lbl.setStyleSheet("color: #22D3EE; font-weight: 600;")
        self.mic_status_lbl = QLabel("Mic: Standby (Wake Word)")
        self.mic_status_lbl.setObjectName("MutedLabel")
        self.heard_lbl = QLabel("Heard: --")
        self.heard_lbl.setWordWrap(True)
        self.heard_lbl.setStyleSheet("color: #CBD5E1; font-size: 8.5pt;")
        self.task_lbl = QLabel("Task: Ready")

        self.waveform = AudioWaveformWidget()
        self.mic_bar = QProgressBar()
        self.mic_bar.setRange(0, 100)
        self.mic_bar.setValue(0)
        self.mic_bar.setFixedHeight(14)
        self.mic_bar.setFormat("Mic Level: %p%")

        s_lay.addWidget(self.ai_status_lbl)
        s_lay.addWidget(self.model_lbl)
        s_lay.addWidget(self.ai_task_lbl)
        s_lay.addWidget(self.ai_device_lbl)
        s_lay.addWidget(self.listen_lbl)
        s_lay.addWidget(self.mic_status_lbl)
        s_lay.addWidget(self.heard_lbl)
        s_lay.addWidget(self.task_lbl)
        s_lay.addWidget(self.waveform)
        s_lay.addWidget(self.mic_bar)
        layout.addWidget(status_grp)

        # Hardware Group
        hw_grp = QGroupBox("System Telemetry")
        h_lay = QVBoxLayout(hw_grp)
        self.cpu_lbl = QLabel("CPU: --%")
        self.ram_lbl = QLabel("RAM: -- / -- GB")
        self.gpu_lbl = QLabel("GPU: --")
        self.gpu_lbl.setWordWrap(True)
        self.gpu_status_lbl = QLabel("GPU Status: Checking...")
        self.disk_lbl = QLabel("Disk C: -- GB free")
        h_lay.addWidget(self.cpu_lbl)
        h_lay.addWidget(self.ram_lbl)
        h_lay.addWidget(self.gpu_lbl)
        h_lay.addWidget(self.gpu_status_lbl)
        h_lay.addWidget(self.disk_lbl)
        layout.addWidget(hw_grp)

        # Quick Actions
        qa_grp = QGroupBox("Quick Actions")
        q_lay = QVBoxLayout(qa_grp)
        actions = [
            ("System Health", "Check system info"),
            ("Scan Downloads", "Downloads folder lo unnecessary files identify cheyyi"),
            ("Take Screenshot", "Take a screenshot now"),
            ("List Reminders", "What reminders do I have pending?"),
        ]
        for label, cmd in actions:
            btn = QPushButton(label)
            btn.clicked.connect(lambda _checked=False, c=cmd: self.quick_command.emit(c))
            q_lay.addWidget(btn)
        layout.addWidget(qa_grp)
        layout.addStretch(1)

        self._clock_timer = QTimer(self)
        self._clock_timer.timeout.connect(self._update_clock)
        self._clock_timer.start(1000)
        self._update_clock()

    def stop_timers(self) -> None:
        """Stop periodic UI timers cleanly on shutdown."""
        if self._clock_timer.isActive():
            self._clock_timer.stop()
        if self.core_ring._timer.isActive():
            self.core_ring._timer.stop()

    def _update_clock(self) -> None:
        self.clock_lbl.setText(datetime.now().strftime("%I:%M:%S %p  |  %d %b"))

    def set_ai_status(self, running: bool, model_name: str | None) -> None:
        if running and model_name:
            self.ai_status_lbl.setText("AI: Online (Local Ollama)")
            self.ai_status_lbl.setStyleSheet("color: #34D399; font-weight: 600;")
            self.model_lbl.setText(f"Model: {model_name}")
        elif running:
            self.ai_status_lbl.setText("AI: Ollama Running (No Model)")
            self.ai_status_lbl.setStyleSheet("color: #FBBF24; font-weight: 600;")
            self.model_lbl.setText("Model: Pull qwen3:4b in Settings")
        else:
            self.ai_status_lbl.setText("AI: Ollama Offline")
            self.ai_status_lbl.setStyleSheet("color: #F87171; font-weight: 600;")
            self.model_lbl.setText("Model: Unavailable")

    def set_listening_status(self, text: str, active: bool = False, color: str = "#22D3EE") -> None:
        self.listen_lbl.setText(f"Voice: {text}")
        self.listen_lbl.setStyleSheet(f"color: {color}; font-weight: 600;")
        self.core_ring.set_state(active, color)
        self.waveform.set_accent_color(color, muted=("Muted" in text))

    def set_mic_status(self, status_text: str) -> None:
        self.mic_status_lbl.setText(status_text)

    def set_recognized_text(self, text: str) -> None:
        short = text if len(text) <= 90 else text[:87] + "..."
        self.heard_lbl.setText(f'Heard: "{short}"' if short else "Heard: --")

    def set_waveform_bars(self, bars: list[float]) -> None:
        self.waveform.set_bars(bars)

    def set_task_status(self, text: str) -> None:
        self.task_lbl.setText(f"Task: {text}")

    def set_mic_level(self, level_0_to_1: float) -> None:
        self.mic_bar.setValue(max(0, min(100, int(level_0_to_1 * 100))))

    def update_telemetry(self, snap) -> None:
        self.cpu_lbl.setText(f"CPU: {snap.cpu_percent:.0f}%")
        self.ram_lbl.setText(f"RAM: {snap.ram_used_gb:.1f} / {snap.ram_total_gb:.1f} GB ({snap.ram_percent:.0f}%)")
        self.gpu_lbl.setText(
            f"GPU: {snap.gpu_name}\nVRAM: {snap.gpu_vram_used_mb}/{snap.gpu_vram_total_mb} MB | Util: {snap.gpu_util_percent}%"
        )
        self.ai_task_lbl.setText(f"AI Task: {snap.current_ai_task}")
        self.ai_device_lbl.setText(
            f"AI Device: {snap.active_device} (LLM: {snap.ollama_device} | STT: {snap.stt_device})"
        )
        self.gpu_status_lbl.setText(f"GPU Status: {snap.gpu_status}")
        color_map = {
            "Available": "#34D399",
            "Busy": "#22D3EE",
            "Fallback": "#FBBF24",
            "Error": "#F87171",
            "Unavailable": "#94A3B8",
            "CPU Mode": "#94A3B8",
        }
        col = color_map.get(snap.gpu_status, "#E2E8F0")
        self.gpu_status_lbl.setStyleSheet(f"color: {col}; font-weight: 600;")
        self.disk_lbl.setText(f"Disk C: {snap.disk_free_gb:.1f} GB free")
