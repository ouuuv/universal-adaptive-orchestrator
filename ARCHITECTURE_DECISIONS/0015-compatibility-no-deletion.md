# ADR-0015: Legacy engine retention and compatibility policy

- **Status:** accepted (2026-12-13). **Work IDs:** UAO-P13-004, UAO-P05-007.

## Decision
The original synchronous `uao.workflow.WorkflowEngine`, its SQLite schema,
`/api/*` routes, CLI commands and tests remain unchanged and supported as
**local mode**. The distributed runtime (`uao.distributed`, `/v1/*`) is added beside
it. No existing table, route, command or test is removed. Unsafe behaviour can
be disabled only by an auditable setting (e.g. `UAO_AUTH_REQUIRED`).
