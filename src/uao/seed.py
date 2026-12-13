"""Built-in capability catalogue.

These manifests describe the reference tools shipped with UAO. They are
registered and activated on first boot so a fresh install can run a real
multi-capability workflow immediately.
"""

from __future__ import annotations

from typing import Any

from .models import LifecycleState

_DIGEST = "sha256:builtin-reference-v1"


def _manifest(
    capability_id: str,
    name: str,
    description: str,
    kind: str,
    operations: list[dict[str, Any]],
    *,
    tags: list[str] | None = None,
    risk: str = "low",
    protocol: str = "builtin",
    entrypoint: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "manifest_version": "1.0",
        "capability_id": capability_id,
        "name": name,
        "description": description,
        "kind": kind,
        "version": "1.0.0",
        "publisher": "UAO Reference",
        "source": {"type": "internal", "digest": _DIGEST},
        "protocol": protocol,
        "entrypoint": entrypoint,
        "operations": operations,
        "permissions": {"filesystem": [], "network": "deny", "secrets": []},
        "resource_limits": {"cpu": "1", "memory_mb": 128, "max_output_bytes": 1048576},
        "risk_class": risk,
        "license": "Apache-2.0",
        "owner": "uao-core",
        "provenance": {"source_digest": _DIGEST, "builder": "uao-bootstrap"},
        "tags": tags or [],
    }


BUILTIN_MANIFESTS: list[dict[str, Any]] = [
    _manifest(
        "uao.builtin.text-normalizer",
        "Text Normalizer",
        "Collapses whitespace and optionally lowercases text.",
        "tool",
        [
            {
                "name": "normalize",
                "input_schema": {
                    "type": "object",
                    "required": ["text"],
                    "properties": {
                        "text": {"type": "string"},
                        "collapse_whitespace": {"type": "boolean"},
                        "lowercase": {"type": "boolean"},
                    },
                },
                "output_schema": {
                    "type": "object",
                    "required": ["normalized_text", "length"],
                    "properties": {
                        "normalized_text": {"type": "string"},
                        "length": {"type": "integer"},
                    },
                },
                "idempotent": True,
                "timeout_seconds": 5,
            }
        ],
        tags=["text", "normalize", "clean"],
    ),
    _manifest(
        "uao.builtin.word-counter",
        "Word Counter",
        "Counts words, characters and unique words in a text.",
        "tool",
        [
            {
                "name": "count",
                "input_schema": {
                    "type": "object",
                    "required": ["text"],
                    "properties": {"text": {"type": "string"}},
                },
                "output_schema": {
                    "type": "object",
                    "required": ["words", "characters", "unique_words"],
                    "properties": {
                        "words": {"type": "integer"},
                        "characters": {"type": "integer"},
                        "unique_words": {"type": "integer"},
                    },
                },
                "idempotent": True,
                "timeout_seconds": 5,
            }
        ],
        tags=["text", "count", "words", "statistics"],
    ),
    _manifest(
        "uao.builtin.json-validator",
        "JSON Validator",
        "Validates a JSON document against a JSON Schema.",
        "tool",
        [
            {
                "name": "validate",
                "input_schema": {
                    "type": "object",
                    "required": ["document", "schema"],
                    "properties": {"document": {}, "schema": {"type": "object"}},
                },
                "output_schema": {
                    "type": "object",
                    "required": ["valid", "errors"],
                    "properties": {
                        "valid": {"type": "boolean"},
                        "errors": {"type": "array", "items": {"type": "string"}},
                    },
                },
                "idempotent": True,
                "timeout_seconds": 5,
            }
        ],
        tags=["json", "validate", "schema"],
    ),
    _manifest(
        "uao.builtin.uppercase",
        "Uppercase",
        "Transforms text to upper case.",
        "tool",
        [
            {
                "name": "transform",
                "input_schema": {
                    "type": "object",
                    "required": ["text"],
                    "properties": {"text": {"type": "string"}},
                },
                "output_schema": {
                    "type": "object",
                    "required": ["text"],
                    "properties": {"text": {"type": "string"}},
                },
                "idempotent": True,
                "timeout_seconds": 5,
            }
        ],
        tags=["text", "uppercase", "transform"],
    ),
    _manifest(
        "uao.builtin.failing-tool",
        "Failing Tool",
        "Always fails with a retryable error; used to exercise retry policy.",
        "tool",
        [
            {
                "name": "fail",
                "input_schema": {
                    "type": "object",
                    "properties": {"message": {"type": "string"}},
                },
                "output_schema": {"type": "object"},
                "idempotent": False,
                "timeout_seconds": 5,
            }
        ],
        tags=["test", "failure", "retry"],
        risk="medium",
    ),
    _manifest(
        "uao.builtin.slow-tool",
        "Slow Tool",
        "Sleeps for a bounded duration; used to exercise timeouts.",
        "tool",
        [
            {
                "name": "sleep",
                "input_schema": {
                    "type": "object",
                    "properties": {"seconds": {"type": "number"}},
                },
                "output_schema": {
                    "type": "object",
                    "required": ["slept"],
                    "properties": {"slept": {"type": "number"}},
                },
                "idempotent": True,
                "timeout_seconds": 10,
            }
        ],
        tags=["test", "timeout", "slow"],
        risk="medium",
    ),
    _manifest(
        "uao.builtin.human-review",
        "Human Review",
        "Pauses the workflow until a human approves the step.",
        "human",
        [
            {
                "name": "review",
                "input_schema": {
                    "type": "object",
                    "properties": {"prompt": {"type": "string"}},
                },
                "output_schema": {
                    "type": "object",
                    "required": ["prompt", "assignee", "operation"],
                    "properties": {
                        "prompt": {"type": "string"},
                        "assignee": {"type": "string"},
                        "operation": {"type": "string"},
                    },
                },
                "idempotent": False,
                "timeout_seconds": 5,
            }
        ],
        tags=["human", "approval", "review"],
        risk="medium",
        protocol="human",
        entrypoint={"assignee": "reviewer", "prompt": "Review this step"},
    ),
]


def seed_builtins(uao: Any) -> list[str]:
    """Register and activate every built-in capability that is not present."""
    activated: list[str] = []
    for data in BUILTIN_MANIFESTS:
        capability_id = data["capability_id"]
        if uao.registry.exists(capability_id):
            continue
        manifest = uao.registry.load_manifest(data)
        uao.registry.register(manifest, actor="bootstrap", state=LifecycleState.DISCOVERED)
        connector = uao.connectors.create(manifest)
        uao.registry.set_health(capability_id, connector.health())
        for _ in range(5):
            uao.registry.advance(capability_id, actor="bootstrap")
        activated.append(capability_id)
    return activated
