# ADR-0001: Python + FastAPI + SQLite modular monolith

- **Status:** accepted
- **Context:** UAO-DOC-03 §14 requires an ADR for the core language, workflow
  engine, database and messaging. The package is stack-neutral and the first
  release is a baseline, not a hyperscale deployment.
- **Decision:** implement the control plane as a Python 3.11+ modular monolith
  using FastAPI for the HTTP surface and SQLite for durable state. The core is
  split into modules with explicit contracts so services can be extracted later.
- **Consequences:** one process, one file database, no external broker. The
  orchestration loop is synchronous and deterministic. Scaling out requires
  replacing the scheduler/state layer, which is isolated behind `workflow.py`
  and `db.py`.
