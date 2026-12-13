"""Scheduler & Resource Manager.

Chooses which ready tasks may run now, respecting dependencies, priority,
retry backoff and the per-workflow concurrency limit (back-pressure).
"""

from __future__ import annotations

from datetime import datetime, timezone

from .models import PRIORITY_ORDER, Task, TaskStatus


def _now() -> datetime:
    return datetime.now(timezone.utc)


class Scheduler:
    def __init__(self, max_parallel: int = 4) -> None:
        self.max_parallel = max_parallel

    def dependencies_satisfied(self, task: Task, tasks: dict[str, Task]) -> bool:
        for dep_id in task.depends_on:
            dep = tasks.get(dep_id)
            if dep is None or dep.status is not TaskStatus.SUCCEEDED:
                return False
        return True

    def runnable(self, tasks: list[Task]) -> list[Task]:
        """Tasks whose dependencies are met and whose backoff has elapsed."""
        by_id = {task.task_id: task for task in tasks}
        now = _now()
        candidates = []
        for task in tasks:
            if task.status not in (TaskStatus.READY, TaskStatus.RETRY_SCHEDULED):
                continue
            if not self.dependencies_satisfied(task, by_id):
                continue
            if task.next_run_at and task.next_run_at > now:
                continue
            candidates.append(task)
        candidates.sort(key=lambda t: (PRIORITY_ORDER[t.priority], t.created_at))
        return candidates

    def select(self, tasks: list[Task]) -> list[Task]:
        """Return the subset that may start now under the concurrency limit."""
        running = sum(1 for task in tasks if task.status is TaskStatus.RUNNING)
        slots = max(self.max_parallel - running, 0)
        return self.runnable(tasks)[:slots]

    def promotable(self, tasks: list[Task]) -> list[Task]:
        """Tasks waiting on dependencies that are now satisfied."""
        by_id = {task.task_id: task for task in tasks}
        return [
            task
            for task in tasks
            if task.status in (TaskStatus.PLANNED, TaskStatus.WAITING_DEPENDENCY)
            and self.dependencies_satisfied(task, by_id)
        ]
