"""UAO-P00-002 responsibility matrix and UAO-P01-001 personas: sources validate, views are generated, and
the validator refuses the defects it is meant to catch (negative tests)."""

from __future__ import annotations

import copy
import importlib.util
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("build_governance", ROOT / "tools" / "build_governance.py")
bg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bg)

MATRIX = yaml.safe_load((ROOT / "governance" / "responsibility_matrix.yaml").read_text(encoding="utf-8"))


def test_matrix_is_valid_and_its_view_is_current():
    assert bg.validate_matrix(MATRIX) == []
    assert bg.build(check=True) == 0


def test_matrix_is_a_draft_until_the_owner_approves_it():
    assert MATRIX["status"] == "DRAFT_AWAITING_OWNER_APPROVAL"
    assert "مسودة تنتظر اعتماد" in (ROOT / "governance" / "RESPONSIBILITY_MATRIX.md").read_text(encoding="utf-8")


def test_every_decision_has_exactly_one_accountable_role_and_a_record():
    for d in MATRIX["decisions"]:
        assert isinstance(d["A"], str) and d["A"] in MATRIX["roles"], d["area"]
        assert d["R"] and d["record"], d["area"]


def test_required_decision_areas_are_covered():
    areas = {d["area"] for d in MATRIX["decisions"]}
    assert {"charter_and_scope", "roadmap_change_request", "close_work_item", "merge_to_main",
            "required_ci_checks", "independent_review", "security_finding", "ot_write_approval",
            "production_release", "emergency_exception", "incident_response"} <= areas


def test_the_implementer_is_never_accountable_for_closing_reviewing_or_releasing():
    for d in MATRIX["decisions"]:
        if d["area"] in ("close_work_item", "independent_review", "production_release", "required_ci_checks"):
            assert d["A"] != "implementing_agent" and "implementing_agent" not in d["R"], d["area"]
        if d["area"] == "security_finding":  # the implementer may fix a finding, never decide on it
            assert d["A"] == "security_officer"


def test_ot_write_approval_matches_the_code():
    from uao.distributed.control import OT_WRITE_APPROVERS
    ot = next(d for d in MATRIX["decisions"] if d["area"] == "ot_write_approval")
    platform = {p for rid in ot["R"] for p in MATRIX["roles"][rid]["platform_roles"]}
    assert set(OT_WRITE_APPROVERS) <= platform
    assert "requester cannot approve" in ot["record"]


def test_unassigned_roles_are_declared_not_invented():
    text = (ROOT / "governance" / "RESPONSIBILITY_MATRIX.md").read_text(encoding="utf-8")
    for rid, r in MATRIX["roles"].items():
        if r.get("holder") is None:
            assert "غير معيّن" in text
    assert MATRIX["roles"]["independent_reviewer"]["holder"] is None  # nobody is named who is not known


@pytest.mark.parametrize("mutate, message", [
    (lambda d: d["decisions"][0].__setitem__("A", ["project_owner", "product_owner"]), "exactly one accountable"),
    (lambda d: d["decisions"][0].__setitem__("A", "ghost"), "undefined role 'ghost'"),
    (lambda d: d["decisions"][0].__setitem__("R", []), "no responsible role"),
    (lambda d: d["decisions"][0].__setitem__("record", ""), "no record location"),
    (lambda d: d["decisions"].append(copy.deepcopy(d["decisions"][0])), "duplicate area"),
    (lambda d: d["roles"]["sre_operator"].__setitem__("platform_roles", ["root"]), "unknown platform roles"),
    (lambda d: d["escalation"][0].__setitem__("path", ["project_owner"]), "at least two levels"),
    (lambda d: d["escalation"][0].__setitem__("time_limit", ""), "no time limit"),
    (lambda d: d["roles"]["product_owner"].__setitem__("holder_until_assigned", "nobody"), "is not a role"),
    (lambda d: d.__setitem__("escalation", []), "no escalation paths"),
])
def test_validator_refuses_defects(mutate, message):
    doc = copy.deepcopy(MATRIX)
    mutate(doc)
    errors = bg.validate_matrix(doc)
    assert any(message in e for e in errors), errors


def test_a_stale_view_is_detected(tmp_path, monkeypatch):
    gov = tmp_path / "governance"
    gov.mkdir()
    (gov / "responsibility_matrix.yaml").write_text((ROOT / "governance" / "responsibility_matrix.yaml").read_text(
        encoding="utf-8"), encoding="utf-8")
    (gov / "RESPONSIBILITY_MATRIX.md").write_text("hand edited\n", encoding="utf-8")
    monkeypatch.setattr(bg, "GOV", gov)
    monkeypatch.setattr(bg, "ROOT", tmp_path)
    assert bg.build(check=True) == 1
    assert bg.build(check=False) == 0 and bg.build(check=True) == 0


def test_owner_identity_conflict_is_recorded_not_resolved_by_the_implementer():
    q = {q["id"]: q for q in MATRIX.get("open_questions") or []}
    assert "Q1" in q and q["Q1"]["decided_by"] == "project_owner"
    assert "organization" in MATRIX["roles"]["project_owner"]["holder"]  # ouuuv is not a person
    assert "Q1" in (ROOT / "governance" / "RESPONSIBILITY_MATRIX.md").read_text(encoding="utf-8")
