"""Delegation Engine.

Selects the capability, enforces policy, builds the minimal context, invokes
the connector, validates the output and records an artifact. Idempotency keys
prevent duplicate external effects on retry (UAO-DOC-03 section 4.4).
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from .audit import AuditLog
from .config import Settings
from .connectors import ConnectorRegistry, InvocationContext
from .context import ContextEngine
from .db import Database, dumps, loads
from .errors import NotFoundError, OutputInvalid
from .validation import check_operation_input, check_operation_output
from .events import EventStore
from .models import (
    Artifact,
    CapabilityRecord,
    Envelope,
    Operation,
    Task,
    TrustLabel,
    Workflow,
    utcnow,
)
from .policy import PolicyEngine
from .registry import CapabilityRegistry
from .validation import ValidationEngine


class DelegationEngine:
    def __init__(
        self,
        *,
        db: Database,
        registry: CapabilityRegistry,
        connectors: ConnectorRegistry,
        policy: PolicyEngine,
        validation: ValidationEngine,
        context: ContextEngine,
        events: EventStore,
        audit: AuditLog,
        settings: Settings,
    ) -> None:
        self.db = db
        self.registry = registry
        self.connectors = connectors
        self.policy = policy
        self.validation = validation
        self.context = context
        self.events = events
        self.audit = audit
        self.settings = settings

    def operation_for(self, record: CapabilityRecord, name: str) -> Operation:
        for operation in record.manifest.operations:
            if operation.name == name:
                return operation
        raise NotFoundError(
            f"operation {name} not found on {record.manifest.capability_id}"
        )

    def invoke(
        self,
        task: Task,
        workflow: Workflow,
        *,
        autonomy: str = "supervised",
        evidence: dict[str, Any] | None = None,
    ) -> Envelope:
        if not task.capability_id:
            raise NotFoundError("task has no capability assigned")
        record = self.registry.get(task.capability_id)
        operation = self.operation_for(record, task.operation)
        self.policy.check_invocation(record, operation, actor=task.owner)
        # UAO-P06-111: the declared input_schema is enforced before the connector is created or invoked, so a
        # wrong input fails with INVALID_INPUT before any external effect (and before an idempotent cache hit).
        check_operation_input(record.manifest, task.operation, task.input)

        cached = self._cached(task.idempotency_key)
        if cached is not None:
            self.events.emit(
                "delegation.idempotent_hit",
                workflow_id=workflow.workflow_id,
                task_id=task.task_id,
                capability_id=record.manifest.capability_id,
                data={"idempotency_key": task.idempotency_key},
            )
            return Envelope.model_validate(cached)

        snapshot = self.context.build(task, workflow, record.manifest, evidence=evidence)
        self.policy.assert_context_trust(snapshot.layers)

        connector = self.connectors.create(record.manifest)
        context = InvocationContext(
            task_id=task.task_id,
            workflow_id=workflow.workflow_id,
            trace_id=task.trace_id or workflow.trace_id,
            tenant_id=workflow.tenant_id,
            actor=task.owner,
            idempotency_key=task.idempotency_key,
            timeout_seconds=self.settings.task_timeout_seconds,
            autonomy=autonomy,
        )
        envelope = connector.invoke(task.operation, task.input, context)

        if envelope.status == "succeeded":
            errors = check_operation_output(record.manifest, task.operation, envelope.output)
            if errors:
                raise OutputInvalid(
                    "output does not match declared schema",
                    detail={"errors": errors},
                )
            self._store_idempotent(task.idempotency_key, envelope)
            self._store_artifact(task, workflow, envelope)
        self.audit.record(
            actor=task.owner,
            action="capability.invoke",
            resource_type="capability",
            resource_id=record.manifest.capability_id,
            outcome=envelope.status,
            detail={"task_id": task.task_id, "operation": task.operation},
            trace_id=task.trace_id,
        )
        return envelope

    # ------------------------------------------------------------------ helpers
    def _cached(self, key: str) -> dict | None:
        if not key:
            return None
        row = self.db.query_one("SELECT result_json FROM idempotency WHERE key = ?", (key,))
        return loads(row["result_json"]) if row else None

    def _store_idempotent(self, key: str, envelope: Envelope) -> None:
        if not key:
            return
        self.db.execute(
            """INSERT OR REPLACE INTO idempotency (key, scope, result_json, created_at)
               VALUES (?,?,?,?)""",
            (key, "invoke", dumps(envelope.model_dump(mode="json")), utcnow().isoformat()),
        )

    def _store_artifact(self, task: Task, workflow: Workflow, envelope: Envelope) -> None:
        raw = json.dumps(envelope.output, sort_keys=True, default=str).encode()
        artifact = Artifact(
            task_id=task.task_id,
            workflow_id=workflow.workflow_id,
            name=f"{task.operation}-output.json",
            digest="sha256:" + hashlib.sha256(raw).hexdigest(),
            trust_label=TrustLabel.VALIDATED,
            content=envelope.output,
        )
        self.db.execute(
            """INSERT INTO artifacts
               (artifact_id, task_id, workflow_id, name, media_type, digest,
                trust_label, content_json, created_at)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (
                artifact.artifact_id,
                artifact.task_id,
                artifact.workflow_id,
                artifact.name,
                artifact.media_type,
                artifact.digest,
                artifact.trust_label.value,
                dumps(artifact.content),
                artifact.created_at.isoformat(),
            ),
        )
