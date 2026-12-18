# UAO-P00-002 cross-identity review: evidence (2026-12-18)

- Branch protection change (admin `xuuux-voox`): `PATCH /branches/main/protection/required_pull_request_reviews`
  with `required_approving_review_count=1, require_last_push_approval=true, dismiss_stale_reviews=true`.
  The protection was read back and matched; `enforce_admins` was already true. `require_code_owner_reviews` is
  still false (see governance/CROSS_IDENTITY_REVIEW.md, Bootstrap).
- `tests/test_cross_identity_review.py`: 74 passed locally (68 at `c96f2f5`; +6 for the `uooouy` review: X10 now has 5 cases instead of 1, X6 adds 2 tests, and the X4 test was rewritten in place) (Python 3.14). They cover all review-state sequences,
  self, third-party and owner reviews, stale SHA, SHA race, malformed data, and the CLI exit codes. Integration
  tests run against a real local HTTP server for pagination, HTTP 401/403/404/500/502, non-JSON bodies, wrong
  shapes, an off-API pagination link, endless pagination, an unreachable API, re-evaluation after a new push, and
  that the token is never included in the report. Static checks cover the workflow triggers, permissions, pinned
  actions and the absence of interpolation.
- `mutation_checks.py` -> `mutation_checks.log`: 12/12 mutants killed, including X4 (no page limit; it now fails in under a second instead of hanging), X6 and X10 from the `uooouy` review on `c96f2f5`. A mutant counts as killed only if pytest exits with 1; crashes and timeouts are counted separately.
- `live_audit_via_gh.py` -> `live_audit_2026-12-18.json`: live audit of this repository, run read-only through
  the `gh` CLI, with PASS. Rerun after the review fixes: #58 merged with a counterpart approval, #57 approved (carried forward to `ffd3336`), and #59-#62 not passing until approved.
  A direct-token run in the agent sandbox got HTTP 401 and failed closed (exit 2), as designed.
- Reviews by `xuuux-voox` were made by an AI agent operating that account. They are formal GitHub reviews, not
  human reviews.

- Decision record for OD-06: `roadmap/decisions/2026-12-18_OWNER_DIRECTIVE_REV3.md`. OD-01 stays open.
