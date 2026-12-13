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


def _stepper(payload: dict[str, Any], connector: "BuiltinConnector", context: InvocationContext) -> dict[str, Any]:
    """Long-running, checkpointed, cooperatively stoppable work.

    Resumes from ``context.metadata['checkpoint']['step']`` when present, calls
    ``context.metadata['on_checkpoint']`` after every step and stops at a safe
    point when ``context.metadata['should_stop']()`` returns True.
    """
    steps = max(0, min(int(payload.get("steps", 5)), 10000))
    step_seconds = max(0.0, min(float(payload.get("step_seconds", 0.05)), 5.0))
    checkpoint = context.metadata.get("checkpoint") or {}
    start = int(checkpoint.get("step", 0))
    on_checkpoint = context.metadata.get("on_checkpoint")
    should_stop = context.metadata.get("should_stop")
    done = start
    for index in range(start, steps):
        if should_stop is not None and should_stop():
            raise ConnectorError(
                f"safe stop at step {index}",
                category=ErrorCategory.CANCELED,
                retryable=True,
                detail={"safe_stop": True, "step": index},
            )
        time.sleep(step_seconds)
        done = index + 1
        if on_checkpoint is not None:
            on_checkpoint({"step": done})
    return {"steps_done": done, "resumed_from": start}


def _effect_post(payload: dict[str, Any], connector: "BuiltinConnector", context: InvocationContext) -> dict[str, Any]:
    """Non-idempotent side effect: POST to the manifest's configured endpoint.

    The target comes from the (admin-approved) manifest, never from task input,
    and every request carries the task's idempotency key.
    """
    import requests

    endpoint = connector.manifest.endpoint
    if not endpoint:
        raise ConnectorError("effect capability has no endpoint", category=ErrorCategory.INVALID_INPUT)
    from ..security.egress import check_egress

    check_egress(endpoint)
    response = requests.post(
        endpoint.rstrip("/") + "/effects",
        json={"key": context.idempotency_key, "data": payload.get("data")},
        headers={"Idempotency-Key": context.idempotency_key, "traceparent": context.metadata.get("traceparent", "")},
        timeout=context.timeout_seconds,
        allow_redirects=False,
    )
    if response.status_code >= 500:
        raise ConnectorError("effect endpoint unavailable", category=ErrorCategory.TRANSIENT_UNAVAILABLE, retryable=True)
    if response.status_code >= 300:
        raise ConnectorError(f"effect rejected: {response.status_code}", category=ErrorCategory.PERMANENT_FAILURE)
    return {"applied": True, "receipt": response.json().get("receipt")}


def _effect_status(payload: dict[str, Any], connector: "BuiltinConnector", context: InvocationContext) -> dict[str, Any]:
    """Read-only reconcile operation for ``_effect_post``."""
    import requests

    endpoint = connector.manifest.endpoint
    if not endpoint:
        raise ConnectorError("effect capability has no endpoint", category=ErrorCategory.INVALID_INPUT)
    from ..security.egress import check_egress

    check_egress(endpoint)
    response = requests.get(
        endpoint.rstrip("/") + "/effects/" + context.idempotency_key, timeout=context.timeout_seconds,
        allow_redirects=False,
    )
    if response.status_code == 404:
        return {"applied": False}
    if response.status_code >= 300:
        raise ConnectorError("effect status unavailable", category=ErrorCategory.TRANSIENT_UNAVAILABLE, retryable=True)
    return {"applied": True, "receipt": response.json().get("receipt")}


CONTEXT_BUILTINS: dict[str, dict[str, Callable[..., dict[str, Any]]]] = {
    "uao.builtin.stepper": {"run": _stepper},
    "uao.builtin.effect": {"post": _effect_post, "status": _effect_status},
}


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

    def _builtin_key(self) -> str:
        """Implementation key: ``entrypoint.builtin`` if set, else the capability id."""
        entry = self.manifest.entrypoint or {}
        return str(entry.get("builtin") or self.manifest.capability_id)

    def health(self) -> str:
        key = self._builtin_key()
        known = key in BUILTINS or key in CONTEXT_BUILTINS
        return "healthy" if known else "unhealthy"

    def invoke(
        self, operation: str, payload: dict[str, Any], context: InvocationContext
    ) -> Envelope:
        ctx_ops = CONTEXT_BUILTINS.get(self._builtin_key())
        if ctx_ops is not None:
            ctx_func = ctx_ops.get(operation)
            if ctx_func is None:
                raise ConnectorError(
                    f"unsupported operation {operation}", category=ErrorCategory.UNSUPPORTED_OPERATION
                )
            started = time.perf_counter()
            output = ctx_func(payload, self, context)
            self._usage = {"duration_ms": round((time.perf_counter() - started) * 1000, 3), "calls": 1}
            return self._envelope(
                status="succeeded",
                output=output,
                usage=self._usage,
                provenance={"protocol": self.protocol, "capability_id": self.manifest.capability_id,
                            "operation": operation, "input_digest": _digest(payload)},
            )
        ops = BUILTINS.get(self._builtin_key())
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
