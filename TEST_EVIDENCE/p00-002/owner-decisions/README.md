# UAO-P00-002: owner decisions recorded as gates (handoff directive, wave 5)

Directive source (INFO-1 of the #57 review): the handoff file `UAO_HANDOFF_DIRECTIVE_NEW_AGENT_2026-12-18.md`, given
to the implementing agent in its session, sha256 `d4a65c34181eed9dd2334886df7a512106e7ef50ee4b99868fc07da8ba735341`.
It is not committed to this repository, so this hash is the only check a reader has; it is not an owner decision.

The directive (2026-12-18, wave 5) says to "record the owner-identity conflict as a required decision, not as a
guess". It also says to design the trusted Work ID check for PRs, and not to attribute an owner decision to an
unconfirmed account.

## Change
- `governance/owner_decisions_required.yaml` lists nine OPEN owner decisions, with facts, options and dependencies:
  - OD-01: the owner account (Q1: @uooouy versus xuuux-voox; ouuuv is an organization).
  - OD-02: approval of the responsibility matrix.
  - OD-03: holders for independent_reviewer and site_owner.
  - OD-04: allow `pull_request_target` for `.github/workflows/work-id-policy.yml` only, through an Actions event policy.
  - OD-05: make work-id-policy a required check.
  - OD-06: CODEOWNERS and required reviews for workflows, governance and roadmap.
  - OD-07: adoption of the Work ID policy.
  - OD-08: approval of the P01-001 personas and G1-G8.
  - OD-09: owner acceptance of UAO-P06-111.
  - `confirmed_owner_account` is null.
- `tools/owner_decisions.py check` (offline) is a consistency check only. It rejects:
  - a DECIDED entry without a record file that resolves inside `roadmap/decisions/` (no `..` traversal) and names
    the decision id and the deciding account;
  - a DECIDED entry without an `evidence_url` pointing to a pull-request review on this repository;
  - a decision by either implementing account (`uooouy`, `xuuux-voox`), by nobody, or by an account other than the
    confirmed owner (logins compared case-insensitively);
  - a decision made before its dependencies;
  - a confirmed owner without a DECIDED OD-01, or one that is an implementing account;
  - an `implementing_accounts` list that is not exactly `[uooouy, xuuux-voox]`, which is pinned in the tool;
  - a matrix that leaves DRAFT without a DECIDED OD-02;
  - unknown statuses, Work IDs missing from the roadmap, unknown `depends_on`/`blocks` references and duplicate IDs.
- What offline cannot prove (MEDIUM-1 of the #57 review): `decided_by_account` is self-declared text. Main now
  requires one counterpart approval, but both accounts are operated by AI implementing agents, so the two of them
  together could still merge a consistent but false entry. The YAML header and this
  README no longer claim that the offline check prevents self-approval.
- `tools/owner_decisions.py check --online` binds each DECIDED entry to GitHub. Through `gh api` it requires the review
  named by `evidence_url` to be APPROVED, written by `decided_by_account`, and written by someone other than the PR
  author and either implementing account. It is not run in CI (no entry is DECIDED yet, and CI has no token for it). A
  human still has to confirm that the GitHub account belongs to the owner.

## OD-04 design note (P00-003)
- The existing `work-id-policy.yml` is already the right trusted design. It runs under `pull_request_target`, checks
  out only the base ref, uses `persist-credentials: false` and `contents: read`, and passes PR text through env only.
- It fails only because GitHub has blocked the event in public repositories since 2026-12-02, unless an Actions event
  policy allows it. Workflow-file targeting can allow specific workflows
  (https://github.blog/changelog/2026-11-02-pull_request_target-blocked-by-default-december-2/).
- The implementing account has admin rights, but it did not change this security setting. That choice is the
  owner's (OD-04).
- `workflow_run` with a commit status was not chosen. It needs `statuses: write`, a write permission the directive
  forbids adding for this, and it is untested.
- The `pull_request` advisory check of PR #48 stays advisory.

## Tests and mutation
- `tests/test_owner_decisions_register.py`, 50 tests:
  - Positive: the committed register is consistent and nothing is decided; a correctly recorded chain (OD-01, then
    OD-02, each with a naming record and a review URL) passes offline and online with an APPROVED owner review.
  - Both implementing accounts are pinned, and the register must declare exactly them (8 malformed variants).
  - #57 review 6414257538: neither implementing account, in any letter case, may decide (4 cases), be the confirmed
    owner (3 cases) or write the proving review (3 cases); owner logins match case-insensitively (1 case).
  - The #57 reviewer's MEDIUM-1 probe (all nine DECIDED by xuuux-voox, pointing at CR-0006-D1) is rejected.
  - Online binding, 5 negative cases: a review that is not APPROVED, a review by another account, a review by the PR
    author, a review by the implementing account, and a failed fetch.
  - Offline, 19 negative cases, including self-approval, a missing decider, path traversal, a record that does not
    name the decision, a missing or foreign evidence URL, an owner equal to the implementer, an OD-01 owner mismatch
    and an unknown `blocks` reference.
  - CLI: it passes on the committed register, exits 1 on a bad register and exits 2 on unknown arguments.
- `pytest.log`: exit 0.
- `mutation_checks.py`: 25 mutants, each removing one rule, all killed (`mutation_checks.log`). Only pytest exit 1
  counts as a kill; any other non-zero exit is reported as CRASH and fails the script. They include the three
  mutants that survived in the first #57 review (missing decider allowed, `blocks` ignored, the CLI always exiting 0)
  and four for review 6414257538: only `uooouy` pinned, an implementer writing the proving review, duplicate
  implementing accounts accepted, and case-sensitive login comparison.
- `tools/build_traceability.py --check`, `tools/build_governance.py --check`, `tools/build_active_roadmap.py --check`
  and `tools/work_id_policy.py check-registry` all pass. No roadmap file changed.

## Not done
- No owner decision is made or implied.
- UAO-P00-002 and UAO-P00-003 stay IN_PROGRESS.
- The register is not yet a CI step of its own; the offline check runs through pytest. The online check has never run
  against a real owner review, because none exists yet.

## Response to review 6414257538 (xuuux-voox, CHANGES_REQUESTED on `ffd3336`)
1. Done: `IMPLEMENTING_ACCOUNTS = {"uooouy", "xuuux-voox"}` is pinned and the register must declare exactly it.
2. Done: both are refused as `decided_by_account`, as `confirmed_owner_account` and as the online review author.
   Logins are compared case-insensitively, so `Xuuux-Voox` is not a separate account.
3. Done: negative tests for each use and four new mutants (above).
4. Done differently: the stale OD-06 fact is replaced (main now requires 1 approval and last-push approval). OD-06
   stays **OPEN**, and is not marked DECIDED. This register's own rules say OD-06 depends on OD-01, which is open,
   and that a DECIDED entry needs a record by the confirmed owner. The REV3 record in PR #63 is an agent
   transcription of a session message that the repository cannot verify. It is cited as a fact, not as a decision.
   OD-01 now also states that `xuuux-voox` cannot be the owner account, since REV3 makes it an implementer.
5. Done: the PR description carries the real counts.
