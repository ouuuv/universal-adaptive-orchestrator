# UAO-P00-003 — mandatory Work ID policy: evidence (2026-12-17)

Base: `main` = `05e69120226cd3f41275948fd63f7fac623fc539`. Environment: local sandbox, Python 3.14.8.
Nothing from a previous agent's local environment was found on `main` or on any remote branch, so this was built
from scratch.

## Historical compliance (recomputed; the reported 19/41 = 46 % is not reproducible)

Input: `prs-2026-12-17.json` (`gh pr list --state all --json number,title,headRefName,state,author`, 42 PRs).

| rule | all PRs | merged PRs |
|---|---|---|
| strict (this policy: `UAO-Pnn-nnn` in title, same ID in branch; dependabot attributed to UAO-P08-003) | 17 / 42 | 16 / 40 (12 of them dependabot) |
| lenient (`Pnn-nnn` in title or branch, ID exists in the active roadmap) | 15 / 42 | 13 / 40 |

`compliance-report.json` lists every PR and why it fails. History is not rewritten. PRs #36 and #37 are attributed
in `governance/work_id_record_corrections.yaml`; other historical non-compliant PRs are listed, not corrected,
because their Work ID cannot be determined without guessing.

## Deliverables

| # | deliverable | state |
|---|---|---|
| 1 | policy file `governance/work_id_policy.yaml` | done (DRAFT) |
| 2 | enforcement tool `tools/work_id_policy.py` (fail closed) | done |
| 3 | workflow `.github/workflows/work-id-policy.yml`: the registry check runs on push to main and a daily schedule, and on a PR it validates the base branch's registers (a PR's own registers are validated before merge by `tests/test_work_id_policy.py` in the normal test job); the PR check runs under `pull_request_target` on opened/edited/synchronize/reopened, so the workflow definition, tool, policy, registers and roadmap all come from the base branch and no PR code runs | done |
| 4 | emergency exception register with approver, evidence and link deadline | done |
| 5 | expired unlinked exception fails the daily scheduled run and every push/PR | done |
| 6 | record corrections for #36/#37 | done |
| 7 | negative tests (`tests/test_work_id_policy.py`, 45) | done |
| 8 | owner adoption recorded in `roadmap/decisions/` | open (owner) |
| 9 | `work-id-policy` made a required status check | open (repository admin) |
| 10 | first PR enforced by the merged check | open (after merge) |

## Independent review (`independent_agent_review`, not human)

The first head (`d95467b`) got CHANGES_REQUESTED, and the follow-up commit addresses findings 1–6:

1. A PR could register its own exception or Work ID. The PR check now reads everything from the base branch.
2. A missing `requested_by` skipped the self-approval check. `requested_by` is now required, and an exception
   approved by the PR author is rejected.
3. A future `approved_on` was accepted. It is now rejected.
4. Editing a PR's title or body did not re-run the check. The `edited` event type is now included.
5. Expiry was only detected on a push. A daily scheduled run now catches it.
6. A malformed entry crashed the tool. It is now a configuration error (exit 2).

Findings 7 (a human commit on a dependabot branch stays exempt) and 9 (regex boundaries) are accepted as low risk
and listed below.

Re-review of `a137ade` (CHANGES_REQUESTED) and the follow-up commit:

- A (HIGH): under `pull_request`, GitHub runs the workflow definition from the PR's own merge commit, so a PR could
  rewrite the check. The check now runs under `pull_request_target`, which uses the base-branch definition.
  Only the base ref is checked out, with `persist-credentials: false`.
- B (MEDIUM): requester, approver and PR author were compared case-sensitively. They are now compared as GitHub
  logins (trimmed, without a leading `@`, casefolded). The two new tests fail with the old comparison (mutation
  checked).
- C (LOW): the test count is corrected.

## Limits
- Bootstrap: `pull_request_target` runs only workflows that already exist on the base branch. The PR that
  introduces this workflow therefore gets no PR check; it was verified locally and by the reviewer's simulated base
  worktree. The check applies from the first PR after the merge.
- A change to this workflow, the tool, the policy or the registers takes effect only after it is merged to main.
  Such a change should get a review independent of its author. CODEOWNERS and required reviews are not configured
  (that needs owner/admin, UAO-P00-002).
- `work-id-policy` is not a required status check. Even once it is, another workflow added by a PR can report a job
  with the same name. The owner should pin the required check to the GitHub Actions app and protect
  `.github/workflows/`.
- A PR that adds a new Work ID to the roadmap cannot cite it in its own title; it must cite an existing one.
- A dependabot branch stays exempt even if a human pushes to it (review finding 7).
- `approved_by` is not checked against the responsibility matrix (holders unassigned, UAO-P00-002).

- The check reads the PR title, branch, author and body from the GitHub event; it does not inspect commit messages.
- Dependabot attribution to UAO-P08-003 is a policy choice inside the DRAFT and needs owner approval.
