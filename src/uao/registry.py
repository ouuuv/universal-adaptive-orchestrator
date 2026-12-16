"""Capability Registry: the authoritative catalogue of usable capabilities.

Registration never implies permission to invoke. Lifecycle state, health and
permissions are all consulted by the delegation engine before a capability is
called (UAO-DOC-03 section 4.8, UAO-DOC-04 section 9).
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import jsonschema
import yaml

from .audit import AuditLog
from .db import Database, dumps, loads
from .errors import NotFoundError, ValidationError
from .events import EventStore
from .models import (
    CapabilityManifest,
    CapabilityRecord,
    LifecycleState,
    assert_lifecycle_transition,
    utcnow,
)


def _strip_none(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _strip_none(item) for key, item in value.items() if item is not None}
    if isinstance(value, list):
        return [_strip_none(item) for item in value]
    return value


def canonical_digest(payload: Any) -> str:
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
    return "sha256:" + hashlib.sha256(raw).hexdigest()


class CapabilityRegistry:
    def __init__(
        self,
        db: Database,
        events: EventStore,
        audit: AuditLog,
        schema_dir: Path | None = None,
    ) -> None:
        self.db = db
        self.events = events
        self.audit = audit
        self.schema_dir = Path(schema_dir) if schema_dir else None

    # ------------------------------------------------------------------ validation
    def load_manifest(self, data: dict[str, Any]) -> CapabilityManifest:
        """Validate a raw manifest against the JSON schema and the model."""
        data = _strip_none(data)
        if self.schema_dir:
            schema_path = self.schema_dir / "capability-manifest.schema.json"
            if not schema_path.exists():
                # fail closed: a configured but missing schema used to skip validation silently (CR-0006 D-8,
                # found by testing the installed wheel outside the repository)
                raise ValidationError(
                    f"manifest schema not found: {schema_path}",
                    detail={"schema_dir": str(self.schema_dir)},
                )
            schema = json.loads(schema_path.read_text(encoding="utf-8"))
            try:
                jsonschema.validate(instance=data, schema=schema)
            except jsonschema.ValidationError as exc:
                raise ValidationError(
                    f"manifest schema violation: {exc.message}",
                    detail={"path": list(exc.absolute_path)},
                ) from exc
        try:
            return CapabilityManifest.model_validate(data)
        except Exception as exc:  # pydantic ValidationError
            raise ValidationError(f"invalid manifest: {exc}") from exc

    def load_manifest_file(self, path: str | Path) -> CapabilityManifest:
        path = Path(path)
        if not path.exists():
            raise NotFoundError(f"manifest not found: {path}")
        text = path.read_text(encoding="utf-8")
        if path.suffix.lower() in (".yaml", ".yml"):
            data = yaml.safe_load(text)
        else:
            data = json.loads(text)
        if not isinstance(data, dict):
            raise ValidationError("manifest must be a mapping")
        return self.load_manifest(data)

    # ------------------------------------------------------------------ persistence
    def register(
        self,
        manifest: CapabilityManifest,
        *,
        actor: str = "system",
        state: LifecycleState = LifecycleState.DISCOVERED,
    ) -> CapabilityRecord:
        existing = self.db.query_one(
            "SELECT capability_id FROM capabilities WHERE capability_id = ?",
            (manifest.capability_id,),
        )
        if existing:
            raise ValidationError(
                f"capability already registered: {manifest.capability_id}",
                detail={"capability_id": manifest.capability_id},
            )
        digest = canonical_digest(manifest.model_dump(mode="json"))
        now = utcnow()
        record = CapabilityRecord(
            manifest=manifest,
            lifecycle_state=state,
            digest=digest,
            created_at=now,
            updated_at=now,
        )
        self.db.execute(
            """INSERT INTO capabilities
               (capability_id, manifest_json, lifecycle_state, health_status, digest,
                created_at, updated_at)
               VALUES (?,?,?,?,?,?,?)""",
            (
                manifest.capability_id,
                dumps(manifest.model_dump(mode="json")),
                state.value,
                record.health_status,
                digest,
                now.isoformat(),
                now.isoformat(),
            ),
        )
        self._record_transition(manifest.capability_id, None, state, actor, "registered")
        self.audit.record(
            actor=actor,
            action="capability.register",
            resource_type="capability",
            resource_id=manifest.capability_id,
            detail={"version": manifest.version, "state": state.value},
        )
        self.events.emit(
            "capability.registered",
            subject=manifest.capability_id,
            capability_id=manifest.capability_id,
            data={"version": manifest.version, "state": state.value},
        )
        return record

    def get(self, capability_id: str) -> CapabilityRecord:
        row = self.db.query_one(
            "SELECT * FROM capabilities WHERE capability_id = ?", (capability_id,)
        )
        if not row:
            raise NotFoundError(f"capability not found: {capability_id}")
        return self._row_to_record(row)

    def exists(self, capability_id: str) -> bool:
        return (
            self.db.query_one(
                "SELECT 1 FROM capabilities WHERE capability_id = ?", (capability_id,)
            )
            is not None
        )

    def list(
        self,
        *,
        state: LifecycleState | None = None,
        kind: str | None = None,
    ) -> list[CapabilityRecord]:
        clauses: list[str] = []
        params: list[Any] = []
        if state:
            clauses.append("lifecycle_state = ?")
            params.append(state.value)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self.db.query(f"SELECT * FROM capabilities {where} ORDER BY capability_id", params)
        records = [self._row_to_record(row) for row in rows]
        if kind:
            records = [r for r in records if r.manifest.kind.value == kind]
        return records

    # ------------------------------------------------------------------ lifecycle
    def transition(
        self,
        capability_id: str,
        target: LifecycleState,
        *,
        actor: str,
        reason: str = "",
    ) -> CapabilityRecord:
        record = self.get(capability_id)
        assert_lifecycle_transition(record.lifecycle_state, target)
        if target is LifecycleState.ACTIVE:
            self._assert_activation_gates(record)
        now = utcnow()
        self.db.execute(
            "UPDATE capabilities SET lifecycle_state = ?, updated_at = ? WHERE capability_id = ?",
            (target.value, now.isoformat(), capability_id),
        )
        self._record_transition(capability_id, record.lifecycle_state, target, actor, reason)
        self.audit.record(
            actor=actor,
            action="capability.transition",
            resource_type="capability",
            resource_id=capability_id,
            detail={"from": record.lifecycle_state.value, "to": target.value, "reason": reason},
        )
        self.events.emit(
            "capability.transitioned",
            subject=capability_id,
            capability_id=capability_id,
            data={"from": record.lifecycle_state.value, "to": target.value, "reason": reason},
        )
        return self.get(capability_id)

    def advance(self, capability_id: str, *, actor: str) -> CapabilityRecord:
        """Move one step along the happy-path lifecycle."""
        order = [
            LifecycleState.DISCOVERED,
            LifecycleState.QUARANTINED,
            LifecycleState.INSPECTED,
            LifecycleState.TESTED,
            LifecycleState.APPROVED,
            LifecycleState.ACTIVE,
        ]
        record = self.get(capability_id)
        if record.lifecycle_state not in order:
            raise ValidationError(
                f"cannot advance capability in state {record.lifecycle_state.value}"
            )
        idx = order.index(record.lifecycle_state)
        if idx == len(order) - 1:
            return record
        return self.transition(capability_id, order[idx + 1], actor=actor, reason="advance")

    def set_health(self, capability_id: str, status: str) -> CapabilityRecord:
        self.get(capability_id)
        self.db.execute(
            "UPDATE capabilities SET health_status = ?, updated_at = ? WHERE capability_id = ?",
            (status, utcnow().isoformat(), capability_id),
        )
        self.events.emit(
            "capability.health",
            subject=capability_id,
            capability_id=capability_id,
            data={"status": status},
        )
        return self.get(capability_id)

    def _assert_activation_gates(self, record: CapabilityRecord) -> None:
        manifest = record.manifest
        problems: list[str] = []
        if not manifest.owner:
            problems.append("owner is required")
        if not (manifest.source.digest or (manifest.provenance or {}).get("source_digest")):
            problems.append("source digest/provenance is required")
        if manifest.risk_class.value == "unassessed":
            problems.append("risk_class must be assessed")
        if not manifest.operations:
            problems.append("at least one operation is required")
        if record.health_status == "unhealthy":
            problems.append("capability health check reports unhealthy")
        if problems:
            raise ValidationError(
                "activation gates failed: " + "; ".join(problems),
                detail={"problems": problems},
            )

    def _record_transition(
        self,
        capability_id: str,
        from_state: LifecycleState | None,
        to_state: LifecycleState,
        actor: str,
        reason: str,
    ) -> None:
        self.db.execute(
            """INSERT INTO capability_events
               (capability_id, from_state, to_state, actor, reason, at)
               VALUES (?,?,?,?,?,?)""",
            (
                capability_id,
                from_state.value if from_state else None,
                to_state.value,
                actor,
                reason,
                utcnow().isoformat(),
            ),
        )

    def history(self, capability_id: str) -> list[dict]:
        return self.db.query(
            "SELECT * FROM capability_events WHERE capability_id = ? ORDER BY id",
            (capability_id,),
        )

    @staticmethod
    def _row_to_record(row: dict) -> CapabilityRecord:
        return CapabilityRecord(
            manifest=CapabilityManifest.model_validate(loads(row["manifest_json"], {})),
            lifecycle_state=LifecycleState(row["lifecycle_state"]),
            health_status=row["health_status"],
            digest=row["digest"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )
