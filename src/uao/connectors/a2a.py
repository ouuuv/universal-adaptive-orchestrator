"""A2A connector (Agent2Agent).

Discovers a remote agent through its Agent Card and sends a task message over
JSON-RPC. The card URL defaults to ``<endpoint>/.well-known/agent.json``.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

import requests

from ..errors import ConnectorError, ErrorCategory, TimeoutError_
from ..models import Envelope
from ..observability import redact
from .base import Connector, InvocationContext


class A2AConnector(Connector):
    protocol = "a2a"

    def _card_url(self) -> str:
        endpoint = (self.manifest.endpoint or "").rstrip("/")
        if not endpoint:
            raise ConnectorError("endpoint is required", category=ErrorCategory.PERMANENT_FAILURE)
        if endpoint.endswith(".json"):
            return endpoint
        return endpoint + "/.well-known/agent.json"

    def fetch_card(self, timeout: int = 10) -> dict[str, Any]:
        try:
            response = requests.get(self._card_url(), timeout=timeout)
            response.raise_for_status()
            return response.json()
        except requests.RequestException as exc:
            raise ConnectorError(
                f"failed to fetch agent card: {exc}",
                category=ErrorCategory.TRANSIENT_UNAVAILABLE,
            ) from exc
        except ValueError as exc:
            raise ConnectorError(
                "agent card was not JSON", category=ErrorCategory.OUTPUT_INVALID
            ) from exc

    def invoke(
        self, operation: str, payload: dict[str, Any], context: InvocationContext
    ) -> Envelope:
        card = self.fetch_card()
        rpc_url = card.get("url") or self.manifest.endpoint
        message = {
            "role": "user",
            "messageId": uuid.uuid4().hex,
            "parts": [
                {
                    "kind": "text",
                    "text": json.dumps({"operation": operation, "input": payload}),
                }
            ],
        }
        body = {
            "jsonrpc": "2.0",
            "id": uuid.uuid4().hex,
            "method": "message/send",
            "params": {"message": message},
        }
        try:
            response = requests.post(rpc_url, json=body, timeout=context.timeout_seconds)
        except requests.Timeout as exc:
            raise TimeoutError_(f"A2A request timed out after {context.timeout_seconds}s") from exc
        except requests.RequestException as exc:
            raise ConnectorError(
                f"A2A request failed: {exc}", category=ErrorCategory.TRANSIENT_UNAVAILABLE
            ) from exc
        if response.status_code >= 400:
            raise ConnectorError(
                f"A2A HTTP {response.status_code}",
                category=ErrorCategory.TRANSIENT_UNAVAILABLE
                if response.status_code >= 500
                else ErrorCategory.PERMANENT_FAILURE,
                detail={"body": redact(response.text[:500])},
            )
        data = response.json()
        if "error" in data:
            raise ConnectorError(
                f"A2A error: {data['error']}", category=ErrorCategory.PERMANENT_FAILURE
            )
        result = data.get("result", {})
        output = self._extract(result)
        return self._envelope(
            status="succeeded",
            output=output,
            usage={"calls": 1},
            provenance={"operation": operation, "agent": card.get("name", "")},
        )

    @staticmethod
    def _extract(result: dict[str, Any]) -> Any:
        artifacts = result.get("artifacts")
        if artifacts:
            parts = []
            for artifact in artifacts:
                for part in artifact.get("parts", []):
                    if part.get("kind") == "text":
                        parts.append(part.get("text", ""))
            joined = "\n".join(parts)
            try:
                return json.loads(joined)
            except (json.JSONDecodeError, TypeError):
                return {"text": joined}
        return result

    def health(self) -> str:
        try:
            self.fetch_card(timeout=5)
            return "healthy"
        except ConnectorError:
            return "unhealthy"
