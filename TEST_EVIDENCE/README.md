# Test evidence

Raw outputs of test, benchmark and drill runs. Each subfolder states the
command, environment and commit. CI artefacts (JUnit XML) are attached to the
GitHub Actions run of each PR. Nothing here is hand-edited except for
replacing local absolute venv paths with `<venv>`.

| Folder | Content |
|---|---|
| `baseline/` | Tests of the untouched repository at `17e1e18` on Python 3.12 and 3.14; roadmap audit JSON |
| `phase1/` | Distributed runtime: pytest summaries on Python 3.12 (SQLite + PostgreSQL 16) and 3.14 |
| `phase2/` | Enterprise/factory domain model, human tasks, OT gateway, ERP simulator and end-to-end scenarios: pytest summaries on Python 3.12 (SQLite + PostgreSQL 16) and 3.14 |
| `phase3/` | Security: bubblewrap sandbox, importer isolation test, SBOM, external audit anchoring, ABAC: pytest summaries on Python 3.12 (SQLite + PostgreSQL 16) and 3.14 |
| `p10-103/` | Disaster-recovery drill: backup under load, store destroyed, restore, measured RPO/RTO and integrity on SQLite + PostgreSQL 16 |
