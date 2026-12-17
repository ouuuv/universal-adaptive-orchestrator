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

Mutation checks (each made `tests/test_personas.py` fail): persona given an operation the code refuses;
surplus role added to a persona; code widened (`submit_workflow` also admits `approver`).
