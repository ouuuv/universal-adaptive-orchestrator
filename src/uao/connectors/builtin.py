"""Built-in reference connector.

Implements a small set of deterministic tools so the platform is useful and
testable without any external service. These are real implementations, not
stubs: text normalisation, word counting, JSON validation and a deliberate
failure tool used to exercise retry/backoff.
"""

from __future__ import annotations

import json
import re
import time
from typing import Any, Callable

import jsonschema

from ..errors import ConnectorError, ErrorCategory
from ..models import Envelope
from .base import Connector, InvocationContext

_WHITESPACE = re.compile(r"\s+")


def _normalize(payload: dict[str, Any]) -> dict[str, Any]:
    text = str(payload.get("text", ""))
    collapse = bool(payload.get("collapse_whitespace", True))
    lowercase = bool(payload.get("lowercase", False))
    result = _WHITESPACE.sub(" ", text).strip() if collapse else text
    if lowercase:
        result = result.lower()
    return {"normalized_text": result, "length": len(result)}


def _count(payload: dict[str, Any]) -> dict[str, Any]:
    text = str(payload.get("text", ""))
    words = [w for w in _WHITESPACE.split(text.strip()) if w]
    return {
        "words": len(words),
        "characters": len(text),
        "unique_words": len({w.lower() for w in words}),
    }


def _validate_json(payload: dict[str, Any]) -> dict[str, Any]:
    document = payload.get("document")
    schema = payload.get("schema") or {}
    validator = jsonschema.Draft202012Validator(schema)
    errors = [f"{'/'.join(map(str, e.absolute_path)) or '<root>'}: {e.message}" for e in validator.iter_errors(document)]
    return {"valid": not errors, "errors": errors}


def _uppercase(payload: dict[str, Any]) -> dict[str, Any]:
    return {"text": str(payload.get("text", "")).upper()}


def _fail(payload: dict[str, Any]) -> dict[str, Any]:
    raise ConnectorError(
        str(payload.get("message", "deliberate failure")),
        category=ErrorCategory.TRANSIENT_UNAVAILABLE,
        retryable=True,
    )


def _sleep(payload: dict[str, Any]) -> dict[str, Any]:
    seconds = min(float(payload.get("seconds", 0.1)), 5.0)
    time.sleep(seconds)
    return {"slept": seconds}


BUILTINS: dict[str, dict[str, Callable[[dict[str, Any]], dict[str, Any]]]] = {
    "uao.builtin.text-normalizer": {"normalize": _normalize},
    "uao.builtin.word-counter": {"count": _count},
    "uao.builtin.json-validator": {"validate": _validate_json},
    "uao.builtin.uppercase": {"transform": _uppercase},
    "uao.builtin.failing-tool": {"fail": _fail},
    "uao.builtin.slow-tool": {"sleep": _sleep},
}


class BuiltinConnector(Connector):
    protocol = "builtin"

    def health(self) -> str:
        return "healthy" if self.manifest.capability_id in BUILTINS else "unhealthy"

    def invoke(
        self, operation: str, payload: dict[str, Any], context: InvocationContext
    ) -> Envelope:
        ops = BUILTINS.get(self.manifest.capability_id)
        if ops is None:
            raise ConnectorError(
                f"unknown builtin capability {self.manifest.capability_id}",
                category=ErrorCategory.UNSUPPORTED_OPERATION,
            )
        func = ops.get(operation)
        if func is None:
            raise ConnectorError(
                f"unsupported operation {operation}",
                category=ErrorCategory.UNSUPPORTED_OPERATION,
            )
        started = time.perf_counter()
        output = func(payload)
        elapsed_ms = round((time.perf_counter() - started) * 1000, 3)
        self._usage = {"duration_ms": elapsed_ms, "calls": 1}
        return self._envelope(
            status="succeeded",
            output=output,
            usage=self._usage,
            provenance={
                "protocol": self.protocol,
                "capability_id": self.manifest.capability_id,
                "operation": operation,
                "input_digest": _digest(payload),
            },
        )


def _digest(payload: dict[str, Any]) -> str:
    import hashlib

    raw = json.dumps(payload, sort_keys=True, default=str).encode()
    return "sha256:" + hashlib.sha256(raw).hexdigest()
