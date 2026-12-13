# Governance

## Decision rights

| Decision | Who decides | Record |
|---|---|---|
| Product scope, charter, roadmap baseline | Project owner (@uooouy) | `spec/baseline/`, `roadmap/active_changes.yaml` |
| Architecture (stack, state, coordination, security boundaries) | Maintainers, approved by project owner | ADR in `ARCHITECTURE_DECISIONS/` |
| Merges to `main` | Maintainers via PR (CI green, conversations resolved) | PR + CI run |
| Releases and tags | Project owner | Git tag + `CHANGELOG.md` |
| Security fixes and disclosure | Maintainers per `SECURITY.md` | GitHub Security Advisory |
| OT write enablement at any site | Site owner **and** site safety officer, outside this repository | Site procedure; UAO approvals (ADR-0011) |

## ADR process

1. Copy an existing ADR, number it with the next free number (numbers are
   never reused), status `proposed`.
2. Include context, options with trade-offs (scale, security, cost,
   operations), decision and consequences; link Work IDs.
3. Merge via PR; set status `accepted`. ADRs are never deleted: a replaced
   ADR is marked `superseded by ADR-NNNN` and kept.
4. Conflicts with the baseline package are recorded (see ADR-0016), never
   silently edited away.

## Roadmap and Work IDs

`roadmap/ROADMAP.csv` is the immutable baseline. All changes go through
`roadmap/active_changes.yaml` (corrections, additions, status updates with
evidence) and the generated `roadmap/ROADMAP.active.csv`. Work IDs are never
deleted or reused. An item is `DONE` only with reproducible evidence.

## Release and versioning

- Semantic Versioning. `0.x` = pre-production: no production-ready claim until
  the gates in `docs/05_GOVERNANCE_SECURITY_OPERATIONS.md` §16 and
  `EXECUTION_STATUS.md` are passed with evidence.
- Release tags `vX.Y.Z` are created only for final releases and are immutable
  (repository ruleset). A release ships the wheel, SBOM, test evidence and
  known untested gates.

## Deprecation without deletion

1. Mark the old API/feature `Deprecated` in code, docs and `CHANGELOG.md`,
   naming its replacement and the earliest version it may be disabled.
2. Keep it working behind a compatibility layer with its tests.
3. Disabling happens only by an auditable setting; the code, tests, data and
   history are retained. Data migrations must be reversible and never drop
   data (retired tables are renamed, not dropped).
