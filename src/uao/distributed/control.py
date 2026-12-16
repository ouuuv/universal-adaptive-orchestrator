"""Control-plane operations executed by any API replica (ADR-0007, ADR-0008).

API replicas are stateless with respect to orchestration decisions: they
authenticate callers, validate input, *append* intents (workflow submissions,
commands, worker reports) and perform the few compare-and-set operations that
must be answered synchronously (claiming a dispatch, extending a lease,
starting/committing an effect). Every orchestration *decision* (promotion,
retry, reclaim, compensation, completion) is taken by the coordinator that
currently owns the workflow's partition, inside a fenced transaction
(:mod:`uao.distributed.coordinator`).
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import secrets
from dataclasses import dataclass
from typing import Any

from ..models import CapabilityManifest, LIFECYCLE_TRANSITIONS, LifecycleState
from ..store import SqlStore, Tx, dumps, loads, migrate
from ..security import site_scope
from .audit import audit
from .limits import (MAX_COST, MAX_STEPS_PER_WORKFLOW, LimitExceeded, demand, fits, node_capacity, step_limits,
                     workflow_limits)
from .common import (
    ACTIVE_WORKFLOW,
    TERMINAL_TASK,
    TERMINAL_WORKFLOW,
    Conflict,
    DistError,
    Forbidden,
    NotFound,
    Overloaded,
    Principal,
    Unauthorized,
    new_id,
    new_span_id,
    new_token,
    new_trace_id,
    now,
    partition_for,
    token_lookup_hash,
    token_verify_hash,
    constant_eq,
)

TRUST_ORDER = {"low": 0, "standard": 1, "high": 2}
STEP_KINDS = {"capability", "human", "approval", "domain"}
OT_WRITE_APPROVERS = ("site_owner", "safety_officer")
OFFLINE_POLICIES = {"safe_stop", "store_and_forward"}
INTEGER_QUOTA_KEYS = frozenset({
    "max_active_workflows",
    "max_inflight_tasks",
    "max_inflight_tasks_per_capability",
    "max_inflight_tasks_per_workflow",
    "max_steps_per_workflow",
})
NUMBER_QUOTA_KEYS = frozenset({"max_cost_per_workflow", "max_active_cost"})

log = logging.getLogger("uao.control")


def validate_quotas(quotas: dict) -> dict:
    """Reject ambiguous quota values at the write boundary.

    Zero is intentionally valid: it is the strongest back-pressure setting.
    Booleans are rejected even though ``bool`` is an ``int`` subclass; values
    such as ``true`` or ``"1"`` must not silently become limits.
    """
    if not isinstance(quotas, dict):
        raise DistError("quotas must be an object")
    for key in INTEGER_QUOTA_KEYS:
        if key not in quotas:
            continue
        value = quotas[key]
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise DistError(f"quota {key} must be a non-negative integer")
    for key in NUMBER_QUOTA_KEYS:
        if key in quotas and not _valid_number_quota(quotas[key]):
            raise DistError(f"quota {key} must be a non-negative finite number")
    return quotas


def _committed_cost(budget: Any) -> float:
    """Cost an active workflow holds against ``max_active_cost``: its ``budget.max_cost``.

    A malformed or missing cap on a workflow stored before validation counts as the
    platform maximum, so it can only make admission stricter (fail closed).
    """
    value = budget.get("max_cost") if isinstance(budget, dict) else None
    if _valid_number_quota(value):
        return float(value)
    return float(MAX_COST)


def _charged_cost(usage_json: Any) -> float | None:
    """``usage.cost`` of a stored workflow, or None when the stored value is malformed.

    Missing usage or cost is 0. A value that is not a finite, non-negative number (including booleans,
    strings, corrupt JSON and non-object usage) is malformed.
    """
    if usage_json in (None, ""):
        return 0.0
    usage = loads(usage_json, None)
    if not isinstance(usage, dict):
        return None
    value = usage.get("cost", 0)
    if value is None:
        return 0.0
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        return None
    return float(value)


def _valid_number_quota(value: Any) -> bool:
    return (not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)
            and 0 <= value <= MAX_COST)



_invalid_quota_warned: set[tuple[str, str]] = set()


def stored_quotas(tenant_id: str, quotas_json: Any) -> dict:
    """Read stored tenant quotas for enforcement, failing closed on malformed values.

    ``validate_quotas`` guards the write path, but rows written before it existed
    (or edited directly in the database) never went through it. An integer quota
    that is not a non-negative ``int`` (``true``, ``"3"``, ``1.5``, ``-1``) is
    enforced as ``0`` - full back-pressure - instead of being coerced with
    ``int()``; ``null`` means "not set". A stored value that is not an object
    (including unparseable JSON) fails closed for every integer quota key. A
    warning is logged once per tenant/key per process.
    """
    corrupt = object()
    raw = {} if quotas_json in (None, "") else loads(quotas_json, corrupt)
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        _warn_invalid_quota(tenant_id, "*", quotas_json if raw is corrupt else raw)
        return {key: 0 for key in INTEGER_QUOTA_KEYS | NUMBER_QUOTA_KEYS}
    quotas = dict(raw)
    for key in INTEGER_QUOTA_KEYS:
        if quotas.get(key) is None:
            quotas.pop(key, None)
            continue
        value = quotas[key]
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            _warn_invalid_quota(tenant_id, key, value)
            quotas[key] = 0
    for key in NUMBER_QUOTA_KEYS:
        if quotas.get(key) is None:
            quotas.pop(key, None)
        elif not _valid_number_quota(quotas[key]):
            _warn_invalid_quota(tenant_id, key, quotas[key])
            quotas[key] = 0
    return quotas


def _warn_invalid_quota(tenant_id: str, key: str, value: Any) -> None:
    if (tenant_id, key) not in _invalid_quota_warned:
        _invalid_quota_warned.add((tenant_id, key))
        log.warning("tenant %s has invalid stored quota %s=%r; enforcing it as 0 (fail closed)",
                    tenant_id, key, value)

# kinds an admin may create; "node" principals come only from enrolment (register_node)
PRINCIPAL_KINDS = frozenset({"user", "service"})
# attributes the platform owns: node identity and its mTLS binding (ADR-0030)
RESERVED_PRINCIPAL_ATTRS = frozenset({"node_id", "cert_sha256"})


class _BindRefused(Exception):
    """Internal: roll back a re-registration whose certificate does not name the node (ADR-0030)."""


@dataclass
class RuntimeConfig:
    partitions: int = 16
    partition_ttl: float = 5.0
    lease_ttl: float = 10.0
    node_ttl: float = 15.0
    tick_interval: float = 0.2
    max_queue_depth: int = 10000
    retry_base: float = 0.5
    retry_cap: float = 30.0
    enrollment_ttl: float = 3600.0
    # ADR-0027: Ed25519 key used to sign approval grants for approved dispatches (None = no grants issued;
    # executors that require grants, such as an advisory-write OT gateway, then refuse the effect).
    approval_signing_key_file: str | None = None
    approval_grant_ttl: float = 900.0
    # ADR-0030: refuse node credentials that are not bound to an mTLS client certificate
    require_node_client_cert: bool = False

    @classmethod
    def from_env(cls) -> "RuntimeConfig":
        def f(name: str, default: float) -> float:
            try:
                return float(os.environ.get(name, default))
            except ValueError:
                return default

        return cls(
            partitions=int(f("UAO_PARTITIONS", 16)),
            partition_ttl=f("UAO_PARTITION_TTL", 5.0),
            lease_ttl=f("UAO_LEASE_TTL", 10.0),
            node_ttl=f("UAO_NODE_TTL", 15.0),
            tick_interval=f("UAO_TICK_INTERVAL", 0.2),
            max_queue_depth=int(f("UAO_MAX_QUEUE_DEPTH", 10000)),
            retry_base=f("UAO_RETRY_BASE", 0.5),
            retry_cap=f("UAO_RETRY_CAP", 30.0),
            approval_signing_key_file=os.environ.get("UAO_APPROVAL_SIGNING_KEY_FILE") or None,
            approval_grant_ttl=f("UAO_APPROVAL_GRANT_TTL", 900.0),
            require_node_client_cert=os.environ.get("UAO_NODE_REQUIRE_CLIENT_CERT") == "1",
        )


def _in(values: list[Any]) -> str:
    return "(" + ",".join("?" for _ in values) + ")"


def event(tx: Tx, type_: str, *, tenant_id: str, workflow_id: str | None = None, task_id: str | None = None,
          node_id: str | None = None, actor: str = "system", trace_id: str = "", data: dict | None = None) -> str:
    event_id = new_id("evt")
    tx.execute(
        "INSERT INTO uao_events(event_id, type, tenant_id, workflow_id, task_id, node_id, actor, trace_id, data_json, time)"
        " VALUES (?,?,?,?,?,?,?,?,?,?)",
        (event_id, type_, tenant_id, workflow_id, task_id, node_id, actor, trace_id, dumps(data or {}), now()),
    )
    return event_id


def outbox(tx: Tx, topic: str, *, ordering_key: str, partition_id: int, tenant_id: str, payload: dict) -> str:
    message_id = new_id("msg")
    tx.execute(
        "INSERT INTO uao_outbox(message_id, topic, ordering_key, partition_id, tenant_id, payload_json, created_at)"
        " VALUES (?,?,?,?,?,?,?)",
        (message_id, topic, ordering_key, partition_id, tenant_id, dumps(payload), now()),
    )
    return message_id


def scope_hash(action: str, resources: list[str], context: dict) -> str:
    raw = json.dumps({"action": action, "resources": resources, "context": context}, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()


def _step_site(row: dict) -> str:
    """Site a validated task row belongs to: its routing site, or for a human step routed anywhere the
    site of its assignee."""
    site = loads(row.get("requirements_json"), {}).get("site", "*")
    if site == "*" and row.get("kind") == "human":
        assignee = (loads(row.get("assignee_json"), {}) or {}).get("assignee") or {}
        if isinstance(assignee, dict) and isinstance(assignee.get("site"), str) and assignee["site"]:
            site = assignee["site"]
    return site or "*"

class ControlPlane:
    def __init__(self, store: SqlStore, config: RuntimeConfig | None = None) -> None:
        self.store = store
        self.config = config or RuntimeConfig()
        self._context_denials_seen: dict[tuple[str, str], float] = {}

    # ================================================================== bootstrap
    def bootstrap(self, *, seed_builtins: bool = True) -> None:
        migrate(self.store)

        def _parts(tx: Tx) -> None:
            for pid in range(self.config.partitions):
                tx.execute(
                    "INSERT INTO uao_partitions(partition_id, owner_id, epoch, lease_until) VALUES (?,NULL,0,0)"
                    " ON CONFLICT (partition_id) DO NOTHING",
                    (pid,),
                )
            tx.execute(
                "INSERT INTO uao_tenants(tenant_id, name, quotas_json, created_at) VALUES ('*','platform','{}',?)"
                " ON CONFLICT (tenant_id) DO NOTHING",
                (now(),),
            )

        self.store.run_tx(_parts)
        existing = self.store.scalar("SELECT COUNT(*) FROM uao_partitions")
        if int(existing) != self.config.partitions:
            raise DistError(
                f"store has {existing} partitions but replica configured for {self.config.partitions}"
            )
        if seed_builtins:
            self._seed_builtins()

    def _seed_builtins(self) -> None:
        from ..seed import BUILTIN_MANIFESTS
        from .builtin_manifests import EXTRA_BUILTINS

        for manifest in list(BUILTIN_MANIFESTS) + EXTRA_BUILTINS:
            CapabilityManifest.model_validate(manifest)

            def _ins(tx: Tx, manifest: dict = manifest) -> None:
                tx.execute(
                    "INSERT INTO uao_capabilities(capability_id, tenant_id, version, manifest_json, lifecycle_state,"
                    " health_status, digest, trust, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)"
                    " ON CONFLICT (capability_id) DO NOTHING",
                    (manifest["capability_id"], "*", manifest["version"], dumps(manifest), "active", "healthy",
                     "sha256:" + hashlib.sha256(dumps(manifest).encode()).hexdigest(), "internal", now(), now()),
                )

            self.store.run_tx(_ins)

    # ================================================================== identity
    def create_tenant(self, actor: Principal, tenant_id: str, name: str, quotas: dict | None = None) -> dict:
        if not (actor.is_admin and actor.tenant_id == "*"):
            raise Forbidden("only platform admins can create tenants")
        if not tenant_id or tenant_id == "*" or len(tenant_id) > 64:
            raise DistError("invalid tenant id")
        quotas = validate_quotas(quotas or {})

        def _tx(tx: Tx) -> dict:
            n = tx.execute(
                "INSERT INTO uao_tenants(tenant_id, name, quotas_json, created_at) VALUES (?,?,?,?)"
                " ON CONFLICT (tenant_id) DO NOTHING",
                (tenant_id, name, dumps(quotas), now()),
            )
            if not n:
                raise Conflict(f"tenant {tenant_id} exists")
            audit(tx, actor=actor.principal_id, action="tenant.create", resource_type="tenant",
                  resource_id=tenant_id, tenant_id=tenant_id, detail={"quotas": quotas})
            return {"tenant_id": tenant_id, "name": name, "quotas": quotas}

        return self.store.run_tx(_tx)

    def set_quotas(self, actor: Principal, tenant_id: str, quotas: dict) -> dict:
        if not (actor.is_admin and actor.can_access_tenant(tenant_id)):
            raise Forbidden("admin required")
        quotas = validate_quotas(quotas)

        def _tx(tx: Tx) -> dict:
            n = tx.execute("UPDATE uao_tenants SET quotas_json=? WHERE tenant_id=?", (dumps(quotas), tenant_id))
            if not n:
                raise NotFound("tenant not found")
            audit(tx, actor=actor.principal_id, action="tenant.quotas", resource_type="tenant",
                  resource_id=tenant_id, tenant_id=tenant_id, detail=quotas)
            return {"tenant_id": tenant_id, "quotas": quotas}

        return self.store.run_tx(_tx)

    _TENANT_READERS = ("admin", "operator", "viewer", "auditor")
    _OBSERVABILITY_READERS = ("admin", "operator", "viewer", "auditor", "monitor")

    def observability_scope(self, actor: Principal) -> tuple[str, set[str] | None] | None:
        """What ``actor`` may observe through metrics/cluster views (UAO-P08-004, ADR-0032).

        ``None`` means installation-wide. That needs a platform principal (tenant ``*``) without site
        restriction; a role inside a tenant, including a tenant admin, is never enough. Every other reader gets
        ``(tenant_id, site_labels)``: counts of its own tenant, limited to the sites it may read.
        """
        if not actor.has(*self._OBSERVABILITY_READERS):
            raise Forbidden("forbidden")
        labels = self._site_labels(self.store, actor)
        if actor.tenant_id == "*" and labels is None:
            return None
        return actor.tenant_id, labels

    def require_platform_observer(self, actor: Principal) -> None:
        if self.observability_scope(actor) is not None:
            raise Forbidden("installation-wide view requires a platform principal without site restriction")

    def list_tenants(self, actor: Principal) -> list[dict]:
        """Tenants visible to ``actor`` with their quotas (admin console, UAO-P09-101).

        Platform principals see every tenant, tenant principals only their own.
        """
        if not actor.has(*self._TENANT_READERS):
            raise Forbidden("forbidden")
        if actor.tenant_id == "*":
            rows = self.store.query("SELECT tenant_id, name, quotas_json, created_at FROM uao_tenants"
                                    " ORDER BY tenant_id")
        else:
            rows = self.store.query("SELECT tenant_id, name, quotas_json, created_at FROM uao_tenants"
                                    " WHERE tenant_id=?", (actor.tenant_id,))
        return [{"tenant_id": r["tenant_id"], "name": r["name"], "quotas": loads(r["quotas_json"], {}),
                 "created_at": r["created_at"]} for r in rows]

    def tenant_usage(self, actor: Principal, tenant_id: str) -> dict:
        """Cost and admission view of one tenant against its quotas (UAO-P06-108 / UAO-P09-101).

        ``committed_cost`` is what active workflows hold against ``max_active_cost``
        (their ``budget.max_cost``, the same rule as admission); ``consumed_cost``
        is the cost actually charged to workflows (``usage.cost``).
        """
        # same visibility as list_workflows: platform principals read every tenant, others their own
        if not (actor.has(*self._TENANT_READERS) and actor.tenant_id in ("*", tenant_id)):
            raise Forbidden("forbidden")
        row = self.store.query_one("SELECT tenant_id, quotas_json FROM uao_tenants WHERE tenant_id=?", (tenant_id,))
        if not row:
            raise NotFound("tenant not found")
        # site scope (ADR-0025/0026, UAO-P08-004): a site-restricted reader aggregates only the workflows it may
        # read one by one; other sites, site-less and legacy (no uao_workflow_sites rows) workflows fail closed
        labels = self._site_labels(self.store, actor)
        sql, params = "SELECT status, budget_json, usage_json FROM uao_workflows WHERE tenant_id=?", [tenant_id]
        if labels is not None:
            if labels:
                clause, extra = site_scope.workflow_clause(labels, "uao_workflows.workflow_id")
                sql += " AND " + clause
                params.extend(extra)
            else:
                sql += " AND 1=0"
        by_status: dict[str, int] = {}
        committed = consumed = active_consumed = 0.0
        active = malformed = 0
        for wf in self.store.query(sql, params):
            by_status[wf["status"]] = by_status.get(wf["status"], 0) + 1
            cost = _charged_cost(wf["usage_json"])
            if cost is None:   # malformed stored value: reported, never a 500 and never summed as a number
                malformed += 1
                cost = 0.0
            consumed += cost
            if wf["status"] in ("RUNNING", "COMPENSATING"):
                active += 1
                active_consumed += cost
                committed += _committed_cost(loads(wf["budget_json"], {}))
        return {"tenant_id": tenant_id, "quotas": loads(row["quotas_json"], {}),
                "scope": {"site_restricted": labels is not None},
                "workflows": {"active": active, "by_status": by_status},
                "cost": {"committed_active": committed, "consumed_active": active_consumed,
                         "consumed_total": consumed, "malformed_usage_records": malformed}}

    def _insert_principal(self, tx: Tx, *, tenant_id: str, kind: str, name: str, roles: list[str],
                          attrs: dict | None = None, principal_id: str | None = None) -> tuple[str, str]:
        token = new_token("uaot")
        salt = secrets.token_hex(16)
        principal_id = principal_id or new_id("prn")
        tx.execute(
            "INSERT INTO uao_principals(principal_id, tenant_id, kind, name, roles_json, attrs_json, token_salt,"
            " token_hash, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (principal_id, tenant_id, kind, name, dumps(sorted(roles)), dumps(attrs or {}),
             salt + ":" + token_verify_hash(token, salt), token_lookup_hash(token), now()),
        )
        return principal_id, token

    def bootstrap_admin(self, name: str = "bootstrap-admin") -> tuple[str, str] | None:
        """Create the first platform admin if none exists; returns (id, token) once."""

        def _tx(tx: Tx) -> tuple[str, str] | None:
            if tx.scalar("SELECT COUNT(*) FROM uao_principals WHERE tenant_id='*' AND active=1"):
                return None
            pid, token = self._insert_principal(tx, tenant_id="*", kind="user", name=name, roles=["admin"])
            audit(tx, actor="bootstrap", action="principal.create", resource_type="principal", resource_id=pid,
                  tenant_id="*", detail={"roles": ["admin"], "bootstrap": True})
            return pid, token

        return self.store.run_tx(_tx)

    def create_principal(self, actor: Principal, *, tenant_id: str, name: str, roles: list[str],
                         kind: str = "user", attrs: dict | None = None) -> dict:
        from .common import ROLES

        if not actor.is_admin or not actor.can_access_tenant(tenant_id):
            raise Forbidden("admin of the tenant required")
        bad = set(roles) - ROLES
        if bad or "node" in roles:
            raise DistError(f"invalid roles: {sorted(bad or {'node'})}")
        # node identities are only issued by enrolment (register_node); an admin must not be able to mint a
        # principal that the node API accepts (UAO-P08-101 escalation fix)
        if kind not in PRINCIPAL_KINDS:
            raise DistError(f"kind must be one of {sorted(PRINCIPAL_KINDS)}; nodes are created by enrolment")
        reserved = RESERVED_PRINCIPAL_ATTRS & set(attrs or {})
        if reserved:
            raise DistError(f"attrs {sorted(reserved)} are set by the platform, not by admins")
        if "admin" in roles and actor.tenant_id != "*" and tenant_id != actor.tenant_id:
            raise Forbidden("cannot grant admin outside own tenant")
        from ..security import abac

        attrs = dict(attrs or {})
        if "clearance" in attrs and attrs["clearance"] not in abac.LEVELS:
            raise DistError(f"attrs.clearance must be one of {list(abac.LEVELS)}")
        if "sites" in attrs and (not isinstance(attrs["sites"], list)
                                 or not all(isinstance(x, str) and x for x in attrs["sites"])):
            raise DistError("attrs.sites must be a list of site ids")
        from ..security import access_context

        problem = access_context.validate(attrs)
        if problem:
            raise DistError(problem)

        def _tx(tx: Tx) -> dict:
            if not tx.scalar("SELECT COUNT(*) FROM uao_tenants WHERE tenant_id=?", (tenant_id,)):
                raise NotFound("tenant not found")
            pid, token = self._insert_principal(tx, tenant_id=tenant_id, kind=kind, name=name, roles=roles,
                                                attrs=attrs)
            audit(tx, actor=actor.principal_id, action="principal.create", resource_type="principal",
                  resource_id=pid, tenant_id=tenant_id, detail={"roles": sorted(roles), "kind": kind})
            return {"principal_id": pid, "tenant_id": tenant_id, "roles": sorted(roles), "token": token}

        return self.store.run_tx(_tx)

    def revoke_principal(self, actor: Principal, principal_id: str) -> None:
        def _tx(tx: Tx) -> None:
            row = tx.query_one("SELECT tenant_id FROM uao_principals WHERE principal_id=?", (principal_id,))
            if not row:
                raise NotFound("principal not found")
            if not actor.is_admin or not actor.can_access_tenant(row["tenant_id"]):
                raise Forbidden("admin of the tenant required")
            tx.execute("UPDATE uao_principals SET active=0, revoked_at=? WHERE principal_id=?", (now(), principal_id))
            audit(tx, actor=actor.principal_id, action="principal.revoke", resource_type="principal",
                  resource_id=principal_id, tenant_id=row["tenant_id"])

        self.store.run_tx(_tx)

    def authenticate(self, token: str | None, *, client_ip: str | None = None, at: float | None = None,
                     client_cert: str | None = None) -> Principal:
        """Resolve a bearer token, then apply the principal's context/time rules (ADR-0028) and its
        certificate binding (ADR-0030).

        ``client_ip`` is the socket peer address of the HTTP request (never a forwarding header). Callers
        that cannot supply it pass ``None``, which denies principals restricted by ``source_networks``.
        ``client_cert`` is the ``sha256:`` fingerprint of the TLS-verified client certificate of the
        connection, or ``None``. A bound credential is refused without it.
        """
        if not token:
            raise Unauthorized("missing bearer token")
        row = self.store.query_one(
            "SELECT * FROM uao_principals WHERE token_hash=? AND active=1", (token_lookup_hash(token),)
        )
        if not row:
            raise Unauthorized("invalid token")
        salt, digest = row["token_salt"].split(":", 1)
        if not constant_eq(token_verify_hash(token, salt), digest):
            raise Unauthorized("invalid token")
        attrs = loads(row["attrs_json"], {})
        from ..security import access_context

        decision = access_context.evaluate(attrs, at=access_context.utcnow_from(now() if at is None else at),
                                           client_ip=client_ip)
        if not decision.allow:
            self._audit_context_denial(row["principal_id"], row["tenant_id"], decision.reason, client_ip)
            raise Forbidden("credential not usable in this context", detail={"reason": decision.reason})
        from ..security.workload_identity import check_binding

        binding = check_binding(attrs, row["kind"], client_cert,
                                require_for_nodes=self.config.require_node_client_cert)
        if not binding.allow:
            self._audit_context_denial(row["principal_id"], row["tenant_id"], binding.reason, client_ip)
            raise Forbidden("credential not usable on this connection", detail={"reason": binding.reason})
        return Principal(row["principal_id"], row["tenant_id"], row["kind"], row["name"],
                         set(loads(row["roles_json"], [])), attrs)

    _CONTEXT_DENIAL_AUDIT_INTERVAL = 60.0

    def _audit_context_denial(self, principal_id: str, tenant_id: str, reason: str, client_ip: str | None) -> None:
        """Audit a context/time denial, at most once per principal+reason per interval (no audit flooding)."""
        seen = self._context_denials_seen
        key = (principal_id, reason)
        t = now()
        if t - seen.get(key, float("-inf")) < self._CONTEXT_DENIAL_AUDIT_INTERVAL:
            return
        seen[key] = t

        def _tx(tx: Tx) -> None:
            audit(tx, actor=principal_id, action="auth.context_denied", resource_type="principal",
                  resource_id=principal_id, tenant_id=tenant_id, outcome="denied",
                  detail={"reason": reason, "client_ip": client_ip})

        try:
            self.store.run_tx(_tx)
        except Exception:   # the denial itself must never turn into an allow or a 500
            seen.pop(key, None)

    # ================================================================== capabilities
    def register_capability(self, actor: Principal, manifest: dict, *, tenant_id: str | None = None) -> dict:
        """Register a manifest in DISCOVERED state. Lifecycle is never taken from the manifest."""
        tenant_id = tenant_id or actor.tenant_id
        if not actor.has("admin", "operator") or not actor.can_access_tenant(tenant_id):
            raise Forbidden("operator required")
        clean = {k: v for k, v in manifest.items() if k not in ("lifecycle_state", "trust", "approved_by")}
        parsed = CapabilityManifest.model_validate(clean)
        data = parsed.model_dump(mode="json")
        digest = "sha256:" + hashlib.sha256(dumps(data).encode()).hexdigest()

        def _tx(tx: Tx) -> dict:
            n = tx.execute(
                "INSERT INTO uao_capabilities(capability_id, tenant_id, version, manifest_json, lifecycle_state,"
                " digest, trust, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)"
                " ON CONFLICT (capability_id) DO NOTHING",
                (parsed.capability_id, tenant_id, parsed.version, dumps(data), "discovered", digest, "untrusted",
                 now(), now()),
            )
            if not n:
                raise Conflict("capability already registered")
            audit(tx, actor=actor.principal_id, action="capability.register", resource_type="capability",
                  resource_id=parsed.capability_id, tenant_id=tenant_id, detail={"digest": digest})
            return {"capability_id": parsed.capability_id, "lifecycle_state": "discovered", "digest": digest}

        return self.store.run_tx(_tx)

    def transition_capability(self, actor: Principal, capability_id: str, target: str, *, note: str = "") -> dict:
        if not actor.has("admin"):
            raise Forbidden("admin required for lifecycle transitions")

        def _tx(tx: Tx) -> dict:
            row = tx.query_one("SELECT * FROM uao_capabilities WHERE capability_id=?" + self.store.for_update,
                               (capability_id,))
            if not row:
                raise NotFound("capability not found")
            if not actor.can_access_tenant(row["tenant_id"]) and row["tenant_id"] != "*":
                raise Forbidden("cross-tenant capability")
            if row["tenant_id"] == "*" and actor.tenant_id != "*":
                raise Forbidden("platform capability")
            current = LifecycleState(row["lifecycle_state"].upper())
            tgt = LifecycleState(target.upper())
            if tgt not in LIFECYCLE_TRANSITIONS[current]:
                raise Conflict(f"illegal transition {current.value} -> {tgt.value}")
            tx.execute(
                "UPDATE uao_capabilities SET lifecycle_state=?, updated_at=?, row_version=row_version+1"
                " WHERE capability_id=?",
                (tgt.value.lower(), now(), capability_id),
            )
            audit(tx, actor=actor.principal_id, action="capability.transition", resource_type="capability",
                  resource_id=capability_id, tenant_id=row["tenant_id"],
                  detail={"from": current.value, "to": tgt.value, "note": note})
            return {"capability_id": capability_id, "lifecycle_state": tgt.value.lower()}

        return self.store.run_tx(_tx)

    def list_capabilities(self, actor: Principal) -> list[dict]:
        rows = self.store.query("SELECT * FROM uao_capabilities ORDER BY capability_id")
        out = []
        for r in rows:
            if r["tenant_id"] in ("*", actor.tenant_id) or actor.tenant_id == "*":
                m = loads(r["manifest_json"], {})
                out.append({"capability_id": r["capability_id"], "tenant_id": r["tenant_id"],
                            "version": r["version"], "lifecycle_state": r["lifecycle_state"],
                            "name": m.get("name"), "protocol": m.get("protocol"), "risk_class": m.get("risk_class"),
                            "operations": [o["name"] for o in m.get("operations", [])], "trust": r["trust"]})
        return out

    def _active_capability(self, tx: Tx, capability_id: str, tenant_id: str) -> dict:
        row = tx.query_one("SELECT * FROM uao_capabilities WHERE capability_id=?", (capability_id,))
        if not row or row["tenant_id"] not in ("*", tenant_id):
            raise DistError(f"unknown capability: {capability_id}")
        if row["lifecycle_state"] != "active":
            raise DistError(f"capability {capability_id} is not active ({row['lifecycle_state']})")
        return loads(row["manifest_json"], {})

    # ================================================================== workflows
    def submit_workflow(self, actor: Principal, request: dict) -> dict:
        if not actor.has("admin", "operator", "submitter"):
            raise Forbidden("submitter role required")
        tenant_id = request.get("tenant_id") or actor.tenant_id
        if tenant_id == "*" or not actor.can_access_tenant(tenant_id):
            raise Forbidden("cannot submit for this tenant")
        goal = str(request.get("goal", "")).strip()
        if not goal:
            raise DistError("goal is required")
        steps = request.get("steps")
        explain: dict[str, Any]
        if not steps:
            from .planner import plan_goal

            steps, explain = plan_goal(self.store, tenant_id, goal, request.get("constraints") or {})
        else:
            explain = {"mode": "explicit", "steps": [s.get("id") for s in steps]}
        client_key = request.get("idempotency_key")
        if client_key is not None and (not isinstance(client_key, str) or len(client_key) > 200):
            raise DistError("invalid idempotency_key")
        priority = int(request.get("priority", 2))
        workflow_id = new_id("wf")
        partition = partition_for(workflow_id, self.config.partitions)
        tp = request.get("_traceparent")
        trace_id, parent_span = (tp if tp else (new_trace_id(), None))
        root_span = new_span_id()
        t0 = now()

        def _tx(tx: Tx) -> dict:
            if client_key:
                existing = tx.query_one(
                    "SELECT workflow_id, status FROM uao_workflows WHERE tenant_id=? AND client_key=?",
                    (tenant_id, client_key),
                )
                if existing:
                    return {"workflow_id": existing["workflow_id"], "status": existing["status"], "duplicate": True}
            tenant = tx.query_one("SELECT quotas_json FROM uao_tenants WHERE tenant_id=?", (tenant_id,))
            if not tenant:
                raise NotFound("tenant not found")
            quotas = stored_quotas(tenant_id, tenant["quotas_json"])
            wf_limits = workflow_limits(request, quotas, len(steps) if isinstance(steps, list) else 0)
            budget, deadline_s = wf_limits["budget"], wf_limits["deadline_seconds"]
            max_active = quotas.get("max_active_workflows")
            max_active_cost = quotas.get("max_active_cost")
            if max_active is not None or max_active_cost is not None:
                self._lock_tenant_admission(tx, tenant_id)
            if max_active_cost is not None:
                if budget.get("max_cost") is None:
                    raise LimitExceeded("tenant has an active-cost budget; the workflow needs budget.max_cost",
                                        detail={"quota": "max_active_cost", "limit": max_active_cost})
                committed = 0.0
                for row in tx.query("SELECT budget_json FROM uao_workflows WHERE tenant_id=?"
                                    " AND status IN ('RUNNING','COMPENSATING')", (tenant_id,)):
                    committed += _committed_cost(loads(row["budget_json"], {}))
                if committed + float(budget["max_cost"]) > float(max_active_cost):
                    raise Overloaded("tenant active-cost budget exhausted",
                                     detail={"quota": "max_active_cost", "limit": max_active_cost,
                                             "committed": committed, "requested": budget["max_cost"]})
            if max_active is not None:
                active = tx.scalar(
                    "SELECT COUNT(*) FROM uao_workflows WHERE tenant_id=? AND status IN ('RUNNING','COMPENSATING')",
                    (tenant_id,),
                )
                if int(active) >= int(max_active):
                    raise Overloaded("tenant active workflow quota exhausted",
                                     detail={"quota": "max_active_workflows", "limit": max_active})
            depth = tx.scalar("SELECT COUNT(*) FROM uao_dispatch WHERE state='QUEUED'")
            if int(depth) >= self.config.max_queue_depth:
                raise Overloaded("dispatch queue is full (back-pressure)", detail={"queue_depth": int(depth)})
            rows = self._validate_steps(tx, tenant_id, workflow_id, steps, t0, actor=actor)
            wf_sites = sorted({_step_site(r) for r in rows})
            labels = self._site_labels(tx, actor)
            if labels is not None:
                outside = [s for s in wf_sites if s not in labels]
                if outside:
                    raise Forbidden("ABAC: site-restricted principals can only submit steps routed to their sites",
                                    detail={"sites": outside})
            tx.execute(
                "INSERT INTO uao_workflows(workflow_id, tenant_id, partition_id, goal, status, owner, plan_json,"
                " budget_json, trace_id, priority, deadline, created_at, updated_at, client_key, root_span_id,"
                " explain_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (workflow_id, tenant_id, partition, goal, "RUNNING", actor.principal_id, dumps(steps), dumps(budget),
                 trace_id, priority, (t0 + float(deadline_s)) if deadline_s else None, t0, t0, client_key,
                 root_span, dumps(explain)),
            )
            for row in rows:
                cols = ",".join(row)
                tx.execute(f"INSERT INTO uao_tasks({cols}) VALUES {_in(list(row))}", tuple(row.values()))
            for site in wf_sites:
                tx.execute("INSERT INTO uao_workflow_sites(workflow_id, tenant_id, site) VALUES (?,?,?)",
                           (workflow_id, tenant_id, site))
            tx.execute(
                "INSERT INTO uao_spans(span_id, trace_id, parent_span_id, name, service, start_time, attrs_json)"
                " VALUES (?,?,?,?,?,?,?)",
                (root_span, trace_id, parent_span, "workflow " + goal[:60], "uao-control-plane", t0,
                 dumps({"uao.workflow_id": workflow_id, "uao.tenant_id": tenant_id, "uao.steps": len(rows)})),
            )
            event(tx, "workflow.submitted", tenant_id=tenant_id, workflow_id=workflow_id, actor=actor.principal_id,
                  trace_id=trace_id, data={"steps": len(rows), "partition": partition})
            outbox(tx, "workflow.submitted", ordering_key=workflow_id, partition_id=partition, tenant_id=tenant_id,
                   payload={"workflow_id": workflow_id, "goal": goal})
            audit(tx, actor=actor.principal_id, action="workflow.submit", resource_type="workflow",
                  resource_id=workflow_id, tenant_id=tenant_id, trace_id=trace_id,
                  detail={"steps": [r["step_id"] for r in rows]})
            return {"workflow_id": workflow_id, "status": "RUNNING", "partition": partition, "trace_id": trace_id,
                    "duplicate": False, "explain": explain}

        return self.store.run_tx(_tx)

    def _lock_tenant_admission(self, tx: Tx, tenant_id: str) -> None:
        """Serialise tenant-wide submit admission (``max_active_workflows`` / ``max_active_cost``).

        Under PostgreSQL READ COMMITTED two concurrent submits could both count the same
        committed workflows and both be admitted past the limit. A transaction-scoped
        advisory lock per tenant (single-bigint key, its own namespace, distinct from the
        coordinator's ``uao.tenant_inflight:`` key) makes the count-then-insert atomic; the
        COUNT runs after the lock, so it sees every workflow committed by the previous
        holder. Only taken when the tenant has one of those quotas. SQLite serialises
        writers already.
        """
        if self.store.dialect == "postgresql":
            tx.execute("SELECT pg_advisory_xact_lock(hashtextextended(?, 0))", ("uao.tenant_submit:" + tenant_id,))

    def _validate_steps(self, tx: Tx, tenant_id: str, workflow_id: str, steps: list[dict], t0: float, *,
                        actor: Principal | None = None) -> list[dict]:
        if not isinstance(steps, list) or not steps:
            raise DistError("steps must be a non-empty list")
        if len(steps) > MAX_STEPS_PER_WORKFLOW:
            raise LimitExceeded(f"a workflow has at most {MAX_STEPS_PER_WORKFLOW} steps",
                                detail={"limit": MAX_STEPS_PER_WORKFLOW, "steps": len(steps)})
        ids = [s.get("id") for s in steps]
        if any(not isinstance(i, str) or not i for i in ids) or len(ids) != len(set(ids)):
            raise DistError("step ids must be unique non-empty strings")
        graph = {s["id"]: list(s.get("depends_on") or []) for s in steps}
        for sid, deps in graph.items():
            for d in deps:
                if d not in graph:
                    raise DistError(f"step {sid} depends on unknown step {d}")
        _assert_acyclic(graph)
        rows = []
        for s in steps:
            kind = s.get("kind", "capability")
            if kind not in STEP_KINDS:
                raise DistError(f"unknown step kind {kind}")
            req = dict(s.get("requirements") or {})
            req.setdefault("pool", "default")
            req.setdefault("site", "*")
            req.setdefault("trust", "standard")
            if req["trust"] not in TRUST_ORDER:
                raise DistError("invalid trust requirement")
            lim = step_limits(s, s["id"])
            need = demand(lim["resources"])
            if need:
                req["resources"] = need        # node CPU/RAM reservation, checked at claim time
            else:
                req.pop("resources", None)
            offline = s.get("offline_policy", "safe_stop")
            if offline not in OFFLINE_POLICIES:
                raise DistError("invalid offline_policy")
            idempotent = True
            requires_approval = bool(s.get("requires_approval", False))
            capability_id = s.get("capability")
            operation = s.get("operation", "")
            compensation = s.get("compensate")
            if kind == "capability":
                manifest = self._active_capability(tx, capability_id, tenant_id)
                op = next((o for o in manifest.get("operations", []) if o["name"] == operation), None)
                if op is None:
                    raise DistError(f"capability {capability_id} has no operation {operation}")
                idempotent = bool(op.get("idempotent", False))
                requires_approval = requires_approval or bool(op.get("requires_approval")) or \
                    manifest.get("risk_class") in ("high", "critical")
                if "ot" in (manifest.get("tags") or []):
                    # ADR-0011/0019: OT work only runs on dedicated gateway-pool nodes; OT writes need two
                    # distinct approvers covering both the site-owner and the safety-officer role.
                    if (s.get("requirements") or {}).get("pool", "ot-gateway") != "ot-gateway":
                        raise DistError(f"step {s['id']}: OT capabilities run only in pool 'ot-gateway'")
                    req["pool"], req["trust"] = "ot-gateway", "high"
                    tag_sites = [t[5:] for t in manifest.get("tags") or [] if t.startswith("site:") and t[5:] != "*"]
                    if tag_sites:
                        # the gateway serves one site: route there and scope approvals to it (ADR-0023)
                        if req["site"] not in ("*", tag_sites[0]):
                            raise DistError(f"step {s['id']}: capability serves site {tag_sites[0]!r} only")
                        req["site"] = tag_sites[0]
                    if not idempotent:
                        requires_approval = True
                        s = {**s, "approvers": list(OT_WRITE_APPROVERS),
                             "required_approvals": max(2, int(s.get("required_approvals", 2))),
                             "require_each_role": True}
                if offline == "store_and_forward" and not idempotent:
                    raise DistError(f"step {s['id']}: store_and_forward requires an idempotent operation")
                if compensation:
                    cm = self._active_capability(tx, compensation.get("capability"), tenant_id)
                    if not any(o["name"] == compensation.get("operation") for o in cm.get("operations", [])):
                        raise DistError(f"step {s['id']}: invalid compensation operation")
            elif kind == "human":
                if not s.get("assignee"):
                    raise DistError(f"human step {s['id']} needs an assignee (role/person/team)")
                from ..domain.humantasks import validate_step

                validate_step(s)
            elif kind == "domain":
                from ..domain.service import DOMAIN_OPS, WRITE_ROLES

                if operation not in DOMAIN_OPS:
                    raise DistError(f"step {s['id']}: unknown domain operation {operation!r}",
                                    detail={"allowed": sorted(DOMAIN_OPS)})
                if actor is not None and operation not in ("get_entity", "impact") and not actor.has(*WRITE_ROLES):
                    raise Forbidden(f"step {s['id']}: domain writes need operator or steward role")
                if actor is not None and actor.attrs.get("sites") is not None and not actor.is_admin:
                    raise Forbidden(f"step {s['id']}: site-restricted principals cannot submit domain steps")
            deadline_s = lim["deadline_seconds"]
            rows.append({
                "task_id": new_id("task"), "workflow_id": workflow_id, "tenant_id": tenant_id,
                "partition_id": partition_for(workflow_id, self.config.partitions), "step_id": s["id"],
                "kind": kind, "capability_id": capability_id, "operation": operation, "status": "PENDING",
                "max_attempts": lim["max_attempts"],
                "priority": int(s.get("priority", 2)), "input_json": dumps(s.get("input") or {}),
                "depends_on_json": dumps(graph[s["id"]]), "requirements_json": dumps(req),
                "resources_json": dumps(lim["resources"]), "idempotent": 1 if idempotent else 0,
                "idempotency_key": f"{tenant_id}:{workflow_id}:{s['id']}", "offline_policy": offline,
                "compensation_json": dumps(compensation) if compensation else None,
                "assignee_json": dumps({"assignee": s.get("assignee"), "requires_approval": requires_approval,
                                        "approvers": s.get("approvers") or ["approver"],
                                        "required_approvals": int(s.get("required_approvals", 1)),
                                        "offline_grace_seconds": float(s.get("offline_grace_seconds", 0)),
                                        "timeout_seconds": lim["timeout_seconds"],
                                        "escalate_after_seconds": s.get("escalate_after_seconds"),
                                        "escalation": s.get("escalation") or [],
                                        "complete_within_seconds": s.get("complete_within_seconds"),
                                        "title": s.get("title"), "instructions": s.get("instructions"),
                                        "output_schema": s.get("output_schema"),
                                        "forbid_requester": bool(s.get("forbid_requester", False)),
                                        "require_each_role": bool(s.get("require_each_role", False))}),
                "deadline": (t0 + float(deadline_s)) if deadline_s else None,
                "created_at": t0, "updated_at": t0,
            })
        return rows

    def get_workflow(self, actor: Principal, workflow_id: str) -> dict:
        wf = self.store.query_one("SELECT * FROM uao_workflows WHERE workflow_id=?", (workflow_id,))
        if (not wf or not actor.can_access_tenant(wf["tenant_id"])
                or not self._site_visible(self.store, actor, workflow_id)):
            raise NotFound("workflow not found")
        tasks = self.store.query(
            "SELECT task_id, step_id, kind, capability_id, operation, status, attempt, max_attempts, output_json,"
            " error_json, depends_on_json, checkpoint_json, idempotent, offline_policy, compensates, started_at,"
            " finished_at FROM uao_tasks WHERE workflow_id=? ORDER BY created_at, step_id",
            (workflow_id,),
        )
        return {
            "workflow_id": wf["workflow_id"], "tenant_id": wf["tenant_id"], "goal": wf["goal"],
            "status": wf["status"], "paused": bool(wf["paused"]), "partition": wf["partition_id"],
            "trace_id": wf["trace_id"], "owner": wf["owner"], "error": loads(wf["error_json"]),
            "usage": loads(wf["usage_json"], {}), "budget": loads(wf["budget_json"], {}),
            "explain": loads(wf["explain_json"], {}),
            "created_at": wf["created_at"], "updated_at": wf["updated_at"], "finished_at": wf["finished_at"],
            "tasks": [
                {"task_id": t["task_id"], "step_id": t["step_id"], "kind": t["kind"],
                 "capability_id": t["capability_id"], "operation": t["operation"], "status": t["status"],
                 "attempt": t["attempt"], "max_attempts": t["max_attempts"], "output": loads(t["output_json"]),
                 "error": loads(t["error_json"]), "depends_on": loads(t["depends_on_json"], []),
                 "checkpoint": loads(t["checkpoint_json"]), "idempotent": bool(t["idempotent"]),
                 "offline_policy": t["offline_policy"], "compensates": t["compensates"],
                 "started_at": t["started_at"], "finished_at": t["finished_at"]}
                for t in tasks
            ],
        }

    def list_workflows(self, actor: Principal, *, status: str | None = None, limit: int = 100) -> list[dict]:
        sql = "SELECT workflow_id, tenant_id, goal, status, paused, created_at, finished_at FROM uao_workflows"
        params: list[Any] = []
        clauses = []
        if actor.tenant_id != "*":
            clauses.append("tenant_id=?")
            params.append(actor.tenant_id)
        if status:
            clauses.append("status=?")
            params.append(status)
        labels = self._site_labels(self.store, actor)
        if labels is not None and not labels:
            return []
        if labels is not None:
            clause, extra = site_scope.workflow_clause(labels, "uao_workflows.workflow_id")
            clauses.append(clause)
            params.extend(extra)
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY created_at DESC LIMIT ?"
        params.append(max(1, min(limit, 1000)))
        return self.store.query(sql, params)

    def command(self, actor: Principal, workflow_id: str, kind: str, payload: dict | None = None) -> dict:
        if kind not in ("pause", "resume", "cancel"):
            raise DistError("unknown command")
        if not actor.has("admin", "operator", "submitter"):
            raise Forbidden("not allowed")

        def _tx(tx: Tx) -> dict:
            wf = tx.query_one("SELECT tenant_id, partition_id, owner, status FROM uao_workflows WHERE workflow_id=?",
                              (workflow_id,))
            if (not wf or not actor.can_access_tenant(wf["tenant_id"])
                    or not self._site_visible(tx, actor, workflow_id)):
                raise NotFound("workflow not found")
            if "submitter" in actor.roles and not actor.has("admin", "operator") and wf["owner"] != actor.principal_id:
                raise Forbidden("submitters can only control their own workflows")
            cid = new_id("cmd")
            tx.execute(
                "INSERT INTO uao_commands(command_id, workflow_id, tenant_id, partition_id, kind, payload_json, actor,"
                " created_at) VALUES (?,?,?,?,?,?,?,?)",
                (cid, workflow_id, wf["tenant_id"], wf["partition_id"], kind, dumps(payload or {}),
                 actor.principal_id, now()),
            )
            audit(tx, actor=actor.principal_id, action=f"workflow.{kind}", resource_type="workflow",
                  resource_id=workflow_id, tenant_id=wf["tenant_id"])
            return {"command_id": cid, "accepted": True}

        return self.store.run_tx(_tx)

    def events(self, actor: Principal, workflow_id: str, after: int = 0) -> list[dict]:
        wf = self.store.query_one("SELECT tenant_id FROM uao_workflows WHERE workflow_id=?", (workflow_id,))
        if (not wf or not actor.can_access_tenant(wf["tenant_id"])
                or not self._site_visible(self.store, actor, workflow_id)):
            raise NotFound("workflow not found")
        rows = self.store.query(
            "SELECT seq, event_id, type, task_id, node_id, actor, data_json, time FROM uao_events"
            " WHERE workflow_id=? AND seq>? ORDER BY seq LIMIT 1000",
            (workflow_id, after),
        )
        return [{**{k: v for k, v in r.items() if k != "data_json"}, "data": loads(r["data_json"], {})} for r in rows]

    def trace(self, actor: Principal, workflow_id: str) -> dict:
        wf = self.store.query_one("SELECT tenant_id, trace_id FROM uao_workflows WHERE workflow_id=?", (workflow_id,))
        if (not wf or not actor.can_access_tenant(wf["tenant_id"])
                or not self._site_visible(self.store, actor, workflow_id)):
            raise NotFound("workflow not found")
        spans = self.store.query("SELECT * FROM uao_spans WHERE trace_id=? ORDER BY start_time", (wf["trace_id"],))
        return {"trace_id": wf["trace_id"],
                "spans": [{**{k: v for k, v in s.items() if k != "attrs_json"}, "attributes": loads(s["attrs_json"], {})}
                          for s in spans]}

    # ================================================================== approvals
    def list_approvals(self, actor: Principal, status: str = "PENDING") -> list[dict]:
        params: list[Any] = [status]
        sql = "SELECT * FROM uao_approvals WHERE status=?"
        if actor.tenant_id != "*":
            sql += " AND tenant_id=?"
            params.append(actor.tenant_id)
        labels = self._site_labels(self.store, actor)
        if labels is not None and not labels:
            return []
        if labels is not None:
            clause, extra = site_scope.workflow_clause(labels, "uao_approvals.workflow_id")
            sql += " AND " + clause
            params.extend(extra)
        rows = self.store.query(sql + " ORDER BY created_at", params)
        return [{**{k: v for k, v in r.items() if not k.endswith("_json")},
                 "resources": loads(r["resources_json"], []), "approver_roles": loads(r["approver_roles_json"], []),
                 "decisions": loads(r["decisions_json"], []), "context": loads(r["context_json"], {})} for r in rows]

    def decide_approval(self, actor: Principal, approval_id: str, decision: str, *, scope: str,
                        resolution: str | None = None, note: str = "") -> dict:
        if decision not in ("approve", "reject"):
            raise DistError("decision must be approve or reject")

        def _tx(tx: Tx) -> dict:
            row = tx.query_one("SELECT * FROM uao_approvals WHERE approval_id=?" + self.store.for_update,
                               (approval_id,))
            if (not row or not actor.can_access_tenant(row["tenant_id"])
                    or not self._site_visible(tx, actor, row["workflow_id"])):
                raise NotFound("approval not found")
            if row["status"] != "PENDING":
                raise Conflict(f"approval already {row['status']}")
            if row["expires_at"] and row["expires_at"] < now():
                raise Conflict("approval expired")
            if not constant_eq(scope, row["scope_hash"]):
                raise Conflict("approval scope mismatch: the action changed since it was displayed")
            roles = set(loads(row["approver_roles_json"], []))
            if not (actor.is_admin or actor.roles & roles):
                raise Forbidden("approver role required")
            if actor.principal_id == row["requested_by"]:
                raise Forbidden("requester cannot approve own request")
            site = loads(row["context_json"], {}).get("site")
            if site and not self._approver_site_ok(tx, actor, row["tenant_id"], site):
                raise Forbidden("ABAC: approver is not authorised for this site", detail={"site": site})
            decisions = loads(row["decisions_json"], [])
            if any(d["by"] == actor.principal_id for d in decisions):
                raise Conflict("already decided by this approver")
            if row["kind"] == "reconcile" and decision == "approve" and resolution not in ("applied", "not_applied"):
                raise DistError("reconcile approvals need resolution=applied|not_applied")
            decisions.append({"by": actor.principal_id, "decision": decision, "at": now(), "note": note[:500],
                              "resolution": resolution, "roles": sorted(actor.roles & roles)})
            approvals = [d for d in decisions if d["decision"] == "approve"]
            covered = {r for d in approvals for r in d.get("roles") or []}
            each_role = bool(loads(row["context_json"], {}).get("require_each_role"))
            status = "PENDING"
            if decision == "reject":
                status = "REJECTED"
            elif len(approvals) >= int(row["required_count"]) and (not each_role or roles <= covered):
                status = "APPROVED"
            tx.execute("UPDATE uao_approvals SET decisions_json=?, status=?, decided_at=? WHERE approval_id=?",
                       (dumps(decisions), status, now() if status != "PENDING" else None, approval_id))
            if status != "PENDING":
                tx.execute(
                    "INSERT INTO uao_commands(command_id, workflow_id, tenant_id, partition_id, kind, payload_json,"
                    " actor, created_at) VALUES (?,?,?,?,?,?,?,?)",
                    (new_id("cmd"), row["workflow_id"], row["tenant_id"], row["partition_id"], "approval_decided",
                     dumps({"approval_id": approval_id, "task_id": row["task_id"], "status": status,
                            "kind": row["kind"], "resolution": resolution}), actor.principal_id, now()),
                )
            audit(tx, actor=actor.principal_id, action="approval." + decision, resource_type="approval",
                  resource_id=approval_id, tenant_id=row["tenant_id"],
                  detail={"task_id": row["task_id"], "status": status, "resolution": resolution})
            return {"approval_id": approval_id, "status": status, "decisions": len(decisions)}

        return self.store.run_tx(_tx)

    # ================================================================== site scope (ADR-0025)
    @staticmethod
    def _site_labels(db: Any, actor: Principal | None) -> set[str] | None:
        """Site labels of a site-restricted principal, ``None`` when unrestricted (see security.site_scope)."""
        return site_scope.labels(db, actor)

    def _site_visible(self, db: Any, actor: Principal, workflow_id: str | None) -> bool:
        return site_scope.workflow_visible(db, actor, workflow_id)

    def visible_audit_rows(self, actor: Principal, rows: list[dict]) -> list[dict]:
        """Site scope for audit listings (ADR-0025): a site-restricted auditor sees only the audit rows of
        workflows in its scope; every other row (tenant/principal/capability/node administration) is
        tenant-wide and hidden, as for any site-less object. Unrestricted principals see all rows."""
        if self._site_labels(self.store, actor) is None:
            return rows
        visible: dict[str, bool] = {}
        out = []
        for r in rows:
            if r.get("resource_type") != "workflow" or not r.get("resource_id"):
                continue
            wid = r["resource_id"]
            if wid not in visible:
                visible[wid] = self._site_visible(self.store, actor, wid)
            if visible[wid]:
                out.append(r)
        return out

    # ================================================================== nodes
    @staticmethod
    def _approver_site_ok(tx: Tx, actor: Principal, tenant_id: str, site: str) -> bool:
        """ABAC for approvals: a site-restricted approver may only decide for its sites.

        ``attrs.sites`` holds domain Site entity ids; a node/gateway site label matches the Site entity
        with that key, or the label itself.
        """
        from ..security import abac

        sites = abac.sites_of(actor)
        if sites is None or site in sites:
            return True
        row = tx.query_one("SELECT entity_id FROM uao_entities WHERE tenant_id=? AND type='Site' AND key=?",
                           (tenant_id, site))
        return bool(row and row["entity_id"] in sites)

    def create_enrollment_token(self, actor: Principal, *, pool: str, site: str, trust: str = "standard",
                                labels: dict | None = None, tenant_id: str | None = None,
                                ttl: float | None = None) -> dict:
        tenant_id = tenant_id or actor.tenant_id
        if not actor.is_admin or not actor.can_access_tenant(tenant_id):
            raise Forbidden("admin required")
        if trust not in TRUST_ORDER:
            raise DistError("invalid trust")
        token = new_token("uaoe")

        def _tx(tx: Tx) -> dict:
            exp = now() + (ttl or self.config.enrollment_ttl)
            tx.execute(
                "INSERT INTO uao_enrollment_tokens(token_hash, tenant_id, pool, site, trust, labels_json, created_by,"
                " created_at, expires_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (token_lookup_hash(token), tenant_id, pool, site, trust, dumps(labels or {}), actor.principal_id,
                 now(), exp),
            )
            audit(tx, actor=actor.principal_id, action="node.enrollment_token", resource_type="enrollment",
                  resource_id=token_lookup_hash(token)[:16], tenant_id=tenant_id,
                  detail={"pool": pool, "site": site, "trust": trust})
            return {"enrollment_token": token, "expires_at": exp, "pool": pool, "site": site}

        return self.store.run_tx(_tx)

    def register_node(self, *, enrollment_token: str | None, credential: Principal | None, info: dict,
                      client_cert: str | None = None, client_cert_names: tuple[str, ...] = ()) -> dict:
        """Enroll a new node (single-use token) or re-register an existing node (its credential).

        Pool, site, trust and tenant come from the enrollment token, never from
        the node's self-description; the node only reports facts (arch,
        version, capabilities, resources, slots).

        ADR-0030: when the enrolment arrives over mTLS (``client_cert`` is the verified certificate's
        fingerprint), the new node credential is bound to that certificate. A node credential that was
        issued without a binding is bound on a re-registration over mTLS **only if the certificate names
        the node** (subject CN or SAN DNS/URI equal to ``node_id``); otherwise the call is refused with 403
        and audited as ``node.certificate_bind_refused``, so a stolen unbound token plus any certificate
        of the same CA cannot take the node over and lock the real node out. An existing binding is never
        replaced here; rotation goes through re-enrolment.
        """
        from ..security.workload_identity import names_node

        refused: dict = {}
        facts = {
            "name": str(info.get("name", "node"))[:120], "arch": str(info.get("arch", ""))[:40],
            "version": str(info.get("version", ""))[:40],
            "capabilities": [str(c) for c in (info.get("capabilities") or [])][:500],
            "resources": info.get("resources") or {}, "slots": max(1, min(int(info.get("slots", 1)), 256)),
            "labels": {str(k): str(v) for k, v in (info.get("labels") or {}).items()},
        }

        def _tx(tx: Tx) -> dict:
            t = now()
            if credential is not None:
                if credential.kind != "node":
                    raise Forbidden("not a node credential")
                node = tx.query_one("SELECT * FROM uao_nodes WHERE principal_id=?", (credential.principal_id,))
                if not node or node["status"] == "DEREGISTERED":
                    raise Forbidden("node is deregistered")
                labels = {**loads(node["labels_json"], {}), **facts["labels"]}
                if client_cert and not credential.attrs.get("cert_sha256") \
                        and not names_node(tuple(client_cert_names), node["node_id"]):
                    refused.update(node_id=node["node_id"], tenant_id=node["tenant_id"])
                    raise _BindRefused()
                if client_cert and not credential.attrs.get("cert_sha256"):
                    row = tx.query_one("SELECT attrs_json FROM uao_principals WHERE principal_id=?"
                                       + self.store.for_update, (credential.principal_id,))
                    attrs = loads(row["attrs_json"], {}) if row else {}
                    if not attrs.get("cert_sha256"):
                        attrs["cert_sha256"] = client_cert
                        tx.execute("UPDATE uao_principals SET attrs_json=? WHERE principal_id=?",
                                   (dumps(attrs), credential.principal_id))
                        audit(tx, actor=credential.principal_id, action="node.certificate_bound",
                              resource_type="node", resource_id=node["node_id"], tenant_id=node["tenant_id"],
                              detail={"cert_sha256": client_cert})
                tx.execute(
                    "UPDATE uao_nodes SET arch=?, version=?, capabilities_json=?, resources_json=?, slots=?,"
                    " labels_json=?, status=CASE WHEN status='DRAINING' THEN 'DRAINING' ELSE 'ACTIVE' END,"
                    " last_heartbeat=? WHERE node_id=?",
                    (facts["arch"], facts["version"], dumps(facts["capabilities"]), dumps(facts["resources"]),
                     facts["slots"], dumps(labels), t, node["node_id"]),
                )
                self._node_event(tx, node["node_id"], "re-registered", credential.principal_id,
                                 {"version": facts["version"], "previous_version": node["version"]})
                audit(tx, actor=credential.principal_id, action="node.reregister", resource_type="node",
                      resource_id=node["node_id"], tenant_id=node["tenant_id"],
                      detail={"version": facts["version"], "previous_version": node["version"]})
                return {"node_id": node["node_id"], "token": None, "pool": node["pool"], "site": node["site"],
                        "lease_ttl": self.config.lease_ttl}
            if not enrollment_token:
                raise Unauthorized("enrollment token required")
            if self.config.require_node_client_cert and not client_cert:
                raise Unauthorized("node enrolment requires an mTLS client certificate")
            enr = tx.query_one("SELECT * FROM uao_enrollment_tokens WHERE token_hash=?" + self.store.for_update,
                               (token_lookup_hash(enrollment_token),))
            if not enr or enr["used_at"] is not None or enr["expires_at"] < t:
                raise Unauthorized("invalid, used or expired enrollment token")
            node_id = new_id("node")
            pid, token = self._insert_principal(tx, tenant_id=enr["tenant_id"], kind="node", name=facts["name"],
                                                roles=["node"], attrs={"node_id": node_id,
                                                                       **({"cert_sha256": client_cert}
                                                                          if client_cert else {})})
            labels = {**facts["labels"], **loads(enr["labels_json"], {})}
            tx.execute(
                "INSERT INTO uao_nodes(node_id, tenant_id, name, pool, site, labels_json, trust, arch, version,"
                " capabilities_json, resources_json, slots, status, principal_id, last_heartbeat, registered_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (node_id, enr["tenant_id"], facts["name"], enr["pool"], enr["site"], dumps(labels), enr["trust"],
                 facts["arch"], facts["version"], dumps(facts["capabilities"]), dumps(facts["resources"]),
                 facts["slots"], "ACTIVE", pid, t, t),
            )
            tx.execute("UPDATE uao_enrollment_tokens SET used_at=?, used_by=? WHERE token_hash=?",
                       (t, node_id, enr["token_hash"]))
            self._node_event(tx, node_id, "registered", enr["created_by"], {"pool": enr["pool"], "site": enr["site"]})
            audit(tx, actor=pid, action="node.register", resource_type="node", resource_id=node_id,
                  tenant_id=enr["tenant_id"], detail={"pool": enr["pool"], "site": enr["site"],
                                                       "trust": enr["trust"], "version": facts["version"],
                                                       "cert_sha256": client_cert})
            return {"node_id": node_id, "token": token, "pool": enr["pool"], "site": enr["site"],
                    "lease_ttl": self.config.lease_ttl}

        try:
            return self.store.run_tx(_tx)
        except _BindRefused:
            pass

        def _audit_refusal(tx: Tx) -> None:
            audit(tx, actor=credential.principal_id, action="node.certificate_bind_refused", resource_type="node",
                  resource_id=refused["node_id"], tenant_id=refused["tenant_id"], outcome="denied",
                  detail={"cert_sha256": client_cert, "cert_names": list(client_cert_names)[:10],
                          "reason": "certificate_does_not_name_node"})

        self.store.run_tx(_audit_refusal)
        raise Forbidden("client certificate does not name this node: an unbound node credential is only bound to "
                        "a certificate whose subject CN or SAN equals the node_id; otherwise re-enrol",
                        detail={"reason": "certificate_does_not_name_node"})

    @staticmethod
    def _node_event(tx: Tx, node_id: str, type_: str, actor: str, detail: dict) -> None:
        tx.execute("INSERT INTO uao_node_events(node_id, type, actor, detail_json, at) VALUES (?,?,?,?,?)",
                   (node_id, type_, actor, dumps(detail), now()))

    def _node_for(self, tx: Tx, principal: Principal, node_id: str, *, lock: bool = False) -> dict:
        if principal.kind != "node" or principal.attrs.get("node_id") != node_id:
            raise Forbidden("node credential does not match node id")
        node = tx.query_one("SELECT * FROM uao_nodes WHERE node_id=?" + (self.store.for_update if lock else ""),
                            (node_id,))
        if not node:
            raise NotFound("node not found")
        # the credential must be the one enrolment issued for this node row; this also neutralises any
        # node-kind principal that was minted before create_principal refused them
        if node["principal_id"] != principal.principal_id or node["tenant_id"] != principal.tenant_id:
            raise Forbidden("node credential does not match node id")
        if node["status"] == "DEREGISTERED":
            raise Forbidden("node is deregistered")
        return node

    def node_admin(self, actor: Principal, node_id: str, action: str, *, reason: str = "") -> dict:
        if action not in ("drain", "undrain", "deregister"):
            raise DistError("unknown node action")
        if not actor.has("admin", "operator"):
            raise Forbidden("operator required")

        def _tx(tx: Tx) -> dict:
            node = tx.query_one("SELECT * FROM uao_nodes WHERE node_id=?" + self.store.for_update, (node_id,))
            if (not node or not actor.can_access_tenant(node["tenant_id"])
                    or not site_scope.site_visible(tx, actor, node["site"])):
                raise NotFound("node not found")
            if action == "drain":
                status = "DRAINING"
            elif action == "undrain":
                if node["status"] != "DRAINING":
                    raise Conflict("node is not draining")
                status = "ACTIVE"
            else:
                live = tx.scalar("SELECT COUNT(*) FROM uao_dispatch WHERE node_id=? AND state='LEASED'", (node_id,))
                if int(live) and node["status"] not in ("LOST",):
                    raise Conflict("node still holds leases; drain first", detail={"leases": int(live)})
                status = "DEREGISTERED"
                tx.execute("UPDATE uao_principals SET active=0, revoked_at=? WHERE principal_id=?",
                           (now(), node["principal_id"]))
            tx.execute("UPDATE uao_nodes SET status=?, deregistered_at=? WHERE node_id=?",
                       (status, now() if status == "DEREGISTERED" else None, node_id))
            self._node_event(tx, node_id, action, actor.principal_id, {"reason": reason})
            audit(tx, actor=actor.principal_id, action="node." + action, resource_type="node", resource_id=node_id,
                  tenant_id=node["tenant_id"], detail={"reason": reason, "from": node["status"], "to": status})
            return {"node_id": node_id, "status": status}

        return self.store.run_tx(_tx)

    def list_nodes(self, actor: Principal) -> list[dict]:
        rows = self.store.query("SELECT * FROM uao_nodes ORDER BY registered_at")
        out = []
        lbls = site_scope.labels(self.store, actor)
        for n in rows:
            if actor.tenant_id != "*" and n["tenant_id"] != actor.tenant_id:
                continue
            if lbls is not None and n["site"] not in lbls:
                continue
            leases = self.store.scalar("SELECT COUNT(*) FROM uao_dispatch WHERE node_id=? AND state='LEASED'",
                                       (n["node_id"],))
            out.append({"node_id": n["node_id"], "tenant_id": n["tenant_id"], "name": n["name"], "pool": n["pool"],
                        "site": n["site"], "trust": n["trust"], "arch": n["arch"], "version": n["version"],
                        "labels": loads(n["labels_json"], {}), "slots": n["slots"], "status": n["status"],
                        "last_heartbeat": n["last_heartbeat"], "active_leases": int(leases),
                        "capabilities": loads(n["capabilities_json"], [])})
        return out

    def node_history(self, actor: Principal, node_id: str) -> list[dict]:
        node = self.store.query_one("SELECT tenant_id, site FROM uao_nodes WHERE node_id=?", (node_id,))
        if (not node or not actor.can_access_tenant(node["tenant_id"])
                or not site_scope.site_visible(self.store, actor, node["site"])):
            raise NotFound("node not found")
        return self.store.query("SELECT type, actor, detail_json, at FROM uao_node_events WHERE node_id=? ORDER BY id",
                                (node_id,))

    # ------------------------------------------------------------------ claims & leases
    def claim(self, principal: Principal, node_id: str, max_items: int = 1) -> list[dict]:
        def _tx(tx: Tx) -> list[dict]:
            t = now()
            node = self._node_for(tx, principal, node_id, lock=True)
            tx.execute("UPDATE uao_nodes SET last_heartbeat=?, status=CASE WHEN status='LOST' THEN 'ACTIVE'"
                       " ELSE status END WHERE node_id=?", (t, node_id))
            if node["status"] not in ("ACTIVE", "LOST"):
                return []
            held = int(tx.scalar("SELECT COUNT(*) FROM uao_dispatch WHERE node_id=? AND state='LEASED'", (node_id,)))
            free = max(0, min(int(max_items), int(node["slots"]) - held))
            if not free:
                return []
            params: list[Any] = [node["pool"], node["site"]]
            tenant_clause = ""
            if node["tenant_id"] != "*":
                tenant_clause = " AND tenant_id=?"
                params.append(node["tenant_id"])
            candidates = tx.query(
                "SELECT * FROM uao_dispatch WHERE state='QUEUED' AND pool=? AND (site='*' OR site=?)" + tenant_clause +
                " ORDER BY priority, enqueued_at LIMIT 50" + self.store.skip_locked,
                params,
            )
            labels = loads(node["labels_json"], {})
            caps = set(loads(node["capabilities_json"], []))
            # node CPU/RAM reservations (UAO-P06-108/P06-103): the node row is locked above, so the
            # leases counted here cannot change under us while this claim decides.
            capacity = node_capacity(loads(node["resources_json"], {}))
            used: dict[str, float] = {}
            for row in tx.query("SELECT requirements_json FROM uao_dispatch WHERE node_id=? AND state='LEASED'",
                                (node_id,)):
                for key, amount in (loads(row["requirements_json"], {}).get("resources") or {}).items():
                    used[key] = used.get(key, 0.0) + float(amount)
            out = []
            for d in candidates:
                if len(out) >= free:
                    break
                req = loads(d["requirements_json"], {})
                if TRUST_ORDER.get(node["trust"], 0) < TRUST_ORDER.get(req.get("trust", "standard"), 1):
                    continue
                if req.get("arch") and req["arch"] != node["arch"]:
                    continue
                if any(labels.get(k) != v for k, v in (req.get("labels") or {}).items()):
                    continue
                payload = loads(d["payload_json"], {})
                if caps and payload.get("capability_id") not in caps and "*" not in caps:
                    continue
                need = req.get("resources") or {}
                if need and not fits(need, capacity, used):
                    continue  # stays QUEUED for a node with room; slots alone are not enough
                token = new_token("lease")
                lease_until = t + self.config.lease_ttl
                n = tx.execute(
                    "UPDATE uao_dispatch SET state='LEASED', node_id=?, lease_token=?, lease_until=?, claimed_at=?,"
                    " heartbeat_at=? WHERE dispatch_id=? AND state='QUEUED'",
                    (node_id, token, lease_until, t, t, d["dispatch_id"]),
                )
                if n != 1:
                    continue
                for key, amount in need.items():
                    used[key] = used.get(key, 0.0) + float(amount)
                if need:
                    payload = {**payload, "resources": dict(need)}
                out.append({**payload, "dispatch_id": d["dispatch_id"], "lease_token": token,
                            "lease_ttl": self.config.lease_ttl, "attempt": d["attempt_no"], "kind": d["kind"],
                            "offline_grace": d["offline_grace"]})
            return out

        return self.store.run_tx(_tx)

    def heartbeat(self, principal: Principal, node_id: str, leases: list[dict], *, stats: dict | None = None) -> dict:
        def _tx(tx: Tx) -> dict:
            t = now()
            node = self._node_for(tx, principal, node_id)
            tx.execute("UPDATE uao_nodes SET last_heartbeat=?, inflight=?, status=CASE WHEN status='LOST'"
                       " THEN 'ACTIVE' ELSE status END WHERE node_id=?",
                       (t, int((stats or {}).get("inflight", len(leases))), node_id))
            revoked, cancel = [], []
            for lease in leases[:256]:
                did, tok = str(lease.get("dispatch_id")), str(lease.get("lease_token"))
                n = tx.execute(
                    "UPDATE uao_dispatch SET lease_until=?, heartbeat_at=? WHERE dispatch_id=? AND lease_token=?"
                    " AND node_id=? AND state='LEASED' AND lease_until>=?",
                    (t + self.config.lease_ttl, t, did, tok, node_id, t),
                )
                if n != 1:
                    revoked.append(did)
                    continue
                flag = tx.scalar("SELECT cancel_requested FROM uao_dispatch WHERE dispatch_id=?", (did,))
                if flag:
                    cancel.append(did)
            return {"status": "DRAINING" if node["status"] == "DRAINING" else "ACTIVE", "revoked": revoked,
                    "cancel": cancel, "lease_ttl": self.config.lease_ttl, "server_time": t}

        return self.store.run_tx(_tx)

    def report(self, principal: Principal, node_id: str, body: dict) -> dict:
        kind = body.get("kind")
        if kind not in ("result", "failure", "checkpoint"):
            raise DistError("invalid report kind")
        report_id = str(body.get("report_id") or new_id("rep"))[:100]

        def _tx(tx: Tx) -> dict:
            self._node_for(tx, principal, node_id)
            d = tx.query_one("SELECT task_id, partition_id, node_id FROM uao_dispatch WHERE dispatch_id=?",
                             (body.get("dispatch_id"),))
            if not d:
                raise NotFound("dispatch not found")
            if d["node_id"] != node_id:
                raise Forbidden("dispatch was not leased by this node")
            n = tx.execute(
                "INSERT INTO uao_reports(report_id, task_id, dispatch_id, partition_id, lease_token, node_id, kind,"
                " payload_json, received_at) VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT (report_id) DO NOTHING",
                (report_id, d["task_id"], body.get("dispatch_id"), d["partition_id"], str(body.get("lease_token")),
                 node_id, kind, dumps(body.get("payload") or {}), now()),
            )
            return {"report_id": report_id, "duplicate": n == 0}

        return self.store.run_tx(_tx)

    # ------------------------------------------------------------------ effect ledger
    def effect_begin(self, principal: Principal, node_id: str, body: dict) -> dict:
        def _tx(tx: Tx) -> dict:
            t = now()
            self._node_for(tx, principal, node_id)
            d = tx.query_one("SELECT * FROM uao_dispatch WHERE dispatch_id=?" + self.store.for_update,
                             (body.get("dispatch_id"),))
            if (not d or d["node_id"] != node_id or d["lease_token"] != body.get("lease_token")
                    or d["state"] != "LEASED" or d["lease_until"] < t):
                return {"decision": "lease_invalid"}
            task = tx.query_one("SELECT idempotency_key, tenant_id, capability_id, operation FROM uao_tasks"
                                " WHERE task_id=?", (d["task_id"],))
            key = task["idempotency_key"]
            eff = tx.query_one("SELECT * FROM uao_effects WHERE idempotency_key=?" + self.store.for_update, (key,))
            hist = loads(eff["history_json"], []) if eff else []
            if eff is None or eff["state"] == "ABSENT":
                hist.append({"at": t, "event": "begin", "node": node_id})
                if eff is None:
                    tx.execute(
                        "INSERT INTO uao_effects(idempotency_key, tenant_id, task_id, capability_id, operation, state,"
                        " node_id, lease_token, request_digest, started_at, history_json)"
                        " VALUES (?,?,?,?,?,'PENDING',?,?,?,?,?)",
                        (key, task["tenant_id"], d["task_id"], task["capability_id"], task["operation"], node_id,
                         d["lease_token"], str(body.get("request_digest", "")), t, dumps(hist)),
                    )
                else:
                    tx.execute("UPDATE uao_effects SET state='PENDING', node_id=?, lease_token=?, started_at=?,"
                               " history_json=? WHERE idempotency_key=?",
                               (node_id, d["lease_token"], t, dumps(hist), key))
                return {"decision": "proceed", "idempotency_key": key}
            if eff["state"] == "APPLIED":
                return {"decision": "already_applied", "result": loads(eff["result_json"], {}), "idempotency_key": key}
            if eff["state"] == "PENDING" and eff["lease_token"] == d["lease_token"]:
                return {"decision": "proceed", "idempotency_key": key}
            return {"decision": "blocked", "state": eff["state"]}

        return self.store.run_tx(_tx)

    def effect_finish(self, principal: Principal, node_id: str, body: dict) -> dict:
        outcome = body.get("outcome")
        if outcome not in ("applied", "absent"):
            raise DistError("outcome must be applied or absent")

        def _tx(tx: Tx) -> dict:
            self._node_for(tx, principal, node_id)
            d = tx.query_one("SELECT task_id, lease_token FROM uao_dispatch WHERE dispatch_id=?",
                             (body.get("dispatch_id"),))
            if not d:
                raise NotFound("dispatch not found")
            key = tx.scalar("SELECT idempotency_key FROM uao_tasks WHERE task_id=?", (d["task_id"],))
            eff = tx.query_one("SELECT * FROM uao_effects WHERE idempotency_key=?" + self.store.for_update, (key,))
            if not eff or eff["lease_token"] != body.get("lease_token") or eff["state"] not in ("PENDING", "UNKNOWN"):
                return {"recorded": False}
            hist = loads(eff["history_json"], [])
            hist.append({"at": now(), "event": outcome, "node": node_id})
            tx.execute("UPDATE uao_effects SET state=?, result_json=?, finished_at=?, history_json=?"
                       " WHERE idempotency_key=?",
                       ("APPLIED" if outcome == "applied" else "ABSENT", dumps(body.get("result") or {}), now(),
                        dumps(hist), key))
            return {"recorded": True}

        return self.store.run_tx(_tx)

    # ================================================================== inbox / dlq
    def receive_event(self, actor: Principal, consumer: str, message_id: str, payload: dict) -> dict:
        """Inbox: at-least-once delivery from outside, deduplicated by (consumer, message_id)."""
        if not actor.has("admin", "operator", "submitter"):
            raise Forbidden("not allowed")
        if not message_id or len(message_id) > 200:
            raise DistError("message_id required")

        def _tx(tx: Tx) -> dict:
            n = tx.execute("INSERT INTO uao_inbox(consumer, message_id, received_at) VALUES (?,?,?)"
                           " ON CONFLICT (consumer, message_id) DO NOTHING",
                           (f"{actor.tenant_id}:{consumer}", message_id, now()))
            if not n:
                return {"duplicate": True}
            event(tx, "inbox.received", tenant_id=actor.tenant_id, actor=actor.principal_id,
                  data={"consumer": consumer, "message_id": message_id, "keys": sorted(payload)[:20]})
            return {"duplicate": False}

        return self.store.run_tx(_tx)

    def dead_letters(self, actor: Principal) -> list[dict]:
        if not actor.has("admin", "operator"):
            raise Forbidden("operator required")
        rows = self.store.query("SELECT * FROM uao_dead_letters ORDER BY id DESC LIMIT 500")
        if actor.tenant_id != "*":
            rows = [r for r in rows if loads(r["payload_json"], {}).get("tenant_id") == actor.tenant_id]
        if site_scope.labels(self.store, actor) is not None:     # only messages of visible workflows (ADR-0026)
            rows = [r for r in rows
                    if self._site_visible(self.store, actor, loads(r["payload_json"], {}).get("workflow_id"))]
        return rows

    def replay_dead_letter(self, actor: Principal, dl_id: int) -> dict:
        if not actor.is_admin:
            raise Forbidden("admin required")

        def _tx(tx: Tx) -> dict:
            row = tx.query_one("SELECT * FROM uao_dead_letters WHERE id=?" + self.store.for_update, (dl_id,))
            if not row or row["replayed_at"] is not None:
                raise NotFound("dead letter not found or already replayed")
            msg = tx.query_one("SELECT * FROM uao_outbox WHERE message_id=?", (row["message_id"],))
            if msg:
                tx.execute("UPDATE uao_outbox SET dead=0, attempts=0, next_attempt_at=0, last_error=NULL"
                           " WHERE message_id=?", (row["message_id"],))
            tx.execute("UPDATE uao_dead_letters SET replayed_at=? WHERE id=?", (now(), dl_id))
            audit(tx, actor=actor.principal_id, action="dlq.replay", resource_type="message",
                  resource_id=row["message_id"], tenant_id=actor.tenant_id)
            return {"replayed": True, "message_id": row["message_id"]}

        return self.store.run_tx(_tx)

    # ================================================================== cluster view
    def cluster(self) -> dict:
        t = now()
        parts = self.store.query("SELECT * FROM uao_partitions ORDER BY partition_id")
        reps = self.store.query("SELECT * FROM uao_replicas ORDER BY replica_id")
        return {
            "server_time": t,
            "replicas": [{"replica_id": r["replica_id"], "alive": r["last_seen"] > t - self.config.partition_ttl,
                          "last_seen": r["last_seen"], "owned": sum(1 for p in parts if p["owner_id"] == r["replica_id"]
                                                                    and p["lease_until"] > t)} for r in reps],
            "partitions": [{"partition_id": p["partition_id"], "owner": p["owner_id"], "epoch": p["epoch"],
                            "lease_valid": p["lease_until"] > t} for p in parts],
            "queue": {r["state"]: int(r["n"]) for r in self.store.query(
                "SELECT state, COUNT(*) AS n FROM uao_dispatch GROUP BY state")},
        }


def _assert_acyclic(graph: dict[str, list[str]]) -> None:
    state: dict[str, int] = {}
    for root in graph:
        if state.get(root):
            continue
        stack = [(root, iter(graph[root]))]
        state[root] = 1
        while stack:
            node, it = stack[-1]
            nxt = next(it, None)
            if nxt is None:
                state[node] = 2
                stack.pop()
                continue
            if state.get(nxt) == 1:
                raise DistError(f"dependency cycle through {nxt}")
            if not state.get(nxt):
                state[nxt] = 1
                stack.append((nxt, iter(graph[nxt])))


__all__ = ["ControlPlane", "RuntimeConfig", "event", "outbox", "scope_hash", "TERMINAL_TASK", "ACTIVE_WORKFLOW",
           "TERMINAL_WORKFLOW", "Conflict"]
