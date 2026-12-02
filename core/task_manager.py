"""Structured task lifecycle and execution tracking for JARVIS."""

from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Callable


class TaskStatus(str, Enum):
    UNDERSTANDING = "Understanding request"
    INSPECTING = "Inspecting system"
    PLANNING = "Planning"
    READY = "Ready"
    RUNNING = "Running"
    EXECUTING = "Executing"
    WAITING_AUTHORIZATION = "Waiting for authorization"
    WAITING_CONFIRMATION = "Waiting for confirmation"
    WAITING_INPUT = "Waiting for user input"
    VERIFYING = "Verifying"
    RECOVERING = "Recovering"
    COMPLETED = "Completed"
    FAILED = "Failed"
    CANCELLED = "Cancelled"


class StepStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    RECOVERING = "recovering"
    DONE = "done"
    FAILED = "failed"
    SKIPPED = "skipped"


@dataclass
class TaskStep:
    index: int
    title: str
    tool: str = ""
    args: dict[str, Any] = field(default_factory=dict)
    status: StepStatus = StepStatus.PENDING
    result: str = ""
    error: str = ""
    verification: str = ""
    verification_status: str = ""
    recovery_note: str = ""


@dataclass
class JarvisTask:
    user_request: str
    task_id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    status: TaskStatus = TaskStatus.PLANNING
    steps: list[TaskStep] = field(default_factory=list)
    current_step_index: int = -1
    current_tool: str = ""
    current_action: str = ""
    active_app: str = ""
    active_session: str = ""
    upcoming_plan: list[str] = field(default_factory=list)
    iteration_count: int = 0
    max_iterations: int = 14
    classification: str = ""
    authorization_required: bool = False
    authorization_note: str = ""
    error: str = ""
    final_response: str = ""
    spoken_response: str = ""
    created_at: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))
    updated_at: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))
    cancel_event: threading.Event = field(default_factory=threading.Event, repr=False)

    def cancel(self) -> None:
        if self.status in (
            TaskStatus.UNDERSTANDING,
            TaskStatus.INSPECTING,
            TaskStatus.PLANNING,
            TaskStatus.READY,
            TaskStatus.RUNNING,
            TaskStatus.EXECUTING,
            TaskStatus.VERIFYING,
            TaskStatus.RECOVERING,
            TaskStatus.WAITING_AUTHORIZATION,
            TaskStatus.WAITING_CONFIRMATION,
            TaskStatus.WAITING_INPUT,
        ):
            self.cancel_event.set()
            self.status = TaskStatus.CANCELLED
            self.updated_at = datetime.now().isoformat(timespec="seconds")

    @property
    def is_cancelled(self) -> bool:
        return self.cancel_event.is_set()

    def touch(self) -> None:
        self.updated_at = datetime.now().isoformat(timespec="seconds")


TaskListener = Callable[[JarvisTask], None]


class TaskManager:
    """Tracks active and historical JARVIS tasks with safe cancellation."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._tasks: dict[str, JarvisTask] = {}
        self._active_task_id: str | None = None
        self._listeners: list[TaskListener] = []

    def subscribe(self, listener: TaskListener) -> None:
        with self._lock:
            if listener not in self._listeners:
                self._listeners.append(listener)

    def unsubscribe(self, listener: TaskListener) -> None:
        with self._lock:
            if listener in self._listeners:
                self._listeners.remove(listener)

    def _notify(self, task: JarvisTask) -> None:
        task.touch()
        for listener in list(self._listeners):
            try:
                listener(task)
            except Exception:
                pass

    def create_task(self, user_request: str, set_active: bool = True) -> JarvisTask:
        task = JarvisTask(user_request=user_request)
        with self._lock:
            self._tasks[task.task_id] = task
            if set_active:
                self._active_task_id = task.task_id
            if len(self._tasks) > 100:
                for k in list(self._tasks.keys()):
                    if k != self._active_task_id and k != task.task_id:
                        self._tasks.pop(k, None)
                        if len(self._tasks) <= 100:
                            break
        self._notify(task)
        return task

    def get_active_task(self) -> JarvisTask | None:
        with self._lock:
            if not self._active_task_id:
                return None
            return self._tasks.get(self._active_task_id)

    def update_task(self, task: JarvisTask) -> None:
        self._notify(task)

    def cancel_active_task(self) -> JarvisTask | None:
        with self._lock:
            task = self._tasks.get(self._active_task_id) if self._active_task_id else None
        if task is not None:
            task.cancel()
            self._notify(task)
        return task

    def list_recent(self, limit: int = 20) -> list[JarvisTask]:
        with self._lock:
            return list(self._tasks.values())[-limit:]
