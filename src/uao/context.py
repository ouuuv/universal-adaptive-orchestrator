"""Context Engine.

Builds a per-task context from ordered trust layers. Higher layers always win;
a conflict is recorded rather than silently resolved (UAO-DOC-03 section 5.3).
The snapshot is frozen with a digest so a decision can be reproduced.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from .db import Database, dumps, loads
from .models import CapabilityManifest, ContextSnapshot, Task, Workflow

LAYERS = [
    (1, "platform_policy", "immutable"),
    (2, "tenant_policy", "authoritative"),
    (3, "workspace_policy", "authoritative"),
    (4, "task_spec", "authoritative"),
    (5, "evidence", "retrieved"),
    (6, "untrusted_external", "untrusted"),
]


class ContextEngine:
    def __init__(self, db: Database) -> None:
        self.db = db

    def build(
        self,
        task: Task,
        workflow: Workflow,
        capability: CapabilityManifest | None,
        *,
        evidence: dict[str, Any] | None = None,
        external: dict[str, Any] | None = None,
    ) -> ContextSnapshot:
        layers: list[dict[str, Any]] = [
            {
                "layer": 1,
                "name": "platform_policy",
                "trust": "immutable",
                "data": {
                    "no_self_grant": True,
                    "untrusted_is_data": True,
                    "secrets_never_inline": True,
                },
            },
            {
                "layer": 2,
                "name": "tenant_policy",
                "trust": "authoritative",
                "data": {"tenant_id": workflow.tenant_id, "policy_version": workflow.policy_version},
            },
            {
                "layer": 3,
                "name": "workspace_policy",
                "trust": "authoritative",
                "data": {"workflow_id": workflow.workflow_id, "owner": workflow.owner},
            },
            {
                "layer": 4,
                "name": "task_spec",
                "trust": "authoritative",
                "data": {
                    "task_id": task.task_id,
                    "goal": task.goal,
                    "operation": task.operation,
                    "input": task.input,
                },
            },
            {
                "layer": 5,
                "name": "evidence",
                "trust": "retrieved",
                "data": evidence or {},
            },
            {
                "layer": 6,
                "name": "untrusted_external",
                "trust": "untrusted",
                "data": external or {},
            },
        ]
        if capability is not None:
            layers[3]["data"]["capability"] = {
                "capability_id": capability.capability_id,
                "version": capability.version,
                "risk_class": capability.risk_class.value,
            }
        digest = self._digest(layers)
        snapshot = ContextSnapshot(task_id=task.task_id, layers=layers, digest=digest)
        self.db.execute(
            """INSERT INTO context_snapshots (snapshot_id, task_id, layers_json, digest, created_at)
               VALUES (?,?,?,?,?)""",
            (snapshot.snapshot_id, task.task_id, dumps(layers), digest, snapshot.created_at.isoformat()),
        )
        return snapshot

    def get(self, snapshot_id: str) -> ContextSnapshot | None:
        row = self.db.query_one(
            "SELECT * FROM context_snapshots WHERE snapshot_id = ?", (snapshot_id,)
        )
        if not row:
            return None
        return ContextSnapshot(
            snapshot_id=row["snapshot_id"],
            task_id=row["task_id"],
            layers=loads(row["layers_json"], []),
            digest=row["digest"],
            created_at=row["created_at"],
        )

    def for_task(self, task_id: str) -> list[ContextSnapshot]:
        rows = self.db.query(
            "SELECT * FROM context_snapshots WHERE task_id = ? ORDER BY created_at DESC",
            (task_id,),
        )
        return [
            ContextSnapshot(
                snapshot_id=row["snapshot_id"],
                task_id=row["task_id"],
                layers=loads(row["layers_json"], []),
                digest=row["digest"],
                created_at=row["created_at"],
            )
            for row in rows
        ]

    @staticmethod
    def conflicts(layers: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Report keys defined in more than one layer; the lowest layer wins."""
        seen: dict[str, int] = {}
        conflicts: list[dict[str, Any]] = []
        for layer in sorted(layers, key=lambda item: item["layer"]):
            for key in layer.get("data", {}):
                if key in seen:
                    conflicts.append(
                        {
                            "key": key,
                            "winner_layer": seen[key],
                            "shadowed_layer": layer["layer"],
                        }
                    )
                else:
                    seen[key] = layer["layer"]
        return conflicts

    @staticmethod
    def _digest(layers: list[dict[str, Any]]) -> str:
        raw = json.dumps(layers, sort_keys=True, ensure_ascii=False, default=str).encode()
        return "sha256:" + hashlib.sha256(raw).hexdigest()
