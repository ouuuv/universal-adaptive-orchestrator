"""UAO-P00-002: the owner-decision register cannot claim a decision that was not recorded by the confirmed owner."""
from __future__ import annotations

import copy
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from owner_decisions import problems  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
REGISTER = ROOT / "governance" / "owner_decisions_required.yaml"
MATRIX = ROOT / "governance" / "responsibility_matrix.yaml"


def _load():
    return yaml.safe_load(REGISTER.read_text("utf-8")), yaml.safe_load(MATRIX.read_text("utf-8"))


def test_the_committed_register_is_consistent_and_nothing_is_decided_yet():
    reg, matrix = _load()
    assert problems(reg, matrix) == []
    assert reg["confirmed_owner_account"] is None
    assert {d["status"] for d in reg["decisions"]} == {"OPEN"}
    assert matrix["status"] == "DRAFT_AWAITING_OWNER_APPROVAL"


def _decided(reg, did, by, path="roadmap/decisions/2026-12-16_CR-0006-D1_OWNER_DECISIONS.md"):
    for d in reg["decisions"]:
        if d["id"] == did:
            d["status"] = "DECIDED"
            d["record"] = {"path": path, "decided_by_account": by}
    return reg


def test_a_correctly_recorded_decision_chain_is_accepted():
    reg, matrix = _load()
    reg = _decided(copy.deepcopy(reg), "OD-01", "owner-account")
    reg["confirmed_owner_account"] = "owner-account"
    reg = _decided(reg, "OD-02", "owner-account")
    assert problems(reg, dict(matrix, status="APPROVED")) == []


@pytest.mark.parametrize("mutate, message", [
    (lambda r, m: _decided(r, "OD-02", "uooouy"), "implementing account"),
    (lambda r, m: _decided(r, "OD-04", "xuuux-voox"), "not by the confirmed owner"),
    (lambda r, m: _decided(r, "OD-02", "owner-account"), "before its dependency OD-01"),
    (lambda r, m: _decided(r, "OD-01", "someone", path="roadmap/decisions/missing.md"), "without a record file"),
    (lambda r, m: _decided(r, "OD-01", "someone", path="README.md"), "without a record file"),
    (lambda r, m: r.update(confirmed_owner_account="xuuux-voox"), "without a DECIDED OD-01"),
    (lambda r, m: m.update(status="APPROVED"), "matrix marked approved"),
    (lambda r, m: r["decisions"][0].update(status="APPROVED_BY_AGENT"), "unknown status"),
    (lambda r, m: r["decisions"][0]["work_ids"].append("UAO-P99-999"), "not in roadmap"),
    (lambda r, m: r["decisions"][1].update(depends_on=["OD-99"]), "unknown reference"),
    (lambda r, m: r["decisions"].append(copy.deepcopy(r["decisions"][0])), "duplicate"),
], ids=["self-approval", "unconfirmed-account", "dependency-skipped", "missing-record", "record-outside-decisions",
        "owner-set-without-od01", "matrix-approved-silently", "agent-status", "unknown-work-id", "unknown-reference",
        "duplicate-id"])
def test_an_unrecorded_or_self_attributed_decision_is_rejected(mutate, message):
    reg, matrix = copy.deepcopy(_load())
    mutate(reg, matrix)
    assert any(message in p for p in problems(reg, matrix)), problems(reg, matrix)


def test_the_cli_passes_on_the_committed_register():
    proc = subprocess.run([sys.executable, str(ROOT / "tools" / "owner_decisions.py"), "check"],
                          capture_output=True, text=True)
    assert proc.returncode == 0 and "ok; open: OD-01" in proc.stdout, proc.stdout + proc.stderr
