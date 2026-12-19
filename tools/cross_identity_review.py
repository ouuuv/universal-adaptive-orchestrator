#!/usr/bin/env python3
"""UAO-P00-002: cross-identity review rule, evaluator and audit.

Enforcement model (see governance/CROSS_IDENTITY_REVIEW.md):

* The authoritative gate is GitHub's own branch protection on ``main``: one required approving review,
  ``require_last_push_approval``, ``dismiss_stale_reviews``, ``require_code_owner_reviews`` and ``enforce_admins``.
  With CODEOWNERS naming exactly the two implementer accounts, the only review that can satisfy GitHub is one
  from the counterpart account.
* This tool is the independent, evidence-producing check of the same rule. It runs only from trusted code
  (schedule, ``workflow_dispatch`` or push to ``main``), never under a pull-request event, because a pull-request
  event runs the workflow file from the pull request itself and a check run published from there can be forged.

The rule is fail-closed:

* only the two approved implementer accounts may author a pull request;
* ``uooouy`` requires a formal APPROVED review from ``xuuux-voox``, and ``xuuux-voox`` one from ``uooouy``;
* the approval must be on the head SHA being evaluated, and that SHA must equal the SHA the caller expected
  (the SHA from the event or listing), otherwise the result is a SHA race and fails;
* the latest decisive review (APPROVED or CHANGES_REQUESTED) of the required reviewer must be APPROVED;
  a DISMISSED approval is not an approval;
* a formal APPROVED or CHANGES_REQUESTED review by the author fails (GitHub forbids self-approval, so seeing one
  means the data is not what we think it is); COMMENTED reviews by the author are replies and are ignored;
* reviews by any third account never count;
* an unknown review state, a malformed record or an API error fails closed (exit 2).

Exit status: 0 pass, 1 violation, 2 usage, input or API error.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, NamedTuple

IMPLEMENTER_REVIEWER = {
    "uooouy": "xuuux-voox",
    "xuuux-voox": "uooouy",
}
DECISIVE_STATES = frozenset({"APPROVED", "CHANGES_REQUESTED"})
NON_DECISIVE_STATES = frozenset({"COMMENTED", "DISMISSED", "PENDING"})
KNOWN_STATES = DECISIVE_STATES | NON_DECISIVE_STATES
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
MAX_PAGES = 50
# GET /pulls/{n}/commits never returns more than 250 commits, even with pagination. A pull request with more
# commits than that cannot be evaluated from the API listing, so it fails closed instead of being judged on a
# partial list.
COMMITS_API_CAP = 250
_CO_AUTHOR_RE = re.compile(r"^co-authored-by:[ \t]*(.*?)[ \t]*<([^<>\s]+)>[ \t]*$", re.I | re.M)
_NOREPLY_RE = re.compile(r"^(?:\d+\+)?([a-z0-9](?:[a-z0-9-]*[a-z0-9])?)@users\.noreply\.github\.com$")


class InputError(Exception):
    """The supplied data cannot be evaluated safely (fail closed)."""


class Decision(NamedTuple):
    ok: bool
    reason: str
    author: str | None = None
    required_reviewer: str | None = None
    head_sha: str | None = None
    approval_sha: str | None = None


def _login(user: Any, field: str) -> str:
    if not isinstance(user, dict):
        raise InputError(f"missing {field}")
    login = user.get("login")
    if not isinstance(login, str) or not login.strip():
        raise InputError(f"missing {field}.login")
    return login.strip().lower()


def _text(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise InputError(f"missing {field}")
    return value.strip()


def _sha(value: Any, field: str) -> str:
    sha = _text(value, field).lower()
    if not SHA_RE.match(sha):
        raise InputError(f"{field} is not a 40-hex commit SHA")
    return sha


def _review_record(raw: Any, index: int) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise InputError(f"review {index} is not an object")
    state = raw.get("state")
    if not isinstance(state, str) or not state.strip():
        raise InputError(f"review {index} has no state")
    state = state.strip().upper()
    if state not in KNOWN_STATES:
        raise InputError(f"review {index} has unknown state {state!r}")
    if state == "PENDING":  # an unsubmitted draft; GitHub returns it only to its author
        return {"ignored": True, "state": state}
    review_id = raw.get("id")
    if not isinstance(review_id, int) or isinstance(review_id, bool):
        raise InputError(f"review {index} has no numeric id")
    return {
        "ignored": False,
        "id": review_id,
        "login": _login(raw.get("user"), f"review {index} user"),
        "state": state,
        "commit_id": _sha(raw.get("commit_id"), f"review {index} commit_id"),
        "submitted_at": _text(raw.get("submitted_at"), f"review {index} submitted_at"),
    }


def _co_author_logins(message: str) -> set[str]:
    """Implementer accounts named in ``Co-authored-by`` trailers, by noreply address or by exact login as name.

    Other co-authors (for example tooling trailers) are not implementer accounts and are not returned.
    """
    found: set[str] = set()
    for name, email in _CO_AUTHOR_RE.findall(message):
        match = _NOREPLY_RE.match(email.strip().lower())
        for candidate in (match.group(1) if match else None, name.strip().lower()):
            if candidate in IMPLEMENTER_REVIEWER:
                found.add(candidate)
    return found


def _commit_logins(commits: Any, declared: int) -> set[str]:
    """Every GitHub account that authored, committed or co-authored a commit of the pull request.

    A commit whose author is not linked to a GitHub account cannot be attributed, so it fails closed: the
    reviewer might have written it. ``web-flow`` (GitHub's own committer for web edits) is not a person.
    The list must be complete: its length must equal the pull request's own ``commits`` count.
    """
    if not isinstance(commits, list) or not commits:
        raise InputError("pull request commits are missing or not a non-empty list")
    if declared > COMMITS_API_CAP:
        raise InputError(f"pull request has {declared} commits; the commits API returns at most {COMMITS_API_CAP}, "
                         "refusing to evaluate a partial list")
    if len(commits) != declared:
        raise InputError(f"commit list has {len(commits)} entries but the pull request declares {declared}; "
                         "refusing to evaluate a partial list")
    logins: set[str] = set()
    for i, c in enumerate(commits):
        if not isinstance(c, dict):
            raise InputError(f"commit {i} is not an object")
        _sha(c.get("sha"), f"commit {i} sha")
        logins.add(_login(c.get("author"), f"commit {i} author (unlinked authors cannot be attributed)"))
        committer = c.get("committer")
        if committer is not None:
            login = _login(committer, f"commit {i} committer")
            if login != "web-flow":
                logins.add(login)
        meta = c.get("commit")
        if not isinstance(meta, dict) or not isinstance(meta.get("message"), str):
            raise InputError(f"commit {i} has no commit.message (co-author trailers cannot be checked)")
        logins |= _co_author_logins(meta["message"])
    return logins


def evaluate(pr: Any, reviews: Any, expected_head_sha: str | None = None, *, commits: Any) -> Decision:
    """Evaluate one pull request against the complete list of its formal reviews and commits.

    ``commits`` is mandatory (keyword-only, no default): leaving it out must not silently skip the
    reviewer-authored-commit rule.

    ``expected_head_sha`` is the SHA the caller will attach the result to (for example the SHA from the event or
    from the pull-request listing). If given and different from ``pr.head.sha`` the result is a failure: the
    decision would otherwise be published for a commit it was not computed for.
    """
    if not isinstance(pr, dict):
        raise InputError("pull request is not an object")
    author = _login(pr.get("user"), "pull request user")
    head = pr.get("head")
    if not isinstance(head, dict):
        raise InputError("missing pull request head")
    head_sha = _sha(head.get("sha"), "pull request head.sha")
    declared = pr.get("commits")
    if not isinstance(declared, int) or isinstance(declared, bool) or declared < 1:
        raise InputError("pull request has no positive integer commits count")
    if expected_head_sha is not None:
        expected = _sha(expected_head_sha, "expected head SHA")
        if expected != head_sha:
            return Decision(False, f"SHA race: expected head {expected}, pull request head is {head_sha}",
                            author=author, head_sha=head_sha)
    if author not in IMPLEMENTER_REVIEWER:
        return Decision(False, f"author {author!r} is not an approved implementer", author=author, head_sha=head_sha)
    required = IMPLEMENTER_REVIEWER[author]

    if not isinstance(reviews, list):
        raise InputError("reviews are not a list")
    formal = [r for r in (_review_record(raw, i) for i, raw in enumerate(reviews)) if not r["ignored"]]

    def fail(reason: str, approval_sha: str | None = None) -> Decision:
        return Decision(False, reason, author, required, head_sha, approval_sha)

    if any(r["login"] == author and r["state"] in DECISIVE_STATES for r in formal):
        return fail(f"implementer {author!r} submitted a decisive review on their own pull request")

    if required in _commit_logins(commits, declared):
        return fail(f"required reviewer {required!r} authored or committed (or co-authored) a commit in this "
                    "pull request")

    decisive = [r for r in formal if r["login"] == required and r["state"] in DECISIVE_STATES]
    if not decisive:
        return fail(f"no APPROVED review from required reviewer {required!r}")
    latest = max(decisive, key=lambda r: (r["submitted_at"], r["id"]))
    if latest["state"] != "APPROVED":
        return fail(f"latest decisive review from {required!r} is {latest['state']}, not APPROVED",
                    latest["commit_id"])
    if latest["commit_id"] != head_sha:
        return fail(f"approval from {required!r} is on {latest['commit_id']}, not the head {head_sha}",
                    latest["commit_id"])
    return Decision(True, f"author {author!r} has a current APPROVED review from {required!r} on {head_sha}",
                    author, required, head_sha, latest["commit_id"])


# --------------------------------------------------------------------------- GitHub API (read-only)

Fetcher = Callable[[str], tuple[int, dict[str, str], bytes]]


def _urllib_fetcher(token: str) -> Fetcher:
    def fetch(url: str) -> tuple[int, dict[str, str], bytes]:
        req = urllib.request.Request(url, headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "uao-cross-identity-review",
        })
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310 - fixed https API base
                return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, {}, b""
        except (urllib.error.URLError, OSError) as exc:
            raise InputError(f"GitHub API unreachable: {exc.__class__.__name__}") from exc
    return fetch


_NEXT_RE = re.compile(r'<([^>]+)>\s*;\s*rel="next"')


class GitHub:
    """Minimal read-only client. Every non-200 response, non-JSON body or wrong shape raises InputError."""

    def __init__(self, repo: str, fetch: Fetcher, api_url: str = "https://api.github.com",
                 max_pages: int = MAX_PAGES) -> None:
        if not re.match(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$", repo):
            raise InputError("repository must be owner/name")
        if not isinstance(max_pages, int) or not 0 < max_pages <= MAX_PAGES:
            raise InputError(f"max_pages must be 1..{MAX_PAGES}")
        self.repo, self.fetch, self.api, self.max_pages = repo, fetch, api_url.rstrip("/"), max_pages

    def _get(self, url: str) -> tuple[Any, dict[str, str]]:
        status, headers, body = self.fetch(url)
        if status != 200:
            raise InputError(f"GitHub API returned HTTP {status} for {urllib.parse.urlsplit(url).path}")
        try:
            return json.loads(body.decode("utf-8")), headers
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise InputError("GitHub API returned a body that is not JSON") from exc

    def get_object(self, path: str) -> dict[str, Any]:
        data, _ = self._get(f"{self.api}/repos/{self.repo}/{path}")
        if not isinstance(data, dict):
            raise InputError(f"{path}: expected an object")
        return data

    def get_list(self, path: str) -> list[Any]:
        sep = "&" if "?" in path else "?"
        url: str | None = f"{self.api}/repos/{self.repo}/{path}{sep}per_page=100"
        items: list[Any] = []
        pages = 0
        while url:
            pages += 1
            if pages > self.max_pages:
                raise InputError(f"{path}: more than {self.max_pages} pages; refusing a partial result")
            data, headers = self._get(url)
            if not isinstance(data, list):
                raise InputError(f"{path}: expected a list")
            items.extend(data)
            match = _NEXT_RE.search(headers.get("link", ""))
            url = match.group(1) if match else None
            if url and not url.startswith(self.api + "/"):
                raise InputError("pagination link points outside the GitHub API")
        return items


def audit(gh: GitHub, enforced_since: str) -> dict[str, Any]:
    """Evaluate every open PR against main, and every PR merged into main at or after ``enforced_since``."""
    open_results, merged_results = [], []
    for item in gh.get_list("pulls?state=open&base=main"):
        number = item.get("number") if isinstance(item, dict) else None
        if not isinstance(number, int):
            raise InputError("open pull request listing has an entry without a number")
        listed_sha = _sha((item.get("head") or {}).get("sha"), f"listed head SHA of #{number}")
        pr = gh.get_object(f"pulls/{number}")
        reviews = gh.get_list(f"pulls/{number}/reviews")
        d = evaluate(pr, reviews, expected_head_sha=listed_sha, commits=gh.get_list(f"pulls/{number}/commits"))
        open_results.append({"number": number, **d._asdict()})
    for item in gh.get_list("pulls?state=closed&base=main&sort=updated&direction=desc"):
        if not isinstance(item, dict) or not isinstance(item.get("number"), int):
            raise InputError("closed pull request listing has a malformed entry")
        merged_at = item.get("merged_at")
        if not merged_at or merged_at < enforced_since:
            continue
        number = item["number"]
        listed_sha = _sha((item.get("head") or {}).get("sha"), f"listed head SHA of #{number}")
        pr = gh.get_object(f"pulls/{number}")
        reviews = gh.get_list(f"pulls/{number}/reviews")
        d = evaluate(pr, reviews, expected_head_sha=listed_sha, commits=gh.get_list(f"pulls/{number}/commits"))
        merged_results.append({"number": number, "merged_at": merged_at, **d._asdict()})
    violations = [r for r in merged_results if not r["ok"]]
    return {"check": "cross-identity-audit", "repo": gh.repo, "enforced_since": enforced_since,
            "ok": not violations, "open": sorted(open_results, key=lambda r: r["number"]),
            "merged": sorted(merged_results, key=lambda r: r["number"]),
            "merged_violations": [r["number"] for r in violations]}


def _summary_markdown(report: dict[str, Any]) -> str:
    lines = [f"## cross-identity-audit: {'PASS' if report['ok'] else 'FAIL'}",
             f"Enforced since `{report['enforced_since']}`.", "", "| PR | kind | ok | reason |", "|---|---|---|---|"]
    for kind in ("merged", "open"):
        for r in report[kind]:
            reason = str(r["reason"]).replace("|", "\\|")
            lines.append(f"| #{r['number']} | {kind} | {'yes' if r['ok'] else 'no'} | {reason} |")
    return "\n".join(lines) + "\n"


def _load_json(path: Path, label: str) -> Any:
    if not path.is_file():
        raise InputError(f"{label} file is missing: {path}")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise InputError(f"{label} file cannot be read as JSON: {exc}") from exc


def _enforced_since(path: Path) -> str:
    """Read ``enforced_since`` from the config with the standard library only (no PyYAML on the runner)."""
    if not path.is_file():
        raise InputError(f"config file is missing: {path}")
    values = re.findall(r'^enforced_since:\s*"?([^"\s#]*)"?\s*(?:#.*)?$', path.read_text(encoding="utf-8"), re.M)
    if len(values) != 1 or not re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$", values[0]):
        raise InputError(f"{path}: exactly one enforced_since ISO-8601 UTC timestamp is required")
    return values[0]


def main(argv: list[str] | None = None, fetch: Fetcher | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("check", help="evaluate pull-request and review JSON files")
    check.add_argument("--pr-json", type=Path, required=True)
    check.add_argument("--reviews-json", type=Path, required=True)
    check.add_argument("--commits-json", type=Path, required=True)
    check.add_argument("--expected-head-sha")
    aud = sub.add_parser("audit", help="evaluate open and merged PRs through the GitHub API (read-only)")
    aud.add_argument("--repo", required=True)
    aud.add_argument("--config", type=Path, default=Path("governance/cross_identity.yaml"))
    aud.add_argument("--api-url", default="https://api.github.com")
    aud.add_argument("--summary", type=Path, help="append a Markdown summary to this file")
    args = parser.parse_args(argv)

    try:
        if args.command == "check":
            decision = evaluate(_load_json(args.pr_json, "pull request"),
                                _load_json(args.reviews_json, "reviews"), args.expected_head_sha,
                                commits=_load_json(args.commits_json, "commits"))
            print(json.dumps({"check": "cross-identity-review", **decision._asdict()}, sort_keys=True))
            return 0 if decision.ok else 1
        token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
        if fetch is None:
            if not token:
                raise InputError("GH_TOKEN or GITHUB_TOKEN is required for audit")
            fetch = _urllib_fetcher(token)
        report = audit(GitHub(args.repo, fetch, args.api_url), _enforced_since(args.config))
    except InputError as exc:
        print(f"cross-identity-review: FAIL CLOSED: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report, sort_keys=True))
    if args.summary:
        with args.summary.open("a", encoding="utf-8") as fh:
            fh.write(_summary_markdown(report))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
