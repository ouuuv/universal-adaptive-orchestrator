"""UAO-P00-002: the owner-decision register cannot claim a decision that was not recorded by the confirmed owner."""
from __future__ import annotations

import copy
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import owner_decisions  # noqa: E402
from owner_decisions import IMPLEMENTING_ACCOUNTS, problems  # noqa: E402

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


URL = "https://github.com/ouuuv/universal-adaptive-orchestrator/pull/{}#pullrequestreview-{}"
REC = "roadmap/decisions/test_owner_record.md"


@pytest.fixture
def root(tmp_path):
    """A repository root whose roadmap/decisions/ holds one record naming OD-01 and OD-02 and the owner account."""
    (tmp_path / "roadmap" / "decisions").mkdir(parents=True)
    (tmp_path / REC).write_text("OD-01 and OD-02 decided by owner-account\n", "utf-8")
    (tmp_path / "README.md").write_text("OD-01 OD-02 owner-account\n", "utf-8")
    return tmp_path


def _decided(reg, did, by, path=REC, url=URL.format(1, 2)):
    for d in reg["decisions"]:
        if d["id"] == did:
            d["status"] = "DECIDED"
            d["record"] = {"path": path, "decided_by_account": by, "evidence_url": url}
    return reg


def _chain(reg):
    reg = _decided(reg, "OD-01", "owner-account")
    reg["confirmed_owner_account"] = "owner-account"
    return _decided(reg, "OD-02", "owner-account")


def _od03_without_naming(reg):
    _chain(reg)
    return _decided(reg, "OD-03", "owner-account")


def _review(state="APPROVED", reviewer="owner-account", pr_author="uooouy"):
    return lambda pr, rid: {"state": state, "reviewer": reviewer, "pr_author": pr_author}


def _fetch_fails(pr, rid):
    raise RuntimeError("404")


def test_a_correctly_recorded_decision_chain_is_accepted(root):
    reg, matrix = copy.deepcopy(_load())
    reg = _chain(reg)
    approved = dict(matrix, status="APPROVED")
    assert problems(reg, approved, root=root) == []
    assert problems(reg, approved, root=root, fetch_review=_review()) == []


def test_both_implementing_accounts_are_pinned():
    assert IMPLEMENTING_ACCOUNTS == {"uooouy", "xuuux-voox"}


@pytest.mark.parametrize("declared", [
    None, "uooouy", ["uooouy"], ["xuuux-voox"], ["uooouy", "someone-else"],
    ["uooouy", "xuuux-voox", "third"], ["uooouy", "uooouy"], ["uooouy", "xuuux-voox", "XUUUX-VOOX"],
], ids=["missing", "string", "only-uooouy", "only-xuuux-voox", "wrong-second", "extra", "duplicate", "case-dup"])
def test_the_register_must_declare_exactly_the_pinned_implementing_accounts(declared):
    reg, matrix = copy.deepcopy(_load())
    reg["implementing_accounts"] = declared
    assert any("implementing_accounts must be" in p for p in problems(reg, matrix))


@pytest.mark.parametrize("by", ["xuuux-voox", "Xuuux-Voox", "UOOOUY", " uooouy "])
def test_no_implementing_account_may_decide_in_any_spelling(root, by):
    """#57 review 6414257538, use 1: decided_by_account may not be either implementing account."""
    reg, matrix = copy.deepcopy(_load())
    reg = _chain(reg)
    _decided(reg, "OD-04", by)
    assert any("OD-04: decided by an implementing account" in p for p in problems(reg, matrix, root=root))


@pytest.mark.parametrize("owner", ["xuuux-voox", "XUUUX-VOOX", "uooouy"])
def test_no_implementing_account_may_be_the_confirmed_owner(root, owner):
    """#57 review 6414257538, use 2: confirmed_owner_account may not be either implementing account."""
    reg, matrix = copy.deepcopy(_load())
    _decided(reg, "OD-01", owner)
    reg["confirmed_owner_account"] = owner
    assert any("is an implementing account" in p and "confirmed_owner_account" in p
               for p in problems(reg, matrix, root=root))


@pytest.mark.parametrize("reviewer", ["xuuux-voox", "Xuuux-Voox", "uooouy"])
def test_no_implementing_account_may_author_the_proving_review(root, reviewer):
    """#57 review 6414257538, use 3: the online review may not be written by either implementing account."""
    reg, matrix = copy.deepcopy(_load())
    found = problems(_chain(reg), matrix, root=root, fetch_review=_review(reviewer=reviewer, pr_author="someone"))
    assert any(f"review author {reviewer!r} is an implementing account" in p for p in found), found


def test_logins_are_compared_case_insensitively_for_the_owner(root):
    reg, matrix = copy.deepcopy(_load())
    reg = _chain(reg)
    reg["confirmed_owner_account"] = "Owner-Account"
    assert problems(reg, dict(matrix, status="APPROVED"), root=root,
                    fetch_review=_review(reviewer="OWNER-ACCOUNT")) == []


def test_reviewer_probe_all_nine_decided_by_an_unconfirmed_account_is_rejected():
    """MEDIUM-1 probe from the #57 review: all 9 DECIDED by xuuux-voox, pointing at an unrelated decisions file."""
    reg, matrix = copy.deepcopy(_load())
    reg["confirmed_owner_account"] = "xuuux-voox"
    for d in reg["decisions"]:
        d["status"] = "DECIDED"
        d["record"] = {"path": "roadmap/decisions/2026-12-16_CR-0006-D1_OWNER_DECISIONS.md",
                       "decided_by_account": "xuuux-voox"}
    found = problems(reg, dict(matrix, status="APPROVED"))
    assert any("does not name" in p for p in found) and any("evidence_url" in p for p in found), found


@pytest.mark.parametrize("review, message", [
    (_review(state="COMMENTED"), "not APPROVED"),
    (_review(reviewer="xuuux-voox"), "is not 'owner-account'"),
    (_review(pr_author="owner-account"), "self-review"),
    (_review(reviewer="uooouy", pr_author="x"), "is an implementing account"),
    (_fetch_fails, "could not be fetched"),
], ids=["not-approved", "other-reviewer", "pr-author-reviews", "implementer-reviews", "fetch-failed"])
def test_online_binding_rejects_a_review_that_does_not_prove_the_decision(root, review, message):
    reg, matrix = copy.deepcopy(_load())
    found = problems(_chain(reg), matrix, root=root, fetch_review=review)
    assert any(message in p for p in found), found


@pytest.mark.parametrize("mutate, message", [
    (lambda r, m: _decided(r, "OD-02", "uooouy"), "implementing account"),
    (lambda r, m: _decided(r, "OD-02", None), "by nobody"),
    (lambda r, m: _decided(r, "OD-04", "xuuux-voox"), "not by the confirmed owner"),
    (lambda r, m: _decided(r, "OD-02", "owner-account"), "before its dependency OD-01"),
    (lambda r, m: _decided(r, "OD-01", "owner-account", path="roadmap/decisions/missing.md"), "without a record file"),
    (lambda r, m: _decided(r, "OD-01", "owner-account", path="README.md"), "without a record file"),
    (lambda r, m: _decided(r, "OD-01", "owner-account", path="roadmap/decisions/../README.md"), "without a record file"),
    (lambda r, m: _od03_without_naming(r), "does not name OD-03"),
    (lambda r, m: _decided(r, "OD-01", "owner-account", url="https://example.com/x"), "evidence_url"),
    (lambda r, m: _decided(r, "OD-01", "owner-account", url=None), "evidence_url"),
    (lambda r, m: _chain(r).update(confirmed_owner_account="uooouy"), "is an implementing account"),
    (lambda r, m: _decided(r, "OD-01", "owner-account").update(confirmed_owner_account="other"), "OD-01: decided by"),
    (lambda r, m: r.update(confirmed_owner_account="xuuux-voox"), "without a DECIDED OD-01"),
    (lambda r, m: m.update(status="APPROVED"), "matrix marked approved"),
    (lambda r, m: r["decisions"][0].update(status="APPROVED_BY_AGENT"), "unknown status"),
    (lambda r, m: r["decisions"][0]["work_ids"].append("UAO-P99-999"), "not in roadmap"),
    (lambda r, m: r["decisions"][1].update(depends_on=["OD-99"]), "unknown reference"),
    (lambda r, m: r["decisions"][0].update(blocks=["OD-99"]), "unknown reference"),
    (lambda r, m: r["decisions"].append(copy.deepcopy(r["decisions"][0])), "duplicate"),
], ids=["self-approval", "nobody", "unconfirmed-account", "dependency-skipped", "missing-record",
        "record-outside-decisions", "path-traversal", "record-not-naming-od", "evidence-not-review-url",
        "evidence-missing", "owner-is-implementer", "od01-owner-mismatch", "owner-set-without-od01",
        "matrix-approved-silently", "agent-status", "unknown-work-id", "unknown-reference", "unknown-blocks",
        "duplicate-id"])
def test_an_unrecorded_or_self_attributed_decision_is_rejected(root, mutate, message):
    reg, matrix = copy.deepcopy(_load())
    mutate(reg, matrix)
    found = problems(reg, matrix, root=root)
    assert any(message in p for p in found), found


def test_the_cli_passes_on_the_committed_register():
    proc = subprocess.run([sys.executable, str(ROOT / "tools" / "owner_decisions.py"), "check"],
                          capture_output=True, text=True)
    assert proc.returncode == 0 and "ok [offline (consistency only)]; open: OD-01" in proc.stdout, \
        proc.stdout + proc.stderr


def test_the_cli_fails_on_a_bad_register(tmp_path):
    reg, _ = _load()
    _decided(reg, "OD-02", "uooouy")
    bad = tmp_path / "bad.yaml"
    bad.write_text(yaml.safe_dump(reg), "utf-8")
    proc = subprocess.run([sys.executable, str(ROOT / "tools" / "owner_decisions.py"), "check", "--register", str(bad)],
                          capture_output=True, text=True)
    assert proc.returncode == 1 and "FAIL" in proc.stdout and "implementing account" in proc.stderr


def test_the_cli_rejects_unknown_arguments():
    proc = subprocess.run([sys.executable, str(ROOT / "tools" / "owner_decisions.py"), "check", "--bogus"],
                          capture_output=True, text=True)
    assert proc.returncode == 2
