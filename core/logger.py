"""Centralized structured logging and action audit trail for JARVIS."""

from __future__ import annotations

import json
import logging
import sys
import threading
from datetime import datetime
from logging.handlers import RotatingFileHandler
from typing import Any

from config.settings import PROJECT_ROOT

LOGS_DIR = PROJECT_ROOT / "logs"
LOGS_DIR.mkdir(parents=True, exist_ok=True)

_INITIALIZED = False
_ACTION_LOG_LOCK = threading.Lock()


def setup_logging(level: int = logging.INFO) -> logging.Logger:
    """Configure root JARVIS logger with rotating file + console handlers."""
    global _INITIALIZED
    logger = logging.getLogger("jarvis")
    if _INITIALIZED:
        return logger

    logger.setLevel(level)
    fmt = logging.Formatter(
        "%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    file_handler = RotatingFileHandler(
        LOGS_DIR / "jarvis.log",
        maxBytes=5 * 1024 * 1024,
        backupCount=3,
        encoding="utf-8",
    )
    file_handler.setFormatter(fmt)
    file_handler.setLevel(level)

    logger.addHandler(file_handler)
    if sys.stderr is not None:
        console_handler = logging.StreamHandler(sys.stderr)
        console_handler.setFormatter(fmt)
        console_handler.setLevel(level)
        logger.addHandler(console_handler)
    _INITIALIZED = True
    return logger


def log_action(
    action: str,
    status: str,
    details: dict[str, Any] | None = None,
    risk_level: str = "LOW",
) -> None:
    """Append a structured JSON-line entry to logs/actions.jsonl."""
    entry = {
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "action": action,
        "status": status,
        "risk_level": risk_level,
        "details": details or {},
    }
    action_log = LOGS_DIR / "actions.jsonl"
    with _ACTION_LOG_LOCK:
        LOGS_DIR.mkdir(parents=True, exist_ok=True)
        with action_log.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
