"""Workflow engine: the logical orchestration core.

Owns the task state machine, dependency promotion, retries with backoff,
approval pauses, idempotency and final workflow status. Execution is
synchronous and deterministic so the same plan always produces the same
observable transitions.
"""

from __future__ import annotations

import hashlib
import json
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from .audit import AuditLog
from .config import Settings
from .db import Database, dumps, loads
from .delegation import DelegationEngine
from .errors import (
    ApprovalRequired,
    ConnectorError,
    ErrorCategory,
    NotFoundError,
    UAOError,
    ValidationError,
)
from .events import EventStore
from .models import (
    Approval,
    ApprovalStatus,
    CapabilityRecord,
    GoalRequest,
    Plan,
    RiskClass,
    Task,
    TaskStatus,
    TrustLabel,
    Workflow,
    WorkflowStatus,
    assert_task_transition,
    new_id,
    utcnow,
)
from .observability import Metrics, new_trace_id
from .planner import GoalInterpreter, Planner
from .policy import PolicyEngine
from .registry import CapabilityRegistry
from .scheduler import Scheduler

TERMINAL_TASK = {TaskStatus.SUCCEEDED, TaskStatus.FAILED, TaskStatus.CANCELED}
TERMINAL_WORKFLOW = {
    WorkflowStatus.SUCCEEDED,
    WorkflowStatus.PARTIAL,
    WorkflowStatus.FAILED,
    WorkflowStatus.CANCELED,
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


class WorkflowEngine:
    def __init__(
        self,
        *,
        db: Database,
        registry: CapabilityRegistry,
        delegation: DelegationEngine,
        policy: PolicyEngine,
        events: EventStore,
        audit: AuditLog,
        settings: Settings,
        metrics: Metrics | None = None,
    ) -> None:
        self.db = db
        self.registry = registry
        self.delegation = delegation
        self.policy = policy
        self.events = events
        self.audit = audit
        self.settings = settings
        self.metrics = metrics or Metrics()
        self.interpreter = GoalInterpreter()
        self.planner = Planner(registry, max_depth=settings.max_plan_depth)
        self.scheduler = Scheduler(settings.max_parallel)

    # ------------------------------------------------------------------ submit
    def submit(self, request: GoalRequest) -> Workflow:
        request = self.interpreter.interpret(request)
        workflow = Workflow(
            goal=request.goal,
            tenant_id=request.tenant_id or self.settings.default_tenant,
            owner=request.owner,
            budget=request.budget,
            trace_id=new_trace_id(),
        )
        plan = self.planner.plan(request, workflow_id=workflow.workflow_id)
        workflow.plan = plan
        self._save_workflow(workflow)
        for step in plan.steps:
            record = self.registry.get(step.capability)
            task = Task(
                task_id=f"{workflow.workflow_id}:{step.id}",
                workflow_id=workflow.workflow_id,
                goal=request.goal,
                operation=step.operation,
                capability_id=step.capability,
                capability_version=record.manifest.version,
                owner=request.owner,
                priority=step.priority,
                input=step.input,
                depends_on=[f"{workflow.workflow_id}:{dep}" for dep in step.depends_on],
                requires_approval=step.requires_approval,
                max_attempts=self.settings.max_attempts,
                trace_id=workflow.trace_id,
            )
            self._save_task(task)
            self._transition_task(task, TaskStatus.PLANNED, "planned")
        self.events.emit(
            "workflow.planned",
            workflow_id=workflow.workflow_id,
            tenant_id=workflow.tenant_id,
            data={"goal": workflow.goal, "steps": len(plan.steps)},
        )
        self.audit.record(
            actor=request.owner,
            action="workflow.submit",
            resource_type="workflow",
            resource_id=workflow.workflow_id,
            detail={"goal": workflow.goal, "steps": len(plan.steps)},
            trace_id=workflow.trace_id,
        )
        self.metrics.incr("workflows_submitted")
        return workflow

    # ------------------------------------------------------------------ run
    def run(self, workflow_id: str, *, max_steps: int = 200) -> Workflow:
        workflow = self.get(workflow_id)
        if workflow.status in TERMINAL_WORKFLOW:
            return workflow
        workflow.status = WorkflowStatus.RUNNING
        self._save_workflow(workflow)
        steps = 0
        while steps < max_steps:
            tasks = self.tasks(workflow_id)
            for task in self.scheduler.promotable(tasks):
                self._transition_task(task, TaskStatus.READY, "dependencies satisfied")
            tasks = self.tasks(workflow_id)
            selected = self.scheduler.select(tasks)
            if not selected:
                if any(t.status is TaskStatus.WAITING_APPROVAL for t in tasks):
                    workflow.status = WorkflowStatus.WAITING_APPROVAL
                    self._save_workflow(workflow)
                    return workflow
                retry_at = [
                    t.next_run_at
                    for t in tasks
                    if t.status is TaskStatus.RETRY_SCHEDULED and t.next_run_at
                ]
                if retry_at:
                    wait = min((min(retry_at) - _now()).total_seconds(), 1.0)
                    if wait > 0:
                        time.sleep(wait)
                    continue
                break
            for task in selected:
                self._execute_task(task, workflow)
                steps += 1
                self.metrics.incr("tasks_executed")
        return self._finalize(workflow_id)

    def resume(self, workflow_id: str) -> Workflow:
        workflow = self.get(workflow_id)
        pending = self.db.query_one(
            "SELECT 1 FROM approvals WHERE workflow_id = ? AND status = 'PENDING'",
            (workflow_id,),
        )
        if pending:
            raise ValidationError("workflow still has pending approvals")
        if workflow.status is WorkflowStatus.WAITING_APPROVAL:
            workflow.status = WorkflowStatus.RUNNING
            self._save_workflow(workflow)
        return self.run(workflow_id)

    def cancel(self, workflow_id: str, *, actor: str = "user") -> Workflow:
        workflow = self.get(workflow_id)
        for task in self.tasks(workflow_id):
            if task.status not in TERMINAL_TASK:
                self._transition_task(task, TaskStatus.CANCELED, "workflow canceled")
        workflow.status = WorkflowStatus.CANCELED
        self._save_workflow(workflow)
        self.audit.record(
            actor=actor,
            action="workflow.cancel",
            resource_type="workflow",
            resource_id=workflow_id,
        )
        self.events.emit("workflow.canceled", workflow_id=workflow_id)
        return workflow

    # ------------------------------------------------------------------ execution
    def _execute_task(self, task: Task, workflow: Workflow) -> None:
        record = self.registry.get(task.capability_id or "")
        operation = self.delegation.operation_for(record, task.operation)
        if record.manifest.kind.value == "human" and self._has_approved(task.task_id):
            if task.status is TaskStatus.RETRY_SCHEDULED:
                self._transition_task(task, TaskStatus.READY, "retry ready")
            self._transition_task(task, TaskStatus.RUNNING, "recording human approval")
            approval = self._approved_for(task.task_id)
            task.output = {
                "approved": True,
                "decided_by": approval.get("decided_by") if approval else None,
                "note": approval.get("note", "") if approval else "",
            }
            task.trust_label = TrustLabel.APPROVED
            task.finished_at = _now()
            self._transition_task(task, TaskStatus.SUCCEEDED, "human approval recorded")
            self.events.emit(
                "task.succeeded",
                workflow_id=workflow.workflow_id,
                task_id=task.task_id,
                capability_id=task.capability_id,
                data={"human_approval": True},
            )
            return
        autonomy = "supervised"
        if self.policy.requires_approval(record.manifest, operation, autonomy=autonomy):
            if not self._has_approved(task.task_id):
                self._request_approval(task, workflow, record, operation.name)
                return
        if task.status is TaskStatus.RETRY_SCHEDULED:
            self._transition_task(task, TaskStatus.READY, "retry ready")
        self._transition_task(task, TaskStatus.RUNNING, "started")
        task.attempt += 1
        task.started_at = _now()
        task.input = self._resolve_inputs(task, workflow)
        task.idempotency_key = self._idempotency_key(task)
        self._save_task(task)
        try:
            envelope = self.delegation.invoke(task, workflow, autonomy=autonomy)
        except ApprovalRequired as exc:
            self._request_approval(task, workflow, record, operation.name, approval_id=exc.approval_id)
            return
        except ConnectorError as exc:
            self._handle_failure(task, workflow, exc)
            return
        except UAOError as exc:
            self._handle_failure(task, workflow, exc)
            return
        except Exception as exc:  # defensive: never crash the loop
            self._handle_failure(
                task,
                workflow,
                ConnectorError(str(exc), category=ErrorCategory.UNKNOWN),
            )
            return

        if envelope.status == "needs_approval":
            self._request_approval(task, workflow, record, operation.name)
            return
        task.output = envelope.output
        task.trust_label = TrustLabel.VALIDATED
        task.finished_at = _now()
        self._transition_task(task, TaskStatus.SUCCEEDED, "validated output")
        self.events.emit(
            "task.succeeded",
            workflow_id=workflow.workflow_id,
            task_id=task.task_id,
            capability_id=task.capability_id,
            data={"attempt": task.attempt},
        )

    def _handle_failure(self, task: Task, workflow: Workflow, exc: UAOError) -> None:
        task.error = exc.to_dict()
        retryable = getattr(exc, "retryable", False)
        if retryable and task.attempt < task.max_attempts:
            backoff = min(0.2 * (2 ** (task.attempt - 1)), 2.0)
            task.next_run_at = _now() + timedelta(seconds=backoff)
            self._transition_task(task, TaskStatus.RETRY_SCHEDULED, f"retry in {backoff:.1f}s")
            self.events.emit(
                "task.retry_scheduled",
                workflow_id=workflow.workflow_id,
                task_id=task.task_id,
                data={"attempt": task.attempt, "backoff": backoff, "error": exc.to_dict()},
            )
            self.metrics.incr("task_retries")
            return
        task.finished_at = _now()
        self._transition_task(task, TaskStatus.FAILED, exc.message)
        self.events.emit(
            "task.failed",
            workflow_id=workflow.workflow_id,
            task_id=task.task_id,
            data={"error": exc.to_dict()},
        )
        self.metrics.incr("task_failures")

    # ------------------------------------------------------------------ approvals
    def _request_approval(
        self,
        task: Task,
        workflow: Workflow,
        record: CapabilityRecord,
        action: str,
        *,
        approval_id: str | None = None,
    ) -> Approval:
        approval = Approval(
            approval_id=approval_id or new_id("apr"),
            workflow_id=workflow.workflow_id,
            task_id=task.task_id,
            action=f"{record.manifest.capability_id}:{action}",
            resources=[record.manifest.capability_id],
            risk_class=record.manifest.risk_class,
        )
        self.db.execute(
            """INSERT INTO approvals
               (approval_id, workflow_id, task_id, action, resources_json, risk_class,
                status, requested_at, decided_at, decided_by, note)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (
                approval.approval_id,
                approval.workflow_id,
                approval.task_id,
                approval.action,
                dumps(approval.resources),
                approval.risk_class.value,
                approval.status.value,
                approval.requested_at.isoformat(),
                None,
                None,
                "",
            ),
        )
        if task.status is TaskStatus.RUNNING:
            self._transition_task(task, TaskStatus.WAITING_APPROVAL, "approval requested")
        elif task.status is TaskStatus.READY:
            self._transition_task(task, TaskStatus.WAITING_APPROVAL, "approval requested")
        workflow.status = WorkflowStatus.WAITING_APPROVAL
        self._save_workflow(workflow)
        self.events.emit(
            "approval.requested",
            workflow_id=workflow.workflow_id,
            task_id=task.task_id,
            capability_id=record.manifest.capability_id,
            data={"approval_id": approval.approval_id, "risk": approval.risk_class.value},
        )
        return approval

    def decide_approval(
        self,
        approval_id: str,
        *,
        approved: bool,
        actor: str,
        note: str = "",
    ) -> Approval:
        row = self.db.query_one("SELECT * FROM approvals WHERE approval_id = ?", (approval_id,))
        if not row:
            raise NotFoundError(f"approval not found: {approval_id}")
        if row["status"] != ApprovalStatus.PENDING.value:
            raise ValidationError(f"approval already {row['status']}")
        status = ApprovalStatus.APPROVED if approved else ApprovalStatus.REJECTED
        self.db.execute(
            "UPDATE approvals SET status = ?, decided_at = ?, decided_by = ?, note = ? WHERE approval_id = ?",
            (status.value, utcnow().isoformat(), actor, note, approval_id),
        )
        task = self.get_task(row["task_id"])
        if approved:
            self._transition_task(task, TaskStatus.READY, "approval granted")
        else:
            task.error = {"code": "ApprovalRejected", "category": "AUTHORIZATION", "retryable": False}
            self._transition_task(task, TaskStatus.FAILED, "approval rejected")
        self.audit.record(
            actor=actor,
            action="approval.decide",
            resource_type="approval",
            resource_id=approval_id,
            outcome=status.value,
            detail={"note": note},
        )
        self.events.emit(
            "approval.decided",
            workflow_id=row["workflow_id"],
            task_id=row["task_id"],
            data={"approval_id": approval_id, "status": status.value},
        )
        return self.get_approval(approval_id)

    def _has_approved(self, task_id: str) -> bool:
        return (
            self.db.query_one(
                "SELECT 1 FROM approvals WHERE task_id = ? AND status = 'APPROVED'",
                (task_id,),
            )
            is not None
        )

    def _approved_for(self, task_id: str) -> dict | None:
        return self.db.query_one(
            "SELECT * FROM approvals WHERE task_id = ? AND status = 'APPROVED' "
            "ORDER BY decided_at DESC LIMIT 1",
            (task_id,),
        )

    # ------------------------------------------------------------------ finalize
    def _finalize(self, workflow_id: str) -> Workflow:
        workflow = self.get(workflow_id)
        tasks = self.tasks(workflow_id)
        if any(t.status is TaskStatus.WAITING_APPROVAL for t in tasks):
            workflow.status = WorkflowStatus.WAITING_APPROVAL
            self._save_workflow(workflow)
            return workflow
        if any(t.status not in TERMINAL_TASK for t in tasks):
            for task in tasks:
                if task.status not in TERMINAL_TASK:
                    self._transition_task(task, TaskStatus.CANCELED, "blocked by failed dependency")
            tasks = self.tasks(workflow_id)
        succeeded = [t for t in tasks if t.status is TaskStatus.SUCCEEDED]
        failed = [t for t in tasks if t.status is TaskStatus.FAILED]
        if len(succeeded) == len(tasks):
            workflow.status = WorkflowStatus.SUCCEEDED
        elif succeeded:
            workflow.status = WorkflowStatus.PARTIAL
        elif failed:
            workflow.status = WorkflowStatus.FAILED
        else:
            workflow.status = WorkflowStatus.CANCELED
        self._save_workflow(workflow)
        self.events.emit(
            "workflow.finished",
            workflow_id=workflow_id,
            data={"status": workflow.status.value, "succeeded": len(succeeded), "total": len(tasks)},
        )
        self.metrics.incr(f"workflow_{workflow.status.value.lower()}")
        return workflow

    # ------------------------------------------------------------------ helpers
    def _resolve_inputs(self, task: Task, workflow: Workflow) -> dict[str, Any]:
        outputs: dict[str, Any] = {}
        for other in self.tasks(workflow.workflow_id):
            if other.status is TaskStatus.SUCCEEDED and other.output is not None:
                outputs[other.task_id] = other.output
                step_id = other.task_id.split(":", 1)[-1]
                outputs[step_id] = other.output
        return Planner.resolve_input(task.input, outputs)

    @staticmethod
    def _idempotency_key(task: Task) -> str:
        raw = json.dumps(
            {"task": task.task_id, "input": task.input, "attempt": 0},
            sort_keys=True,
            default=str,
        ).encode()
        return "sha256:" + hashlib.sha256(raw).hexdigest()

    def _transition_task(self, task: Task, target: TaskStatus, reason: str) -> Task:
        assert_task_transition(task.status, target)
        previous = task.status
        task.status = target
        task.updated_at = _now()
        self._save_task(task)
        self.events.emit(
            "task.transition",
            workflow_id=task.workflow_id,
            task_id=task.task_id,
            capability_id=task.capability_id,
            data={"from": previous.value, "to": target.value, "reason": reason},
        )
        return task

    # ------------------------------------------------------------------ persistence
    def _save_workflow(self, workflow: Workflow) -> None:
        workflow.updated_at = _now()
        self.db.execute(
            """INSERT INTO workflows
               (workflow_id, goal, status, tenant_id, owner, policy_version,
                context_version, plan_json, budget_json, error_json, trace_id,
                created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(workflow_id) DO UPDATE SET
                 status=excluded.status, plan_json=excluded.plan_json,
                 budget_json=excluded.budget_json, error_json=excluded.error_json,
                 context_version=excluded.context_version, updated_at=excluded.updated_at""",
            (
                workflow.workflow_id,
                workflow.goal,
                workflow.status.value,
                workflow.tenant_id,
                workflow.owner,
                workflow.policy_version,
                workflow.context_version,
                dumps(workflow.plan.model_dump(mode="json")) if workflow.plan else None,
                dumps(workflow.budget),
                dumps(workflow.error) if workflow.error else None,
                workflow.trace_id,
                workflow.created_at.isoformat(),
                workflow.updated_at.isoformat(),
            ),
        )

    def _save_task(self, task: Task) -> None:
        task.updated_at = _now()
        self.db.execute(
            """INSERT INTO tasks
               (task_id, workflow_id, parent_task_id, goal, operation, capability_id,
                capability_version, context_version, policy_version, owner, priority,
                resource_budget_json, idempotency_key, deadline, status, attempt,
                max_attempts, input_json, output_json, error_json, depends_on_json,
                trust_label, requires_approval, next_run_at, trace_id, created_at,
                updated_at, started_at, finished_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(task_id) DO UPDATE SET
                 status=excluded.status, attempt=excluded.attempt,
                 input_json=excluded.input_json, output_json=excluded.output_json,
                 error_json=excluded.error_json, trust_label=excluded.trust_label,
                 idempotency_key=excluded.idempotency_key,
                 next_run_at=excluded.next_run_at, updated_at=excluded.updated_at,
                 started_at=excluded.started_at, finished_at=excluded.finished_at""",
            (
                task.task_id,
                task.workflow_id,
                task.parent_task_id,
                task.goal,
                task.operation,
                task.capability_id,
                task.capability_version,
                task.context_version,
                task.policy_version,
                task.owner,
                task.priority.value,
                dumps(task.resource_budget),
                task.idempotency_key,
                task.deadline.isoformat() if task.deadline else None,
                task.status.value,
                task.attempt,
                task.max_attempts,
                dumps(task.input),
                dumps(task.output) if task.output is not None else None,
                dumps(task.error) if task.error else None,
                dumps(task.depends_on),
                task.trust_label.value,
                1 if task.requires_approval else 0,
                task.next_run_at.isoformat() if task.next_run_at else None,
                task.trace_id,
                task.created_at.isoformat(),
                task.updated_at.isoformat(),
                task.started_at.isoformat() if task.started_at else None,
                task.finished_at.isoformat() if task.finished_at else None,
            ),
        )

    def get(self, workflow_id: str) -> Workflow:
        row = self.db.query_one("SELECT * FROM workflows WHERE workflow_id = ?", (workflow_id,))
        if not row:
            raise NotFoundError(f"workflow not found: {workflow_id}")
        return self._row_to_workflow(row)

    def list_workflows(self, *, limit: int = 100) -> list[Workflow]:
        rows = self.db.query("SELECT * FROM workflows ORDER BY created_at DESC LIMIT ?", (limit,))
        return [self._row_to_workflow(row) for row in rows]

    def tasks(self, workflow_id: str) -> list[Task]:
        rows = self.db.query(
            "SELECT * FROM tasks WHERE workflow_id = ? ORDER BY created_at", (workflow_id,)
        )
        return [self._row_to_task(row) for row in rows]

    def get_task(self, task_id: str) -> Task:
        row = self.db.query_one("SELECT * FROM tasks WHERE task_id = ?", (task_id,))
        if not row:
            raise NotFoundError(f"task not found: {task_id}")
        return self._row_to_task(row)

    def get_approval(self, approval_id: str) -> Approval:
        row = self.db.query_one("SELECT * FROM approvals WHERE approval_id = ?", (approval_id,))
        if not row:
            raise NotFoundError(f"approval not found: {approval_id}")
        return Approval(
            approval_id=row["approval_id"],
            workflow_id=row["workflow_id"],
            task_id=row["task_id"],
            action=row["action"],
            resources=loads(row["resources_json"], []),
            risk_class=RiskClass(row["risk_class"]),
            status=ApprovalStatus(row["status"]),
            requested_at=row["requested_at"],
            decided_at=row["decided_at"],
            decided_by=row["decided_by"],
            note=row["note"],
        )

    def list_approvals(self, *, status: str | None = None) -> list[Approval]:
        if status:
            rows = self.db.query(
                "SELECT approval_id FROM approvals WHERE status = ? ORDER BY requested_at DESC",
                (status,),
            )
        else:
            rows = self.db.query("SELECT approval_id FROM approvals ORDER BY requested_at DESC")
        return [self.get_approval(row["approval_id"]) for row in rows]

    @staticmethod
    def _row_to_workflow(row: dict) -> Workflow:
        plan_data = loads(row["plan_json"])
        return Workflow(
            workflow_id=row["workflow_id"],
            goal=row["goal"],
            status=WorkflowStatus(row["status"]),
            tenant_id=row["tenant_id"],
            owner=row["owner"],
            policy_version=row["policy_version"],
            context_version=row["context_version"],
            plan=Plan.model_validate(plan_data) if plan_data else None,
            budget=loads(row["budget_json"], {}),
            error=loads(row["error_json"]),
            trace_id=row["trace_id"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    @staticmethod
    def _row_to_task(row: dict) -> Task:
        return Task(
            task_id=row["task_id"],
            workflow_id=row["workflow_id"],
            parent_task_id=row["parent_task_id"],
            goal=row["goal"],
            operation=row["operation"],
            capability_id=row["capability_id"],
            capability_version=row["capability_version"],
            context_version=row["context_version"],
            policy_version=row["policy_version"],
            owner=row["owner"],
            priority=row["priority"],
            resource_budget=loads(row["resource_budget_json"], {}),
            idempotency_key=row["idempotency_key"],
            deadline=row["deadline"],
            status=TaskStatus(row["status"]),
            attempt=row["attempt"],
            max_attempts=row["max_attempts"],
            input=loads(row["input_json"], {}),
            output=loads(row["output_json"]),
            error=loads(row["error_json"]),
            depends_on=loads(row["depends_on_json"], []),
            trust_label=TrustLabel(row["trust_label"]),
            requires_approval=bool(row["requires_approval"]),
            next_run_at=row["next_run_at"],
            trace_id=row["trace_id"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            started_at=row["started_at"],
            finished_at=row["finished_at"],
        )
