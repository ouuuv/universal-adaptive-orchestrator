"""UAO-P00-002: cross-identity review rule, evaluator, audit and workflow (fail closed)."""

from __future__ import annotations

import http.server
import json
import subprocess
import sys
import threading
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import cross_identity_review as cir  # noqa: E402

A, B, C = "a" * 40, "b" * 40, "c" * 40
U, X = "uooouy", "xuuux-voox"


def pr(author=U, sha=A, number=1, commits=1):
    return {"number": number, "user": {"login": author}, "head": {"sha": sha}, "commits": commits}


def cm(author, committer=None, sha=A, message="change"):
    c = {"sha": sha, "author": None if author is None else {"login": author}, "commit": {"message": message}}
    c["committer"] = {"login": committer or author} if author is not None or committer else None
    return c


def ev(p, reviews, expected_head_sha=None, commits=None):
    """evaluate() with a complete commit list; by default one commit by the PR author."""
    if commits is None:
        author = ((p or {}).get("user") or {}).get("login") if isinstance(p, dict) else None
        commits = [cm(author or U)]
    if isinstance(p, dict) and isinstance(commits, list) and "commits" in p:
        p = {**p, "commits": len(commits) or 1}
    return cir.evaluate(p, reviews, expected_head_sha, commits=commits)


def rv(login, state, sha=A, at="2026-12-18T07:00:00Z", rid=None):
    rv.n += 1
    return {"id": rid or rv.n, "user": {"login": login}, "state": state, "commit_id": sha, "submitted_at": at}


rv.n = 0


def t(minute):
    return f"2026-12-18T07:{minute:02d}:00Z"


# --------------------------------------------------------------------------- the rule


@pytest.mark.parametrize("author, reviewer", [(U, X), (X, U)])
def test_counterpart_approval_on_head_passes(author, reviewer):
    d = ev(pr(author), [rv(reviewer, "APPROVED")])
    assert d.ok and d.required_reviewer == reviewer and d.approval_sha == A


def test_login_case_does_not_matter():
    assert ev(pr("UOOOUY"), [rv("Xuuux-Voox", "APPROVED")]).ok


@pytest.mark.parametrize("reviews, why", [
    ([], "no APPROVED review"),
    ([rv(U, "APPROVED")], "submitted a decisive review on their own"),  # self-approval
    ([rv(U, "CHANGES_REQUESTED")], "own pull request"),
    ([rv("ouuuv", "APPROVED")], "no APPROVED review"),  # third account never counts (ouuuv is an Organization; any login other than the counterpart)
    ([rv("someone-else", "APPROVED"), rv("ouuuv", "APPROVED")], "no APPROVED review"),
    ([rv(X, "COMMENTED")], "no APPROVED review"),
    ([rv(X, "APPROVED", sha=B)], "not the head"),  # stale approval on an earlier SHA
    ([rv(X, "APPROVED", at=t(1)), rv(X, "CHANGES_REQUESTED", at=t(2))], "CHANGES_REQUESTED, not APPROVED"),
    ([rv(X, "DISMISSED", at=t(1))], "no APPROVED review"),  # APPROVED later dismissed: GitHub reports DISMISSED
    ([rv(X, "DISMISSED", at=t(1)), rv(X, "COMMENTED", at=t(2))], "no APPROVED review"),
    ([rv(X, "APPROVED", sha=B, at=t(1)), rv(X, "DISMISSED", at=t(2))], "not the head"),
])
def test_violations_fail(reviews, why):
    d = ev(pr(), reviews)
    assert not d.ok and why in d.reason


def test_changes_requested_then_approved_passes():
    assert ev(pr(), [rv(X, "CHANGES_REQUESTED", at=t(1)), rv(X, "APPROVED", at=t(2))]).ok


def test_comment_after_approval_does_not_revoke_it():
    assert ev(pr(), [rv(X, "APPROVED", at=t(1)), rv(X, "COMMENTED", at=t(2))]).ok


def test_author_replies_are_not_reviews():
    assert ev(pr(), [rv(U, "COMMENTED", at=t(1)), rv(X, "APPROVED", at=t(2))]).ok


def test_same_timestamp_uses_review_id_order():
    a = rv(X, "APPROVED", at=t(1), rid=10)
    c = rv(X, "CHANGES_REQUESTED", at=t(1), rid=11)
    assert not ev(pr(), [a, c]).ok
    assert ev(pr(), [{**c, "id": 9}, a]).ok


def test_pending_draft_is_ignored():
    assert ev(pr(), [{"state": "PENDING"}, rv(X, "APPROVED")]).ok


@pytest.mark.parametrize("author", ["ouuuv", "dependabot[bot]", "someone"])
def test_unapproved_author_fails(author):
    d = ev(pr(author), [rv(X, "APPROVED"), rv(U, "APPROVED")])
    assert not d.ok and "not an approved implementer" in d.reason


def test_sha_race_fails_closed():
    d = ev(pr(sha=B), [rv(X, "APPROVED", sha=B)], expected_head_sha=A)
    assert not d.ok and d.reason.startswith("SHA race")
    assert ev(pr(sha=B), [rv(X, "APPROVED", sha=B)], expected_head_sha=B.upper()).ok


@pytest.mark.parametrize("bad_pr", [
    None, [], {}, {"user": {"login": U}}, {"user": {"login": ""}, "head": {"sha": A}},
    {"user": None, "head": {"sha": A}}, {"user": {"login": U}, "head": {"sha": ""}},
    {"user": {"login": U}, "head": {"sha": "not-a-sha"}}, {"user": {"login": U}, "head": "x"},
])
def test_malformed_pull_request_fails_closed(bad_pr):
    with pytest.raises(cir.InputError):
        ev(bad_pr, [rv(X, "APPROVED")])


@pytest.mark.parametrize("bad", [
    {"id": 1, "user": {"login": X}, "state": "APPROVE", "commit_id": A, "submitted_at": t(1)},  # unknown state
    {"id": 1, "user": {"login": X}, "state": "SUPERSEDED", "commit_id": A, "submitted_at": t(1)},
    {"id": 1, "user": {"login": X}, "commit_id": A, "submitted_at": t(1)},
    {"id": 1, "user": {"login": X}, "state": "APPROVED", "submitted_at": t(1)},
    {"id": 1, "user": {"login": X}, "state": "APPROVED", "commit_id": "abc", "submitted_at": t(1)},
    {"id": 1, "user": {"login": X}, "state": "APPROVED", "commit_id": A},
    {"id": "1", "user": {"login": X}, "state": "APPROVED", "commit_id": A, "submitted_at": t(1)},
    {"id": True, "user": {"login": X}, "state": "APPROVED", "commit_id": A, "submitted_at": t(1)},
    {"id": 1, "user": None, "state": "APPROVED", "commit_id": A, "submitted_at": t(1)},
    "APPROVED",
])
def test_malformed_review_fails_closed_even_next_to_a_valid_approval(bad):
    with pytest.raises(cir.InputError):
        ev(pr(), [rv(X, "APPROVED"), bad])


@pytest.mark.parametrize("reviews", [{}, {"reviews": []}, "", None, 0])
def test_reviews_not_a_list_fails_closed(reviews):
    # {} and "" iterate as empty: without the explicit list check they would read as "no reviews" (review X10)
    with pytest.raises(cir.InputError, match="not a list"):
        ev(pr(), reviews)


# --------------------------------------------------------------------------- check CLI


def _cli(*args):
    return subprocess.run([sys.executable, str(ROOT / "tools/cross_identity_review.py"), *args],
                          capture_output=True, text=True)


def test_cli_exit_codes(tmp_path):
    (tmp_path / "pr.json").write_text(json.dumps(pr()))
    (tmp_path / "ok.json").write_text(json.dumps([rv(X, "APPROVED")]))
    (tmp_path / "no.json").write_text("[]")
    (tmp_path / "bad.json").write_text("{not json")
    (tmp_path / "c.json").write_text(json.dumps([cm(U)]))
    (tmp_path / "cx.json").write_text(json.dumps([cm(U, committer=X)]))
    base = ["check", "--pr-json", str(tmp_path / "pr.json"), "--commits-json", str(tmp_path / "c.json"),
            "--reviews-json"]
    assert _cli("check", "--pr-json", str(tmp_path / "pr.json"), "--commits-json", str(tmp_path / "cx.json"),
                "--reviews-json", str(tmp_path / "ok.json")).returncode == 1  # reviewer wrote a commit
    assert _cli("check", "--pr-json", str(tmp_path / "pr.json"),
                "--reviews-json", str(tmp_path / "ok.json")).returncode == 2  # commits are mandatory
    assert _cli(*base, str(tmp_path / "ok.json")).returncode == 0
    assert _cli(*base, str(tmp_path / "no.json")).returncode == 1
    assert _cli(*base, str(tmp_path / "ok.json"), "--expected-head-sha", B).returncode == 1
    r = _cli(*base, str(tmp_path / "bad.json"))
    assert r.returncode == 2 and "FAIL CLOSED" in r.stderr
    assert _cli(*base, str(tmp_path / "missing.json")).returncode == 2


# --------------------------------------------------------------------------- audit against a fake GitHub API


class FakeGitHub:
    """A real HTTP server that answers like the GitHub REST API for the endpoints the audit reads."""

    def __init__(self):
        self.routes: dict[str, tuple[int, object, str]] = {}
        self.requests: list[tuple[str, dict]] = []
        fake = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                fake.requests.append((self.path, dict(self.headers)))
                status, body, link = fake.routes.get(self.path, (404, {"message": "Not Found"}, ""))
                raw = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                if link:
                    self.send_header("Link", link)
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *a):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def route(self, path, body, status=200, link=""):
        self.routes[f"/repos/o/r/{path}"] = (status, body, link)

    def pr(self, number, author, sha, reviews, merged_at=None, listed_sha=None, commits=None):
        commits = commits if commits is not None else [cm(author, sha=sha)]
        self.route(f"pulls/{number}", {**pr(author, sha, number, len(commits)), "merged_at": merged_at})
        self.route(f"pulls/{number}/reviews?per_page=100", reviews)
        self.route(f"pulls/{number}/commits?per_page=100", commits)
        return {"number": number, "user": {"login": author}, "head": {"sha": listed_sha or sha},
                "merged_at": merged_at}


@pytest.fixture
def gh():
    fake = FakeGitHub()
    yield fake
    fake.server.shutdown()


OPEN = "pulls?state=open&base=main&per_page=100"
CLOSED = "pulls?state=closed&base=main&sort=updated&direction=desc&per_page=100"
SINCE = "2026-12-18T06:00:00Z"


def _audit(gh, token="test-token"):
    return cir.audit(cir.GitHub("o/r", cir._urllib_fetcher(token), gh.url), SINCE)


def test_audit_open_and_merged(gh):
    gh.route(OPEN, [gh.pr(1, U, A, [rv(X, "APPROVED")]), gh.pr(2, X, B, [])])
    gh.route(CLOSED, [gh.pr(3, U, C, [rv(X, "APPROVED", sha=C)], merged_at="2026-12-18T06:12:59Z"),
                      gh.pr(4, U, A, [], merged_at="2026-12-18T01:28:30Z"),  # before the cutover: history
                      gh.pr(5, U, B, [], merged_at=None)])  # closed without merge
    rep = _audit(gh)
    assert rep["ok"] and rep["merged_violations"] == []
    assert [(r["number"], r["ok"]) for r in rep["open"]] == [(1, True), (2, False)]
    assert [r["number"] for r in rep["merged"]] == [3]
    # the token is sent as a header and never appears in the report
    assert all(h.get("Authorization") == "Bearer test-token" for _, h in gh.requests)
    assert "test-token" not in json.dumps(rep)


def test_audit_fails_on_a_merged_pr_without_counterpart_approval(gh):
    gh.route(OPEN, [])
    gh.route(CLOSED, [gh.pr(7, U, A, [rv(U, "COMMENTED"), rv("ouuuv", "APPROVED")], merged_at="2026-12-18T09:00:00Z")])
    rep = _audit(gh)
    assert not rep["ok"] and rep["merged_violations"] == [7]


def test_audit_follows_pagination_and_sees_a_later_page(gh):
    gh.route(OPEN, [])
    gh.route(CLOSED, [])
    gh.route("pulls/1", pr(U, A, 1))
    gh.route("pulls/1/commits?per_page=100", [cm(U)])
    first = [rv(X, "APPROVED", at=t(1))]
    gh.route("pulls/1/reviews?per_page=100", first, link=f'<{gh.url}/repos/o/r/pulls/1/reviews?per_page=100&page=2>; rel="next"')
    gh.route("pulls/1/reviews?per_page=100&page=2", [rv(X, "CHANGES_REQUESTED", at=t(2))])  # page 2 revokes
    gh.route(OPEN, [{"number": 1, "head": {"sha": A}}])
    rep = _audit(gh)
    assert rep["open"][0]["ok"] is False and "CHANGES_REQUESTED" in rep["open"][0]["reason"]


def test_audit_refuses_a_pagination_link_outside_the_api(gh):
    gh.route(OPEN, [], link='<https://evil.example/repos/o/r/pulls?page=2>; rel="next"')
    with pytest.raises(cir.InputError, match="outside"):
        _audit(gh)


def test_audit_refuses_endless_pagination():
    # in-memory API that always offers a next page; it stops the test itself after 200 pages, so removing the
    # page limit makes this test fail quickly instead of hanging (review X4)
    calls = []

    def fetch(url):
        calls.append(url)
        if len(calls) > 200:
            raise AssertionError("page limit not enforced")
        return 200, {"link": f'<https://api.github.com/repos/o/r/pulls?page={len(calls) + 1}>; rel="next"'}, b"[]"

    with pytest.raises(cir.InputError, match="pages"):
        cir.audit(cir.GitHub("o/r", fetch), SINCE)
    assert len(calls) == cir.MAX_PAGES
    with pytest.raises(cir.InputError, match="max_pages"):
        cir.GitHub("o/r", fetch, max_pages=cir.MAX_PAGES + 1)


@pytest.mark.parametrize("status", [401, 403, 404, 500, 502])
def test_audit_api_errors_fail_closed(gh, status):
    gh.route(OPEN, [gh.pr(1, U, A, [rv(X, "APPROVED")])])
    gh.route("pulls/1/reviews?per_page=100", {"message": "x"}, status=status)
    with pytest.raises(cir.InputError, match=f"HTTP {status}"):
        _audit(gh)


@pytest.mark.parametrize("body", [b"{broken", {"not": "a list"}])
def test_audit_incomplete_or_wrong_shape_fails_closed(gh, body):
    gh.route(OPEN, body)
    with pytest.raises(cir.InputError):
        _audit(gh)


def test_audit_listing_without_head_sha_fails_closed(gh):
    gh.route(OPEN, [{"number": 1, "head": {}}])
    with pytest.raises(cir.InputError, match="listed head SHA"):
        _audit(gh)


def test_audit_detects_a_head_change_between_listing_and_detail(gh):
    # the head moved from A to B after the listing; the approval is on B, but the result belongs to A -> fail
    gh.route(OPEN, [gh.pr(1, U, B, [rv(X, "APPROVED", sha=B)], listed_sha=A)])
    gh.route(CLOSED, [])
    rep = _audit(gh)
    assert rep["open"][0]["ok"] is False and rep["open"][0]["reason"].startswith("SHA race")


def test_audit_binds_merged_prs_to_the_listed_head(gh):
    # a merged PR whose detail read shows another head than the listing is a SHA race, not a pass (review X6)
    gh.route(OPEN, [])
    gh.route(CLOSED, [gh.pr(8, U, B, [rv(X, "APPROVED", sha=B)], merged_at="2026-12-18T09:00:00Z", listed_sha=A)])
    rep = _audit(gh)
    assert not rep["ok"] and rep["merged_violations"] == [8] and rep["merged"][0]["reason"].startswith("SHA race")


def test_audit_merged_listing_without_head_sha_fails_closed(gh):
    gh.route(OPEN, [])
    gh.route(CLOSED, [{"number": 9, "merged_at": "2026-12-18T09:00:00Z", "head": None}])
    with pytest.raises(cir.InputError, match="listed head SHA"):
        _audit(gh)


def test_audit_reevaluates_after_a_new_push(gh):
    gh.route(CLOSED, [])
    gh.route(OPEN, [gh.pr(1, U, A, [rv(X, "APPROVED", sha=A)])])
    assert _audit(gh)["open"][0]["ok"]
    gh.route(OPEN, [gh.pr(1, U, B, [rv(X, "APPROVED", sha=A)])])  # new head B, approval still on A
    assert not _audit(gh)["open"][0]["ok"]


def test_audit_unreachable_api_fails_closed():
    with pytest.raises(cir.InputError, match="unreachable"):
        cir.audit(cir.GitHub("o/r", cir._urllib_fetcher("t"), "http://127.0.0.1:9"), SINCE)


def test_audit_cli_requires_a_token_and_writes_a_summary(gh, tmp_path, monkeypatch):
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    cfg = ROOT / "governance/cross_identity.yaml"
    assert cir.main(["audit", "--repo", "o/r", "--config", str(cfg), "--api-url", gh.url]) == 2
    gh.route(OPEN, [gh.pr(1, U, A, [rv(X, "APPROVED")])])
    gh.route(CLOSED, [gh.pr(2, U, A, [], merged_at="2026-12-18T10:00:00Z")])
    monkeypatch.setenv("GH_TOKEN", "t")
    summary = tmp_path / "s.md"
    code = cir.main(["audit", "--repo", "o/r", "--config", str(cfg), "--api-url", gh.url, "--summary", str(summary)])
    assert code == 1 and "| #2 | merged | no |" in summary.read_text()


@pytest.mark.parametrize("text", ["", "enforced_since: 2026-12-18\n",
                                  'enforced_since: "2026-12-18T06:00:00Z"\nenforced_since: "2026-12-19T06:00:00Z"\n'])
def test_bad_config_fails_closed(tmp_path, text):
    (tmp_path / "c.yaml").write_text(text)
    with pytest.raises(cir.InputError):
        cir._enforced_since(tmp_path / "c.yaml")


def test_repository_config_cutover():
    assert cir._enforced_since(ROOT / "governance/cross_identity.yaml") == SINCE


# --------------------------------------------------------------------------- workflow and CODEOWNERS


WF = ROOT / ".github/workflows/cross-identity-audit.yml"


def test_workflow_uses_only_trusted_triggers():
    doc = yaml.safe_load(WF.read_text())
    triggers = doc.get("on", doc.get(True))
    assert set(triggers) == {"schedule", "workflow_dispatch", "push"}
    assert triggers["push"] == {"branches": ["main"]}
    assert not any(n for n in (ROOT / ".github/workflows").glob("cross-identity-review.yml"))


def test_workflow_is_read_only_and_runs_no_pr_code():
    doc = yaml.safe_load(WF.read_text())
    assert doc["permissions"] == {"contents": "read", "pull-requests": "read"}
    steps = doc["jobs"]["audit"]["steps"]
    checkout = steps[0]
    assert checkout["uses"].startswith("actions/checkout@") and len(checkout["uses"].split("@")[1].split()[0]) == 40
    assert checkout["with"] == {"ref": "${{ github.event.repository.default_branch }}", "persist-credentials": False}
    for step in steps:
        if "uses" in step:
            assert len(step["uses"].split("@")[1]) == 40, step["uses"]  # pinned by commit SHA
        run = step.get("run", "")
        assert "${{" not in run  # no expression is interpolated into a shell command
    assert "github.event.pull_request" not in WF.read_text()


def test_codeowners_names_exactly_the_two_implementers():
    rules = [line.split() for line in (ROOT / ".github/CODEOWNERS").read_text().splitlines()
             if line.strip() and not line.lstrip().startswith("#")]
    assert rules == [["*", "@uooouy", "@xuuux-voox"]]
    text = (ROOT / ".github/CODEOWNERS").read_text()
    assert "ouuuv is an Organization" in text and "2026-12-18_OWNER_DIRECTIVE_REV3.md" in text
    assert (ROOT / "roadmap/decisions/2026-12-18_OWNER_DIRECTIVE_REV3.md").is_file()
    assert {f"@{k}" for k in cir.IMPLEMENTER_REVIEWER} == set(rules[0][1:])
    assert all(cir.IMPLEMENTER_REVIEWER[v] == k for k, v in cir.IMPLEMENTER_REVIEWER.items())


# --------------------------------------------------------------------------- reviewer-authored commits (PR #60 incident)


@pytest.mark.parametrize("commits", [[cm(U), cm(X)], [cm(U, committer=X)], [cm(X)]])
def test_a_reviewer_who_wrote_or_committed_a_commit_cannot_approve(commits):
    d = ev(pr(U), [rv(X, "APPROVED")], commits=commits)
    assert not d.ok and "authored or committed" in d.reason


def test_web_flow_committer_is_not_a_person():
    assert ev(pr(U), [rv(X, "APPROVED")], commits=[cm(U, committer="web-flow")]).ok


@pytest.mark.parametrize("commits", [[], None, {}, [cm(None)], [{"author": {"login": U}}], ["x"]])
def test_missing_or_unattributable_commits_fail_closed(commits):
    if commits is None:  # None means "not supplied" to evaluate; the audit and CLI never pass None
        commits = "not a list"
    with pytest.raises(cir.InputError):
        ev(pr(U), [rv(X, "APPROVED")], commits=commits)


def test_audit_reads_commits_and_rejects_reviewer_commits(gh):
    gh.route(OPEN, [gh.pr(60, X, A, [rv(U, "APPROVED")], commits=[cm(X), cm(U), cm(U)])])
    gh.route(CLOSED, [])
    rep = _audit(gh)
    assert rep["open"][0]["ok"] is False and "authored or committed" in rep["open"][0]["reason"]
    assert any(path.startswith("/repos/o/r/pulls/60/commits") for path, _ in gh.requests)


# --------------------------------------------------------------------------- review of 77f2c30 (uooouy, 2026-12-19)


def test_commits_argument_is_mandatory():
    # leaving out the commit list must not silently skip the reviewer-commit rule
    with pytest.raises(TypeError):
        cir.evaluate(pr(), [rv(X, "APPROVED")])  # noqa


def test_audit_merged_pr_with_a_reviewer_commit_is_a_violation(gh):
    # review mutant N2: the merged loop must read commits too; it is the only loop that fails the job
    gh.route(OPEN, [])
    gh.route(CLOSED, [gh.pr(61, U, A, [rv(X, "APPROVED")], merged_at="2026-12-19T09:00:00Z",
                            commits=[cm(U), cm(X)])])
    rep = _audit(gh)
    assert not rep["ok"] and rep["merged_violations"] == [61]
    assert "authored or committed" in rep["merged"][0]["reason"]


@pytest.mark.parametrize("declared, n", [(2, 1), (1, 2), (300, 250), (251, 251)])
def test_partial_or_capped_commit_list_fails_closed(declared, n):
    with pytest.raises(cir.InputError, match="partial list"):
        cir.evaluate(pr(commits=declared), [rv(X, "APPROVED")], commits=[cm(U)] * n)


def test_exactly_the_api_cap_is_accepted_when_complete():
    assert cir.evaluate(pr(commits=250), [rv(X, "APPROVED")], commits=[cm(U)] * 250).ok


@pytest.mark.parametrize("declared", [None, 0, -1, "1", True])
def test_missing_commit_count_fails_closed(declared):
    p = pr()
    p["commits"] = declared
    with pytest.raises(cir.InputError, match="commits count"):
        cir.evaluate(p, [rv(X, "APPROVED")], commits=[cm(U)])


def test_audit_refuses_a_listing_shorter_than_the_declared_count(gh):
    gh.route(OPEN, [gh.pr(1, U, A, [rv(X, "APPROVED")])])
    gh.route("pulls/1", {**pr(U, A, 1, 300), "merged_at": None})  # declares 300; listing has 1
    gh.route(CLOSED, [])
    with pytest.raises(cir.InputError, match="partial list"):
        _audit(gh)


@pytest.mark.parametrize("message", [
    "fix\n\nCo-authored-by: xuuux-voox <334893315+xuuux-voox@users.noreply.github.com>",
    "fix\n\nco-authored-by: Someone <xuuux-voox@users.noreply.github.com>",
    "fix\n\nCo-Authored-By: XUUUX-VOOX <someone@example.com>",
])
def test_reviewer_as_co_author_cannot_approve(message):
    d = ev(pr(U), [rv(X, "APPROVED")], commits=[cm(U, message=message)])
    assert not d.ok and "co-authored" in d.reason


@pytest.mark.parametrize("message", [
    "fix\n\nCo-authored-by: Perplexity <noreply@perplexity.ai>",
    "fix\n\nCo-authored-by: uooouy <368474296+uooouy@users.noreply.github.com>",  # the author themself
    "mentions xuuux-voox in the body but has no trailer",
])
def test_other_co_authors_do_not_block(message):
    assert ev(pr(U), [rv(X, "APPROVED")], commits=[cm(U, message=message)]).ok


@pytest.mark.parametrize("meta", [None, {}, {"message": None}, "x"])
def test_commit_without_message_fails_closed(meta):
    c = cm(U)
    c["commit"] = meta
    with pytest.raises(cir.InputError, match="commit.message"):
        ev(pr(U), [rv(X, "APPROVED")], commits=[c])


def test_commit_helper_rejects_an_empty_list_on_its_own():
    # defence in depth: evaluate() already rejects declared < 1, so an empty list is also caught by the count
    # check; the helper must still refuse it if called with declared == 0 (mutant I4)
    with pytest.raises(cir.InputError, match="non-empty"):
        cir._commit_logins([], 0)
