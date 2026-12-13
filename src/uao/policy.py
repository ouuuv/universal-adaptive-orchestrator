"""Policy & Approval Engine.

Keeps security decisions out of model output. Hard deny rules cannot be
overridden by task context; risky operations require an explicit, scoped
approval (UAO-DOC-03 section 4.6, UAO-DOC-05 section 4).
"""

from __future__ import annotations

import re
from typing import Any

from .audit import AuditLog
from .config import Settings
from .db import Database, dumps, loads
from .errors import PolicyDenied, SecurityBlock
from .events import EventStore
from .models import (
    CapabilityManifest,
    CapabilityRecord,
    Grant,
    LifecycleState,
    Operation,
    RiskClass,
    utcnow,
)

_SECRET_VALUE = re.compile(r"^[A-Za-z0-9_\-]{24,}$")


class PolicyEngine:
    def __init__(
        self,
        db: Database,
        settings: Settings,
        events: EventStore,
        audit: AuditLog,
    ) -> None:
        self.db = db
        self.settings = settings
        self.events = events
        self.audit = audit

    # ------------------------------------------------------------------ approvals
    def requires_approval(
        self,
        capability: CapabilityManifest,
        operation: Operation,
        *,
        autonomy: str = "supervised",
    ) -> bool:
        if operation.requires_approval:
            return True
        risk = capability.risk_class.value
        if risk in self.settings.approval_risk_classes:
            return True
        if autonomy == "manual":
            return True
        if autonomy == "autonomous" and risk == "critical":
            return True
        return False

    # ------------------------------------------------------------------ hard rules
    def check_invocation(
        self,
        record: CapabilityRecord,
        operation: Operation,
        *,
        actor: str,
    ) -> None:
        if record.lifecycle_state is not LifecycleState.ACTIVE:
            raise PolicyDenied(
                f"capability {record.manifest.capability_id} is not ACTIVE",
                detail={"state": record.lifecycle_state.value},
            )
        if record.health_status == "unhealthy":
            raise PolicyDenied(
                f"capability {record.manifest.capability_id} is unhealthy",
                detail={"health": record.health_status},
            )
        self.assert_manifest_safe(record.manifest)
        if record.manifest.risk_class is RiskClass.CRITICAL and not self.has_grant(
            actor, "invoke", record.manifest.capability_id
        ):
            raise PolicyDenied(
                "critical capability requires an explicit grant",
                detail={"capability_id": record.manifest.capability_id},
            )

    def assert_manifest_safe(self, manifest: CapabilityManifest) -> None:
        """Reject manifests that inline raw secrets instead of referencing them."""
        secrets = manifest.permissions.get("secrets", [])
        if isinstance(secrets, dict):
            secrets = list(secrets.values())
        for entry in secrets or []:
            if isinstance(entry, str) and _SECRET_VALUE.match(entry):
                raise SecurityBlock(
                    "manifest appears to inline a secret value; use an auth_profile reference",
                    detail={"capability_id": manifest.capability_id},
                )

    # ------------------------------------------------------------------ grants
    def grant(
        self,
        *,
        actor: str,
        action: str,
        resource: str,
        scope: str = "*",
        conditions: dict[str, Any] | None = None,
        granted_by: str = "system",
    ) -> Grant:
        grant = Grant(
            actor=actor,
            action=action,
            resource=resource,
            scope=scope,
            conditions=conditions or {},
            granted_by=granted_by,
        )
        self.db.execute(
            """INSERT INTO grants
               (grant_id, actor, action, resource, scope, conditions_json,
                not_before, not_after, granted_by, active)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (
                grant.grant_id,
                grant.actor,
                grant.action,
                grant.resource,
                grant.scope,
                dumps(grant.conditions),
                None,
                None,
                grant.granted_by,
                1,
            ),
        )
        self.audit.record(
            actor=granted_by,
            action="grant.create",
            resource_type="grant",
            resource_id=grant.grant_id,
            detail={"actor": actor, "action": action, "resource": resource},
        )
        return grant

    def has_grant(self, actor: str, action: str, resource: str) -> bool:
        row = self.db.query_one(
            """SELECT 1 FROM grants
               WHERE active = 1 AND actor = ? AND action = ?
                 AND (resource = ? OR resource = '*') LIMIT 1""",
            (actor, action, resource),
        )
        return row is not None

    def revoke(self, grant_id: str, *, actor: str) -> None:
        self.db.execute("UPDATE grants SET active = 0 WHERE grant_id = ?", (grant_id,))
        self.audit.record(
            actor=actor,
            action="grant.revoke",
            resource_type="grant",
            resource_id=grant_id,
        )

    def list_grants(self) -> list[dict]:
        rows = self.db.query("SELECT * FROM grants ORDER BY granted_by, actor")
        for row in rows:
            row["conditions"] = loads(row.pop("conditions_json"), {})
            row["active"] = bool(row["active"])
        return rows

    # ------------------------------------------------------------------ context
    def assert_context_trust(self, layers: list[dict[str, Any]]) -> None:
        """Untrusted layers may never carry policy keys."""
        forbidden = {"policy", "permissions", "grants", "secrets"}
        for layer in layers:
            if layer.get("trust") == "untrusted":
                if forbidden & set(layer.get("data", {})):
                    raise SecurityBlock(
                        "untrusted context attempted to set policy keys",
                        detail={"layer": layer.get("name")},
                    )
