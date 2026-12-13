"""Domain models for UAO.

These Pydantic models are the single source of truth for the data contracts
described in the architecture package (UAO-DOC-03 section 6/7 and UAO-DOC-04
section 5/7). Persistence stores them as JSON columns; the API serialises them
directly.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


class CapabilityKind(str, Enum):
    AGENT = "agent"
    MODEL = "model"
    TOOL = "tool"
    API = "api"
    LIBRARY = "library"
    ALGORITHM = "algorithm"
    WORKFLOW = "workflow"
    DATA = "data"
    HUMAN = "human"
    OTHER = "other"


class RiskClass(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"
    UNASSESSED = "unassessed"


class LifecycleState(str, Enum):
    DISCOVERED = "DISCOVERED"
    QUARANTINED = "QUARANTINED"
    INSPECTED = "INSPECTED"
    TESTED = "TESTED"
    APPROVED = "APPROVED"
    ACTIVE = "ACTIVE"
    REJECTED = "REJECTED"
    DISABLED = "DISABLED"
    DEPRECATED = "DEPRECATED"
    REVOKED = "REVOKED"
    ARCHIVED = "ARCHIVED"


LIFECYCLE_TRANSITIONS: dict[LifecycleState, set[LifecycleState]] = {
    LifecycleState.DISCOVERED: {LifecycleState.QUARANTINED, LifecycleState.REJECTED},
    LifecycleState.QUARANTINED: {LifecycleState.INSPECTED, LifecycleState.REJECTED},
    LifecycleState.INSPECTED: {LifecycleState.TESTED, LifecycleState.REJECTED},
    LifecycleState.TESTED: {LifecycleState.APPROVED, LifecycleState.REJECTED},
    LifecycleState.APPROVED: {LifecycleState.ACTIVE, LifecycleState.REJECTED},
    LifecycleState.ACTIVE: {
        LifecycleState.DISABLED,
        LifecycleState.DEPRECATED,
        LifecycleState.REVOKED,
    },
    LifecycleState.DISABLED: {LifecycleState.ACTIVE, LifecycleState.REVOKED, LifecycleState.ARCHIVED},
    LifecycleState.DEPRECATED: {LifecycleState.REVOKED, LifecycleState.ARCHIVED},
    LifecycleState.REVOKED: {LifecycleState.ARCHIVED},
    LifecycleState.REJECTED: {LifecycleState.ARCHIVED},
    LifecycleState.ARCHIVED: set(),
}


class TaskStatus(str, Enum):
    DRAFT = "DRAFT"
    PLANNED = "PLANNED"
    READY = "READY"
    RUNNING = "RUNNING"
    WAITING_APPROVAL = "WAITING_APPROVAL"
    WAITING_DEPENDENCY = "WAITING_DEPENDENCY"
    RETRY_SCHEDULED = "RETRY_SCHEDULED"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    CANCELED = "CANCELED"


TASK_TRANSITIONS: dict[TaskStatus, set[TaskStatus]] = {
    TaskStatus.DRAFT: {TaskStatus.PLANNED, TaskStatus.CANCELED},
    TaskStatus.PLANNED: {TaskStatus.READY, TaskStatus.WAITING_DEPENDENCY, TaskStatus.CANCELED},
    TaskStatus.READY: {TaskStatus.RUNNING, TaskStatus.WAITING_APPROVAL, TaskStatus.CANCELED},
    TaskStatus.RUNNING: {
        TaskStatus.SUCCEEDED,
        TaskStatus.FAILED,
        TaskStatus.RETRY_SCHEDULED,
        TaskStatus.WAITING_APPROVAL,
        TaskStatus.CANCELED,
    },
    TaskStatus.WAITING_APPROVAL: {TaskStatus.READY, TaskStatus.CANCELED, TaskStatus.FAILED},
    TaskStatus.WAITING_DEPENDENCY: {TaskStatus.READY, TaskStatus.CANCELED, TaskStatus.FAILED},
    TaskStatus.RETRY_SCHEDULED: {TaskStatus.READY, TaskStatus.FAILED, TaskStatus.CANCELED},
    TaskStatus.SUCCEEDED: set(),
    TaskStatus.FAILED: {TaskStatus.RETRY_SCHEDULED, TaskStatus.CANCELED},
    TaskStatus.CANCELED: set(),
}


class WorkflowStatus(str, Enum):
    PLANNED = "PLANNED"
    RUNNING = "RUNNING"
    WAITING_APPROVAL = "WAITING_APPROVAL"
    SUCCEEDED = "SUCCEEDED"
    PARTIAL = "PARTIAL"
    FAILED = "FAILED"
    CANCELED = "CANCELED"


class TrustLabel(str, Enum):
    UNVERIFIED = "unverified"
    VALIDATED = "validated"
    APPROVED = "approved"
    REJECTED = "rejected"


class ApprovalStatus(str, Enum):
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    EXPIRED = "EXPIRED"


class Priority(str, Enum):
    CRITICAL = "critical"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


PRIORITY_ORDER = {
    Priority.CRITICAL: 0,
    Priority.HIGH: 1,
    Priority.MEDIUM: 2,
    Priority.LOW: 3,
}


class Source(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["git", "file", "registry", "url", "internal"]
    repository: str | None = None
    revision: str | None = None
    digest: str | None = None


class Operation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    input_schema: dict[str, Any] = Field(default_factory=dict)
    output_schema: dict[str, Any] = Field(default_factory=dict)
    idempotent: bool = False
    timeout_seconds: int | None = Field(default=None, ge=1)
    requires_approval: bool = False
    # Optional read-only operation that reports whether a previous, possibly
    # interrupted invocation with the same idempotency key took effect
    # (used by the distributed runtime to reconcile UNKNOWN effects).
    reconcile_operation: str | None = None


class CapabilityManifest(BaseModel):
    """The internal capability contract (UAO-DOC-04 section 5)."""

    model_config = ConfigDict(extra="forbid")

    manifest_version: Literal["1.0"] = "1.0"
    capability_id: str = Field(pattern=r"^[a-z0-9][a-z0-9._-]{2,127}$")
    name: str = Field(min_length=1, max_length=160)
    description: str = Field(min_length=1, max_length=2000)
    kind: CapabilityKind
    version: str = Field(min_length=1, max_length=80)
    publisher: str = ""
    source: Source
    protocol: str = Field(min_length=1)
    entrypoint: dict[str, Any] | None = None
    endpoint: str | None = None
    operations: list[Operation] = Field(min_length=1)
    permissions: dict[str, Any] = Field(default_factory=dict)
    resource_limits: dict[str, Any] = Field(default_factory=dict)
    risk_class: RiskClass = RiskClass.UNASSESSED
    license: str | None = None
    dependencies: list[dict[str, Any]] = Field(default_factory=list)
    healthcheck: dict[str, Any] | None = None
    owner: str = ""
    provenance: dict[str, Any] | None = None
    tags: list[str] = Field(default_factory=list)

    @field_validator("operations")
    @classmethod
    def _unique_operations(cls, ops: list[Operation]) -> list[Operation]:
        names = [op.name for op in ops]
        if len(names) != len(set(names)):
            raise ValueError("operation names must be unique")
        return ops


class CapabilityRecord(BaseModel):
    """A manifest plus platform-owned lifecycle metadata."""

    manifest: CapabilityManifest
    lifecycle_state: LifecycleState = LifecycleState.DISCOVERED
    health_status: str = "unknown"
    digest: str = ""
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class PlanStep(BaseModel):
    id: str
    capability: str
    operation: str
    input: dict[str, Any] = Field(default_factory=dict)
    depends_on: list[str] = Field(default_factory=list)
    priority: Priority = Priority.MEDIUM
    requires_approval: bool = False


class Plan(BaseModel):
    plan_id: str = Field(default_factory=lambda: new_id("plan"))
    workflow_id: str
    steps: list[PlanStep]
    edges: list[tuple[str, str]] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class GoalRequest(BaseModel):
    goal: str = Field(min_length=1)
    tenant_id: str | None = None
    owner: str = "user"
    constraints: dict[str, Any] = Field(default_factory=dict)
    autonomy: Literal["manual", "supervised", "autonomous"] = "supervised"
    steps: list[PlanStep] | None = None
    budget: dict[str, Any] = Field(default_factory=dict)


class Task(BaseModel):
    task_id: str = Field(default_factory=lambda: new_id("task"))
    workflow_id: str
    parent_task_id: str | None = None
    goal: str = ""
    operation: str = ""
    capability_id: str | None = None
    capability_version: str | None = None
    context_version: str | None = None
    policy_version: str = "1"
    owner: str = "user"
    priority: Priority = Priority.MEDIUM
    resource_budget: dict[str, Any] = Field(default_factory=dict)
    idempotency_key: str = ""
    deadline: datetime | None = None
    status: TaskStatus = TaskStatus.DRAFT
    attempt: int = 0
    max_attempts: int = 3
    input: dict[str, Any] = Field(default_factory=dict)
    output: dict[str, Any] | None = None
    error: dict[str, Any] | None = None
    depends_on: list[str] = Field(default_factory=list)
    trust_label: TrustLabel = TrustLabel.UNVERIFIED
    requires_approval: bool = False
    next_run_at: datetime | None = None
    trace_id: str = ""
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)
    started_at: datetime | None = None
    finished_at: datetime | None = None


class Workflow(BaseModel):
    workflow_id: str = Field(default_factory=lambda: new_id("wf"))
    goal: str
    status: WorkflowStatus = WorkflowStatus.PLANNED
    tenant_id: str = "default"
    owner: str = "user"
    policy_version: str = "1"
    context_version: str | None = None
    plan: Plan | None = None
    budget: dict[str, Any] = Field(default_factory=dict)
    error: dict[str, Any] | None = None
    trace_id: str = ""
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class Event(BaseModel):
    event_id: str = Field(default_factory=lambda: new_id("evt"))
    type: str
    source: str = "uao.core"
    subject: str = ""
    time: datetime = Field(default_factory=utcnow)
    tenant_id: str = "default"
    workflow_id: str | None = None
    task_id: str | None = None
    capability_id: str | None = None
    schema_version: str = "1.0"
    data: dict[str, Any] = Field(default_factory=dict)
    seq: int | None = None


class Approval(BaseModel):
    approval_id: str = Field(default_factory=lambda: new_id("apr"))
    workflow_id: str
    task_id: str
    action: str
    resources: list[str] = Field(default_factory=list)
    risk_class: RiskClass = RiskClass.MEDIUM
    status: ApprovalStatus = ApprovalStatus.PENDING
    requested_at: datetime = Field(default_factory=utcnow)
    decided_at: datetime | None = None
    decided_by: str | None = None
    note: str = ""


class Grant(BaseModel):
    grant_id: str = Field(default_factory=lambda: new_id("grant"))
    actor: str
    action: str
    resource: str
    scope: str = "*"
    conditions: dict[str, Any] = Field(default_factory=dict)
    not_before: datetime | None = None
    not_after: datetime | None = None
    granted_by: str = "system"
    active: bool = True


class Artifact(BaseModel):
    artifact_id: str = Field(default_factory=lambda: new_id("art"))
    task_id: str
    workflow_id: str
    name: str
    media_type: str = "application/json"
    digest: str = ""
    trust_label: TrustLabel = TrustLabel.UNVERIFIED
    content: Any = None
    created_at: datetime = Field(default_factory=utcnow)


class ContextSnapshot(BaseModel):
    snapshot_id: str = Field(default_factory=lambda: new_id("ctx"))
    task_id: str
    layers: list[dict[str, Any]] = Field(default_factory=list)
    digest: str = ""
    created_at: datetime = Field(default_factory=utcnow)


class MemoryFact(BaseModel):
    fact_id: str = Field(default_factory=lambda: new_id("fact"))
    key: str
    value: Any
    source: str
    owner: str
    trust: TrustLabel = TrustLabel.UNVERIFIED
    scope: str = "default"
    version: int = 1
    created_at: datetime = Field(default_factory=utcnow)
    superseded_by: str | None = None


class WorkItem(BaseModel):
    work_id: str = Field(pattern=r"^UAO-P[0-9]{2}-[0-9]{3}$")
    phase: str = Field(pattern=r"^P[0-9]{2}$")
    title: str = Field(min_length=5)
    description: str = ""
    acceptance_criterion: str = Field(min_length=10)
    owner_role: str = Field(min_length=2)
    priority: Literal["حرج", "عالٍ", "متوسط", "منخفض"] = "متوسط"
    status: Literal[
        "PROPOSED",
        "READY",
        "IN_PROGRESS",
        "BLOCKED",
        "IN_REVIEW",
        "DONE",
        "REJECTED",
        "DEFERRED",
        "REOPENED",
        "NOT_STARTED",
    ] = "NOT_STARTED"
    percent_complete: int = Field(default=0, ge=0, le=100)
    dependencies: list[str] = Field(default_factory=list)
    evidence: list[str] = Field(default_factory=list)
    blocked_by: list[str] = Field(default_factory=list)
    updated_at: datetime | None = None
    change_request_id: str | None = None


class Envelope(BaseModel):
    """Unified connector response (UAO-DOC-04 section 7)."""

    execution_id: str = Field(default_factory=lambda: new_id("exec"))
    capability_id: str
    capability_version: str
    status: Literal[
        "accepted", "running", "succeeded", "failed", "canceled", "needs_approval"
    ] = "succeeded"
    output: Any = None
    artifact_refs: list[str] = Field(default_factory=list)
    error: dict[str, Any] | None = None
    usage: dict[str, Any] = Field(default_factory=dict)
    provenance: dict[str, Any] = Field(default_factory=dict)


def assert_task_transition(current: TaskStatus, target: TaskStatus) -> None:
    from .errors import InvalidTransition

    if target not in TASK_TRANSITIONS[current]:
        raise InvalidTransition(
            f"illegal task transition {current.value} -> {target.value}",
            detail={"from": current.value, "to": target.value},
        )


def assert_lifecycle_transition(current: LifecycleState, target: LifecycleState) -> None:
    from .errors import InvalidTransition

    if target not in LIFECYCLE_TRANSITIONS[current]:
        raise InvalidTransition(
            f"illegal capability transition {current.value} -> {target.value}",
            detail={"from": current.value, "to": target.value},
        )
