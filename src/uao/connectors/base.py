"""Connector SDK base contract.

Every connector translates a capability's native interface into the internal
contract: discover / validate_config / health / invoke / cancel / get_status /
close / get_usage (UAO-DOC-04 section 6).
"""

from __future__ import annotations

import os
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

from ..config import Settings
from ..models import CapabilityManifest, Envelope


@dataclass
class InvocationContext:
    task_id: str
    workflow_id: str
    trace_id: str
    tenant_id: str = "default"
    actor: str = "system"
    idempotency_key: str = ""
    timeout_seconds: int = 30
    autonomy: str = "supervised"
    metadata: dict[str, Any] = field(default_factory=dict)


class Connector(ABC):
    protocol: str = "abstract"

    def __init__(self, manifest: CapabilityManifest, settings: Settings) -> None:
        self.manifest = manifest
        self.settings = settings
        self._usage: dict[str, Any] = {}

    def discover(self) -> dict[str, Any]:
        return {
            "capability_id": self.manifest.capability_id,
            "version": self.manifest.version,
            "protocol": self.protocol,
            "operations": [op.name for op in self.manifest.operations],
        }

    def validate_config(self) -> list[str]:
        return []

    def health(self) -> str:
        return "unknown"

    @abstractmethod
    def invoke(
        self, operation: str, payload: dict[str, Any], context: InvocationContext
    ) -> Envelope:
        raise NotImplementedError

    def cancel(self, execution_id: str) -> bool:
        return False

    def get_status(self, execution_id: str) -> dict[str, Any]:
        return {"execution_id": execution_id, "status": "unknown"}

    def close(self) -> None:
        return None

    def get_usage(self) -> dict[str, Any]:
        return dict(self._usage)

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def resolve_command(command: list[str]) -> list[str]:
        """Make relative script paths absolute before changing working dir."""
        resolved: list[str] = []
        for arg in command:
            if isinstance(arg, str) and ("/" in arg or arg.endswith(".py")) and os.path.exists(arg):
                resolved.append(os.path.abspath(arg))
            else:
                resolved.append(arg)
        return resolved

    def _envelope(self, **kwargs: Any) -> Envelope:
        provenance = {
            "protocol": self.protocol,
            "source": self.manifest.source.model_dump(mode="json"),
            "digest": (self.manifest.provenance or {}).get("source_digest", ""),
        }
        provenance.update(kwargs.pop("provenance", None) or {})
        return Envelope(
            capability_id=self.manifest.capability_id,
            capability_version=self.manifest.version,
            provenance=provenance,
            **kwargs,
        )
