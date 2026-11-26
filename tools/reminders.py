"""Local SQLite reminders, natural Telugu-English due-time parsing, and Windows notifications."""

from __future__ import annotations

import logging
import re
import subprocess
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Callable

from memory.database import Database

logger = logging.getLogger("jarvis.reminders")


@dataclass
class Reminder:
    id: int
    title: str
    due_at: str
    recurrence: str
    status: str
    notified: bool
    notes: str = ""


def parse_due_datetime(text: str, now: datetime | None = None) -> datetime:
    """Parse English & Telugu-English natural time expressions into a local datetime."""
    now = now or datetime.now()
    low = text.strip().lower()

    # Exact ISO format
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(low, fmt)
        except ValueError:
            pass

    # Relative "in X minutes/hours"
    m_rel = re.search(r"in\s+(\d+)\s+(minute|minutes|min|mins|hour|hours|hr|hrs)", low)
    if m_rel:
        qty = int(m_rel.group(1))
        unit = m_rel.group(2)
        if unit.startswith("min"):
            return now + timedelta(minutes=qty)
        return now + timedelta(hours=qty)

    # Day offset: today vs tomorrow / repu / ellundi
    day_offset = 0
    if any(w in low for w in ("tomorrow", "repu", "రేపు")):
        day_offset = 1
    elif any(w in low for w in ("ellundi", "day after tomorrow")):
        day_offset = 2

    target_date = (now + timedelta(days=day_offset)).date()

    # Time extraction: e.g. "6 PM", "6:30 pm", "18:00", "9 am"
    hour, minute = 9, 0
    m_time = re.search(r"(\d{1,2})(?::(\d{2}))?\s*(am|pm)?", low)
    found_explicit_time = False
    if m_time:
        h = int(m_time.group(1))
        mins = int(m_time.group(2) or 0)
        ampm = m_time.group(3)
        if ampm == "pm" and h < 12:
            h += 12
        elif ampm == "am" and h == 12:
            h = 0
        if 0 <= h <= 23 and 0 <= mins <= 59:
            hour, minute = h, mins
            found_explicit_time = True

    if not found_explicit_time:
        if any(w in low for w in ("morning", "udayam", "ఉదయం")):
            hour, minute = 9, 0
        elif any(w in low for w in ("afternoon", "madhyahnam")):
            hour, minute = 14, 0
        elif any(w in low for w in ("evening", "sayantram", "సాయంత్రం")):
            hour, minute = 18, 0
        elif any(w in low for w in ("night", "ratri", "రాత్రి")):
            hour, minute = 21, 0
        else:
            # Default: 1 hour from now
            return (now + timedelta(hours=1)).replace(second=0, microsecond=0)

    dt = datetime.combine(target_date, datetime.min.time()).replace(hour=hour, minute=minute)
    if day_offset == 0 and dt <= now:
        dt += timedelta(days=1)
    return dt


class ReminderManager:
    """Stores, verifies, updates, and checks due reminders in SQLite."""

    def __init__(self, db: Database) -> None:
        self.db = db

    def add_reminder(
        self,
        title: str,
        due_text: str,
        recurrence: str = "none",
        notes: str = "",
    ) -> tuple[bool, Reminder | None, str]:
        due_dt = parse_due_datetime(due_text)
        due_iso = due_dt.isoformat(timespec="minutes")
        now_iso = datetime.now().isoformat(timespec="seconds")
        rec = recurrence.lower() if recurrence.lower() in ("none", "daily", "weekly") else "none"

        with self.db._lock, self.db.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO reminders (title, due_at, recurrence, status, notified, notes, created_at, updated_at)
                VALUES (?, ?, ?, 'pending', 0, ?, ?, ?)
                """,
                (title.strip(), due_iso, rec, notes.strip(), now_iso, now_iso),
            )
            rid = int(cur.lastrowid)
            conn.commit()
            row = conn.execute("SELECT * FROM reminders WHERE id=?", (rid,)).fetchone()

        if not row:
            return False, None, "Failed to verify saved reminder in SQLite."

        rem = self._row_to_reminder(row)
        return True, rem, f"Reminder #{rem.id} saved & verified for {rem.due_at}: '{rem.title}'."

    def list_reminders(self, status_filter: str = "pending") -> list[Reminder]:
        with self.db._lock, self.db.connect() as conn:
            if status_filter == "all":
                rows = conn.execute("SELECT * FROM reminders ORDER BY due_at ASC").fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM reminders WHERE status=? ORDER BY due_at ASC",
                    (status_filter,),
                ).fetchall()
            return [self._row_to_reminder(r) for r in rows]

    def complete_reminder(self, reminder_id: int) -> bool:
        now_iso = datetime.now().isoformat(timespec="seconds")
        with self.db._lock, self.db.connect() as conn:
            cur = conn.execute(
                "UPDATE reminders SET status='completed', updated_at=? WHERE id=?",
                (now_iso, reminder_id),
            )
            conn.commit()
            return cur.rowcount > 0

    def delete_reminder(self, reminder_id: int) -> bool:
        with self.db._lock, self.db.connect() as conn:
            cur = conn.execute("DELETE FROM reminders WHERE id=?", (reminder_id,))
            conn.commit()
            return cur.rowcount > 0

    def pop_due_reminders(self, now: datetime | None = None) -> list[Reminder]:
        now = now or datetime.now()
        now_iso = now.isoformat(timespec="minutes")
        due: list[Reminder] = []
        with self.db._lock, self.db.connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM reminders
                WHERE status='pending' AND notified=0 AND due_at <= ?
                ORDER BY due_at ASC
                """,
                (now_iso,),
            ).fetchall()
            for r in rows:
                rem = self._row_to_reminder(r)
                due.append(rem)
                if rem.recurrence == "daily":
                    next_due = (datetime.fromisoformat(rem.due_at) + timedelta(days=1)).isoformat(timespec="minutes")
                    conn.execute("UPDATE reminders SET due_at=?, updated_at=? WHERE id=?", (next_due, now_iso, rem.id))
                elif rem.recurrence == "weekly":
                    next_due = (datetime.fromisoformat(rem.due_at) + timedelta(days=7)).isoformat(timespec="minutes")
                    conn.execute("UPDATE reminders SET due_at=?, updated_at=? WHERE id=?", (next_due, now_iso, rem.id))
                else:
                    conn.execute("UPDATE reminders SET notified=1, updated_at=? WHERE id=?", (now_iso, rem.id))
            conn.commit()
        return due

    @staticmethod
    def _row_to_reminder(r) -> Reminder:
        return Reminder(
            id=r["id"],
            title=r["title"],
            due_at=r["due_at"],
            recurrence=r["recurrence"],
            status=r["status"],
            notified=bool(r["notified"]),
            notes=r["notes"],
        )


def send_windows_notification(title: str, message: str) -> None:
    """Show a free Windows balloon/toast notification via PowerShell."""
    ps_script = (
        "Add-Type -AssemblyName System.Windows.Forms; "
        "$n = New-Object System.Windows.Forms.NotifyIcon; "
        "$n.Icon = [System.Drawing.SystemIcons]::Information; "
        "$n.Visible = $true; "
        f"$n.ShowBalloonTip(5000, '{title.replace(chr(39), '')}', '{message.replace(chr(39), '')}', [System.Windows.Forms.ToolTipIcon]::Info); "
        "Start-Sleep -Seconds 2; $n.Dispose()"
    )
    try:
        subprocess.Popen(
            ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps_script],
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except Exception as exc:
        logger.debug("Notification fallback skipped: %s", exc)


class ReminderWatcher:
    """Lightweight background timer checking due reminders."""

    def __init__(
        self,
        manager: ReminderManager,
        on_due: Callable[[Reminder], None],
        interval_sec: int = 15,
    ) -> None:
        self.manager = manager
        self.on_due = on_due
        self.interval_sec = interval_sec
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="ReminderWatcher")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.wait(self.interval_sec):
            try:
                for rem in self.manager.pop_due_reminders():
                    self.on_due(rem)
            except Exception as exc:
                logger.warning("ReminderWatcher error: %s", exc)
