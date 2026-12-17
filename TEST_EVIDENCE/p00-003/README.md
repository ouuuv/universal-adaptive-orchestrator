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
| 3 | CI job `work-id-policy` (registry every run, PR check on pull requests) | done |
| 4 | emergency exception register with approver, evidence and link deadline | done |
| 5 | expired unlinked exception fails CI | done |
| 6 | record corrections for #36/#37 | done |
| 7 | negative tests (`tests/test_work_id_policy.py`, 32) | done |
| 8 | owner adoption recorded in `roadmap/decisions/` | open (owner) |
| 9 | `work-id-policy` made a required status check | open (repository admin) |
| 10 | first PR enforced by the merged check | open (after merge) |

## Limits

- The check reads the PR title, branch, author and body from the GitHub event; it does not inspect commit messages.
- Dependabot attribution to UAO-P08-003 is a policy choice inside the DRAFT and needs owner approval.
