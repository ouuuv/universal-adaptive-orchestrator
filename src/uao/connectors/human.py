"""Human-in-the-loop connector.

A capability of kind ``human`` represents an approval or review step. Invoking
it returns ``needs_approval``; the workflow engine materialises the approval
record and pauses the task until a decision is recorded.
"""

from __future__ import annotations

from typing import Any

from ..models import Envelope
from .base import Connector, InvocationContext


class HumanConnector(Connector):
    protocol = "human"

    def health(self) -> str:
        return "healthy"

    def invoke(
        self, operation: str, payload: dict[str, Any], context: InvocationContext
    ) -> Envelope:
        entrypoint = self.manifest.entrypoint or {}
        prompt = payload.get("prompt") or entrypoint.get("prompt") or f"Approve {operation}"
        assignee = entrypoint.get("assignee", "reviewer")
        return self._envelope(
            status="needs_approval",
            output={"prompt": prompt, "assignee": assignee, "operation": operation},
            usage={"calls": 1},
        )
