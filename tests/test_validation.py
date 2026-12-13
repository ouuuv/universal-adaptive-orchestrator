"""Validation engine tests."""

from __future__ import annotations

from uao.models import TrustLabel
from uao.validation import ValidationEngine

SCHEMA = {
    "type": "object",
    "required": ["count"],
    "properties": {"count": {"type": "integer"}},
}


def test_valid_payload():
    engine = ValidationEngine()
    ok, errors = engine.validate({"count": 3}, SCHEMA)
    assert ok and errors == []


def test_invalid_payload_reports_path():
    engine = ValidationEngine()
    ok, errors = engine.validate({"count": "three"}, SCHEMA)
    assert not ok
    assert any("count" in error for error in errors)


def test_missing_required_field():
    engine = ValidationEngine()
    ok, errors = engine.validate({}, SCHEMA)
    assert not ok
    assert errors


def test_empty_schema_accepts_anything():
    engine = ValidationEngine()
    ok, errors = engine.validate({"anything": True}, {})
    assert ok and errors == []


def test_trust_labels():
    assert ValidationEngine.trust_for(True) is TrustLabel.VALIDATED
    assert ValidationEngine.trust_for(False) is TrustLabel.REJECTED
