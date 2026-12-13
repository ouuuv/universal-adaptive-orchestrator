"""HTTP / REST connector.

Calls a declared endpoint with a JSON envelope. Credentials are resolved from
an environment variable named by ``entrypoint.auth_profile``; raw secrets are
never stored in the manifest (UAO-DOC-04 section 3).
"""

from __future__ import annotations

import os
import re
from typing import Any
from urllib.parse import quote

import requests

from ..errors import ConnectorError, ErrorCategory, TimeoutError_
from ..models import Envelope
from ..observability import redact
from .base import Connector, InvocationContext

_STATUS_MAP = {
    400: ErrorCategory.INVALID_INPUT,
    401: ErrorCategory.AUTHENTICATION,
    403: ErrorCategory.AUTHORIZATION,
    404: ErrorCategory.UNSUPPORTED_OPERATION,
    409: ErrorCategory.PERMANENT_FAILURE,
    422: ErrorCategory.INVALID_INPUT,
    429: ErrorCategory.RATE_LIMITED,
}


_PLACEHOLDER = re.compile(r"\{([A-Za-z0-9_]+)\}")


def _render_path(template: str, payload: dict[str, Any], context: InvocationContext) -> str:
    def sub(m: re.Match) -> str:
        name = m.group(1)
        value = context.idempotency_key if name == "idempotency_key" else payload.get(name)
        if value is None:
            raise ConnectorError(f"missing path parameter {name}", category=ErrorCategory.INVALID_INPUT)
        return quote(str(value), safe="")

    return _PLACEHOLDER.sub(sub, template)


class HttpConnector(Connector):
    protocol = "http"

    def _config(self) -> dict[str, Any]:
        return self.manifest.entrypoint or {}

    def validate_config(self) -> list[str]:
        problems = []
        if not self.manifest.endpoint:
            problems.append("endpoint is required")
        return problems

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        headers.update(self._config().get("headers", {}))
        profile = self._config().get("auth_profile")
        if profile:
            token = os.environ.get(profile)
            if token:
                headers.setdefault("Authorization", f"Bearer {token}")
        return headers

    def invoke(
        self, operation: str, payload: dict[str, Any], context: InvocationContext
    ) -> Envelope:
        if not self.manifest.endpoint:
            raise ConnectorError("endpoint is required", category=ErrorCategory.PERMANENT_FAILURE)
        config = self._config()
        route = (config.get("routes") or {}).get(operation)
        headers = self._headers()
        if route is not None:
            # REST/OpenAPI-style route: {method, path with {placeholders}}; the raw input is the JSON body.
            method = str(route.get("method", "POST")).upper()
            path = _render_path(str(route.get("path", "")), payload, context)
            body: Any = payload if method in ("POST", "PUT", "PATCH") else None
            headers["Idempotency-Key"] = context.idempotency_key
            if context.metadata.get("traceparent"):
                headers["traceparent"] = context.metadata["traceparent"]
        else:
            method = str(config.get("method", "POST")).upper()
            path = str(config.get("path", ""))
            body = {"operation": operation, "input": payload, "idempotency_key": context.idempotency_key}
        url = self.manifest.endpoint.rstrip("/") + path
        if os.environ.get("UAO_EGRESS_ENFORCE") == "1":
            from ..security.egress import check_egress

            check_egress(url)
        try:
            response = requests.request(
                method,
                url,
                json=body,
                headers=headers,
                timeout=context.timeout_seconds,
                allow_redirects=False,
            )
        except requests.Timeout as exc:
            raise TimeoutError_(f"HTTP request timed out after {context.timeout_seconds}s") from exc
        except requests.RequestException as exc:
            raise ConnectorError(
                f"HTTP request failed: {exc}",
                category=ErrorCategory.TRANSIENT_UNAVAILABLE,
            ) from exc

        if route is not None and response.status_code == 404 and route.get("not_found") == "absent":
            # reconcile lookups: "no such record" means the effect was not applied
            self._usage = {"calls": 1, "status_code": 404}
            return self._envelope(status="succeeded", output={"applied": False}, usage=self._usage,
                                  provenance={"operation": operation, "status_code": 404})
        if 300 <= response.status_code < 400:
            raise ConnectorError(f"HTTP {response.status_code}: redirects are not followed",
                                 category=ErrorCategory.PERMANENT_FAILURE)
        if response.status_code >= 400:
            category = _STATUS_MAP.get(
                response.status_code,
                ErrorCategory.TRANSIENT_UNAVAILABLE
                if response.status_code >= 500
                else ErrorCategory.PERMANENT_FAILURE,
            )
            raise ConnectorError(
                f"HTTP {response.status_code}",
                category=category,
                detail={"body": redact(response.text[:500])},
            )
        try:
            data = response.json()
        except ValueError as exc:
            raise ConnectorError(
                "response was not JSON",
                category=ErrorCategory.OUTPUT_INVALID,
                detail={"body": redact(response.text[:500])},
            ) from exc
        output = data.get("output", data) if isinstance(data, dict) else data
        self._usage = {"calls": 1, "status_code": response.status_code}
        return self._envelope(
            status="succeeded",
            output=output,
            usage=self._usage,
            provenance={"operation": operation, "status_code": response.status_code},
        )

    def health(self) -> str:
        if not self.manifest.endpoint:
            return "unhealthy"
        try:
            response = requests.get(self.manifest.endpoint, timeout=5)
            return "healthy" if response.status_code < 500 else "degraded"
        except requests.RequestException:
            return "unhealthy"
