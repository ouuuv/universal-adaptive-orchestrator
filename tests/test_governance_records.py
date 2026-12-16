"""Governance records behind status changes (owner directive 2026-12-17).

* UAO-P00-001 is DONE because the owner approved docs/02 §1–§6 (A-1) and explicitly approved closure.
  The approved text is pinned by hash: a later edit of §1–§6 must fail here and needs a new decision.
* The roadmap builder refuses DONE without 100 %, without evidence, or with evidence paths that do not exist.
"""

from __future__ import annotations

import csv
import hashlib
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from build_active_roadmap import check_done_updates  # noqa: E402

CHARTER = ROOT / "docs" / "02_PRODUCT_CHARTER_REQUIREMENTS.md"
PINNED = ROOT / "roadmap" / "decisions" / "P00-001_CHARTER_APPROVAL.sha256"
DECISIONS = ROOT / "roadmap" / "decisions"


def charter_sections_1_to_6(text: str) -> str:
    out, inside = [], False
    for line in text.splitlines(keepends=True):
        if line.startswith("## 1. "):
            inside = True
        elif line.startswith("## 7. "):
            break
        if inside:
            out.append(line)
    if not out:
        raise ValueError("section 1 not found")
    return "".join(out)


def _pinned() -> dict[str, str]:
    lines = PINNED.read_text(encoding="utf-8").splitlines()
    return {"sections": lines[0].split()[0], "file": lines[1].split()[0]}


def _active() -> dict[str, dict]:
    with (ROOT / "roadmap" / "ROADMAP.active.csv").open(encoding="utf-8") as fh:
        return {r["work_id"]: r for r in csv.DictReader(fh)}


def test_approved_charter_sections_are_unchanged():
    text = CHARTER.read_text(encoding="utf-8")
    assert hashlib.sha256(charter_sections_1_to_6(text).encode()).hexdigest() == _pinned()["sections"]
    assert hashlib.sha256(CHARTER.read_bytes()).hexdigest() == _pinned()["file"]
    baseline = (ROOT / "spec" / "baseline" / "UNPACKED_SHA256SUMS").read_text()
    assert f"{_pinned()['file']}  ./docs/02_PRODUCT_CHARTER_REQUIREMENTS.md" in baseline


def test_an_edit_inside_sections_1_to_6_changes_the_pinned_hash_and_one_after_does_not():
    text = CHARTER.read_text(encoding="utf-8")
    edited_inside = text.replace("## 2. ", "## 2.  ", 1)
    edited_after = text.replace("## 7. ", "## 7. x", 1)
    digest = lambda t: hashlib.sha256(charter_sections_1_to_6(t).encode()).hexdigest()  # noqa: E731
    assert digest(edited_inside) != _pinned()["sections"]
    assert digest(edited_after) == _pinned()["sections"]  # §7+ (FR/NFR) is outside the approval
    with pytest.raises(ValueError):
        charter_sections_1_to_6("no sections here")


def test_p00_001_done_with_both_decision_records_and_nothing_else_closed_by_them():
    row = _active()["UAO-P00-001"]
    assert row["status"] == "DONE" and row["percent_complete"] == "100"
    assert row["dependencies_active"] == "" and "ST-OWNER-2026-12-17-P00-001" in row["change_refs"]
    for name in ("2026-12-16_CR-0006-D1_OWNER_DECISIONS.md", "2026-12-17_OWNER_DIRECTIVE_POST_a1c5ed7.md"):
        assert name in row["evidence"] and (DECISIONS / name).is_file()
    a1 = (DECISIONS / "2026-12-16_CR-0006-D1_OWNER_DECISIONS.md").read_text(encoding="utf-8")
    assert "A-1: APPROVED" in a1 and "لا يشمل ذلك اعتماد جميع FR/NFR تلقائياً" in a1
    directive = (DECISIONS / "2026-12-17_OWNER_DIRECTIVE_POST_a1c5ed7.md").read_text(encoding="utf-8")
    assert "OWNER EXPLICITLY APPROVES CLOSURE." in directive and "Do not close any other Work ID in this PR." in directive
    # the directive closes exactly one item; later items started under it (P00-002, ...) stay open
    under = {w: r for w, r in _active().items() if "ST-OWNER-2026-12-17" in r["change_refs"]}
    assert [w for w, r in under.items() if r["status"] == "DONE"] == ["UAO-P00-001"]
    assert all(r["status"] != "DONE" for w, r in under.items() if w != "UAO-P00-001")


def test_builder_accepts_valid_done_and_ignores_open_items(tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "x.md").write_text("x")
    check_done_updates([
        {"work_id": "A", "status": "DONE", "percent_complete": 100, "evidence": ["docs/x.md §1", "free text"]},
        {"work_id": "B", "status": "IN_PROGRESS", "percent_complete": 10, "evidence": []},
    ], tmp_path)


@pytest.mark.parametrize("upd,msg", [
    ({"percent_complete": 90, "evidence": ["free text"]}, "percent_complete 100"),
    ({"percent_complete": 100, "evidence": []}, "DONE without evidence"),
    ({"percent_complete": 100}, "DONE without evidence"),
    ({"percent_complete": 100, "evidence": ["docs/missing.md §1"]}, "evidence path does not exist: docs/missing.md"),
    ({"percent_complete": 100, "evidence": ["`tests/nope.py::test_x`"]}, "evidence path does not exist: tests/nope.py"),
])
def test_builder_refuses_done_without_valid_evidence(tmp_path, upd, msg):
    with pytest.raises(SystemExit, match=msg):
        check_done_updates([{"work_id": "A", "status": "DONE", **upd}], tmp_path)
