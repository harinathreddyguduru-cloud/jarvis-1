"""Task execution tracker, live pipeline statuses, execution history, and Reminders panel."""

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

from core.task_manager import JarvisTask, StepStatus, TaskStatus

STATUS_BADGE_STYLES: dict[str, str] = {
    TaskStatus.UNDERSTANDING.value: "color: #38BDF8; font-weight: 700;",
    TaskStatus.INSPECTING.value: "color: #38BDF8; font-weight: 700;",
    TaskStatus.PLANNING.value: "color: #A78BFA; font-weight: 700;",
    TaskStatus.READY.value: "color: #22D3EE; font-weight: 700;",
    TaskStatus.RUNNING.value: "color: #22D3EE; font-weight: 700;",
    TaskStatus.EXECUTING.value: "color: #22D3EE; font-weight: 700;",
    TaskStatus.WAITING_AUTHORIZATION.value: "color: #FBBF24; font-weight: 700;",
    TaskStatus.WAITING_CONFIRMATION.value: "color: #FBBF24; font-weight: 700;",
    TaskStatus.WAITING_INPUT.value: "color: #FBBF24; font-weight: 700;",
    TaskStatus.VERIFYING.value: "color: #34D399; font-weight: 700;",
    TaskStatus.RECOVERING.value: "color: #F59E0B; font-weight: 700;",
    TaskStatus.COMPLETED.value: "color: #34D399; font-weight: 700;",
    TaskStatus.FAILED.value: "color: #F87171; font-weight: 700;",
    TaskStatus.CANCELLED.value: "color: #94A3B8; font-weight: 700;",
}


class TaskPanel(QFrame):
    """Displays live autonomous execution state, verification, authorization, history, STOP button, and reminders."""

    stop_task_clicked = Signal()
    add_reminder_requested = Signal(str, str)
    complete_reminder_requested = Signal(int)
    delete_reminder_requested = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Card")
        self._history_ids: set[str] = set()
        self._history_items: dict[str, QListWidgetItem] = {}
        layout = QVBoxLayout(self)
        layout.setSpacing(8)

        # Active Task section
        t_grp = QGroupBox("Autonomous Task Execution")
        t_lay = QVBoxLayout(t_grp)
        t_lay.setSpacing(5)

        top_row = QHBoxLayout()
        self.status_lbl = QLabel("Status: Ready")
        self.status_lbl.setObjectName("BadgeCyan")
        self.stop_btn = QPushButton("STOP TASK")
        self.stop_btn.setObjectName("DangerBtn")
        self.stop_btn.clicked.connect(self.stop_task_clicked.emit)
        top_row.addWidget(self.status_lbl, stretch=1)
        top_row.addWidget(self.stop_btn)
        t_lay.addLayout(top_row)

        self.request_lbl = QLabel("Goal: No active task.")
        self.request_lbl.setWordWrap(True)
        self.task_id_lbl = QLabel("Task ID: -- | Mode: Ready")
        self.task_id_lbl.setObjectName("MutedLabel")
        self.session_lbl = QLabel("Session: Idle")
        self.session_lbl.setStyleSheet("color: #38BDF8; font-size: 8.5pt; font-weight: 600;")
        self.step_lbl = QLabel("Step: --")
        self.step_lbl.setWordWrap(True)
        self.action_lbl = QLabel("Action: --")
        self.action_lbl.setWordWrap(True)
        self.action_lbl.setObjectName("MutedLabel")
        self.plan_lbl = QLabel("Upcoming Plan: --")
        self.plan_lbl.setWordWrap(True)
        self.plan_lbl.setObjectName("MutedLabel")
        self.tool_lbl = QLabel("Tool: -- | Auth: Auto")
        self.tool_lbl.setObjectName("MutedLabel")
        self.verify_lbl = QLabel("Verification: --")
        self.verify_lbl.setWordWrap(True)
        self.verify_lbl.setObjectName("MutedLabel")
        self.error_lbl = QLabel("")
        self.error_lbl.setWordWrap(True)
        self.error_lbl.setStyleSheet("color: #F87171; font-size: 8.5pt;")
        self.error_lbl.hide()
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.steps_list = QListWidget()
        self.steps_list.setMinimumHeight(130)

        t_lay.addWidget(self.request_lbl)
        t_lay.addWidget(self.task_id_lbl)
        t_lay.addWidget(self.session_lbl)
        t_lay.addWidget(self.step_lbl)
        t_lay.addWidget(self.action_lbl)
        t_lay.addWidget(self.plan_lbl)
        t_lay.addWidget(self.tool_lbl)
        t_lay.addWidget(self.verify_lbl)
        t_lay.addWidget(self.error_lbl)
        t_lay.addWidget(self.progress)
        t_lay.addWidget(self.steps_list)

        hist_lbl = QLabel("Recent Execution History")
        hist_lbl.setObjectName("MutedLabel")
        self.history_list = QListWidget()
        self.history_list.setMaximumHeight(92)
        t_lay.addWidget(hist_lbl)
        t_lay.addWidget(self.history_list)
        layout.addWidget(t_grp, stretch=2)

        # Reminders section
        r_grp = QGroupBox("Reminders")
        r_lay = QVBoxLayout(r_grp)
        add_row = QHBoxLayout()
        self.rem_title = QLineEdit()
        self.rem_title.setPlaceholderText("Reminder title...")
        self.rem_title.returnPressed.connect(self._emit_add_reminder)
        self.rem_due = QLineEdit()
        self.rem_due.setPlaceholderText("e.g. '6 PM' or 'repu morning'")
        self.rem_due.returnPressed.connect(self._emit_add_reminder)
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
        style = STATUS_BADGE_STYLES.get(task.status.value, "color: #22D3EE; font-weight: 700;")
        self.status_lbl.setStyleSheet(style)
        self.request_lbl.setText(f"Goal: {task.user_request}")
        iter_txt = f" | Iter {task.iteration_count}/{task.max_iterations}" if task.iteration_count else ""
        cls_txt = f" | {task.classification}" if task.classification else ""
        self.task_id_lbl.setText(f"Task ID: {task.task_id}{cls_txt}{iter_txt}")
        app_txt = task.active_app or "Desktop"
        sess_txt = task.active_session or "Ready"
        self.session_lbl.setText(f"App: {app_txt} | Session: {sess_txt}")

        auth_txt = task.authorization_note or ("Requires Confirmation" if task.authorization_required else "Auto-Authorized")
        self.tool_lbl.setText(f"Tool: {task.current_tool or '--'} | Auth: {auth_txt}")

        cur_act = task.current_action or (task.steps[task.current_step_index].title if 0 <= task.current_step_index < len(task.steps) else task.status.value)
        self.action_lbl.setText(f"Action: {cur_act}")
        plan_txt = " -> ".join(task.upcoming_plan[:4]) if task.upcoming_plan else "--"
        self.plan_lbl.setText(f"Upcoming Plan: {plan_txt}")

        if 0 <= task.current_step_index < len(task.steps):
            cur = task.steps[task.current_step_index]
            self.step_lbl.setText(f"Step {task.current_step_index + 1}/{len(task.steps)}: {cur.title}")
            self.verify_lbl.setText(f"Verification: {cur.verification or cur.error or 'Pending...'}")
        else:
            self.step_lbl.setText(f"Step: {task.status.value}")
            ver = next((s.verification for s in reversed(task.steps) if s.verification), "")
            self.verify_lbl.setText(f"Verification: {ver or task.error or '--'}")

        last_err = task.error or (
            next((s.error for s in reversed(task.steps) if s.error), "")
            if (task.status == TaskStatus.FAILED or (task.steps and task.steps[-1].status == StepStatus.FAILED))
            else ""
        )
        if last_err:
            self.error_lbl.setText(f"Error: {last_err[:160]}")
            self.error_lbl.show()
        else:
            self.error_lbl.clear()
            self.error_lbl.hide()

        self.steps_list.clear()
        if not task.steps:
            self.progress.setValue(100 if task.status == TaskStatus.COMPLETED else 0)
        else:
            done_count = sum(1 for s in task.steps if s.status in (StepStatus.DONE, StepStatus.FAILED, StepStatus.SKIPPED))
            self.progress.setValue(int((done_count / len(task.steps)) * 100))

            icons = {
                StepStatus.PENDING: "[ ]",
                StepStatus.RUNNING: "[>]",
                StepStatus.RECOVERING: "[REC]",
                StepStatus.DONE: "[OK]",
                StepStatus.FAILED: "[ERR]",
                StepStatus.SKIPPED: "[SKIP]",
            }
            for step in task.steps:
                icon = icons.get(step.status, "[ ]")
                rec = f" [{step.recovery_note}]" if step.recovery_note else ""
                ver = f" — {step.verification}" if step.verification else ""
                self.steps_list.addItem(f"{icon} {step.index + 1}. {step.title} ({step.tool}){rec}{ver}")

        if task.status in (TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED):
            tag = "[OK]" if task.status == TaskStatus.COMPLETED else ("[ERR]" if task.status == TaskStatus.FAILED else "[STOP]")
            req_short = task.user_request[:42] + ("..." if len(task.user_request) > 42 else "")
            line_text = f"{tag} {req_short} ({task.status.value})"
            if task.task_id in self._history_items:
                self._history_items[task.task_id].setText(line_text)
            elif task.task_id not in self._history_ids:
                self._history_ids.add(task.task_id)
                item = QListWidgetItem(line_text)
                item.setData(256, task.task_id)
                self._history_items[task.task_id] = item
                self.history_list.insertItem(0, item)
                while self.history_list.count() > 25:
                    removed = self.history_list.takeItem(self.history_list.count() - 1)
                    if removed is not None:
                        old_id = removed.data(256)
                        if old_id:
                            self._history_items.pop(str(old_id), None)

    def load_history(self, records: list[dict]) -> None:
        """Populate Recent Execution History from SQLite on startup without duplicates."""
        for r in records[:15]:
            tid = str(r.get("task_id", ""))
            if not tid or tid in self._history_ids:
                continue
            self._history_ids.add(tid)
            st = str(r.get("status", ""))
            tag = "[OK]" if st == TaskStatus.COMPLETED.value else ("[ERR]" if st == TaskStatus.FAILED.value else "[STOP]")
            req = str(r.get("user_request", ""))
            req_short = req[:42] + ("..." if len(req) > 42 else "")
            item = QListWidgetItem(f"{tag} {req_short} ({st})")
            item.setData(256, tid)
            self._history_items[tid] = item
            self.history_list.addItem(item)

    def refresh_reminders(self, reminders: list) -> None:
        self.rem_list.clear()
        for r in reminders:
            item = QListWidgetItem(f"#{r.id} | {r.due_at} | {r.title} [{r.status}]")
            item.setData(256, r.id)
            self.rem_list.addItem(item)
