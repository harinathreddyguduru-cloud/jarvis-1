"""Dark cyan futuristic QSS theme for JARVIS desktop UI."""

JARVIS_QSS = """
QMainWindow, QWidget {
    background-color: #090E1A;
    color: #E2E8F0;
    font-family: "Segoe UI", "Nirmala UI", sans-serif;
    font-size: 10pt;
}

QFrame#Card, QGroupBox {
    background-color: #0F172A;
    border: 1px solid #1E293B;
    border-radius: 10px;
}

QGroupBox {
    margin-top: 12px;
    padding: 12px 10px 10px 10px;
    font-weight: 600;
    color: #38BDF8;
}

QGroupBox::title {
    subcontrol-origin: margin;
    left: 12px;
    padding: 0 6px;
}

QLabel#TitleLabel {
    font-size: 16pt;
    font-weight: 700;
    color: #22D3EE;
    letter-spacing: 2px;
}

QLabel#MutedLabel {
    color: #94A3B8;
    font-size: 9pt;
}

QLabel#BadgeCyan {
    background-color: rgba(6, 182, 212, 0.16);
    color: #22D3EE;
    border: 1px solid rgba(34, 211, 238, 0.4);
    border-radius: 6px;
    padding: 3px 8px;
    font-weight: 600;
}

QLabel#BadgeWarn {
    background-color: rgba(245, 158, 11, 0.16);
    color: #FBBF24;
    border: 1px solid rgba(251, 191, 36, 0.4);
    border-radius: 6px;
    padding: 3px 8px;
    font-weight: 600;
}

QPushButton {
    background-color: #162238;
    color: #E2E8F0;
    border: 1px solid #263B5E;
    border-radius: 7px;
    padding: 7px 14px;
    font-weight: 600;
}

QPushButton:hover {
    background-color: #1E3152;
    border-color: #22D3EE;
}

QPushButton:pressed {
    background-color: #0E7490;
}

QPushButton#PrimaryBtn {
    background-color: #0891B2;
    border: 1px solid #22D3EE;
    color: #FFFFFF;
}

QPushButton#PrimaryBtn:hover {
    background-color: #06B6D4;
}

QPushButton#DangerBtn {
    background-color: #7F1D1D;
    border: 1px solid #EF4444;
    color: #FEE2E2;
}

QPushButton#DangerBtn:hover {
    background-color: #991B1B;
}

QPushButton:checked {
    background-color: #0E7490;
    border-color: #22D3EE;
    color: #FFFFFF;
}

QLineEdit, QTextEdit, QPlainTextEdit, QComboBox, QSpinBox, QDoubleSpinBox {
    background-color: #0B1220;
    color: #F1F5F9;
    border: 1px solid #24324B;
    border-radius: 7px;
    padding: 6px 10px;
}

QLineEdit:focus, QTextEdit:focus, QComboBox:focus {
    border-color: #22D3EE;
}

QListWidget, QTableWidget {
    background-color: #0B1220;
    border: 1px solid #1E293B;
    border-radius: 8px;
    alternate-background-color: #10192D;
}

QTabWidget::pane {
    border: 1px solid #1E293B;
    border-radius: 8px;
    background-color: #0D1424;
}

QTabBar::tab {
    background-color: #0F172A;
    color: #94A3B8;
    border: 1px solid #1E293B;
    padding: 8px 16px;
    border-top-left-radius: 7px;
    border-top-right-radius: 7px;
    margin-right: 4px;
    font-weight: 600;
}

QTabBar::tab:selected {
    background-color: #162238;
    color: #22D3EE;
    border-bottom: 2px solid #22D3EE;
}

QProgressBar {
    background-color: #0B1220;
    border: 1px solid #1E293B;
    border-radius: 5px;
    text-align: center;
    height: 14px;
    color: #E2E8F0;
}

QProgressBar::chunk {
    background-color: #06B6D4;
    border-radius: 4px;
}
"""
