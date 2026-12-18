"""UAO-P00-002: cross-identity review checker tests."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "cross_identity_review", ROOT / "tools" / "cross_identity_review.py"
)
cir = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cir)

HEAD = "a" * 40
OLD = "b" * 40


def pr(author: str = "uooouy", head: str = HEAD) -> dict:
    return {"number": 1, "user": {"login": author}, "head": {"sha": head}}


def review(
    login: str = "xuuux-voox",
    state: str = "APPROVED",
    sha: str = HEAD,
    review_id: int = 1,
    submitted: str = "2026-12-18T01:00:00Z",
) -> dict:
    return {
        "id": review_id,
        "user": {"login": login},
        "state": state,
        "commit_id": sha,
        "submitted_at": submitted,
    }


# ---------------------------------------------------------------- positive
def test_uooouy_with_counterpart_approval_passes():
    result = cir.evaluate(pr("uooouy"), [review("xuuux-voox")])
    assert result.ok is True
    assert result.required_reviewer == "xuuux-voox"


def test_xuuux_with_counterpart_approval_passes():
    result = cir.evaluate(pr("xuuux-voox"), [review("uooouy")])
    assert result.ok is True
    assert result.required_reviewer == "uooouy"


def test_extra_third_party_approval_does_not_replace_counterpart():
    result = cir.evaluate(
        pr("uooouy"),
        [review("third-party"), review("xuuux-voox", review_id=2)],
    )
    assert result.ok is True


def test_approval_after_changes_requested_passes():
    result = cir.evaluate(
        pr("uooouy"),
        [
            review("xuuux-voox", "CHANGES_REQUESTED", review_id=1,
                   submitted="2026-12-18T01:00:00Z"),
            review("xuuux-voox", "APPROVED", review_id=2,
                   submitted="2026-12-18T02:00:00Z"),
        ],
    )
    assert result.ok is True


# ---------------------------------------------------------------- negative
def test_self_approval_fails():
    result = cir.evaluate(
        pr("uooouy"), [review("uooouy")]
    )
    assert result.ok is False
    assert "submitted a formal review" in result.reason


def test_third_party_only_approval_fails():
    result = cir.evaluate(pr("uooouy"), [review("third-party")])
    assert result.ok is False
    assert "no formal review" in result.reason


def test_no_review_fails():
    result = cir.evaluate(pr("uooouy"), [])
    assert result.ok is False
    assert "no formal review" in result.reason


def test_textual_approve_is_not_a_review():
    result = cir.evaluate(pr("uooouy"), [])
    assert result.ok is False


def test_old_sha_approval_fails():
    result = cir.evaluate(
        pr("uooouy", head=HEAD),
        [review("xuuux-voox", "APPROVED", sha=OLD)],
    )
    assert result.ok is False
    assert "not the current head" in result.reason


def test_changes_requested_fails():
    result = cir.evaluate(
        pr("uooouy"),
        [review("xuuux-voox", "CHANGES_REQUESTED")],
    )
    assert result.ok is False
    assert "not APPROVED" in result.reason


def test_commented_is_not_approval():
    result = cir.evaluate(
        pr("uooouy"),
        [review("xuuux-voox", "COMMENTED")],
    )
    assert result.ok is False
    assert "no APPROVED review" in result.reason


def test_unapproved_author_fails():
    result = cir.evaluate(pr("third-party"), [review("uooouy")])
    assert result.ok is False
    assert "not an approved implementer" in result.reason


def test_author_commented_review_fails():
    result = cir.evaluate(
        pr("uooouy"),
        [review("uooouy", "COMMENTED"), review("xuuux-voox", review_id=2)],
    )
    assert result.ok is False
    assert "submitted a formal review" in result.reason


def test_latest_changes_requested_after_approval_fails():
    result = cir.evaluate(
        pr("uooouy"),
        [
            review("xuuux-voox", "APPROVED", review_id=1,
                   submitted="2026-12-18T01:00:00Z"),
            review("xuuux-voox", "CHANGES_REQUESTED", review_id=2,
                   submitted="2026-12-18T02:00:00Z"),
        ],
    )
    assert result.ok is False
    assert "not APPROVED" in result.reason


def test_dismissed_approval_fails():
    result = cir.evaluate(
        pr("uooouy"),
        [review("xuuux-voox", "DISMISSED")],
    )
    assert result.ok is False
    assert "no APPROVED review" in result.reason


def test_missing_head_fails_closed():
    with pytest.raises(cir.InputError):
        cir.evaluate({"user": {"login": "uooouy"}}, [])


def test_missing_review_user_fails_closed():
    with pytest.raises(cir.InputError):
        cir.evaluate(pr(), [{"id": 1, "state": "APPROVED", "commit_id": HEAD,
                             "submitted_at": "2026-12-18T01:00:00Z"}])


def test_missing_review_id_fails_closed():
    with pytest.raises(cir.InputError):
        cir.evaluate(pr(), [{"user": {"login": "xuuux-voox"}, "state": "APPROVED",
                             "commit_id": HEAD, "submitted_at": "2026-12-18T01:00:00Z"}])


def test_reviews_not_a_list_fails_closed():
    with pytest.raises(cir.InputError):
        cir.evaluate(pr(), {"state": "APPROVED"})


# ---------------------------------------------------------------- CLI
def test_cli_passes_valid_json(tmp_path: Path, capsys):
    pr_path = tmp_path / "pr.json"
    reviews_path = tmp_path / "reviews.json"
    pr_path.write_text(json.dumps(pr()), encoding="utf-8")
    reviews_path.write_text(json.dumps([review()]), encoding="utf-8")

    assert cir.main(["check", "--pr-json", str(pr_path),
                     "--reviews-json", str(reviews_path)]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["check"] == "cross-identity-review"
    assert payload["ok"] is True


def test_cli_fails_closed_on_missing_file(tmp_path: Path):
    pr_path = tmp_path / "pr.json"
    pr_path.write_text(json.dumps(pr()), encoding="utf-8")

    assert cir.main(["check", "--pr-json", str(pr_path),
                     "--reviews-json", str(tmp_path / "missing.json")]) == 2
