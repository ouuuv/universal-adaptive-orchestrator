# UAO-P00-002 cross-identity review: evidence (2026-12-18)

- Branch protection change (admin `xuuux-voox`): `PATCH /branches/main/protection/required_pull_request_reviews`
  with `required_approving_review_count=1, require_last_push_approval=true, dismiss_stale_reviews=true`.
  The protection was read back and matched; `enforce_admins` was already true. `require_code_owner_reviews` is
  still false (see governance/CROSS_IDENTITY_REVIEW.md, Bootstrap).
- `tests/test_cross_identity_review.py`: 109 passed locally (85 at `77f2c30`; +24 for the `uooouy` review of `77f2c30`: merged-audit reviewer commit (N2), mandatory `commits`, partial/capped commit lists, commit-count validation, `Co-authored-by` trailers, missing `commit.message`, and a direct test of the empty-list guard) (Python 3.14). They cover all review-state sequences,
  self, third-party and owner reviews, stale SHA, SHA race, malformed data, and the CLI exit codes. Integration
  tests run against a real local HTTP server for pagination, HTTP 401/403/404/500/502, non-JSON bodies, wrong
  shapes, an off-API pagination link, endless pagination, an unreachable API, re-evaluation after a new push, and
  that the token is never included in the report. Static checks cover the workflow triggers, permissions, pinned
  actions and the absence of interpolation.
- `mutation_checks.py` -> `mutation_checks.log`: 25/25 mutants killed, 0 survived, 0 crashed, 0 timed out. This includes the 17 earlier mutants and 8 new ones from the `uooouy` review of `77f2c30`: N2 (merged audit does not read commits), C1 (`commits` optional again), C2 (partial list accepted), C3 (250 cap ignored), C4 (count not validated), C5/C6 (co-author trailers ignored, by address or by name), C7 (`commit.message` not required). On the first run, I4 (empty list accepted) survived because the new count check also catches an empty list. A direct test of the guard now kills it. A mutant counts as killed only if pytest exits with 1; crashes and timeouts are counted separately.
- `live_audit_via_gh.py` -> `live_audit_2026-12-18.json`: live audit of this repository, run read-only through
  the `gh` CLI, with PASS. Rerun after the review fixes: #58 merged with a counterpart approval, #57 approved (carried forward to `ffd3336`), and #59-#62 not passing until approved.
  A direct-token run in the agent sandbox got HTTP 401 and failed closed (exit 2), as designed.
- Reviews by `xuuux-voox` were made by an AI agent operating that account. They are formal GitHub reviews, not
  human reviews.

- `live_audit_2026-12-19.json`: rerun after these fixes with real commit lists (count and `commit.message` checks active): `ok: true`, no merged violations. #58 passes; #57, #59, #61, #62 and #63 are not passing (latest decisive review is CHANGES_REQUESTED). The 2026-12-18 snapshot is kept unchanged; it was taken while #60 was open and shows its violation.
- REV3 record: `roadmap/decisions/2026-12-18_OWNER_DIRECTIVE_REV3.md`. It **directs** the OD-06 rule but does not formally decide OD-06: OD-06 depends on OD-01, which stays open, and the record is an unverifiable agent transcription.

## PR #60 identity incident and the move to a clean PR

Commits `d5805c2` and `9d542ac` on PR #60 were written by the author-side agent (the one operating
`xuuux-voox`). Between sessions the sandbox credentials and the `GIT_AUTHOR_*`/`GIT_COMMITTER_*` environment were
switched to `uooouy`, so those commits were pushed as `uooouy`, the PR's required reviewer. This was disclosed on
PR #60 (comment 7846152044). The rule that this PR now enforces (reviewers must not have authored or committed
in the PR) makes #60 unmergeable, so the same tree was re-committed as one `xuuux-voox` commit on a new branch
and #60 was closed. `live_audit_2026-12-18.json` was regenerated through `gh` with the new rule. It flags #60
("required reviewer 'uooouy' authored or committed a commit in this pull request"), and merged #58 still passes.
