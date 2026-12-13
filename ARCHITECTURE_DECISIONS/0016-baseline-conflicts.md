# ADR-0016: Conflicts between the baseline package and mandate section A

- **Status:** accepted (2026-12-13). **Work IDs:** UAO-P01-007, UAO-P00-006.

| # | Baseline text | Mandate A | Resolution |
|---|---|---|---|
| 1 | DOC-03 §13 allows a modular monolith first | A-6 requires real distribution with split-brain prevention | Keep modular core; distribute coordination by partitions (ADR-0007) and execution by workers (ADR-0009) |
| 2 | ROADMAP.csv has 3 dependency cycles | A-5(6/7) requires an acyclic, corrected active version | CR-0001..0003 (roadmap/DEPENDENCY_CORRECTIONS.md) |
| 3 | Package does not cover enterprise/factory/OT entities | A-7/A-8 require them | Additions UAO-P04-101..104, UAO-P07-101, UAO-P11-103/104 |
| 4 | `schemas/capability-manifest.schema.json` in repo diverged from the package draft without record | A-3 requires recorded deviations | Package original preserved in spec/baseline; repo schema documented as v1.0-ext (adds `requires_approval`, `tags`) |
| 5 | Package is stack-neutral | Decisions needed | ADR-0006..0014 |
