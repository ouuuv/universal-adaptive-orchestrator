"""UAO-P00-003: the Work ID policy tool blocks work without a Work ID and audits emergency exceptions."""

from __future__ import annotations

import datetime as dt
import importlib.util
import json
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("work_id_policy", ROOT / "tools" / "work_id_policy.py")
wp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(wp)

TODAY = "2026-12-17"


@pytest.fixture()
def env(tmp_path: Path):
    roadmap = tmp_path / "roadmap.csv"
    roadmap.write_text("work_id,status\nUAO-P00-003,IN_PROGRESS\nUAO-P00-001,DONE\nUAO-P08-003,NOT_STARTED\n",
                       encoding="utf-8")
    policy = yaml.safe_load((ROOT / "governance" / "work_id_policy.yaml").read_text(encoding="utf-8"))
    pol = tmp_path / "policy.yaml"
    pol.write_text(yaml.safe_dump(policy), encoding="utf-8")
    exc = tmp_path / "exc.yaml"
    exc.write_text(yaml.safe_dump({"schema": "uao-work-id-exceptions/1", "exceptions": []}), encoding="utf-8")
    corr = tmp_path / "corr.yaml"
    corr.write_text(yaml.safe_dump({"schema": "uao-work-id-record-corrections/1", "corrections": []}),
                    encoding="utf-8")

    def run(*args: str, exceptions=None, corrections=None, roadmap_text=None) -> int:
        if exceptions is not None:
            exc.write_text(yaml.safe_dump({"schema": "uao-work-id-exceptions/1", "exceptions": exceptions}))
        if corrections is not None:
            corr.write_text(yaml.safe_dump({"schema": "uao-work-id-record-corrections/1",
                                            "corrections": corrections}))
        if roadmap_text is not None:
            roadmap.write_text(roadmap_text, encoding="utf-8")
        return wp.main(["--policy", str(pol), "--exceptions", str(exc), "--corrections", str(corr),
                        "--roadmap", str(roadmap), "--today", TODAY, *args])

    run.tmp = tmp_path
    return run


def _pr(env, title, branch, body="", author="someone", pr=50):
    body_file = env.tmp / "body.md"
    body_file.write_text(body, encoding="utf-8")
    return env("check-pr", "--title", title, "--branch", branch, "--author", author, "--pr", str(pr),
               "--body-file", str(body_file))


def _exception(**over):
    e = {"id": "EX-2026-001", "pr": 50, "reason": "production outage hotfix", "requested_by": "alice",
         "approved_by": "owner", "approved_on": "2026-12-16", "link_deadline": "2026-12-19",
         "evidence": "https://example.invalid/incident/1"}
    e.update(over)
    return e


# ---------------------------------------------------------------- positive
def test_valid_pr_passes(env):
    assert _pr(env, "UAO-P00-003: work id policy", "p00-003-work-id-policy") == 0


def test_full_id_in_branch_is_accepted(env):
    assert _pr(env, "UAO-P00-003: x", "feat/UAO-P00-003-policy") == 0


def test_registry_of_the_repository_is_valid():
    assert wp.main(["--today", TODAY, "check-registry"]) == 0


# ---------------------------------------------------------------- negative
def test_pr_without_work_id_is_rejected(env, capsys):
    assert _pr(env, "Admin console: drop superseded renders", "admin-console-fix") == 1
    assert "names no Work ID" in capsys.readouterr().err


def test_unknown_work_id_is_rejected(env, capsys):
    assert _pr(env, "UAO-P99-999: invented", "p99-999-invented") == 1
    assert "not in the active roadmap" in capsys.readouterr().err


def test_partial_id_form_in_title_is_not_enough(env):
    assert _pr(env, "P00-003: policy", "p00-003-policy") == 1


def test_branch_must_name_the_same_work_id(env, capsys):
    assert _pr(env, "UAO-P00-003: policy", "random-branch") == 1
    assert "branch" in capsys.readouterr().err
    assert _pr(env, "UAO-P00-003: policy", "p08-003-other") == 1


def test_branch_id_must_not_match_a_longer_number(env):
    assert _pr(env, "UAO-P00-003: policy", "p00-0031-x") == 1


def test_done_work_id_needs_a_reopen_reason(env, capsys):
    assert _pr(env, "UAO-P00-001: tweak", "p00-001-tweak") == 1
    assert "is DONE" in capsys.readouterr().err
    assert _pr(env, "UAO-P00-001: tweak", "p00-001-tweak", body="Reopens-Work-ID: UAO-P00-001:\n") == 1
    assert _pr(env, "UAO-P00-001: tweak", "p00-001-tweak",
               body="Reopens-Work-ID: UAO-P00-001: charter typo found\n") == 0


def test_duplicate_work_id_in_roadmap_is_a_configuration_error(env):
    rc = env("check-registry", roadmap_text="work_id,status\nUAO-P00-003,X\nUAO-P00-003,Y\n")
    assert rc == 2


def test_malformed_work_id_in_roadmap_is_a_configuration_error(env):
    assert env("check-registry", roadmap_text="work_id,status\nP00-003,X\n") == 2


def test_missing_policy_file_fails_closed(env, tmp_path):
    assert wp.main(["--policy", str(tmp_path / "nope.yaml"), "check-registry"]) == 2


def test_check_pr_without_title_is_a_configuration_error(env):
    assert env("check-pr", "--branch", "x") == 2


# ---------------------------------------------------------------- automated authors
def test_dependabot_branch_is_attributed_to_supply_chain(env):
    assert _pr(env, "chore(deps): bump x", "dependabot/pip/x", author="dependabot[bot]") == 0


def test_dependabot_name_alone_is_not_an_exemption(env):
    assert _pr(env, "chore(deps): bump x", "my-branch", author="dependabot[bot]") == 1
    assert _pr(env, "chore(deps): bump x", "dependabot/pip/x", author="mallory") == 1


# ---------------------------------------------------------------- emergency exceptions
def test_registered_exception_allows_a_pr_without_work_id(env):
    env("check-registry", exceptions=[_exception()])
    assert _pr(env, "hotfix outage", "hotfix", body="Work-ID-Exception: EX-2026-001\n") == 0


def test_unregistered_exception_is_rejected(env, capsys):
    assert _pr(env, "hotfix outage", "hotfix", body="Work-ID-Exception: EX-2026-009\n") == 1
    assert "not a registered" in capsys.readouterr().err


def test_exception_for_another_pr_is_rejected(env):
    env("check-registry", exceptions=[_exception(pr=49)])
    assert _pr(env, "hotfix", "hotfix", body="Work-ID-Exception: EX-2026-001\n") == 1


@pytest.mark.parametrize("field", ["reason", "requested_by", "approved_by", "evidence", "link_deadline"])
def test_exception_missing_a_required_field_is_rejected(env, field, capsys):
    assert env("check-registry", exceptions=[_exception(**{field: ""})]) == 1
    assert f"missing {field}" in capsys.readouterr().err


def test_self_approved_exception_is_rejected(env):
    assert env("check-registry", exceptions=[_exception(approved_by="alice")]) == 1


def test_exception_deadline_longer_than_policy_is_rejected(env):
    assert env("check-registry", exceptions=[_exception(link_deadline="2026-12-30")]) == 1


def test_expired_unlinked_exception_fails_every_run(env, capsys):
    assert env("check-registry", exceptions=[_exception(approved_on="2026-12-10", link_deadline="2026-12-12")]) == 1
    assert "passed without linked_work_id" in capsys.readouterr().err


def test_expired_exception_linked_to_a_work_id_is_accepted(env):
    rc = env("check-registry", exceptions=[_exception(approved_on="2026-12-10", link_deadline="2026-12-12",
                                                      linked_work_id="UAO-P00-003")])
    assert rc == 0


def test_exception_linked_to_an_unknown_work_id_is_rejected(env):
    assert env("check-registry", exceptions=[_exception(linked_work_id="UAO-P99-999")]) == 1


def test_duplicate_exception_id_is_rejected(env):
    assert env("check-registry", exceptions=[_exception(), _exception(pr=51)]) == 1


# ---------------------------------------------------------------- record corrections and report
def test_correction_must_reference_a_real_work_id(env):
    assert env("check-registry", corrections=[{"pr": 36, "work_id": "UAO-P99-999", "reason": "x"}]) == 1
    assert env("check-registry", corrections=[{"pr": 36, "work_id": "UAO-P00-003", "reason": ""}]) == 1
    assert env("check-registry", corrections=[{"pr": 36, "work_id": "UAO-P00-003", "reason": "x"},
                                              {"pr": 36, "work_id": "UAO-P00-003", "reason": "y"}]) == 1


def test_repository_corrections_cover_prs_36_and_37():
    doc = yaml.safe_load((ROOT / "governance" / "work_id_record_corrections.yaml").read_text(encoding="utf-8"))
    assert {c["pr"] for c in doc["corrections"]} >= {36, 37}


def test_report_counts_compliance(env, capsys):
    prs = [{"number": 1, "title": "UAO-P00-003: a", "headRefName": "p00-003-a", "state": "MERGED",
            "author": {"login": "x"}},
           {"number": 2, "title": "no id", "headRefName": "b", "state": "MERGED", "author": {"login": "x"}},
           {"number": 3, "title": "bump", "headRefName": "dependabot/pip/y", "state": "MERGED",
            "author": {"login": "app/dependabot"}}]
    f = env.tmp / "prs.json"
    f.write_text(json.dumps(prs))
    assert env("report", "--prs", str(f)) == 0
    out = json.loads(capsys.readouterr().out)
    assert (out["merged"], out["merged_compliant"], out["merged_noncompliant_uncorrected"]) == (3, 2, [2])


def test_today_default_is_a_date():
    assert isinstance(dt.date.fromisoformat(TODAY), dt.date)


# ---------------------------------------------------------------- independent review of PR #43 (findings 1-6)
def test_future_approval_date_is_rejected(env, capsys):
    assert env("check-registry", exceptions=[_exception(approved_on="2030-01-01", link_deadline="2030-01-02")]) == 1
    assert "in the future" in capsys.readouterr().err


def test_missing_requester_no_longer_skips_the_self_approval_check(env):
    e = _exception()
    del e["requested_by"]
    assert env("check-registry", exceptions=[e]) == 1


def test_exception_approved_by_the_pr_author_is_rejected(env, capsys):
    env("check-registry", exceptions=[_exception(approved_by="mallory", requested_by="bob")])
    assert _pr(env, "anything", "evil", body="Work-ID-Exception: EX-2026-001\n", author="mallory") == 1
    assert "approved by the PR author" in capsys.readouterr().err


@pytest.mark.parametrize("entry", ["not-a-mapping", {"id": "EX-2026-001", "pr": "50"}, {"id": "EX-2026-001", "pr": True}])
def test_malformed_exception_entry_is_a_configuration_error(env, entry):
    assert env("check-registry", exceptions=[entry]) == 2


def test_malformed_correction_entry_is_a_configuration_error(env):
    assert env("check-registry", corrections=["oops"]) == 2


def test_pr_check_reads_policy_and_registers_from_the_base_branch():
    wf = yaml.safe_load((ROOT / ".github" / "workflows" / "work-id-policy.yml").read_text(encoding="utf-8"))
    triggers = wf.get("on") or wf.get(True)
    assert set(triggers["pull_request_target"]["types"]) >= {"opened", "edited", "synchronize", "reopened"}
    assert "schedule" in triggers
    step = next(s for s in wf["jobs"]["work-id-policy"]["steps"] if "check-pr" in s.get("run", ""))
    assert step["if"] == "github.event_name == 'pull_request_target'"
    assert "${{" not in step["run"]  # PR-controlled text reaches the tool only through env, never the script
    assert {"PR_TITLE", "PR_BODY", "PR_BRANCH", "PR_AUTHOR", "PR_NUMBER"} <= set(step["env"])


def test_self_registered_exception_does_not_help_when_registers_come_from_base(env, tmp_path):
    # the reviewer's probe: the PR adds its own exception; the base-branch registers do not contain it
    base_exc = tmp_path / "base_exc.yaml"
    base_exc.write_text(yaml.safe_dump({"schema": "uao-work-id-exceptions/1", "exceptions": []}))
    body = tmp_path / "b.md"
    body.write_text("Work-ID-Exception: EX-2026-009\n")
    rc = wp.main(["--policy", str(ROOT / "governance/work_id_policy.yaml"), "--exceptions", str(base_exc),
                  "--today", TODAY, "check-pr", "--title", "anything", "--branch", "evil", "--author", "mallory",
                  "--pr", "99", "--body-file", str(body)])
    assert rc == 1


# ---------------------------------------------------------------- re-review of a137ade (finding B: logins are case-insensitive)
def test_requester_approving_with_different_case_is_rejected(env):
    assert env("check-registry", exceptions=[_exception(requested_by="Bob", approved_by="@bob")]) == 1


def test_pr_author_approving_with_different_case_is_rejected(env, capsys):
    env("check-registry", exceptions=[_exception(approved_by="Mallory", requested_by="bob")])
    assert _pr(env, "anything", "evil", body="Work-ID-Exception: EX-2026-001\n", author="mallory") == 1
    assert "approved by the PR author" in capsys.readouterr().err


def test_pr_check_runs_the_base_branch_workflow_definition():
    # re-review finding A: under pull_request a PR can rewrite the workflow itself; pull_request_target runs the
    # base branch's definition, and only the base ref is checked out (no PR code is executed)
    wf = yaml.safe_load((ROOT / ".github" / "workflows" / "work-id-policy.yml").read_text(encoding="utf-8"))
    triggers = wf.get("on") or wf.get(True)
    assert "pull_request" not in triggers
    job = wf["jobs"]["work-id-policy"]
    for step in job["steps"]:
        if "actions/checkout" in step.get("uses", ""):
            assert "ref" not in step.get("with", {}), "must not check out the PR head"
            assert step["with"]["persist-credentials"] is False
    assert wf["permissions"] == {"contents": "read"}


# ---------------------------------------------------------------- pull_request_target blocked by GitHub (2026-12-02)
def test_advisory_pr_check_runs_base_commit_code_only():
    """Interim check while GitHub blocks pull_request_target here. It is advisory, because a PR can edit this file.
    It still must not run PR code and must not interpolate PR text into the script."""
    wf = yaml.safe_load((ROOT / ".github" / "workflows" / "work-id-policy-advisory.yml").read_text(encoding="utf-8"))
    triggers = wf.get("on") or wf.get(True)
    assert set(triggers) == {"pull_request"}
    assert set(triggers["pull_request"]["types"]) >= {"opened", "edited", "synchronize", "reopened"}
    assert wf["permissions"] == {"contents": "read"}
    [job] = wf["jobs"].values()
    assert job["name"] == "work-id-policy-advisory"  # never the authoritative check's name
    co = next(s for s in job["steps"] if "actions/checkout" in s.get("uses", ""))
    assert co["with"]["ref"] == "${{ github.event.pull_request.base.sha }}"
    assert co["with"]["persist-credentials"] is False
    step = next(s for s in job["steps"] if "check-pr" in s.get("run", ""))
    assert "${{" not in step["run"]
    assert {"PR_TITLE", "PR_BODY", "PR_BRANCH", "PR_AUTHOR", "PR_NUMBER"} <= set(step["env"])
