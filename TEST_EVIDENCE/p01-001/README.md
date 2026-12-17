# UAO-P01-001 — personas: evidence (2026-12-17)

Base `main` = `05e69120226cd3f41275948fd63f7fac623fc539`; Python 3.14.8, local sandbox.
No earlier persona draft exists on `main` or any remote branch (`git grep -il persona` over all remote branches),
so the previous agent's local draft is not available and was not assumed.

| # | deliverable | state |
|---|---|---|
| 1 | personas for every charter §5 user (7) plus approver, data steward, OT site owner, OT safety officer, monitoring integration | done (DRAFT) |
| 2 | goals, tasks, context, information needs, permissions (allowed/denied), approvals, risks, success metrics per persona | done |
| 3 | permissions checked against the code (derived from source, not copied) | done |
| 4 | no unjustified role (surplus-role test; admin only for platform owner and tenant admin) | done |
| 5 | charter/code gaps recorded (G1–G8) | done |
| 6 | generated view + CI check (`tools/build_governance.py --check`) | done |
| 7 | tool runs without the uao package (jsonschema/pydantic root cause) | done |
| 8 | owner/product-owner approval recorded | open |
| 9 | decision on gaps G1–G8 | open |
| 10 | personas reviewed by an independent reviewer | open |

Mutation checks. Earlier, by hand: a persona given an operation the code refuses, a surplus role added to a
persona, and the code widened. Since the independent review of `c957772` (CHANGES_REQUESTED, agent review, not
human), `mutation_checks.py` applies five source mutations and reverts each one; output in `mutation-checks.log`.
Every mutation makes `tests/test_personas.py` fail:

- M1 `submit_workflow` also admits `approver`: assertion failure.
- M2 an `audit_list` has() argument passed through a variable: Unreadable.
- M3 `audit_list` widened through `"operator" in p.roles`: Unreadable.
- M4 the default generic approvers widened to `submitter`: assertion failure, since that set is now read from
  control.py, not hand-coded.
- M5 `audit_verify` guard with `pass` instead of `raise`: Unreadable.

The platform-only set (`create_tenant`) is also read from the code: the `tenant_id == "*"` condition inside a
raising guard.

Limits: this is static analysis of the listed functions, not a behavioural test that calls each operation with
one principal per role. It does not see role logic in helpers the guarded functions delegate to, or in the callers
of a returned predicate (`_may_verify`). A behavioural matrix test remains open.
