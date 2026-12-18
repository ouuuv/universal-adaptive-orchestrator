# UAO handoff status: 2026-12-18 (REV3 directive)

Recorded by an AI engineering agent operating the account `xuuux-voox`. This is a live-verified snapshot of
GitHub state at about 06:00-07:00Z. The labels are VERIFIED, IMPLEMENTED BUT NOT VERIFIED, PARTIALLY VERIFIED,
EXTERNALLY_GATED, BLOCKED and NOT STARTED.

## Repository and identities (VERIFIED)
- `main` at handoff: `0113418dd1b544c0204dfc70d50d02764af12f33`. After merging #58: `28be2fab7cc48e46a9c9112f2c7eec409fe2ea29`.
- Collaborators (`GET /collaborators`): `xuuux-voox` admin and `uooouy` admin. No admin change was needed or made.

## Branch protection on `main`
| Setting | Before | Now | Evidence |
|---|---|---|---|
| required approving reviews | 0 | 1 | VERIFIED (protection API read-back) |
| require_last_push_approval | false | true | VERIFIED |
| dismiss_stale_reviews | true | true | VERIFIED |
| enforce_admins | true | true | VERIFIED |
| require_code_owner_reviews | false | false | PENDING: enable after #60 (CODEOWNERS for both accounts) merges |
| required checks (strict) | 11: baseline-integrity, tests py3.11-3.14, package, distributed-postgres, admin-ui-smoke, codeql x3 | unchanged | VERIFIED |
| force push / deletion | blocked | blocked | VERIFIED; rulesets `protect-all-branches-history` and `protect-all-tags` are active |

Finding: before this change, PRs #45-#56 were merged with 0 required approvals and no counterpart review. This is
recorded as history and was not re-judged.

## Cross-identity review
- PR #59 (`uooouy`): CHANGES_REQUESTED by `xuuux-voox` on `19b4418` (review 6405599434). Its `pull_request_target`
  runs ended in `startup_failure`, because GitHub blocks that event in public repositories by default.
  `pull_request_review` runs the PR's own workflow file, so the result can be forged.
- The rule is now enforced natively (see the table). PR #60 (`xuuux-voox`) adds CODEOWNERS for both accounts, a
  fail-closed checker and a trusted-trigger audit. 68 tests pass and 9/9 mutants are killed. The live audit
  passed. #60 needs a formal APPROVED review from `uooouy`.
- Status: PARTIALLY VERIFIED. The native rule is verified in the settings and was used for #58. The Actions audit
  has not run yet; it first runs after #60 merges.

## Pull requests
| PR | Author | Status | Note |
|---|---|---|---|
| #57 OD-01..OD-09 register | uooouy | APPROVED by xuuux-voox on `f0699fe`; BEHIND main | needs a base update by `uooouy`, then re-approval (stale approvals are dismissed) |
| #58 F17 labels | uooouy | MERGED `28be2fa` (squash) | APPROVED by xuuux-voox on `ebc5b08`; all required checks green |
| #59 cross-identity workflow | uooouy | CHANGES_REQUESTED | superseded by #60 |
| #60 cross-identity audit | xuuux-voox | open | needs `uooouy` |
| #61 P11-009 F9 completion + F17 fail-closed | xuuux-voox | open | needs `uooouy` |

## Roadmap (`roadmap/ROADMAP.active.csv`, live count)
154 Work IDs: 18 DONE, 14 IN_PROGRESS, 122 NOT_STARTED. This pass changed no status. Full per-Work-ID
traceability (requirement -> code -> tests -> evidence) has NOT been rebuilt yet. `REQUIREMENTS_TRACEABILITY.csv`
(checked by `tools/build_traceability.py --check`) remains the current artifact.

## UAO-P11-009 findings (live check)
| Finding | State |
|---|---|
| F1-F8, F10-F16 | merged into main (PRs #42, #47, #49, #50, #52, #55, #56); IMPLEMENTED, with tests |
| F17 | merged (#58); the fail-closed follow-up is in #61 |
| F9 | the provenance was merged; the digest binding is in #61 |
| F18 | OPEN (mutants M5, M6, M13 and the section 2 coverage gaps) |
UAO-P11-009 stays IN_PROGRESS. Agent reviews are not human reviews, and no human labels exist.

## Tests run by this agent (local, Python 3.14.8)
- Full suite on `main` at `28be2fa`: one failure, `tests/security/test_sbom.py`, caused by the environment. `httpx`
  was missing in the sandbox and `httpx2` was installed instead; CI on main is green. The rerun with `httpx`
  installed is recorded in the PR #60 discussion.
- `tests/test_cross_identity_review.py`: 68 passed. Evaluation suites: 198 passed (on #58 and on #61).

## External gates (EXTERNALLY_GATED, unchanged)
A real LLM provider, real human labels, OIDC/SAML IdP, PLC/OPC UA/MQTT/ERP, KMS/HSM, PITR on a separate host,
and multi-host production and performance evidence. None of these was available in this pass.

## Blocked on the counterpart identity
Every PR authored by `xuuux-voox` needs a formal review from `uooouy`. The agent cannot and must not provide it.
Staging and production readiness: NOT VERIFIED. No production claim is made.
