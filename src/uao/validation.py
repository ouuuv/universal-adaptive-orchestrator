"""Validation Engine.

Validates structured inputs and outputs against JSON Schema and assigns a trust
label. A syntactically complete result is not automatically a trusted result
(UAO-DOC-05 section 7.3).
"""

from __future__ import annotations

from typing import Any

import jsonschema

from .models import TrustLabel


class ValidationEngine:
    def validate(self, payload: Any, schema: dict[str, Any] | None) -> tuple[bool, list[str]]:
        if not schema:
            return True, []
        validator = jsonschema.Draft202012Validator(schema)
        errors = sorted(validator.iter_errors(payload), key=lambda e: list(e.absolute_path))
        if not errors:
            return True, []
        messages = []
        for error in errors:
            location = "/".join(str(part) for part in error.absolute_path) or "<root>"
            messages.append(f"{location}: {error.message}")
        return False, messages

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
