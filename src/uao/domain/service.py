"""Domain-plane storage operations (entities, relations, knowledge facts).

All functions take an open transaction so they can be composed either by the
API (:class:`DomainAPI`) or by the partition-owning coordinator when a workflow
executes a ``kind: domain`` step (the domain change then commits atomically with
the task completion inside the fenced coordinator transaction).
"""

from __future__ import annotations

import time
from collections import deque
from typing import Any

from ..distributed.audit import audit
from ..distributed.common import Conflict, DistError, Forbidden, NotFound, Principal, new_id, now
from ..security import abac
from ..store import SqlStore, Tx, dumps, loads
from .model import (
    ENTITY_TYPES,
    IMPACT_EDGES,
    TRUST_RANK,
    DomainValidationError,
    check_transition,
    describe_schema,
    initial_state,
    normalize_provenance,
    validate_entity,
    validate_relation,
)

WRITE_ROLES = ("admin", "operator", "steward")
VERIFY_ROLES = ("admin", "steward")
BUNDLE_FORMAT = "uao-domain-v1"


def _invalid(exc: DomainValidationError) -> DistError:
    return DistError("domain validation failed: " + "; ".join(exc.problems)[:500], detail={"problems": exc.problems})


def entity_view(row: dict) -> dict:
    return {"entity_id": row["entity_id"], "tenant_id": row["tenant_id"], "type": row["type"], "key": row["key"],
            "ref": f"{row['type']}:{row['key']}", "name": row["name"], "status": row["status"],
            "parent_id": row["parent_id"], "site_id": row["site_id"], "principal_id": row["principal_id"],
            "attrs": loads(row["attrs_json"], {}), "provenance": loads(row["prov_json"], {}),
            "version": int(row["version"]), "created_at": row["created_at"], "updated_at": row["updated_at"],
            "created_by": row["created_by"], "updated_by": row["updated_by"]}


def relation_view(row: dict) -> dict:
    return {"relation_id": row["relation_id"], "type": row["type"], "src_id": row["src_id"], "dst_id": row["dst_id"],
            "status": row["status"], "attrs": loads(row["attrs_json"], {}), "provenance": loads(row["prov_json"], {}),
            "created_at": row["created_at"], "created_by": row["created_by"]}


def fact_view(row: dict) -> dict:
    return {k: v for k, v in row.items() if k != "value_json"} | {"value": loads(row["value_json"])}


# ---------------------------------------------------------------------------- resolution
def resolve(tx: Tx, tenant_id: str, ref: str | None, *, required: bool = True, lock: bool = False) -> dict | None:
    """Resolve ``ent_...`` ids or ``Type:key`` business references within a tenant."""
    if ref in (None, ""):
        if required:
            raise DistError("entity reference required")
        return None
    if not isinstance(ref, str):
        raise DistError("entity reference must be a string")
    suffix = tx.store.for_update if lock else ""
    if ref.startswith("ent_"):
        row = tx.query_one("SELECT * FROM uao_entities WHERE entity_id=? AND tenant_id=?" + suffix, (ref, tenant_id))
    else:
        etype, _, key = ref.partition(":")
        if etype not in ENTITY_TYPES or not key:
            raise DistError(f"invalid entity reference {ref!r} (use ent_... or Type:key)")
        row = tx.query_one("SELECT * FROM uao_entities WHERE tenant_id=? AND type=? AND key=?" + suffix,
                           (tenant_id, etype, key))
    if row is None and required:
        raise NotFound(f"entity {ref} not found")
    return row


def _site_of(tx: Tx, etype: str, entity_id: str, parent: dict | None) -> str | None:
    if etype == "Site":
        return entity_id
    return parent["site_id"] if parent else None


def _abac(actor: Principal | None, site_id: str | None, classification: str | None = None) -> None:
    """ABAC for writes (ADR-0023): site restriction and clearance vs. data classification."""
    if actor is None:
        return
    d = abac.explain(actor, site_id=site_id, classification=classification)
    if not d.allow:
        msg = ("ABAC: principal is not authorised for this site" if d.reason == "site_not_authorised"
               else "ABAC: clearance below the data classification")
        raise Forbidden(msg, detail={"site_id": site_id, "reason": d.reason})


def _cls(row: dict) -> str:
    return abac.classification_of(loads(row["attrs_json"], {}))


def _visible(actor: Principal | None, row: dict | None) -> bool:
    if row is None:
        return False
    return actor is None or abac.allowed(actor, site_id=row["site_id"], classification=_cls(row))


def _must_see(actor: Principal | None, row: dict) -> dict:
    """ABAC for reads: an invisible entity is reported as not found (no existence oracle)."""
    if not _visible(actor, row):
        raise NotFound("entity not found")
    return row


def _snapshot(tx: Tx, row: dict, actor: str, change: str) -> None:
    tx.execute("INSERT INTO uao_entity_versions(entity_id, version, snapshot_json, actor, at, change)"
               " VALUES (?,?,?,?,?,?)", (row["entity_id"], int(row["version"]), dumps(entity_view(row)), actor, now(),
                                         change))


# ---------------------------------------------------------------------------- entities
def upsert_entity(tx: Tx, tenant_id: str, actor_id: str, spec: dict, *, actor: Principal | None = None,
                  may_verify: bool = False, mode: str = "upsert") -> dict:
    etype, key = spec.get("type"), spec.get("key")
    if etype not in ENTITY_TYPES:
        raise DistError(f"unknown entity type {etype!r}")
    existing = tx.query_one("SELECT * FROM uao_entities WHERE tenant_id=? AND type=? AND key=?" + tx.store.for_update,
                            (tenant_id, etype, key))
    if existing and mode == "create":
        raise Conflict(f"{etype}:{key} already exists")
    if not existing and mode == "update":
        raise NotFound(f"{etype}:{key} not found")
    if_version = spec.get("if_version")
    if existing and if_version is not None and int(if_version) != int(existing["version"]):
        raise Conflict("version mismatch (optimistic concurrency)",
                       detail={"expected": if_version, "actual": int(existing["version"])})
    parent_ref = spec.get("parent")
    if parent_ref is None and existing:
        parent_ref = existing["parent_id"]  # omitted/None parent keeps the current one on update
    parent = resolve(tx, tenant_id, parent_ref, required=parent_ref is not None) if parent_ref else None
    attrs = dict(loads(existing["attrs_json"], {})) if existing and spec.get("merge", True) else {}
    attrs.update(spec.get("attrs") or {})
    if attrs.get("state") is None and initial_state(etype):
        attrs["state"] = initial_state(etype)
    if existing and "state" in (spec.get("attrs") or {}):
        old = loads(existing["attrs_json"], {}).get("state")
        if old != attrs["state"]:
            raise DistError("change state with the transition operation, not by overwriting attrs.state")
    name = spec.get("name") or (existing["name"] if existing else key)
    problems = validate_entity(etype, key, name, attrs, parent["type"] if parent else None)
    if problems:
        raise DistError("domain validation failed: " + "; ".join(problems)[:500], detail={"problems": problems})
    try:
        prov = normalize_provenance(spec.get("provenance") or (loads(existing["prov_json"]) if existing else None),
                                    actor=actor_id, may_verify=may_verify)
    except DomainValidationError as exc:
        raise _invalid(exc) from exc
    if parent and existing and _creates_cycle(tx, existing["entity_id"], parent["entity_id"]):
        raise DistError("parent would create a cycle")
    t = now()
    entity_id = existing["entity_id"] if existing else new_id("ent")
    site_id = _site_of(tx, etype, entity_id, parent)
    label_problem = abac.validate_label(attrs.get("classification"))
    if label_problem:
        raise DistError("domain validation failed: " + label_problem, detail={"problems": [label_problem]})
    if existing:
        _abac(actor, existing["site_id"], _cls(existing))
    _abac(actor, site_id, abac.classification_of(attrs))
    principal_id = spec.get("principal_id", existing["principal_id"] if existing else None)
    if principal_id is not None:
        if etype != "Person":
            raise DistError("only Person entities can be linked to a principal")
        prn = tx.query_one("SELECT tenant_id FROM uao_principals WHERE principal_id=?", (principal_id,))
        if not prn or prn["tenant_id"] != tenant_id:
            raise DistError("principal_id must reference a principal of the same tenant")
        clash = tx.query_one("SELECT entity_id FROM uao_entities WHERE principal_id=? AND entity_id<>?",
                             (principal_id, entity_id))
        if clash:
            raise Conflict("principal already linked to another Person")
    if existing:
        tx.execute("UPDATE uao_entities SET name=?, parent_id=?, site_id=?, principal_id=?, attrs_json=?, prov_json=?,"
                   " version=version+1, updated_at=?, updated_by=? WHERE entity_id=?",
                   (name, parent["entity_id"] if parent else None, site_id, principal_id, dumps(attrs), dumps(prov), t,
                    actor_id, entity_id))
        change = "update"
    else:
        tx.execute("INSERT INTO uao_entities(entity_id, tenant_id, type, key, name, status, parent_id, site_id,"
                   " principal_id, attrs_json, prov_json, version, created_at, updated_at, created_by, updated_by)"
                   " VALUES (?,?,?,?,?,'ACTIVE',?,?,?,?,?,1,?,?,?,?)",
                   (entity_id, tenant_id, etype, key, name, parent["entity_id"] if parent else None, site_id,
                    principal_id, dumps(attrs), dumps(prov), t, t, actor_id, actor_id))
        change = "create"
    row = tx.query_one("SELECT * FROM uao_entities WHERE entity_id=?", (entity_id,))
    _snapshot(tx, row, actor_id, change)
    audit(tx, actor=actor_id, action=f"entity.{change}", resource_type=etype, resource_id=entity_id,
          tenant_id=tenant_id, detail={"key": key, "version": int(row["version"]), "source": prov["source"],
                                       "trust": prov["trust"]})
    return entity_view(row)


def _creates_cycle(tx: Tx, entity_id: str, new_parent_id: str) -> bool:
    cur, seen = new_parent_id, 0
    while cur and seen < 1000:
        if cur == entity_id:
            return True
        cur = tx.scalar("SELECT parent_id FROM uao_entities WHERE entity_id=?", (cur,))
        seen += 1
    return False


def transition(tx: Tx, tenant_id: str, actor_id: str, ref: str, target: str, *, reason: str = "",
               actor: Principal | None = None, if_version: int | None = None) -> dict:
    row = resolve(tx, tenant_id, ref, lock=True)
    _abac(actor, row["site_id"], _cls(row))
    if row["status"] != "ACTIVE":
        raise Conflict("entity is archived")
    if if_version is not None and int(if_version) != int(row["version"]):
        raise Conflict("version mismatch (optimistic concurrency)")
    attrs = loads(row["attrs_json"], {})
    try:
        check_transition(row["type"], attrs.get("state"), target)
    except DomainValidationError as exc:
        raise _invalid(exc) from exc
    previous = attrs.get("state")
    attrs["state"] = target
    attrs.setdefault("state_history", []).append({"from": previous, "to": target, "at": now(), "by": actor_id,
                                                   "reason": reason[:300]})
    attrs["state_history"] = attrs["state_history"][-50:]
    tx.execute("UPDATE uao_entities SET attrs_json=?, version=version+1, updated_at=?, updated_by=? WHERE entity_id=?",
               (dumps(attrs), now(), actor_id, row["entity_id"]))
    row = tx.query_one("SELECT * FROM uao_entities WHERE entity_id=?", (row["entity_id"],))
    _snapshot(tx, row, actor_id, f"transition:{previous}->{target}")
    audit(tx, actor=actor_id, action="entity.transition", resource_type=row["type"], resource_id=row["entity_id"],
          tenant_id=tenant_id, detail={"from": previous, "to": target, "reason": reason[:300]})
    return entity_view(row)


def archive(tx: Tx, tenant_id: str, actor_id: str, ref: str, *, reason: str = "",
            actor: Principal | None = None) -> dict:
    """Entities are never deleted: archiving keeps history and relations auditable."""
    row = resolve(tx, tenant_id, ref, lock=True)
    _abac(actor, row["site_id"], _cls(row))
    tx.execute("UPDATE uao_entities SET status='ARCHIVED', version=version+1, updated_at=?, updated_by=?"
               " WHERE entity_id=?", (now(), actor_id, row["entity_id"]))
    row = tx.query_one("SELECT * FROM uao_entities WHERE entity_id=?", (row["entity_id"],))
    _snapshot(tx, row, actor_id, "archive")
    audit(tx, actor=actor_id, action="entity.archive", resource_type=row["type"], resource_id=row["entity_id"],
          tenant_id=tenant_id, detail={"reason": reason[:300]})
    return entity_view(row)


def link(tx: Tx, tenant_id: str, actor_id: str, rtype: str, src_ref: str, dst_ref: str, *,
         attrs: dict | None = None, provenance: dict | None = None, may_verify: bool = False,
         actor: Principal | None = None, active: bool = True) -> dict:
    src, dst = resolve(tx, tenant_id, src_ref), resolve(tx, tenant_id, dst_ref)
    problems = validate_relation(rtype, src["type"], dst["type"])
    if src["entity_id"] == dst["entity_id"]:
        problems.append("self relations are not allowed")
    if problems:
        raise DistError("domain validation failed: " + "; ".join(problems)[:500], detail={"problems": problems})
    _abac(actor, src["site_id"], _cls(src))
    if actor is not None and not _visible(actor, dst):
        raise NotFound("entity not found")
    if rtype in ("depends_on", "reports_to") and active and _reachable(tx, dst["entity_id"], src["entity_id"], rtype):
        raise DistError(f"{rtype} would create a cycle")
    try:
        prov = normalize_provenance(provenance, actor=actor_id, may_verify=may_verify)
    except DomainValidationError as exc:
        raise _invalid(exc) from exc
    t = now()
    status = "ACTIVE" if active else "ARCHIVED"
    row = tx.query_one("SELECT * FROM uao_relations WHERE tenant_id=? AND type=? AND src_id=? AND dst_id=?",
                       (tenant_id, rtype, src["entity_id"], dst["entity_id"]))
    if row:
        tx.execute("UPDATE uao_relations SET status=?, attrs_json=?, prov_json=?, updated_at=? WHERE relation_id=?",
                   (status, dumps(attrs or loads(row["attrs_json"], {})), dumps(prov), t, row["relation_id"]))
        rid = row["relation_id"]
    elif active:
        rid = new_id("rel")
        tx.execute("INSERT INTO uao_relations(relation_id, tenant_id, type, src_id, dst_id, status, attrs_json,"
                   " prov_json, created_at, created_by, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                   (rid, tenant_id, rtype, src["entity_id"], dst["entity_id"], status, dumps(attrs or {}), dumps(prov),
                    t, actor_id, t))
    else:
        raise NotFound("relation not found")
    audit(tx, actor=actor_id, action="relation." + ("link" if active else "unlink"), resource_type="relation",
          resource_id=rid, tenant_id=tenant_id, detail={"type": rtype, "src": src["entity_id"], "dst": dst["entity_id"]})
    return relation_view(tx.query_one("SELECT * FROM uao_relations WHERE relation_id=?", (rid,)))


def _reachable(tx: Tx, start: str, target: str, rtype: str) -> bool:
    seen, queue = {start}, deque([start])
    while queue:
        cur = queue.popleft()
        if cur == target:
            return True
        for r in tx.query("SELECT dst_id FROM uao_relations WHERE src_id=? AND type=? AND status='ACTIVE'", (cur, rtype)):
            if r["dst_id"] not in seen and len(seen) < 10_000:
                seen.add(r["dst_id"])
                queue.append(r["dst_id"])
    return False


# ---------------------------------------------------------------------------- knowledge facts
def record_fact(tx: Tx, tenant_id: str, actor_id: str, subject_ref: str, predicate: str, value: Any, *,
                provenance: dict | None = None, may_verify: bool = False, valid_from: float | None = None,
                actor: Principal | None = None) -> dict:
    """Append a fact; the current fact for (subject, predicate) is superseded only by a fact that is
    at least as trusted and not older (late or less-trusted observations are kept as history)."""
    subject = resolve(tx, tenant_id, subject_ref)
    _abac(actor, subject["site_id"], _cls(subject))
    if not isinstance(predicate, str) or not predicate or len(predicate) > 200:
        raise DistError("predicate must be a non-empty string")
    try:
        prov = normalize_provenance(provenance, actor=actor_id, may_verify=may_verify)
    except DomainValidationError as exc:
        raise _invalid(exc) from exc
    t = now()
    current = tx.query_one("SELECT * FROM uao_facts WHERE subject_id=? AND predicate=? AND superseded_by IS NULL"
                           + tx.store.for_update, (subject["entity_id"], predicate))
    fact_id = new_id("fact")
    superseded_by = None
    outcome = "current"
    if current is not None:
        newer = prov["observed_at"] >= float(current["observed_at"])
        as_trusted = TRUST_RANK[prov["trust"]] >= TRUST_RANK[current["trust"]]
        if newer and as_trusted:
            tx.execute("UPDATE uao_facts SET superseded_by=?, valid_to=? WHERE fact_id=?",
                       (fact_id, prov["observed_at"], current["fact_id"]))
        else:
            superseded_by = current["fact_id"]
            outcome = "history_late" if not newer else "history_lower_trust"
    tx.execute("INSERT INTO uao_facts(fact_id, tenant_id, subject_id, predicate, value_json, source, source_version,"
               " owner, observed_at, valid_from, valid_to, scope, trust, superseded_by, recorded_by, recorded_at)"
               " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (fact_id, tenant_id, subject["entity_id"], predicate, dumps(value), prov["source"],
                prov["source_version"], prov["owner"], prov["observed_at"],
                float(valid_from if valid_from is not None else prov["observed_at"]),
                prov["observed_at"] if superseded_by else None, prov["scope"], prov["trust"], superseded_by,
                actor_id, t))
    audit(tx, actor=actor_id, action="fact.record", resource_type="fact", resource_id=fact_id, tenant_id=tenant_id,
          detail={"subject": subject["entity_id"], "predicate": predicate, "outcome": outcome,
                  "source": prov["source"], "trust": prov["trust"]})
    out = fact_view(tx.query_one("SELECT * FROM uao_facts WHERE fact_id=?", (fact_id,)))
    out["outcome"] = outcome
    return out


def query_facts(tx: Tx, tenant_id: str, subject_ref: str, predicate: str | None = None, *,
                as_of: float | None = None, history: bool = False) -> list[dict]:
    subject = resolve(tx, tenant_id, subject_ref)
    sql, params = "SELECT * FROM uao_facts WHERE subject_id=?", [subject["entity_id"]]
    if predicate:
        sql += " AND predicate=?"
        params.append(predicate)
    rows = tx.query(sql + " ORDER BY observed_at, recorded_at", params)
    if history:
        return [fact_view(r) for r in rows]
    if as_of is None:
        return [fact_view(r) for r in rows if r["superseded_by"] is None]
    # point-in-time: the most trusted, latest observation valid at as_of per predicate (excluding late history)
    best: dict[str, dict] = {}
    for r in rows:
        if r["valid_from"] <= as_of and (r["valid_to"] is None or r["valid_to"] > as_of):
            cur = best.get(r["predicate"])
            if cur is None or (TRUST_RANK[r["trust"]], r["observed_at"]) >= (TRUST_RANK[cur["trust"]],
                                                                             cur["observed_at"]):
                best[r["predicate"]] = r
    return [fact_view(r) for r in best.values()]


# ---------------------------------------------------------------------------- graph queries
def impact(tx: Tx, tenant_id: str, ref: str, *, depth: int = 6) -> dict:
    """Everything transitively affected if ``ref`` becomes unavailable (children + dependents)."""
    root = resolve(tx, tenant_id, ref)
    seen: dict[str, dict] = {}
    queue = deque([(root["entity_id"], 0, None)])
    while queue:
        cur, d, via = queue.popleft()
        if d >= depth:
            continue
        nxt: list[tuple[str, str]] = []
        for r in tx.query("SELECT entity_id FROM uao_entities WHERE parent_id=? AND status='ACTIVE'", (cur,)):
            nxt.append((r["entity_id"], "child_of"))
        for rtype, direction in IMPACT_EDGES:
            if direction == "in":
                for r in tx.query("SELECT src_id FROM uao_relations WHERE dst_id=? AND type=? AND status='ACTIVE'",
                                  (cur, rtype)):
                    nxt.append((r["src_id"], rtype))
        for eid, how in nxt:
            if eid not in seen and eid != root["entity_id"] and len(seen) < 5000:
                row = tx.query_one("SELECT * FROM uao_entities WHERE entity_id=?", (eid,))
                if row is None:
                    continue
                seen[eid] = {"entity_id": eid, "ref": f"{row['type']}:{row['key']}", "type": row["type"],
                             "depth": d + 1, "via": how, "from": cur}
                queue.append((eid, d + 1, how))
    return {"root": entity_view(root), "impacted": sorted(seen.values(), key=lambda x: (x["depth"], x["ref"]))}


def neighbors(tx: Tx, tenant_id: str, ref: str) -> dict:
    row = resolve(tx, tenant_id, ref)
    out = tx.query("SELECT * FROM uao_relations WHERE src_id=? AND status='ACTIVE'", (row["entity_id"],))
    inc = tx.query("SELECT * FROM uao_relations WHERE dst_id=? AND status='ACTIVE'", (row["entity_id"],))
    children = tx.query("SELECT * FROM uao_entities WHERE parent_id=? AND status='ACTIVE' ORDER BY type, key",
                        (row["entity_id"],))
    return {"entity": entity_view(row), "outgoing": [relation_view(r) for r in out],
            "incoming": [relation_view(r) for r in inc], "children": [entity_view(c) for c in children]}


# ---------------------------------------------------------------------------- resources: inventory & budget
def adjust_inventory(tx: Tx, tenant_id: str, actor_id: str, ref: str, delta: float, *, reason: str = "") -> dict:
    row = resolve(tx, tenant_id, ref, lock=True)
    if row["type"] != "Inventory":
        raise DistError("adjust_inventory needs an Inventory entity")
    attrs = loads(row["attrs_json"], {})
    new_qty = float(attrs.get("quantity", 0)) + float(delta)
    if new_qty < 0:
        raise Conflict("insufficient inventory", detail={"available": attrs.get("quantity"), "delta": delta})
    attrs["quantity"] = new_qty
    tx.execute("UPDATE uao_entities SET attrs_json=?, version=version+1, updated_at=?, updated_by=? WHERE entity_id=?",
               (dumps(attrs), now(), actor_id, row["entity_id"]))
    row = tx.query_one("SELECT * FROM uao_entities WHERE entity_id=?", (row["entity_id"],))
    _snapshot(tx, row, actor_id, f"inventory:{delta:+g}")
    audit(tx, actor=actor_id, action="inventory.adjust", resource_type="Inventory", resource_id=row["entity_id"],
          tenant_id=tenant_id, detail={"delta": delta, "quantity": new_qty, "reason": reason[:300]})
    below = attrs.get("reorder_point") is not None and new_qty <= float(attrs["reorder_point"])
    return {"inventory": row["key"], "quantity": new_qty, "below_reorder_point": below}


def spend_budget(tx: Tx, tenant_id: str, actor_id: str, ref: str, amount: float, *, commit: bool,
                 reason: str = "") -> dict:
    row = resolve(tx, tenant_id, ref, lock=True)
    if row["type"] != "Budget":
        raise DistError("budget operation needs a Budget entity")
    attrs = loads(row["attrs_json"], {})
    remaining = float(attrs["amount"]) - float(attrs.get("spent", 0))
    if amount < 0:
        raise DistError("amount must be >= 0")
    if amount > remaining:
        raise Conflict("budget exceeded", detail={"remaining": remaining, "requested": amount})
    if commit:
        attrs["spent"] = float(attrs.get("spent", 0)) + float(amount)
        tx.execute("UPDATE uao_entities SET attrs_json=?, version=version+1, updated_at=?, updated_by=?"
                   " WHERE entity_id=?", (dumps(attrs), now(), actor_id, row["entity_id"]))
        row = tx.query_one("SELECT * FROM uao_entities WHERE entity_id=?", (row["entity_id"],))
        _snapshot(tx, row, actor_id, f"budget:spend:{amount:g}")
        audit(tx, actor=actor_id, action="budget.spend", resource_type="Budget", resource_id=row["entity_id"],
              tenant_id=tenant_id, detail={"amount": amount, "reason": reason[:300]})
        remaining -= amount
    return {"budget": row["key"], "remaining": remaining, "currency": attrs.get("currency"), "ok": True}


# ---------------------------------------------------------------------------- people, roles & shifts
def _minutes(hhmm: str) -> int:
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def shift_active(attrs: dict, t: float) -> bool:
    """True if the shift covers epoch ``t`` (supports overnight shifts, e.g. 22:00-06:00)."""
    offset = int(attrs.get("utc_offset_minutes", 0))
    local = time.gmtime(t + offset * 60)
    minute = local.tm_hour * 60 + local.tm_min
    start, end = _minutes(attrs["start"]), _minutes(attrs["end"])
    days = attrs.get("days")
    weekday = local.tm_wday
    if start <= end:
        return start <= minute < end and (days is None or weekday in days)
    if minute >= start:  # evening part of an overnight shift belongs to today's day
        return days is None or weekday in days
    if minute < end:     # morning part belongs to the shift that started yesterday
        return days is None or (weekday - 1) % 7 in days
    return False


def on_shift(tx: Tx, person: dict, t: float) -> bool:
    shifts = tx.query("SELECT e.attrs_json FROM uao_relations r JOIN uao_entities e ON e.entity_id=r.dst_id"
                      " WHERE r.src_id=? AND r.type='works_shift' AND r.status='ACTIVE' AND e.status='ACTIVE'",
                      (person["entity_id"],))
    if not shifts:  # inherit the team's shifts
        shifts = tx.query(
            "SELECT e.attrs_json FROM uao_relations m JOIN uao_relations r ON r.src_id=m.dst_id"
            " JOIN uao_entities e ON e.entity_id=r.dst_id WHERE m.src_id=? AND m.type='member_of'"
            " AND m.status='ACTIVE' AND r.type='works_shift' AND r.status='ACTIVE' AND e.status='ACTIVE'",
            (person["entity_id"],))
    return any(shift_active(loads(s["attrs_json"], {}), t) for s in shifts)


def resolve_people(tx: Tx, tenant_id: str, spec: dict, t: float) -> list[dict]:
    """Candidates for a human-task assignment spec.

    ``spec`` keys (combinable, AND semantics): ``person`` (key or ref), ``role`` (Role key), ``team`` (Team key),
    ``site`` (Site key), ``skills`` (all required), ``shift_aware`` (default True), ``exclude`` (entity ids),
    ``manager_of`` (entity ids: their ``reports_to`` targets).
    """
    if spec.get("person"):
        ref = spec["person"] if ":" in str(spec["person"]) or str(spec["person"]).startswith("ent_") \
            else f"Person:{spec['person']}"
        row = resolve(tx, tenant_id, ref, required=False)
        people = [row] if row and row["type"] == "Person" else []
    elif spec.get("manager_of"):
        ids = list(spec["manager_of"])
        people = []
        for eid in ids:
            for r in tx.query("SELECT e.* FROM uao_relations r JOIN uao_entities e ON e.entity_id=r.dst_id"
                              " WHERE r.src_id=? AND r.type='reports_to' AND r.status='ACTIVE'", (eid,)):
                if all(p["entity_id"] != r["entity_id"] for p in people):
                    people.append(r)
    else:
        people = tx.query("SELECT * FROM uao_entities WHERE tenant_id=? AND type='Person' AND status='ACTIVE'"
                          " ORDER BY key", (tenant_id,))
    out = []
    role_id = team_id = site_id = None
    if spec.get("role"):
        role = resolve(tx, tenant_id, f"Role:{spec['role']}", required=False)
        if role is None:
            return []
        role_id = role["entity_id"]
    if spec.get("team"):
        team = resolve(tx, tenant_id, f"Team:{spec['team']}", required=False)
        if team is None:
            return []
        team_id = team["entity_id"]
    if spec.get("site"):
        site = resolve(tx, tenant_id, f"Site:{spec['site']}", required=False)
        if site is None:
            return []
        site_id = site["entity_id"]
    exclude = set(spec.get("exclude") or [])
    skills = set(spec.get("skills") or [])
    for p in people:
        if p["status"] != "ACTIVE" or p["entity_id"] in exclude:
            continue
        attrs = loads(p["attrs_json"], {})
        if attrs.get("available") is False:
            continue
        if role_id and not tx.scalar("SELECT COUNT(*) FROM uao_relations WHERE src_id=? AND dst_id=? AND"
                                     " type='holds_role' AND status='ACTIVE'", (p["entity_id"], role_id)):
            continue
        if team_id and not (p["parent_id"] == team_id or tx.scalar(
                "SELECT COUNT(*) FROM uao_relations WHERE src_id=? AND dst_id=? AND type='member_of'"
                " AND status='ACTIVE'", (p["entity_id"], team_id))):
            continue
        if site_id and p["site_id"] != site_id:
            continue
        if skills and not skills.issubset(set(attrs.get("skills") or [])):
            continue
        if spec.get("shift_aware", True) and not on_shift(tx, p, t):
            continue
        out.append(p)
    return out


def person_for_principal(tx: Tx, principal_id: str) -> dict | None:
    return tx.query_one("SELECT * FROM uao_entities WHERE principal_id=? AND type='Person' AND status='ACTIVE'",
                        (principal_id,))


# ---------------------------------------------------------------------------- export / import
def export_bundle(tx: Tx, tenant_id: str) -> dict:
    ents = tx.query("SELECT * FROM uao_entities WHERE tenant_id=? ORDER BY created_at, entity_id", (tenant_id,))
    by_id = {e["entity_id"]: f"{e['type']}:{e['key']}" for e in ents}
    rels = tx.query("SELECT * FROM uao_relations WHERE tenant_id=? ORDER BY created_at", (tenant_id,))
    facts = tx.query("SELECT * FROM uao_facts WHERE tenant_id=? AND superseded_by IS NULL ORDER BY recorded_at",
                     (tenant_id,))
    return {
        "format": BUNDLE_FORMAT, "tenant_id": tenant_id, "exported_at": now(),
        "entities": [{"type": e["type"], "key": e["key"], "name": e["name"], "status": e["status"],
                      "parent": by_id.get(e["parent_id"]) if e["parent_id"] else None,
                      "attrs": loads(e["attrs_json"], {}), "provenance": loads(e["prov_json"], {})} for e in ents],
        "relations": [{"type": r["type"], "src": by_id[r["src_id"]], "dst": by_id[r["dst_id"]], "status": r["status"],
                       "attrs": loads(r["attrs_json"], {}), "provenance": loads(r["prov_json"], {})} for r in rels
                      if r["src_id"] in by_id and r["dst_id"] in by_id],
        "facts": [{"subject": by_id.get(f["subject_id"]), "predicate": f["predicate"], "value": loads(f["value_json"]),
                   "provenance": {"source": f["source"], "source_version": f["source_version"], "owner": f["owner"],
                                  "observed_at": f["observed_at"], "scope": f["scope"], "trust": f["trust"]}}
                  for f in facts if f["subject_id"] in by_id],
    }


def import_bundle(tx: Tx, tenant_id: str, actor_id: str, bundle: dict, *, may_verify: bool,
                  actor: Principal | None = None) -> dict:
    """All-or-nothing import (runs in one transaction). Entities are ordered parent-first."""
    if not isinstance(bundle, dict) or bundle.get("format") != BUNDLE_FORMAT:
        raise DistError(f"bundle format must be {BUNDLE_FORMAT}")
    ents = list(bundle.get("entities") or [])
    if len(ents) > 20_000:
        raise DistError("bundle too large")
    pending = {f"{e.get('type')}:{e.get('key')}": e for e in ents}
    done: set[str] = set()
    counts = {"entities": 0, "relations": 0, "facts": 0, "archived": 0}
    while pending:
        progressed = False
        for ref, e in list(pending.items()):
            parent = e.get("parent")
            if parent and parent in pending and parent not in done:
                continue
            spec = {"type": e.get("type"), "key": e.get("key"), "name": e.get("name"), "parent": parent,
                    "attrs": {k: v for k, v in (e.get("attrs") or {}).items() if k != "state"},
                    "provenance": e.get("provenance"), "merge": False}
            existing = resolve(tx, tenant_id, ref, required=False) if e.get("type") in ENTITY_TYPES else None
            state = (e.get("attrs") or {}).get("state")
            if not existing and state is not None:
                spec["attrs"]["state"] = state
            elif existing and state is not None:
                spec["attrs"]["state"] = loads(existing["attrs_json"], {}).get("state")
            upsert_entity(tx, tenant_id, actor_id, spec, actor=actor, may_verify=may_verify)
            if e.get("status") == "ARCHIVED":
                archive(tx, tenant_id, actor_id, ref, reason="import", actor=actor)
                counts["archived"] += 1
            done.add(ref)
            pending.pop(ref)
            counts["entities"] += 1
            progressed = True
        if not progressed:
            raise DistError("bundle has unresolved or cyclic parents", detail={"refs": sorted(pending)[:20]})
    for r in bundle.get("relations") or []:
        link(tx, tenant_id, actor_id, r.get("type"), r.get("src"), r.get("dst"), attrs=r.get("attrs"),
             provenance=r.get("provenance"), may_verify=may_verify, actor=actor,
             active=r.get("status", "ACTIVE") == "ACTIVE")
        counts["relations"] += 1
    for f in bundle.get("facts") or []:
        record_fact(tx, tenant_id, actor_id, f.get("subject"), f.get("predicate"), f.get("value"),
                    provenance=f.get("provenance"), may_verify=may_verify, actor=actor)
        counts["facts"] += 1
    return counts


# ---------------------------------------------------------------------------- workflow "domain" steps
DOMAIN_OPS = {"upsert_entity", "transition", "link", "record_fact", "adjust_inventory", "check_budget",
              "spend_budget", "get_entity", "impact"}


def execute_domain_op(tx: Tx, tenant_id: str, actor_id: str, op: str, data: dict) -> Any:
    """Execute a workflow ``kind: domain`` step inside the coordinator transaction."""
    if op == "upsert_entity":
        return upsert_entity(tx, tenant_id, actor_id, data)
    if op == "transition":
        return transition(tx, tenant_id, actor_id, data.get("ref"), data.get("state"), reason=data.get("reason", ""))
    if op == "link":
        return link(tx, tenant_id, actor_id, data.get("type"), data.get("src"), data.get("dst"),
                    attrs=data.get("attrs"), provenance=data.get("provenance"))
    if op == "record_fact":
        return record_fact(tx, tenant_id, actor_id, data.get("subject"), data.get("predicate"), data.get("value"),
                           provenance=data.get("provenance"))
    if op == "adjust_inventory":
        return adjust_inventory(tx, tenant_id, actor_id, data.get("ref"), float(data.get("delta", 0)),
                                reason=data.get("reason", ""))
    if op in ("check_budget", "spend_budget"):
        return spend_budget(tx, tenant_id, actor_id, data.get("ref"), float(data.get("amount", 0)),
                            commit=op == "spend_budget", reason=data.get("reason", ""))
    if op == "get_entity":
        return entity_view(resolve(tx, tenant_id, data.get("ref")))
    if op == "impact":
        return impact(tx, tenant_id, data.get("ref"), depth=int(data.get("depth", 6)))
    raise DistError(f"unknown domain operation {op}")


# ---------------------------------------------------------------------------- API facade
class DomainAPI:
    """Authorised entry points used by the HTTP server and the CLI."""

    def __init__(self, store: SqlStore) -> None:
        self.store = store

    @staticmethod
    def _tenant(actor: Principal, tenant_id: str | None) -> str:
        tenant = tenant_id or actor.tenant_id
        if tenant == "*" or not actor.can_access_tenant(tenant):
            raise Forbidden("tenant not accessible")
        if actor.kind == "node":
            raise Forbidden("nodes cannot use the domain API")
        return tenant

    def _writer(self, actor: Principal, tenant_id: str | None) -> str:
        tenant = self._tenant(actor, tenant_id)
        if not actor.has(*WRITE_ROLES):
            raise Forbidden("operator or steward role required to change domain data")
        return tenant

    @staticmethod
    def _may_verify(actor: Principal) -> bool:
        return actor.has(*VERIFY_ROLES)

    def schema(self) -> dict:
        return describe_schema()

    def upsert(self, actor: Principal, spec: dict, *, mode: str = "upsert") -> dict:
        tenant = self._writer(actor, spec.get("tenant_id"))
        return self.store.run_tx(lambda tx: upsert_entity(tx, tenant, actor.principal_id, spec, actor=actor,
                                                          may_verify=self._may_verify(actor), mode=mode))

    def transition(self, actor: Principal, ref: str, state: str, *, reason: str = "", tenant_id: str | None = None,
                   if_version: int | None = None) -> dict:
        tenant = self._writer(actor, tenant_id)
        return self.store.run_tx(lambda tx: transition(tx, tenant, actor.principal_id, ref, state, reason=reason,
                                                       actor=actor, if_version=if_version))

    def archive(self, actor: Principal, ref: str, *, reason: str = "", tenant_id: str | None = None) -> dict:
        tenant = self._writer(actor, tenant_id)
        return self.store.run_tx(lambda tx: archive(tx, tenant, actor.principal_id, ref, reason=reason, actor=actor))

    def link(self, actor: Principal, body: dict) -> dict:
        tenant = self._writer(actor, body.get("tenant_id"))
        return self.store.run_tx(lambda tx: link(
            tx, tenant, actor.principal_id, body.get("type"), body.get("src"), body.get("dst"),
            attrs=body.get("attrs"), provenance=body.get("provenance"), may_verify=self._may_verify(actor),
            actor=actor, active=not body.get("unlink", False)))

    def record_fact(self, actor: Principal, body: dict) -> dict:
        tenant = self._writer(actor, body.get("tenant_id"))
        return self.store.run_tx(lambda tx: record_fact(
            tx, tenant, actor.principal_id, body.get("subject"), body.get("predicate"), body.get("value"),
            provenance=body.get("provenance"), may_verify=self._may_verify(actor), valid_from=body.get("valid_from"),
            actor=actor))

    def get(self, actor: Principal, ref: str, *, tenant_id: str | None = None) -> dict:
        tenant = self._tenant(actor, tenant_id)

        def _tx(tx: Tx) -> dict:
            _must_see(actor, resolve(tx, tenant, ref))
            res = neighbors(tx, tenant, ref)
            res["children"] = [c for c in res["children"]
                               if abac.allowed(actor, site_id=c["site_id"],
                                               classification=abac.classification_of(c["attrs"]))]

            def other_visible(rel: dict, key: str) -> bool:
                return _visible(actor, tx.query_one("SELECT * FROM uao_entities WHERE entity_id=?", (rel[key],)))

            res["outgoing"] = [r for r in res["outgoing"] if other_visible(r, "dst_id")]
            res["incoming"] = [r for r in res["incoming"] if other_visible(r, "src_id")]
            return res

        return self.store.run_tx(_tx)

    def history(self, actor: Principal, ref: str, *, tenant_id: str | None = None) -> list[dict]:
        tenant = self._tenant(actor, tenant_id)

        def _tx(tx: Tx) -> list[dict]:
            row = _must_see(actor, resolve(tx, tenant, ref))
            rows = tx.query("SELECT * FROM uao_entity_versions WHERE entity_id=? ORDER BY version", (row["entity_id"],))
            return [{"version": int(r["version"]), "actor": r["actor"], "at": r["at"], "change": r["change"],
                     "snapshot": loads(r["snapshot_json"], {})} for r in rows]

        return self.store.run_tx(_tx)

    def list(self, actor: Principal, *, etype: str | None = None, parent: str | None = None,
             status: str = "ACTIVE", tenant_id: str | None = None, limit: int = 500) -> list[dict]:
        tenant = self._tenant(actor, tenant_id)

        def _tx(tx: Tx) -> list[dict]:
            sql, params = "SELECT * FROM uao_entities WHERE tenant_id=?", [tenant]
            if etype:
                sql += " AND type=?"
                params.append(etype)
            if status:
                sql += " AND status=?"
                params.append(status)
            if parent:
                sql += " AND parent_id=?"
                params.append(resolve(tx, tenant, parent)["entity_id"])
            rows = tx.query(sql + " ORDER BY type, key LIMIT ?", params + [max(1, min(int(limit), 5000))])
            return [entity_view(r) for r in rows if _visible(actor, r)]

        return self.store.run_tx(_tx)

    def facts(self, actor: Principal, subject: str, *, predicate: str | None = None, as_of: float | None = None,
              history: bool = False, tenant_id: str | None = None) -> list[dict]:
        tenant = self._tenant(actor, tenant_id)

        def _tx(tx: Tx) -> list[dict]:
            _must_see(actor, resolve(tx, tenant, subject))
            return query_facts(tx, tenant, subject, predicate, as_of=as_of, history=history)

        return self.store.run_tx(_tx)

    def impact(self, actor: Principal, ref: str, *, depth: int = 6, tenant_id: str | None = None) -> dict:
        tenant = self._tenant(actor, tenant_id)

        def _tx(tx: Tx) -> dict:
            _must_see(actor, resolve(tx, tenant, ref))
            res = impact(tx, tenant, ref, depth=depth)
            hidden = 0
            kept = []
            for item in res["impacted"]:
                if _visible(actor, tx.query_one("SELECT * FROM uao_entities WHERE entity_id=?", (item["entity_id"],))):
                    kept.append(item)
                else:
                    hidden += 1
            res["impacted"] = kept
            res["hidden_by_policy"] = hidden    # the count is disclosed so impact is not silently understated
            return res

        return self.store.run_tx(_tx)

    def export(self, actor: Principal, *, tenant_id: str | None = None) -> dict:
        tenant = self._tenant(actor, tenant_id)
        if not actor.has("admin", "operator", "steward", "auditor"):
            raise Forbidden("export requires operator, steward or auditor")
        if abac.sites_of(actor) is not None:
            raise Forbidden("ABAC: site-restricted principals cannot export the tenant model")

        def _max_label(tx: Tx) -> str:
            top = abac.DEFAULT_CLASSIFICATION
            for r in tx.query("SELECT attrs_json FROM uao_entities WHERE tenant_id=?", (tenant,)):
                lbl = abac.classification_of(loads(r["attrs_json"], {}))
                top = lbl if abac.RANK[lbl] > abac.RANK[top] else top
            return top

        top = self.store.run_tx(_max_label)
        if abac.RANK[top] > abac.RANK[abac.clearance_of(actor)]:
            raise Forbidden("ABAC: clearance below the most sensitive data in the export",
                            detail={"required": top})
        return self.store.run_tx(lambda tx: export_bundle(tx, tenant))

    def import_(self, actor: Principal, bundle: dict, *, tenant_id: str | None = None) -> dict:
        tenant = self._writer(actor, tenant_id)
        return self.store.run_tx(lambda tx: import_bundle(tx, tenant, actor.principal_id, bundle,
                                                          may_verify=self._may_verify(actor), actor=actor))
