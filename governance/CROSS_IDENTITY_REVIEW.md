# Cross-identity review (UAO-P00-002)

Decision record: [`roadmap/decisions/2026-12-18_OWNER_DIRECTIVE_REV3.md`](../roadmap/decisions/2026-12-18_OWNER_DIRECTIVE_REV3.md)
(REV3 §5, §7.6 and §8). REV3 directs the rule below. It does not formally decide OD-06 of the owner-decision
register: OD-06 depends on OD-01 (the identity of the owner account), which stays open, and the record is an agent
transcription that the repository cannot verify.

Rule: a change by `uooouy` needs a formal GitHub review in state `APPROVED` from `xuuux-voox`, and a change by
`xuuux-voox` needs one from `uooouy`. The approval must be on the current head SHA. It must not be dismissed or
superseded by a later `CHANGES_REQUESTED` from the same reviewer. Comments, agent reports, CI results and
self-approval never count.

## Enforcement layers

| Layer | What it enforces | Status (2026-12-18) |
|---|---|---|
| Branch protection on `main` | 1 approving review, `require_last_push_approval`, `dismiss_stale_reviews`, `enforce_admins`, 11 required checks, strict up-to-date, conversation resolution | VERIFIED via `GET /branches/main/protection` by `xuuux-voox` (admin) after the change |
| `require_code_owner_reviews` + CODEOWNERS `* @uooouy @xuuux-voox` | an approval from any third collaborator added later does not satisfy `main` (`ouuuv` is an Organization and cannot review at all) | PENDING: enabled only after this CODEOWNERS is on `main`. Enabling it earlier, with `* @uooouy` alone, would make every `uooouy` PR unmergeable. |
| `tools/cross_identity_review.py audit` + `.github/workflows/cross-identity-audit.yml` | an independent, fail-closed re-check of every open PR and every PR merged after `enforced_since` | IMPLEMENTED; the live run through the `gh` CLI passed (see `TEST_EVIDENCE/p00-002/cross-identity/`); the first Actions run happens after merge |

Today the repository has exactly two collaborators, both admins (`GET /collaborators`). Under the first layer,
a PR author cannot approve their own PR, and the last pusher cannot provide the approval. The only approval that
can count is therefore the counterpart's.

## What this is not

- **Not human review.** Both accounts are operated by AI agents, so mutual review is review of one agent by
  another. It is the review REV3 §5 requires, and it does not replace an owner decision or a human sign-off.
- **Not tamper-proof against an admin.** Both accounts are admins (and `uooouy` owns the organization), so either
  can change branch protection. The audit detects a bad merge after the fact. It does not prevent one, and it
  cannot read the protection settings (`GITHUB_TOKEN` has no administration scope).
- **Commit authorship is checked, but only by GitHub login.** Since the PR #60 incident, the audit also reads
  every commit of the PR. It fails if the required reviewer authored or committed any of them (GitHub's
  `web-flow` committer is ignored), and it fails closed if a commit's author is not linked to a GitHub account.
  `require_last_push_approval` covers the last pusher natively. A login says which credential was used, not which
  agent or person wrote the change. That is exactly how PR #60 failed: author-side work was pushed under the
  reviewer's credential after the sandbox identity was switched.
  - Attribution comes from the commit e-mail that GitHub maps to a login, and that e-mail can be set freely.
    Forging the reviewer's e-mail only blocks the PR (fail closed). The reverse case cannot be detected: commits
    written by the reviewer but recorded under the author's e-mail and pushed with the author's credential look
    exactly like the author's own work. No commit in this repository is signed, so there is no stronger signal.
    The remaining control against that is procedural.
  - `Co-authored-by` trailers are also checked: a trailer that names the required reviewer by noreply address or
    by login fails the PR. Trailers that name other parties (for example tooling) are ignored.
  - The commit list must be complete. `GET /pulls/{n}/commits` returns at most 250 commits, so the evaluator
    compares the list with the PR's own `commits` count and fails closed when they differ or the count is above
    250.
- **Not a check of direct pushes.** A push to `main` without a PR is prevented by branch protection, and the
  audit does not detect it.

## GitHub semantics inherited

"Approval on the current head" uses GitHub's own meaning. When a branch is updated by merging `main` and the PR
diff does not change, GitHub does **not** dismiss the approval. It moves the review's `commit_id` to the new head,
which was observed live on #57 (`f0699fe` -> `ffd3336`, review 6405596104). `dismiss_stale_reviews` dismisses
only when the diff changes, so the checker accepts such a carried-forward approval just as GitHub does.

## Why there is no PR-event check run (supersedes PR #59's workflow)

- `pull_request_target` is blocked by GitHub by default in public repositories. Every run, including the run on
  PR #59 head `19b4418`, ended in `startup_failure`.
- `pull_request` and `pull_request_review` run the workflow file from the PR merge ref, so a PR can edit the
  workflow and publish `success`. Any workflow in a PR can also create a check run with any name through the
  GitHub Actions app. A check run published by a PR-event workflow is therefore not a trusted required check.
- The audit therefore runs only on `schedule`, `workflow_dispatch` and `push` to `main`. It has read-only
  permissions, checks out the default branch and executes no PR code.

## Fail-closed behaviour

The following cases fail closed: an unknown review state; a missing or malformed author, SHA, review id, commit id
or timestamp; any non-200 API response; a non-JSON or wrongly shaped body; a pagination link outside the API; more
than 50 pages; a commit list that is missing, unattributable, without `commit.message`, or shorter or longer than
the PR's `commits` count (or a PR with more than 250 commits); a head SHA that changed between the listing and the detail read (SHA race); a missing token. The
`check` command exits with 0 for pass, 1 for a violation, and 2 for an input or API error.

## Bootstrap (one time)

The PR that adds this file was reviewed under the first layer only: GitHub's native review rule with 1 approval
and last-push approval. It is the bootstrap PR for CODEOWNERS. After it merges:
1. enable `require_code_owner_reviews` on `main` and verify it through the protection API;
2. run `cross-identity-audit` with `workflow_dispatch` and keep the run id as evidence;
3. do not make `cross-identity-audit` a required status check. It does not run on PR events. The native rule is
   the gate.

## History before `enforced_since`

PRs merged before 2026-12-18T06:00Z (up to #56) were merged under `required_approving_review_count: 0` and have
no counterpart review. They are history and were not re-judged. Re-reviewing them is a separate decision.
