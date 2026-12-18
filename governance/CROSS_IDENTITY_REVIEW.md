# Cross-identity review (UAO-P00-002)

Rule: a change by `uooouy` needs a formal GitHub review in state `APPROVED` from `xuuux-voox`, and a change by
`xuuux-voox` needs one from `uooouy`. The approval must be on the current head SHA. It must not be dismissed or
superseded by a later `CHANGES_REQUESTED` from the same reviewer. Comments, agent reports, CI results and
self-approval never count.

## Enforcement layers

| Layer | What it enforces | Status (2026-12-18) |
|---|---|---|
| Branch protection on `main` | 1 approving review, `require_last_push_approval`, `dismiss_stale_reviews`, `enforce_admins`, 11 required checks, strict up-to-date, conversation resolution | VERIFIED via `GET /branches/main/protection` by `xuuux-voox` (admin) after the change |
| `require_code_owner_reviews` + CODEOWNERS `* @uooouy @xuuux-voox` | an approval from a third account (including the owner account `ouuuv`) does not satisfy `main` | PENDING: enabled only after this CODEOWNERS is on `main`. Enabling it earlier, with `* @uooouy` alone, would make every `uooouy` PR unmergeable. |
| `tools/cross_identity_review.py audit` + `.github/workflows/cross-identity-audit.yml` | an independent, fail-closed re-check of every open PR and every PR merged after `enforced_since` | IMPLEMENTED; the live run through the `gh` CLI passed (see `TEST_EVIDENCE/p00-002/cross-identity/`); the first Actions run happens after merge |

Today the repository has exactly two collaborators, both admins (`GET /collaborators`). Under the first layer,
a PR author cannot approve their own PR, and the last pusher cannot provide the approval. The only approval that
can count is therefore the counterpart's.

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
than 50 pages; a head SHA that changed between the listing and the detail read (SHA race); a missing token. The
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
