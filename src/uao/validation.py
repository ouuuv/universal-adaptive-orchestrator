"""Validation Engine.

Validates structured inputs and outputs against JSON Schema and assigns a trust
label. A syntactically complete result is not automatically a trusted result
(UAO-DOC-05 section 7.3).

UAO-P06-111: every execution path (single-node delegation, distributed worker,
importer isolation test) enforces the operation contract through
``check_operation_input`` *before* the connector is invoked, and
``check_operation_output`` on every successful output. A wrong input therefore
fails with INVALID_INPUT before any external effect can happen.

Schemas are applied with an empty ``referencing.Registry``: a remote ``$ref`` is
never fetched (no network request, no SSRF), it is an unresolvable reference.
A declared schema that is not a valid JSON Schema, or that cannot be applied
(unresolvable ``$ref``, ``$ref`` cycle), is reported as a contract error and
never crashes the caller.
"""

from __future__ import annotations

from typing import Any

import jsonschema
import referencing
import referencing.exceptions

from .models import TrustLabel


class SchemaUnusable(Exception):
    """The declared schema is not a valid JSON Schema or cannot be applied."""


def _validator_for(schema: Any) -> Any:
    cls = (jsonschema.validators.validator_for(schema, default=jsonschema.Draft202012Validator)
           if isinstance(schema, dict) and isinstance(schema.get("$schema"), str)
           else jsonschema.Draft202012Validator)
    try:
        cls.check_schema(schema)
    except jsonschema.SchemaError as exc:
        raise SchemaUnusable(f"not a valid JSON Schema: {exc.message}"[:300]) from exc
    # empty registry: no retriever, so a remote $ref is never fetched
    return cls(schema, registry=referencing.Registry())


def schema_errors(payload: Any, schema: Any) -> list[str]:
    """Return the validation errors of ``payload`` against ``schema``.

    An absent or empty schema (``None`` or ``{}``) means "no constraints". Raises
    :class:`SchemaUnusable` when the schema itself is unusable.
    """
    if schema is None or (isinstance(schema, dict) and not schema):
        return []
    validator = _validator_for(schema)
    try:
        errors = sorted(validator.iter_errors(payload), key=lambda e: [str(p) for p in e.absolute_path])
    except referencing.exceptions.Unresolvable as exc:
        raise SchemaUnusable(f"unresolvable $ref: {exc}"[:300]) from exc
    except RecursionError as exc:
        raise SchemaUnusable("recursion limit reached ($ref cycle or document nested too deeply)") from exc
    except (TypeError, AttributeError, OverflowError) as exc:
        raise SchemaUnusable(f"schema could not be applied: {type(exc).__name__}: {exc}"[:300]) from exc
    return [f"{'/'.join(str(p) for p in e.absolute_path) or '<root>'}: {e.message}" for e in errors]


def _find_operation(manifest: Any, name: str) -> Any | None:
    for operation in getattr(manifest, "operations", None) or []:
        if operation.name == name:
            return operation
    return None


def check_operation_input(manifest: Any, operation: str, payload: Any) -> None:
    """Raise ValidationError (INVALID_INPUT) unless ``payload`` matches the declared input_schema.

    An operation the manifest does not declare is left to the connector, which
    reports UNSUPPORTED_OPERATION as before.
    """
    from .errors import ValidationError

    op = _find_operation(manifest, operation)
    if op is None:
        return
    try:
        errors = schema_errors(payload, op.input_schema)
    except SchemaUnusable as exc:
        raise ValidationError(f"operation {operation}: declared input_schema is unusable: {exc}",
                              detail={"errors": [str(exc)], "schema": "input"}) from exc
    if errors:
        raise ValidationError(f"operation {operation}: input does not match input_schema",
                              detail={"errors": errors, "schema": "input"})


def check_operation_output(manifest: Any, operation: str, payload: Any) -> list[str]:
    """Return the errors of a successful output against the declared output_schema (empty when valid).

    An unusable output_schema is itself an error (the output cannot be validated, so it is not accepted).
    """
    op = _find_operation(manifest, operation)
    if op is None:
        return []
    try:
        return schema_errors(payload, op.output_schema)
    except SchemaUnusable as exc:
        return [f"declared output_schema is unusable: {exc}"]


class ValidationEngine:
    def validate(self, payload: Any, schema: dict[str, Any] | None) -> tuple[bool, list[str]]:
        try:
            errors = schema_errors(payload, schema)
        except SchemaUnusable as exc:
            return False, [f"schema is unusable: {exc}"]
        return (not errors), errors

    def validate_input(self, payload: Any, schema: dict[str, Any] | None) -> None:
        ok, errors = self.validate(payload, schema)
        if not ok:
            from .errors import ValidationError

            raise ValidationError("input does not match schema", detail={"errors": errors})

    def validate_output(self, payload: Any, schema: dict[str, Any] | None) -> tuple[bool, list[str]]:
        return self.validate(payload, schema)

    @staticmethod
    def trust_for(ok: bool) -> TrustLabel:
        return TrustLabel.VALIDATED if ok else TrustLabel.REJECTED
