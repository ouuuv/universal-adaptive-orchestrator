"""Versioned, reversible, non-destructive schema migrations (ADR-0006).

Each migration has an ``up`` list of statements (dialect templated) and the
list of tables it creates. ``down`` never drops data: the tables created by the
migration are renamed to ``<table>__retired_v<version>`` so a rollback can be
undone by renaming back. Applied migrations are recorded with a checksum in
``uao_schema_migrations``; a changed checksum for an applied migration is an
error (migrations are immutable once released).
"""

from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass, field

from .sql import SqlStore, StoreError, Tx

TYPES = {
    "sqlite": {"pk_serial": "INTEGER PRIMARY KEY AUTOINCREMENT", "real": "REAL", "bigint": "INTEGER",
               "text": "TEXT", "int": "INTEGER"},
    "postgresql": {"pk_serial": "BIGSERIAL PRIMARY KEY", "real": "DOUBLE PRECISION", "bigint": "BIGINT",
                   "text": "TEXT", "int": "INTEGER"},
}


@dataclass
class Migration:
    version: int
    name: str
    up: list[str]
    tables: list[str] = field(default_factory=list)

    def render(self, dialect: str) -> list[str]:
        return [stmt.format(**TYPES[dialect]) for stmt in self.up]

    def checksum(self) -> str:
        return hashlib.sha256("\n".join(self.up).encode()).hexdigest()


M1_TABLES = [
    "uao_tenants", "uao_principals", "uao_enrollment_tokens", "uao_replicas", "uao_partitions",
    "uao_capabilities", "uao_capability_stats", "uao_workflows", "uao_tasks", "uao_attempts",
    "uao_dispatch", "uao_reports", "uao_commands", "uao_effects", "uao_events", "uao_outbox",
    "uao_inbox", "uao_dead_letters", "uao_nodes", "uao_node_events", "uao_approvals",
    "uao_audit_chain", "uao_spans", "uao_quotas", "uao_usage",
]

M1 = Migration(
    version=1,
    name="distributed_runtime_core",
    tables=M1_TABLES,
    up=[
        """CREATE TABLE uao_tenants (
            tenant_id {text} PRIMARY KEY, name {text} NOT NULL, quotas_json {text} NOT NULL DEFAULT '{{}}',
            created_at {real} NOT NULL)""",
        """CREATE TABLE uao_principals (
            principal_id {text} PRIMARY KEY, tenant_id {text} NOT NULL, kind {text} NOT NULL,
            name {text} NOT NULL, roles_json {text} NOT NULL DEFAULT '[]', attrs_json {text} NOT NULL DEFAULT '{{}}',
            token_salt {text} NOT NULL, token_hash {text} NOT NULL, active {int} NOT NULL DEFAULT 1,
            created_at {real} NOT NULL, revoked_at {real})""",
        "CREATE UNIQUE INDEX uao_principals_token ON uao_principals(token_hash)",
        """CREATE TABLE uao_enrollment_tokens (
            token_hash {text} PRIMARY KEY, tenant_id {text} NOT NULL, pool {text} NOT NULL, site {text} NOT NULL,
            trust {text} NOT NULL, labels_json {text} NOT NULL DEFAULT '{{}}', created_by {text} NOT NULL,
            created_at {real} NOT NULL, expires_at {real} NOT NULL, used_at {real}, used_by {text})""",
        """CREATE TABLE uao_replicas (
            replica_id {text} PRIMARY KEY, started_at {real} NOT NULL, last_seen {real} NOT NULL,
            info_json {text} NOT NULL DEFAULT '{{}}')""",
        """CREATE TABLE uao_partitions (
            partition_id {int} PRIMARY KEY, owner_id {text}, epoch {bigint} NOT NULL DEFAULT 0,
            lease_until {real} NOT NULL DEFAULT 0, acquired_at {real})""",
        """CREATE TABLE uao_capabilities (
            capability_id {text} PRIMARY KEY, tenant_id {text} NOT NULL DEFAULT '*', version {text} NOT NULL,
            manifest_json {text} NOT NULL, lifecycle_state {text} NOT NULL, health_status {text} NOT NULL DEFAULT 'unknown',
            digest {text} NOT NULL DEFAULT '', trust {text} NOT NULL DEFAULT 'untrusted',
            created_at {real} NOT NULL, updated_at {real} NOT NULL, row_version {bigint} NOT NULL DEFAULT 1)""",
        """CREATE TABLE uao_capability_stats (
            capability_id {text} PRIMARY KEY, successes {bigint} NOT NULL DEFAULT 0, failures {bigint} NOT NULL DEFAULT 0,
            total_latency_ms {real} NOT NULL DEFAULT 0, consecutive_failures {int} NOT NULL DEFAULT 0,
            circuit_open_until {real} NOT NULL DEFAULT 0, updated_at {real} NOT NULL DEFAULT 0)""",
        """CREATE TABLE uao_workflows (
            workflow_id {text} PRIMARY KEY, tenant_id {text} NOT NULL, partition_id {int} NOT NULL,
            goal {text} NOT NULL, status {text} NOT NULL, owner {text} NOT NULL, plan_json {text},
            budget_json {text} NOT NULL DEFAULT '{{}}', usage_json {text} NOT NULL DEFAULT '{{}}',
            trace_id {text} NOT NULL, priority {int} NOT NULL DEFAULT 2, deadline {real},
            paused {int} NOT NULL DEFAULT 0, error_json {text}, row_version {bigint} NOT NULL DEFAULT 1,
            client_key {text}, root_span_id {text} NOT NULL DEFAULT '', explain_json {text},
            created_at {real} NOT NULL, updated_at {real} NOT NULL, finished_at {real})""",
        "CREATE INDEX uao_workflows_part ON uao_workflows(partition_id, status)",
        "CREATE INDEX uao_workflows_tenant ON uao_workflows(tenant_id, created_at)",
        "CREATE UNIQUE INDEX uao_workflows_client_key ON uao_workflows(tenant_id, client_key)",
        """CREATE TABLE uao_tasks (
            task_id {text} PRIMARY KEY, workflow_id {text} NOT NULL, tenant_id {text} NOT NULL,
            partition_id {int} NOT NULL, step_id {text} NOT NULL, kind {text} NOT NULL,
            capability_id {text}, operation {text} NOT NULL DEFAULT '', status {text} NOT NULL,
            attempt {int} NOT NULL DEFAULT 0, max_attempts {int} NOT NULL DEFAULT 3, priority {int} NOT NULL DEFAULT 2,
            input_json {text} NOT NULL DEFAULT '{{}}', output_json {text}, error_json {text},
            depends_on_json {text} NOT NULL DEFAULT '[]', requirements_json {text} NOT NULL DEFAULT '{{}}',
            resources_json {text} NOT NULL DEFAULT '{{}}', idempotent {int} NOT NULL DEFAULT 0,
            idempotency_key {text} NOT NULL, offline_policy {text} NOT NULL DEFAULT 'safe_stop',
            compensation_json {text}, compensates {text}, assignee_json {text},
            next_run_at {real} NOT NULL DEFAULT 0, deadline {real}, trace_id {text} NOT NULL DEFAULT '',
            span_id {text} NOT NULL DEFAULT '', checkpoint_json {text}, cost {real} NOT NULL DEFAULT 0,
            row_version {bigint} NOT NULL DEFAULT 1, created_at {real} NOT NULL, updated_at {real} NOT NULL,
            started_at {real}, finished_at {real})""",
        "CREATE INDEX uao_tasks_wf ON uao_tasks(workflow_id)",
        "CREATE INDEX uao_tasks_part_status ON uao_tasks(partition_id, status)",
        "CREATE UNIQUE INDEX uao_tasks_idem ON uao_tasks(idempotency_key)",
        """CREATE TABLE uao_attempts (
            attempt_id {text} PRIMARY KEY, task_id {text} NOT NULL, attempt_no {int} NOT NULL,
            node_id {text}, lease_token {text}, status {text} NOT NULL, started_at {real}, finished_at {real},
            error_json {text}, output_json {text})""",
        "CREATE UNIQUE INDEX uao_attempts_task_no ON uao_attempts(task_id, attempt_no)",
        """CREATE TABLE uao_dispatch (
            dispatch_id {text} PRIMARY KEY, task_id {text} NOT NULL, tenant_id {text} NOT NULL,
            partition_id {int} NOT NULL, attempt_no {int} NOT NULL, pool {text} NOT NULL, site {text} NOT NULL DEFAULT '*',
            requirements_json {text} NOT NULL DEFAULT '{{}}', priority {int} NOT NULL DEFAULT 2,
            enqueued_at {real} NOT NULL, state {text} NOT NULL, node_id {text}, lease_token {text},
            lease_until {real} NOT NULL DEFAULT 0, offline_grace {real} NOT NULL DEFAULT 0,
            payload_json {text} NOT NULL DEFAULT '{{}}', claimed_at {real}, heartbeat_at {real}, closed_at {real},
            kind {text} NOT NULL DEFAULT 'execute', cancel_requested {int} NOT NULL DEFAULT 0)""",
        "CREATE INDEX uao_dispatch_claim ON uao_dispatch(state, pool, priority, enqueued_at)",
        "CREATE INDEX uao_dispatch_task ON uao_dispatch(task_id)",
        "CREATE INDEX uao_dispatch_part ON uao_dispatch(partition_id, state)",
        """CREATE TABLE uao_reports (
            report_id {text} PRIMARY KEY, task_id {text} NOT NULL, dispatch_id {text} NOT NULL,
            partition_id {int} NOT NULL, lease_token {text} NOT NULL, node_id {text} NOT NULL, kind {text} NOT NULL,
            payload_json {text} NOT NULL DEFAULT '{{}}', received_at {real} NOT NULL, applied {int} NOT NULL DEFAULT 0,
            applied_at {real}, outcome {text})""",
        "CREATE INDEX uao_reports_pending ON uao_reports(partition_id, applied, received_at)",
        """CREATE TABLE uao_commands (
            command_id {text} PRIMARY KEY, workflow_id {text} NOT NULL, tenant_id {text} NOT NULL,
            partition_id {int} NOT NULL, kind {text} NOT NULL, payload_json {text} NOT NULL DEFAULT '{{}}',
            actor {text} NOT NULL, created_at {real} NOT NULL, applied {int} NOT NULL DEFAULT 0,
            applied_at {real}, outcome {text})""",
        "CREATE INDEX uao_commands_pending ON uao_commands(partition_id, applied, created_at)",
        """CREATE TABLE uao_effects (
            idempotency_key {text} PRIMARY KEY, tenant_id {text} NOT NULL, task_id {text} NOT NULL,
            capability_id {text} NOT NULL, operation {text} NOT NULL, state {text} NOT NULL,
            node_id {text}, lease_token {text}, request_digest {text} NOT NULL DEFAULT '',
            result_json {text}, started_at {real} NOT NULL, finished_at {real}, history_json {text} NOT NULL DEFAULT '[]')""",
        """CREATE TABLE uao_events (
            seq {pk_serial}, event_id {text} NOT NULL UNIQUE, type {text} NOT NULL, tenant_id {text} NOT NULL,
            workflow_id {text}, task_id {text}, node_id {text}, actor {text} NOT NULL DEFAULT 'system',
            trace_id {text} NOT NULL DEFAULT '', data_json {text} NOT NULL DEFAULT '{{}}', time {real} NOT NULL)""",
        "CREATE INDEX uao_events_wf ON uao_events(workflow_id, seq)",
        """CREATE TABLE uao_outbox (
            seq {pk_serial}, message_id {text} NOT NULL UNIQUE, topic {text} NOT NULL, ordering_key {text} NOT NULL,
            partition_id {int} NOT NULL DEFAULT 0, tenant_id {text} NOT NULL, payload_json {text} NOT NULL, created_at {real} NOT NULL,
            published_at {real}, attempts {int} NOT NULL DEFAULT 0, last_error {text},
            next_attempt_at {real} NOT NULL DEFAULT 0, dead {int} NOT NULL DEFAULT 0)""",
        "CREATE INDEX uao_outbox_pending ON uao_outbox(partition_id, published_at, seq)",
        """CREATE TABLE uao_inbox (
            consumer {text} NOT NULL, message_id {text} NOT NULL, received_at {real} NOT NULL,
            PRIMARY KEY (consumer, message_id))""",
        """CREATE TABLE uao_dead_letters (
            id {pk_serial}, message_id {text} NOT NULL, source {text} NOT NULL, topic {text} NOT NULL,
            payload_json {text} NOT NULL, error {text} NOT NULL, attempts {int} NOT NULL, created_at {real} NOT NULL,
            replayed_at {real})""",
        """CREATE TABLE uao_nodes (
            node_id {text} PRIMARY KEY, tenant_id {text} NOT NULL, name {text} NOT NULL, pool {text} NOT NULL,
            site {text} NOT NULL, labels_json {text} NOT NULL DEFAULT '{{}}', trust {text} NOT NULL,
            arch {text} NOT NULL DEFAULT '', version {text} NOT NULL DEFAULT '', capabilities_json {text} NOT NULL DEFAULT '[]',
            resources_json {text} NOT NULL DEFAULT '{{}}', slots {int} NOT NULL DEFAULT 1, status {text} NOT NULL,
            principal_id {text} NOT NULL, last_heartbeat {real} NOT NULL, registered_at {real} NOT NULL,
            deregistered_at {real}, inflight {int} NOT NULL DEFAULT 0)""",
        "CREATE INDEX uao_nodes_pool ON uao_nodes(pool, status)",
        """CREATE TABLE uao_node_events (
            id {pk_serial}, node_id {text} NOT NULL, type {text} NOT NULL, actor {text} NOT NULL,
            detail_json {text} NOT NULL DEFAULT '{{}}', at {real} NOT NULL)""",
        """CREATE TABLE uao_approvals (
            approval_id {text} PRIMARY KEY, tenant_id {text} NOT NULL, workflow_id {text} NOT NULL,
            task_id {text} NOT NULL, action {text} NOT NULL, resources_json {text} NOT NULL DEFAULT '[]',
            risk {text} NOT NULL, requested_by {text} NOT NULL, approver_roles_json {text} NOT NULL DEFAULT '[]',
            required_count {int} NOT NULL DEFAULT 1, scope_hash {text} NOT NULL, status {text} NOT NULL,
            decisions_json {text} NOT NULL DEFAULT '[]', expires_at {real}, created_at {real} NOT NULL,
            decided_at {real}, kind {text} NOT NULL DEFAULT 'step', partition_id {int} NOT NULL DEFAULT 0,
            context_json {text} NOT NULL DEFAULT '{{}}')""",
        "CREATE INDEX uao_approvals_status ON uao_approvals(tenant_id, status)",
        """CREATE TABLE uao_audit_chain (
            seq {pk_serial}, at {real} NOT NULL, actor {text} NOT NULL, action {text} NOT NULL,
            resource_type {text} NOT NULL, resource_id {text} NOT NULL, tenant_id {text} NOT NULL,
            outcome {text} NOT NULL, detail_json {text} NOT NULL DEFAULT '{{}}', trace_id {text} NOT NULL DEFAULT '',
            prev_hash {text} NOT NULL, hash {text} NOT NULL)""",
        """CREATE TABLE uao_spans (
            span_id {text} PRIMARY KEY, trace_id {text} NOT NULL, parent_span_id {text}, name {text} NOT NULL,
            service {text} NOT NULL, start_time {real} NOT NULL, end_time {real}, status {text} NOT NULL DEFAULT 'OK',
            attrs_json {text} NOT NULL DEFAULT '{{}}', exported {int} NOT NULL DEFAULT 0)""",
        "CREATE INDEX uao_spans_trace ON uao_spans(trace_id)",
        """CREATE TABLE uao_quotas (
            scope_type {text} NOT NULL, scope_id {text} NOT NULL, limits_json {text} NOT NULL DEFAULT '{{}}',
            updated_at {real} NOT NULL, PRIMARY KEY (scope_type, scope_id))""",
        """CREATE TABLE uao_usage (
            scope_type {text} NOT NULL, scope_id {text} NOT NULL, metric {text} NOT NULL,
            value {real} NOT NULL DEFAULT 0, PRIMARY KEY (scope_type, scope_id, metric))""",
    ],
)

M2_TABLES = ["uao_entities", "uao_entity_versions", "uao_relations", "uao_facts", "uao_human_tasks"]

M2 = Migration(
    version=2,
    name="domain_model_knowledge_human_tasks",
    tables=M2_TABLES,
    up=[
        """CREATE TABLE uao_entities (
            entity_id {text} PRIMARY KEY, tenant_id {text} NOT NULL, type {text} NOT NULL, key {text} NOT NULL,
            name {text} NOT NULL, status {text} NOT NULL DEFAULT 'ACTIVE', parent_id {text}, site_id {text},
            principal_id {text}, attrs_json {text} NOT NULL DEFAULT '{{}}', prov_json {text} NOT NULL DEFAULT '{{}}',
            version {bigint} NOT NULL DEFAULT 1, created_at {real} NOT NULL, updated_at {real} NOT NULL,
            created_by {text} NOT NULL, updated_by {text} NOT NULL, UNIQUE (tenant_id, type, key))""",
        "CREATE INDEX ix_entities_parent ON uao_entities(parent_id)",
        "CREATE INDEX ix_entities_principal ON uao_entities(principal_id)",
        "CREATE INDEX ix_entities_tenant_type ON uao_entities(tenant_id, type, status)",
        """CREATE TABLE uao_entity_versions (
            entity_id {text} NOT NULL, version {bigint} NOT NULL, snapshot_json {text} NOT NULL,
            actor {text} NOT NULL, at {real} NOT NULL, change {text} NOT NULL, PRIMARY KEY (entity_id, version))""",
        """CREATE TABLE uao_relations (
            relation_id {text} PRIMARY KEY, tenant_id {text} NOT NULL, type {text} NOT NULL, src_id {text} NOT NULL,
            dst_id {text} NOT NULL, status {text} NOT NULL DEFAULT 'ACTIVE', attrs_json {text} NOT NULL DEFAULT '{{}}',
            prov_json {text} NOT NULL DEFAULT '{{}}', created_at {real} NOT NULL, created_by {text} NOT NULL,
            updated_at {real} NOT NULL, UNIQUE (tenant_id, type, src_id, dst_id))""",
        "CREATE INDEX ix_relations_src ON uao_relations(src_id, type)",
        "CREATE INDEX ix_relations_dst ON uao_relations(dst_id, type)",
        """CREATE TABLE uao_facts (
            fact_id {text} PRIMARY KEY, tenant_id {text} NOT NULL, subject_id {text} NOT NULL,
            predicate {text} NOT NULL, value_json {text} NOT NULL, source {text} NOT NULL,
            source_version {text} NOT NULL DEFAULT '', owner {text} NOT NULL, observed_at {real} NOT NULL,
            valid_from {real} NOT NULL, valid_to {real}, scope {text} NOT NULL, trust {text} NOT NULL,
            superseded_by {text}, recorded_by {text} NOT NULL, recorded_at {real} NOT NULL)""",
        "CREATE INDEX ix_facts_subject ON uao_facts(subject_id, predicate)",
        """CREATE TABLE uao_human_tasks (
            htask_id {text} PRIMARY KEY, tenant_id {text} NOT NULL, workflow_id {text} NOT NULL,
            task_id {text} NOT NULL UNIQUE, partition_id {int} NOT NULL, title {text} NOT NULL,
            instructions {text} NOT NULL DEFAULT '', spec_json {text} NOT NULL, state {text} NOT NULL,
            candidates_json {text} NOT NULL DEFAULT '[]', refused_json {text} NOT NULL DEFAULT '[]',
            assigned_to {text}, level {int} NOT NULL DEFAULT 0, escalate_at {real},
            output_schema_json {text}, output_json {text}, history_json {text} NOT NULL DEFAULT '[]',
            requested_by {text} NOT NULL, created_at {real} NOT NULL, updated_at {real} NOT NULL,
            row_version {bigint} NOT NULL DEFAULT 1)""",
        "CREATE INDEX ix_htasks_due ON uao_human_tasks(partition_id, state, escalate_at)",
    ],
)

M3 = Migration(
    version=3,
    name="workflow_site_scope",
    tables=["uao_workflow_sites"],
    up=[
        # ABAC site scope of a workflow (ADR-0025): one row per distinct site its steps are routed to
        # ("*" = site-less). Workflows submitted before this migration have no rows and are therefore
        # invisible to site-restricted principals (fail closed).
        """CREATE TABLE uao_workflow_sites (
            workflow_id {text} NOT NULL, tenant_id {text} NOT NULL, site {text} NOT NULL,
            PRIMARY KEY (workflow_id, site))""",
        "CREATE INDEX uao_workflow_sites_site ON uao_workflow_sites(tenant_id, site)",
    ],
)

MIGRATIONS: list[Migration] = [M1, M2, M3]


def register(migration: Migration) -> None:
    """Register an additional migration (used by domain modules)."""
    if any(m.version == migration.version for m in MIGRATIONS):
        existing = next(m for m in MIGRATIONS if m.version == migration.version)
        if existing.checksum() != migration.checksum():
            raise StoreError(f"migration version {migration.version} already registered differently")
        return
    MIGRATIONS.append(migration)
    MIGRATIONS.sort(key=lambda m: m.version)


def _ensure_table(store: SqlStore) -> None:
    store.executescript([
        """CREATE TABLE IF NOT EXISTS uao_schema_migrations (
            version INTEGER PRIMARY KEY, name TEXT NOT NULL, checksum TEXT NOT NULL,
            applied_at {real} NOT NULL, state TEXT NOT NULL DEFAULT 'applied')""".format(**TYPES[store.dialect])
    ])


def applied_versions(store: SqlStore) -> dict[int, dict]:
    _ensure_table(store)
    rows = store.query("SELECT version, name, checksum, state FROM uao_schema_migrations")
    return {int(r["version"]): r for r in rows}


def migrate(store: SqlStore, *, target: int | None = None) -> list[int]:
    """Apply pending migrations up to ``target`` (default: latest)."""
    _ensure_table(store)
    done: list[int] = []
    for mig in MIGRATIONS:
        if target is not None and mig.version > target:
            break

        def _apply(tx: Tx, mig: Migration = mig) -> bool:
            row = tx.query_one(
                "SELECT checksum, state FROM uao_schema_migrations WHERE version = ?" + store.for_update,
                (mig.version,),
            )
            if row and row["state"] == "applied":
                if row["checksum"] != mig.checksum():
                    raise StoreError(f"checksum mismatch for applied migration {mig.version}")
                return False
            if row and row["state"] == "retired":
                # roll forward again: rename retired tables back (no data loss)
                for table in mig.tables:
                    tx.execute(f"ALTER TABLE {table}__retired_v{mig.version} RENAME TO {table}")
                tx.execute(
                    "UPDATE uao_schema_migrations SET state='applied', applied_at=? WHERE version=?",
                    (time.time(), mig.version),
                )
                return True
            for stmt in mig.render(store.dialect):
                tx.execute(stmt)
            tx.execute(
                "INSERT INTO uao_schema_migrations(version, name, checksum, applied_at, state) VALUES (?,?,?,?,?)",
                (mig.version, mig.name, mig.checksum(), time.time(), "applied"),
            )
            return True

        if _locked_apply(store, _apply):
            done.append(mig.version)
    return done


def _locked_apply(store: SqlStore, fn) -> bool:
    """Apply under a global advisory lock on PostgreSQL so replicas can migrate concurrently."""
    if store.dialect == "postgresql":
        def _wrapped(tx: Tx) -> bool:
            tx.execute("SELECT pg_advisory_xact_lock(?)", (727274,))
            return fn(tx)
        return store.run_tx(_wrapped)
    return store.run_tx(fn)


def rollback(store: SqlStore, version: int) -> None:
    """Non-destructive down migration: rename the migration's tables aside."""
    mig = next(m for m in MIGRATIONS if m.version == version)
    later = [v for v, r in applied_versions(store).items() if v > version and r["state"] == "applied"]
    if later:
        raise StoreError(f"roll back later migrations first: {sorted(later)}")

    def _down(tx: Tx) -> None:
        for table in mig.tables:
            tx.execute(f"ALTER TABLE {table} RENAME TO {table}__retired_v{version}")
        tx.execute("UPDATE uao_schema_migrations SET state='retired' WHERE version=?", (version,))

    _locked_apply(store, lambda tx: (_down(tx), True)[1])


def schema_version(store: SqlStore) -> int:
    versions = [v for v, r in applied_versions(store).items() if r["state"] == "applied"]
    return max(versions) if versions else 0
