"""Additional reference capabilities used by the distributed runtime."""

from __future__ import annotations

from typing import Any

_DIGEST = "sha256:builtin-reference-v1"


def _base(capability_id: str, name: str, description: str, operations: list[dict[str, Any]],
          **extra: Any) -> dict[str, Any]:
    manifest = {
        "manifest_version": "1.0", "capability_id": capability_id, "name": name, "description": description,
        "kind": "tool", "version": "1.0.0", "publisher": "UAO Reference",
        "source": {"type": "internal", "digest": _DIGEST}, "protocol": "builtin", "operations": operations,
        "permissions": {"filesystem": [], "network": "deny", "secrets": []},
        "resource_limits": {"cpu": "1", "memory_mb": 128}, "risk_class": "low", "license": "Apache-2.0",
        "owner": "uao-core", "provenance": {"source_digest": _DIGEST, "builder": "uao-bootstrap"},
        "tags": ["reference"],
    }
    manifest.update(extra)
    return manifest


EXTRA_BUILTINS: list[dict[str, Any]] = [
    _base(
        "uao.builtin.stepper", "Checkpointed Stepper",
        "Long-running work that checkpoints after every step and stops at safe points.",
        [{"name": "run", "idempotent": True,
          "input_schema": {"type": "object", "properties": {"steps": {"type": "integer"},
                                                            "step_seconds": {"type": "number"}}},
          "output_schema": {"type": "object"}}],
        tags=["reference", "long-running", "checkpoint"],
    ),
]


def effect_manifest(capability_id: str, endpoint: str, *, with_reconcile: bool = True) -> dict[str, Any]:
    """Manifest for a non-idempotent HTTP side effect (POST <endpoint>/effects)."""
    ops: list[dict[str, Any]] = [
        {"name": "post", "idempotent": False, "input_schema": {"type": "object"}, "output_schema": {"type": "object"},
         "reconcile_operation": "status" if with_reconcile else None},
    ]
    if with_reconcile:
        ops.append({"name": "status", "idempotent": True, "input_schema": {"type": "object"},
                    "output_schema": {"type": "object"}})
    return _base(
        capability_id, "HTTP Side Effect", "Applies a non-idempotent side effect at an approved endpoint.", ops,
        endpoint=endpoint, entrypoint={"builtin": "uao.builtin.effect"},
        permissions={"filesystem": [], "network": "allowlist", "secrets": []}, risk_class="medium",
        tags=["reference", "side-effect"],
    )
