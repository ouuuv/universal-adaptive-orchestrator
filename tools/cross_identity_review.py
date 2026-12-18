#!/usr/bin/env python3
"""UAO-P00-002: enforce cross-identity review for pull requests.

The rule is deliberately narrow and fail-closed:

* only the two approved implementer accounts may author a pull request;
* the author ``uooouy`` requires a formal APPROVED review from ``xuuux-voox``;
* the author ``xuuux-voox`` requires a formal APPROVED review from ``uooouy``;
* the approval must be on the current pull-request head SHA;
* the implementer may not review their own pull request;
* a newer CHANGES_REQUESTED review from the required reviewer blocks the PR;
* COMMENTED, DISMISSED, PENDING or missing review records are not approvals;
* incomplete or untrusted API data fails closed.

The tool reads GitHub pull-request and review JSON. It never reads the PR body
for identity, never executes pull-request code and never prints credentials.

Exit status: 0 pass, 1 violation, 2 usage or input error.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, NamedTuple


IMPLEMENTER_REVIEWER = {
    "uooouy": "xuuux-voox",
    "xuuux-voox": "uooouy",
}
DECISIVE_STATES = frozenset({"APPROVED", "CHANGES_REQUESTED"})
IGNORED_STATES = frozenset({"PENDING"})


class InputError(Exception):
    """The supplied API data cannot be evaluated safely."""


class Decision(NamedTuple):
    ok: bool
    reason: str
    author: str | None = None
    required_reviewer: str | None = None
    head_sha: str | None = None
    approval_sha: str | None = None


def _login(user: Any) -> str:
    if not isinstance(user, dict):
        raise InputError("missing user object")
    login = user.get("login")
    if not isinstance(login, str) or not login.strip():
        raise InputError("missing user.login")
    return login.strip()


def _text(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise InputError(f"missing {field}")
    return value.strip()


def _review_record(raw: Any, index: int) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise InputError(f"review {index} is not an object")
    state = raw.get("state")
    if not isinstance(state, str) or not state.strip():
        raise InputError(f"review {index} has no state")
    state = state.strip().upper()
    if state in IGNORED_STATES:
        return {"ignored": True, "state": state}
    login = _login(raw.get("user"))
    commit_id = _text(raw.get("commit_id"), f"review {index} commit_id")
    submitted_at = _text(raw.get("submitted_at"), f"review {index} submitted_at")
    review_id = raw.get("id")
    if not isinstance(review_id, int) or isinstance(review_id, bool):
        raise InputError(f"review {index} has no numeric id")
    return {
        "ignored": False,
        "id": review_id,
        "login": login,
        "state": state,
        "commit_id": commit_id,
        "submitted_at": submitted_at,
    }


def evaluate(pr: Any, reviews: Any) -> Decision:
    """Evaluate one pull request against its formal GitHub reviews.

    ``pr`` is a GitHub Pull Request object. ``reviews`` is the complete list of
    GitHub Pull Request Review objects. Any malformed or missing field raises
    ``InputError`` so the caller can fail closed.
    """
    if not isinstance(pr, dict):
        raise InputError("pull request is not an object")
    author = _login(pr.get("user"))
    if author not in IMPLEMENTER_REVIEWER:
        return Decision(
            ok=False,
            reason=f"author {author!r} is not an approved implementer",
            author=author,
        )
    required = IMPLEMENTER_REVIEWER[author]
    head = pr.get("head")
    if not isinstance(head, dict):
        raise InputError("missing pull request head")
    head_sha = _text(head.get("sha"), "pull request head.sha")

    if not isinstance(reviews, list):
        raise InputError("reviews are not a list")
    records = [_review_record(raw, i) for i, raw in enumerate(reviews)]
    formal = [r for r in records if not r["ignored"]]

    author_reviews = [r for r in formal if r["login"] == author]
    if author_reviews:
        return Decision(
            ok=False,
            reason=f"implementer {author!r} submitted a formal review",
            author=author,
            required_reviewer=required,
            head_sha=head_sha,
        )

    counterpart = [r for r in formal if r["login"] == required]
    if not counterpart:
        return Decision(
            ok=False,
            reason=f"no formal review from required reviewer {required!r}",
            author=author,
            required_reviewer=required,
            head_sha=head_sha,
        )

    decisive = [r for r in counterpart if r["state"] in DECISIVE_STATES]
    if not decisive:
        return Decision(
            ok=False,
            reason=f"no APPROVED review from required reviewer {required!r}",
            author=author,
            required_reviewer=required,
            head_sha=head_sha,
        )

    latest = max(decisive, key=lambda r: (r["submitted_at"], r["id"]))
    if latest["state"] != "APPROVED":
        return Decision(
            ok=False,
            reason=(
                f"latest decisive review from {required!r} is "
                f"{latest['state']}, not APPROVED"
            ),
            author=author,
            required_reviewer=required,
            head_sha=head_sha,
            approval_sha=latest["commit_id"],
        )
    if latest["commit_id"] != head_sha:
        return Decision(
            ok=False,
            reason=(
                f"approval from {required!r} is on {latest['commit_id']}, "
                f"not the current head {head_sha}"
            ),
            author=author,
            required_reviewer=required,
            head_sha=head_sha,
            approval_sha=latest["commit_id"],
        )

    return Decision(
        ok=True,
        reason=(
            f"author {author!r} has a current APPROVED review from "
            f"{required!r} on {head_sha}"
        ),
        author=author,
        required_reviewer=required,
        head_sha=head_sha,
        approval_sha=latest["commit_id"],
    )


def _load_json(path: Path, label: str) -> Any:
    if not path.is_file():
        raise InputError(f"{label} file is missing: {path}")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise InputError(f"{label} file cannot be read as JSON: {exc}") from exc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("check", help="evaluate pull-request and review JSON")
    check.add_argument("--pr-json", type=Path, required=True)
    check.add_argument("--reviews-json", type=Path, required=True)
    args = parser.parse_args(argv)

    try:
        pr = _load_json(args.pr_json, "pull request")
        reviews = _load_json(args.reviews_json, "reviews")
        decision = evaluate(pr, reviews)
    except InputError as exc:
        print(f"cross-identity-review: FAIL CLOSED: {exc}", file=sys.stderr)
        return 2

    payload = {
        "check": "cross-identity-review",
        "ok": decision.ok,
        "reason": decision.reason,
        "author": decision.author,
        "required_reviewer": decision.required_reviewer,
        "head_sha": decision.head_sha,
        "approval_sha": decision.approval_sha,
    }
    print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    return 0 if decision.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
