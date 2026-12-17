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
import referencing
import referencing.exceptions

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
    # PR #49 review MEDIUM-2: only an absent schema means "no constraints". A present schema is used as given, so
    # the boolean schema false (reject everything) is not turned into accept-all by `or {}`; 0, "" and [] are not
    # JSON Schemas and are rejected by check_schema below.
    schema = payload["schema"] if "schema" in payload else {}
    # PR #50 review LOW: honour a declared "$schema" (for example draft-07) instead of always using 2020-12.
    # An unknown or absent "$schema" falls back to 2020-12. Non-dict values go straight to check_schema.
    # PR #50 re-review MEDIUM-1: only a string "$schema" is looked up; [] or {} (unhashable) and 5 used to crash
    # validator_for, so any other value goes to the 2020-12 check_schema, which rejects it as INVALID_INPUT.
    cls = (jsonschema.validators.validator_for(schema, default=jsonschema.Draft202012Validator)
           if isinstance(schema, dict) and isinstance(schema.get("$schema"), str)
           else jsonschema.Draft202012Validator)
    try:
        cls.check_schema(schema)
    except jsonschema.SchemaError as exc:
        # review F12: an invalid schema such as {"type": 5} used to crash with TypeError inside iter_errors
        raise ConnectorError(f"schema is not a valid JSON Schema: {exc.message}"[:300],
                             category=ErrorCategory.INVALID_INPUT) from exc
    # PR #50 review HIGH (SSRF): without registry= jsonschema uses its default registry, whose retriever calls
    # urlopen on any remote $ref. An empty referencing.Registry has no retriever, so a remote $ref is never
    # fetched and becomes Unresolvable; the bundled metaschemas are still resolved by the specification.
    validator = cls(schema, registry=referencing.Registry())
    try:
        errors = [f"{'/'.join(map(str, e.absolute_path)) or '<root>'}: {e.message}"
                  for e in validator.iter_errors(document)]
    except referencing.exceptions.Unresolvable as exc:
        # PR #49 review MEDIUM-1: a dangling or remote $ref passes check_schema and fails only while validating.
        raise ConnectorError(f"schema has an unresolvable $ref: {exc}"[:300],
                             category=ErrorCategory.INVALID_INPUT) from exc
    except RecursionError as exc:
        # PR #50 review MEDIUM: {"$ref": "#"} passes check_schema and recurses without end; a legitimately
        # recursive schema applied to a very deeply nested document ends the same way, so the message names both.
        raise ConnectorError("schema could not be applied: recursion limit reached ($ref cycle or document nested "
                             "too deeply)", category=ErrorCategory.INVALID_INPUT) from exc
    except (TypeError, AttributeError, OverflowError) as exc:
        # PR #50 reviews: a schema that passed check_schema can still fail while it is applied, for example a $ref to
        # a number ({"minimum": 5, "$ref": "#/minimum"}: TypeError), to a string or list ({"$ref": "#/required"}:
        # AttributeError), or multipleOf 0.1 against 10**400 (OverflowError). Only iter_errors on the caller's
        # schema and document is covered here, and the cause stays chained.
        raise ConnectorError(f"schema could not be applied: {type(exc).__name__}: {exc}"[:300],
                             category=ErrorCategory.INVALID_INPUT) from exc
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


def _ot_call(connector: "BuiltinConnector", context: InvocationContext, method: str, path: str,
             body: dict[str, Any] | None = None) -> Any:
    """Call the site's OT gateway named by the (admin-approved) manifest endpoint.

    The gateway token is read on the worker from the environment variable named by
    ``entrypoint.auth_profile``; it is never stored in the manifest or the control plane.
    """
    import os

    import requests

    from ..security.egress import check_egress

    endpoint = connector.manifest.endpoint
    if not endpoint:
        raise ConnectorError("OT capability has no gateway endpoint", category=ErrorCategory.INVALID_INPUT)
    check_egress(endpoint)
    profile = str((connector.manifest.entrypoint or {}).get("auth_profile") or "UAO_OT_GATEWAY_TOKEN")
    token = os.environ.get(profile)
    if not token:
        raise ConnectorError(f"OT gateway credential {profile} is not configured on this node",
                             category=ErrorCategory.AUTHENTICATION)
    try:
        response = requests.request(method, endpoint.rstrip("/") + path, json=body, timeout=context.timeout_seconds,
                                    headers={"Authorization": f"Bearer {token}",
                                             "traceparent": context.metadata.get("traceparent", "")},
                                    allow_redirects=False)
    except requests.RequestException as exc:
        raise ConnectorError(f"OT gateway unreachable: {exc}", category=ErrorCategory.TRANSIENT_UNAVAILABLE,
                             retryable=True) from exc
    if response.status_code >= 500:
        raise ConnectorError("OT gateway error", category=ErrorCategory.TRANSIENT_UNAVAILABLE, retryable=True)
    if response.status_code >= 300:
        try:
            err = response.json().get("error", {})
        except ValueError:
            err = {}
        category = {401: ErrorCategory.AUTHENTICATION, 403: ErrorCategory.SECURITY_BLOCK,
                    422: ErrorCategory.INVALID_INPUT, 429: ErrorCategory.RATE_LIMITED}.get(
            response.status_code, ErrorCategory.PERMANENT_FAILURE)
        raise ConnectorError(f"OT gateway refused: {err.get('code', response.status_code)}", category=category,
                             detail={"code": err.get("code"), "message": err.get("message")})
    return response.json()


def _ot_read(payload: dict[str, Any], connector: "BuiltinConnector", context: InvocationContext) -> dict[str, Any]:
    res = _ot_call(connector, context, "POST", "/ot/v1/read", {"tags": payload.get("tags")})
    # template-friendly view: workflow templates address path segments without dots
    res["flat"] = {t.replace(".", "_"): v.get("value") for t, v in (res.get("values") or {}).items()}
    return res


def _ot_write(payload: dict[str, Any], connector: "BuiltinConnector", context: InvocationContext) -> dict[str, Any]:
    approval = payload.get("approval_ref") or context.metadata.get("approval_id")
    return _ot_call(connector, context, "POST", "/ot/v1/write",
                    {"tag": payload.get("tag"), "value": payload.get("value"), "reason": payload.get("reason", ""),
                     "request_id": context.idempotency_key, "approval_ref": approval,
                     "approval_grant": context.metadata.get("approval_grant")})


def _ot_write_status(payload: dict[str, Any], connector: "BuiltinConnector",
                     context: InvocationContext) -> dict[str, Any]:
    from urllib.parse import quote

    res = _ot_call(connector, context, "GET", "/ot/v1/writes/" + quote(context.idempotency_key, safe=""))
    return {"applied": bool(res.get("applied")), "result": res.get("result")}


CONTEXT_BUILTINS: dict[str, dict[str, Callable[..., dict[str, Any]]]] = {
    "uao.builtin.stepper": {"run": _stepper},
    "uao.builtin.effect": {"post": _effect_post, "status": _effect_status},
    "uao.builtin.ot-gateway": {"read_tags": _ot_read, "write_setpoint": _ot_write, "write_status": _ot_write_status},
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
