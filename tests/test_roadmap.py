"""Roadmap / work registry tests."""

from __future__ import annotations

import pytest

from uao.errors import ValidationError
from uao.models import WorkItem


def test_load_csv(uao):
    items = uao.roadmap.list_items()
    assert len(items) == 119
    assert items[0].work_id.startswith("UAO-P")


def test_validate_detects_known_cycles(uao):
    # The shipped roadmap contains three dependency cycles; the validator must
    # surface them rather than silently accepting the registry.
    problems = uao.roadmap.validate()
    cycles = [p for p in problems if p.startswith("dependency cycle")]
    assert len(cycles) == 3


def test_stats(uao):
    stats = uao.roadmap.stats()
    assert stats["total"] == 119
    assert "P00" in stats["by_phase"]


def test_duplicate_work_id_rejected(uao):
    item = uao.roadmap.get("UAO-P00-001")
    with pytest.raises(ValidationError):
        uao.roadmap.create_item(item)


def test_evidence_required(uao):
    with pytest.raises(ValidationError):
        uao.roadmap.add_evidence("UAO-P00-001", "   ")


def test_add_evidence_and_close(uao):
    item = uao.roadmap.add_evidence("UAO-P00-001", "commit:abc123")
    assert "commit:abc123" in item.evidence
    closed = uao.roadmap.close("UAO-P00-001", "review:approved")
    assert closed.status == "DONE"
    assert closed.percent_complete == 100


def test_find_similar(uao):
    matches = uao.roadmap.find_similar("اعتماد ميثاق المشروع وحدوده", threshold=0.4)
    assert matches
    assert matches[0]["work_id"] == "UAO-P00-001"


def test_unknown_work_item(uao):
    with pytest.raises(Exception):
        uao.roadmap.get("UAO-P99-999")
