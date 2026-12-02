"""Conversation & Voice Control panel for JARVIS."""

from __future__ import annotations

from datetime import datetime
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)


class ChatPanel(QFrame):
    """Interactive Telugu-English chat log and voice controls."""

    send_message = Signal(str)
    ptt_pressed = Signal()
    ptt_released = Signal()
    listen_once_clicked = Signal()
    hands_free_toggled = Signal(bool)
    mute_toggled = Signal(bool)
    tts_toggled = Signal(bool)
    stop_speaking_clicked = Signal()
    clear_clicked = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Card")
        layout = QVBoxLayout(self)
        layout.setSpacing(8)

        # Top toolbar
        bar = QHBoxLayout()
        hdr = QLabel("Conversation")
        hdr.setStyleSheet("font-size: 11pt; font-weight: 700; color: #38BDF8;")
        bar.addWidget(hdr)
        bar.addStretch(1)

        self.hands_free_btn = QPushButton("Hands-Free: ON")
        self.hands_free_btn.setCheckable(True)
        self.hands_free_btn.setChecked(True)
        self.hands_free_btn.toggled.connect(self._on_hands_free_toggled)

        self.mute_btn = QPushButton("Mic: ON")
        self.mute_btn.setCheckable(True)
        self.mute_btn.toggled.connect(self._on_mute_toggled)

        self.tts_btn = QPushButton("Voice Output: ON")
        self.tts_btn.setCheckable(True)
        self.tts_btn.setChecked(True)
        self.tts_btn.toggled.connect(self._on_tts_toggled)

        self.stop_voice_btn = QPushButton("Silence TTS")
        self.stop_voice_btn.clicked.connect(self.stop_speaking_clicked.emit)

        self.clear_btn = QPushButton("Clear")
        self.clear_btn.clicked.connect(self.clear_clicked.emit)

        bar.addWidget(self.hands_free_btn)
        bar.addWidget(self.mute_btn)
        bar.addWidget(self.tts_btn)
        bar.addWidget(self.stop_voice_btn)
        bar.addWidget(self.clear_btn)
        layout.addLayout(bar)

        # Live Voice Banner
        self.voice_banner = QLabel('Hands-Free Ready — Say "Hey JARVIS" or "JARVIS"')
        self.voice_banner.setStyleSheet(
            "background-color: #0D1829; border: 1px solid #1E293B; border-radius: 6px; "
            "padding: 5px 10px; color: #94A3B8; font-size: 9pt; font-weight: 600;"
        )
        layout.addWidget(self.voice_banner)

        # Chat history browser
        self.history_view = QTextBrowser()
        self.history_view.setOpenExternalLinks(True)
        self.history_view.document().setMaximumBlockCount(1000)
        self.history_view.setStyleSheet(
            "QTextBrowser { background-color: #080D18; border: 1px solid #1E293B; border-radius: 8px; padding: 10px; }"
        )
        layout.addWidget(self.history_view, stretch=1)

        # Input + Voice row
        input_row = QHBoxLayout()
        self.input_box = QLineEdit()
        self.input_box.setPlaceholderText(
            "Type in English, Telugu, or Roman Telugu (e.g. 'Brave lo AI news search cheyyi')..."
        )
        self.input_box.returnPressed.connect(self._submit_text)

        self.send_btn = QPushButton("Send")
        self.send_btn.setObjectName("PrimaryBtn")
        self.send_btn.clicked.connect(self._submit_text)

        self.ptt_btn = QPushButton("Hold to Talk")
        self.ptt_btn.pressed.connect(self.ptt_pressed.emit)
        self.ptt_btn.released.connect(self.ptt_released.emit)

        self.listen_btn = QPushButton("Listen")
        self.listen_btn.clicked.connect(self.listen_once_clicked.emit)

        input_row.addWidget(self.input_box, stretch=1)
        input_row.addWidget(self.send_btn)
        input_row.addWidget(self.ptt_btn)
        input_row.addWidget(self.listen_btn)
        layout.addLayout(input_row)

    def _submit_text(self) -> None:
        text = self.input_box.text().strip()
        if text:
            self.input_box.clear()
            self.send_message.emit(text)

    def _on_hands_free_toggled(self, checked: bool) -> None:
        self.hands_free_btn.setText("Hands-Free: ON" if checked else "Hands-Free: OFF")
        self.hands_free_toggled.emit(checked)

    def set_voice_banner(self, status_text: str, color: str = "#94A3B8") -> None:
        self.voice_banner.setText(status_text)
        self.voice_banner.setStyleSheet(
            f"background-color: #0D1829; border: 1px solid #1E293B; border-radius: 6px; "
            f"padding: 5px 10px; color: {color}; font-size: 9pt; font-weight: 600;"
        )

    def _on_mute_toggled(self, checked: bool) -> None:
        self.mute_btn.setText("Mic: MUTED" if checked else "Mic: ON")
        self.mute_toggled.emit(checked)

    def _on_tts_toggled(self, checked: bool) -> None:
        self.tts_btn.setText("Voice Output: ON" if checked else "Voice Output: OFF")
        self.tts_toggled.emit(checked)

    def append_message(self, role: str, text: str) -> None:
        ts = datetime.now().strftime("%I:%M %p")
        escaped = (
            text.replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace("\n", "<br>")
        )
        if role == "user":
            html = (
                f"<div style='margin: 6px 0; padding: 8px 12px; background:#152238; "
                f"border-left: 3px solid #38BDF8; border-radius: 6px;'>"
                f"<span style='color:#38BDF8; font-weight:700;'>YOU</span> "
                f"<span style='color:#64748B; font-size:8pt;'>{ts}</span><br>{escaped}</div>"
            )
        elif role == "system":
            html = (
                f"<div style='margin: 6px 0; padding: 6px 10px; background:#1E1B2E; "
                f"border-left: 3px solid #FBBF24; border-radius: 6px; color:#FDE68A;'>"
                f"<b>SYSTEM</b> <span style='color:#94A3B8; font-size:8pt;'>{ts}</span>: {escaped}</div>"
            )
        else:
            html = (
                f"<div style='margin: 6px 0; padding: 8px 12px; background:#0F1E2E; "
                f"border-left: 3px solid #22D3EE; border-radius: 6px;'>"
                f"<span style='color:#22D3EE; font-weight:700;'>JARVIS</span> "
                f"<span style='color:#64748B; font-size:8pt;'>{ts}</span><br>{escaped}</div>"
            )
        self.history_view.append(html)

    def clear_messages(self) -> None:
        self.history_view.clear()
