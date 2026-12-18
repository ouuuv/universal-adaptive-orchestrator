# UAO-P00-002: owner decisions recorded as gates (handoff directive, wave 5)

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
- `tools/owner_decisions.py check` enforces these rules:
  - No DECIDED entry without a record file in `roadmap/decisions/`.
  - No decision by the implementing account (uooouy), and none by any account other than the confirmed owner.
  - No decision before its dependencies.
  - No confirmed owner without a DECIDED OD-01.
  - The matrix cannot leave DRAFT without a DECIDED OD-02.
  - Only known statuses, Work IDs that exist in the roadmap, known references and unique IDs.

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
- `tests/test_owner_decisions_register.py`, 14 tests:
  - The committed register is consistent and nothing is decided.
  - A correctly recorded chain (OD-01, then OD-02 by the confirmed owner) is accepted.
  - 11 negative cases: self-approval, an unconfirmed account, a skipped dependency, a missing record, a record
    outside roadmap/decisions, an owner set without OD-01, the matrix approved silently, an agent-made status, an
    unknown Work ID, an unknown reference and a duplicate ID.
  - The CLI passes.
- `pytest.log`: exit 0.
- `mutation_checks.py`: 9 mutants, each removing one rule, all killed (`mutation_checks.log`).
- `tools/build_traceability.py --check`, `tools/build_governance.py --check`, `tools/build_active_roadmap.py --check`
  and `tools/work_id_policy.py check-registry` all pass. No roadmap file changed.

## Not done
- No owner decision is made or implied.
- UAO-P00-002 and UAO-P00-003 stay IN_PROGRESS.
- The register is not yet a CI step of its own; it runs through pytest.
