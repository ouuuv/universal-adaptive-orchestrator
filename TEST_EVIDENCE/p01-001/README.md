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
persona, and the code widened.

Independent agent review (not human) of `c957772` and of `b802eab` came back CHANGES_REQUESTED both times. The
extractor now reads every guard with three-valued (Kleene) logic:

- A guard counts only if it is a top-level `if <cond>: raise` with nothing before it that can return or swallow it
  (a `run_tx(_tx)` transaction body is followed).
- <cond> must be definitely true when every has()/is_admin is false. Any non-role operand is unknown.
- The approval decision guard is pinned to its exact expression.
- `Principal.has`/`is_admin` are checked behaviourally, one principal per role.
- The extracted role sets are identical to those of the previous extractor.

Round 4 (`59464af`, CHANGES_REQUESTED) added further rules:

- the predicate must be on the function's single `Principal` parameter;
- before the guard, only a docstring, an import, a validation `if <no calls>: raise`, or an assignment to a local
  name other than the principal without `.roles` is allowed;
- only route decorators and staticmethod/classmethod are allowed;
- the guard must raise `Forbidden`;
- a role constant may not be rebound (AugAssign, AnnAssign or a non-literal Assign).

Round 5 (`6231cbc`, CHANGES_REQUESTED) added more:

- a constant counts as rebound under any binding form: tuple unpacking, starred, for/with/comprehension targets,
  walrus, del, import, def/class or parameter;
- the transaction body may not shadow or rebind the principal;
- a walrus or reflective mutation (`setattr`, `__setattr__`, `__dict__`) is not allowed before the guard;
- `Forbidden` must be bound exactly once, by an import from the common module;
- a listed function may not be rebound or wrapped after its definition.

Round 6 (`b2e4530`, CHANGES_REQUESTED: D1–D4 not caught) added more:

- a def, lambda or transaction body before the guard must be inert at definition time: no decorators, no positional
  or keyword-only defaults, and annotations without a call, walrus, lambda, await or yield (D1, D2, D3, D5, D6, D8);
  a class definition before the guard is rejected;
- a route's principal parameter must default to exactly `Depends(principal)`, with `principal` bound once as a
  function and `Depends` bound only by an import; a non-route function's principal parameter may not have a
  default (D4, D7).

Round 7 (`1582193`, CHANGES_REQUESTED: E1–E3 not caught; the reviewer showed E1 and E2 working in a standalone
FastAPI demo, because FastAPI caches `Depends(principal)` per request and a sibling dependency gets the same object):

- a guarded route may have no other per-request code: every other parameter default may call only `Body`, `Query`,
  `Header` or `Path`, each bound only by `from fastapi import ...` (E1);
- the route decorator must be exactly `app.<method>("<path>")`, with no keywords such as `dependencies=` (E2);
- `Depends` must be bound only by `from fastapi import Depends`, not under an alias or from another module (E3);
- `FastAPI(..., dependencies=...)`, `include_router`, `add_api_route` and `api_route` in the module are rejected
  (E4, added by the implementer).

`mutation_checks.py` applies 39 source mutations (M1–M5, N1–N9, B1–B6, B8, C1–C6, D1–D8, E1–E4) and restores each
one. A mutation counts as caught only with the expected marker (AssertionError or Unreadable). Output is in
`mutation-checks.log`: 39/39 caught, rc 0. D1–D4 and E1–E3 come from the review rounds 6 and 7; D5–D8 and E4 are
variants added by the implementer.

Limits: this is static analysis of the listed functions, not a behavioural test that calls each operation with
one principal per role. It does not see:

- role logic in helpers that a guarded function calls before or after its guard, such as `_tenant()`;
- the callers of a returned predicate (`_may_verify`);
- exceptions raised by the guard expression itself;
- side effects in the right-hand side of an assignment allowed before the guard (for example
  `tenant = self._tenant(actor, ...)`; a called function could do work, or change the principal's internals
  through code outside the analysed function);
- what `principal()` itself returns (it is pinned by name, not analysed), and HTTP middleware or request state that
  `principal()` might read;
- `setattr(obj, "transition_capability", ...)` with a computed name, or monkey-patching from another module;
- routes or methods that are not listed in `FUNCTIONS`. A new unguarded endpoint is not detected (review B7);
  an inventory test of every `@app` route and public ControlPlane method against an explicit allow-list is open.

A behavioural matrix test remains open.
