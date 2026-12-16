"""CR-0006 D-5/D-6: the roadmap builder enforces explicit cascade exceptions for DONE items with open upstream."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
from build_active_roadmap import apply_cascade_exceptions, open_upstream  # noqa: E402


def _rows(**spec):
    return {wid: {"status": st, "dependencies_active": deps, "change_refs": [], "blocked_by": ""}
            for wid, (st, deps) in spec.items()}


EXC = {"change_id": "CR-X", "decision": "owner D-5", "production_gate": "not production-ready",
       "review_after": "D-1"}


def test_open_upstream_walks_through_done_items_only():
    rows = _rows(A=("NOT_STARTED", []), B=("IN_PROGRESS", ["A"]), C=("DONE", ["B"]), D=("DONE", ["C"]),
                 E=("DONE", []))
    assert open_upstream(rows, "D") == {"B"}  # stops at the first open item, does not report A
    assert open_upstream(rows, "E") == set()


def test_missing_stale_and_inexact_exceptions_fail():
    rows = _rows(B=("IN_PROGRESS", []), C=("DONE", ["B"]), E=("DONE", []))
    with pytest.raises(SystemExit, match="C is DONE with open hard upstream"):
        apply_cascade_exceptions(rows, [], {})
    with pytest.raises(SystemExit, match="stale cascade exception: E"):
        apply_cascade_exceptions(rows, [{**EXC, "items": [{"work_id": "C", "open_upstream": ["B"]},
                                                         {"work_id": "E", "open_upstream": []}]}], {})
    with pytest.raises(SystemExit, match=r"C: open_upstream \['X'\] != computed \['B'\]"):
        apply_cascade_exceptions(rows, [{**EXC, "items": [{"work_id": "C", "open_upstream": ["X"]}]}], {})
    with pytest.raises(SystemExit, match="listed twice"):
        apply_cascade_exceptions(rows, [{**EXC, "items": [{"work_id": "C", "open_upstream": ["B"]}]},
                                        {**EXC, "items": [{"work_id": "C", "open_upstream": ["B"]}]}], {})


def test_exact_exception_writes_the_gate_and_change_ref():
    rows = _rows(B=("IN_PROGRESS", []), C=("DONE", ["B"]))
    gates: dict = {}
    apply_cascade_exceptions(rows, [{**EXC, "items": [{"work_id": "C", "open_upstream": ["B"],
                                                       "gate": "extra gate"}]}], gates)
    assert rows["C"]["change_refs"] == ["CR-X"]
    assert gates["C"][0].startswith("CR-X temporary exception (owner D-5): DONE kept while hard upstream B is open")
    assert "extra gate" in gates["C"][0] and gates["C"][0].endswith("recompute after D-1")
