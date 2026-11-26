"""Task execution tracker and Reminders panel."""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from core.task_manager import JarvisTask, StepStatus


class TaskPanel(QFrame):
    """Displays live multi-step task progress, emergency STOP button, and local reminders."""

    stop_task_clicked = Signal()
    add_reminder_requested = Signal(str, str)
    complete_reminder_requested = Signal(int)
    delete_reminder_requested = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Card")
        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        # Active Task section
        t_grp = QGroupBox("Current Task Execution")
        t_lay = QVBoxLayout(t_grp)

        top_row = QHBoxLayout()
        self.status_lbl = QLabel("Status: Idle")
        self.status_lbl.setObjectName("BadgeCyan")
        self.stop_btn = QPushButton("STOP TASK")
        self.stop_btn.setObjectName("DangerBtn")
        self.stop_btn.clicked.connect(self.stop_task_clicked.emit)
        top_row.addWidget(self.status_lbl)
        top_row.addStretch(1)
        top_row.addWidget(self.stop_btn)
        t_lay.addLayout(top_row)

        self.request_lbl = QLabel("No active task.")
        self.request_lbl.setWordWrap(True)
        self.tool_lbl = QLabel("Tool: --")
        self.tool_lbl.setObjectName("MutedLabel")
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.steps_list = QListWidget()
        self.steps_list.setMinimumHeight(170)

        t_lay.addWidget(self.request_lbl)
        t_lay.addWidget(self.tool_lbl)
        t_lay.addWidget(self.progress)
        t_lay.addWidget(self.steps_list)
        layout.addWidget(t_grp)

        # Reminders section
        r_grp = QGroupBox("Reminders")
        r_lay = QVBoxLayout(r_grp)
        add_row = QHBoxLayout()
        self.rem_title = QLineEdit()
        self.rem_title.setPlaceholderText("Reminder title...")
        self.rem_due = QLineEdit()
        self.rem_due.setPlaceholderText("e.g. '6 PM' or 'repu morning'")
        add_btn = QPushButton("Add")
        add_btn.setObjectName("PrimaryBtn")
        add_btn.clicked.connect(self._emit_add_reminder)
        add_row.addWidget(self.rem_title, stretch=2)
        add_row.addWidget(self.rem_due, stretch=1)
        add_row.addWidget(add_btn)
        r_lay.addLayout(add_row)

        self.rem_list = QListWidget()
        r_lay.addWidget(self.rem_list)

        rem_btns = QHBoxLayout()
        done_btn = QPushButton("Mark Done")
        done_btn.clicked.connect(self._emit_complete_reminder)
        del_btn = QPushButton("Delete")
        del_btn.clicked.connect(self._emit_delete_reminder)
        rem_btns.addWidget(done_btn)
        rem_btns.addWidget(del_btn)
        r_lay.addLayout(rem_btns)

        layout.addWidget(r_grp, stretch=1)

    def _emit_add_reminder(self) -> None:
        title = self.rem_title.text().strip()
        due = self.rem_due.text().strip() or "in 1 hour"
        if title:
            self.rem_title.clear()
            self.rem_due.clear()
            self.add_reminder_requested.emit(title, due)

    def _selected_reminder_id(self) -> int | None:
        item = self.rem_list.currentItem()
        if not item:
            return None
        return item.data(256)

    def _emit_complete_reminder(self) -> None:
        rid = self._selected_reminder_id()
        if rid is not None:
            self.complete_reminder_requested.emit(int(rid))

    def _emit_delete_reminder(self) -> None:
        rid = self._selected_reminder_id()
        if rid is not None:
            self.delete_reminder_requested.emit(int(rid))

    def update_task(self, task: JarvisTask) -> None:
        self.status_lbl.setText(f"Status: {task.status.value}")
        self.request_lbl.setText(f"Request: {task.user_request}")
        self.tool_lbl.setText(f"Tool: {task.current_tool or '--'}")
        self.steps_list.clear()

        if not task.steps:
            self.progress.setValue(100 if task.status.value == "Completed" else 0)
            return

        done_count = sum(1 for s in task.steps if s.status in (StepStatus.DONE, StepStatus.FAILED, StepStatus.SKIPPED))
        self.progress.setValue(int((done_count / len(task.steps)) * 100))

        icons = {
            StepStatus.PENDING: "[ ]",
            StepStatus.RUNNING: "[>]",
            StepStatus.DONE: "[OK]",
            StepStatus.FAILED: "[ERR]",
            StepStatus.SKIPPED: "[SKIP]",
        }
        for step in task.steps:
            icon = icons.get(step.status, "[ ]")
            ver = f" — {step.verification}" if step.verification else ""
            self.steps_list.addItem(f"{icon} {step.index + 1}. {step.title} ({step.tool}){ver}")

    def refresh_reminders(self, reminders: list) -> None:
        self.rem_list.clear()
        for r in reminders:
            item = QListWidgetItem(f"#{r.id} | {r.due_at} | {r.title} [{r.status}]")
            item.setData(256, r.id)
            self.rem_list.addItem(item)
