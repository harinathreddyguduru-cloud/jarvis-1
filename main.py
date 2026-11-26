"""Entry point for the JARVIS Windows desktop AI assistant."""

from __future__ import annotations

import sys

from PySide6.QtWidgets import QApplication

from core.assistant import JarvisAssistant
from core.logger import setup_logging
from ui.main_window import MainWindow


def main() -> int:
    setup_logging()
    app = QApplication(sys.argv)
    app.setApplicationName("JARVIS")
    assistant = JarvisAssistant()
    window = MainWindow(assistant=assistant)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
