"""Left-side JARVIS status dashboard with core ring, telemetry, and quick actions."""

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


class DashboardPanel(QFrame):
    """Displays live JARVIS identity, AI/Voice/Hardware telemetry, and quick tools."""

    quick_command = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Card")
        self.setMinimumWidth(265)
        self.setMaximumWidth(320)

        layout = QVBoxLayout(self)
        layout.setSpacing(10)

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

        # Status Group
        status_grp = QGroupBox("Assistant Status")
        s_lay = QVBoxLayout(status_grp)
        self.ai_status_lbl = QLabel("AI: Checking...")
        self.model_lbl = QLabel("Model: --")
        self.model_lbl.setObjectName("MutedLabel")
        self.listen_lbl = QLabel("Voice: Idle")
        self.task_lbl = QLabel("Task: Ready")
        self.mic_bar = QProgressBar()
        self.mic_bar.setRange(0, 100)
        self.mic_bar.setValue(0)
        self.mic_bar.setFormat("Mic Level: %p%")
        s_lay.addWidget(self.ai_status_lbl)
        s_lay.addWidget(self.model_lbl)
        s_lay.addWidget(self.listen_lbl)
        s_lay.addWidget(self.task_lbl)
        s_lay.addWidget(self.mic_bar)
        layout.addWidget(status_grp)

        # Hardware Group
        hw_grp = QGroupBox("System Telemetry")
        h_lay = QVBoxLayout(hw_grp)
        self.cpu_lbl = QLabel("CPU: --%")
        self.ram_lbl = QLabel("RAM: -- / -- GB")
        self.gpu_lbl = QLabel("GPU: --")
        self.gpu_lbl.setWordWrap(True)
        self.disk_lbl = QLabel("Disk C: -- GB free")
        h_lay.addWidget(self.cpu_lbl)
        h_lay.addWidget(self.ram_lbl)
        h_lay.addWidget(self.gpu_lbl)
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
        self.core_ring.set_state(active, color)

    def set_task_status(self, text: str) -> None:
        self.task_lbl.setText(f"Task: {text}")

    def set_mic_level(self, level_0_to_1: float) -> None:
        self.mic_bar.setValue(max(0, min(100, int(level_0_to_1 * 100))))

    def update_telemetry(self, snap) -> None:
        self.cpu_lbl.setText(f"CPU: {snap.cpu_percent:.0f}%")
        self.ram_lbl.setText(f"RAM: {snap.ram_used_gb:.1f} / {snap.ram_total_gb:.1f} GB ({snap.ram_percent:.0f}%)")
        self.gpu_lbl.setText(
            f"GPU: {snap.gpu_name}\nVRAM: {snap.gpu_vram_used_mb}/{snap.gpu_vram_total_mb} MB ({snap.gpu_util_percent}%)"
        )
        self.disk_lbl.setText(f"Disk C: {snap.disk_free_gb:.1f} GB free")
