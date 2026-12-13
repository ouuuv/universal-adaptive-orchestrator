# ADR-0005: Deterministic planner with explicit plans first

- **Status:** accepted
- **Context:** UAO-DOC-03 §4.2 requires a planner that produces a DAG with
  dependencies, outputs and acceptance criteria. The package does not mandate an
  LLM planner.
- **Decision:** accept explicit `steps` as the primary planning input. When only
  a goal is given, use a documented keyword-matching heuristic that chains the
  best-matching ACTIVE capabilities. The planner never invents capabilities that
  are not registered.
- **Consequences:** plans are reproducible and testable. A model-backed planner
  can be added later behind the same `Plan` contract.
