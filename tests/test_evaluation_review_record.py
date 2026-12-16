"""UAO-P11-009: the independent agent review is recorded unchanged and does not close the item."""

from __future__ import annotations

import csv
import hashlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REVIEW = ROOT / "evaluation" / "reviews" / "2026-12-17_evaluation_reviewer.md"


def test_review_is_recorded_byte_for_byte():
    pinned = (ROOT / "TEST_EVIDENCE" / "p11-009" / "independent-review" / "SHA256SUMS").read_text().split()[0]
    assert hashlib.sha256(REVIEW.read_bytes()).hexdigest() == pinned


def test_review_is_classified_as_an_agent_review_with_a_decision_and_the_reviewed_commit():
    text = REVIEW.read_text(encoding="utf-8")
    assert "**`independent_agent_review`**" in text and "It is **not** a human review" in text
    assert "81e57ce87663efe57d1e9b22b876489bf66b3f97" in text
    assert "**ACCEPTED_WITH_FINDINGS**" in text
    for f in range(1, 19):
        assert f"**F{f} (" in text, f


def test_review_does_not_close_p11_009():
    rows = {r["work_id"]: r for r in csv.DictReader((ROOT / "roadmap" / "ROADMAP.active.csv").open(encoding="utf-8"))}
    row = rows["UAO-P11-009"]
    assert row["status"] == "IN_PROGRESS"
    assert "ACCEPTED_WITH_FINDINGS" in row["blocked_by"] and "F1-F7" in row["blocked_by"]
    assert "owner's decision" in row["blocked_by"]
