"""Human work items: responsibility, accept/refuse, escalation chains and shifts (ADR-0018).

A workflow step ``{"kind": "human", "assignee": {"role"|"team"|"person"|"site"|"skills": ...}}`` creates a
human task. Candidates are resolved from the domain model (Person entities linked to principals,
``holds_role`` / ``member_of`` / ``works_shift`` relations). The partition-owning coordinator creates the
item and performs escalations; people act through the API (accept / refuse with reason / complete with
schema-validated output). Completion is handed back to the coordinator as a command, so the workflow
decision stays with the partition owner.

Legacy human steps whose assignee is a list of principal roles (``{"roles": [...]}`` or a string) keep the
Phase-1 approval-based behaviour.
"""

from __future__ import annotations

from typing import Any

import jsonschema

from ..distributed.audit import audit
from ..security import site_scope
from ..distributed.common import Conflict, DistError, Forbidden, NotFound, Principal, new_id, now
from ..store import SqlStore, Tx, dumps, loads
from .service import entity_view, person_for_principal, resolve, resolve_people

DOMAIN_ASSIGNEE_KEYS = {"person", "role", "team", "site", "skills"}
OPEN_STATES = ("OFFERED", "ACCEPTED", "UNASSIGNED")
RECHECK_SECONDS = 30.0


def is_domain_assignee(assignee: Any) -> bool:
    return isinstance(assignee, dict) and bool(DOMAIN_ASSIGNEE_KEYS & set(assignee))


def validate_step(step: dict) -> None:
    assignee = step.get("assignee")
    if not is_domain_assignee(assignee):
        return
    for i, level in enumerate(step.get("escalation") or []):
        if not isinstance(level, dict) or not (DOMAIN_ASSIGNEE_KEYS | {"manager"}) & set(level):
            raise DistError(f"human step {step['id']}: escalation[{i}] needs person/role/team/site or manager")
    for name in ("escalate_after_seconds", "complete_within_seconds"):
        v = step.get(name)
        if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float)) or v <= 0):
            raise DistError(f"human step {step['id']}: {name} must be a positive number")
    schema = step.get("output_schema")
    if schema is not None:
        try:
            jsonschema.Draft202012Validator.check_schema(schema)
        except jsonschema.SchemaError as exc:
            raise DistError(f"human step {step['id']}: invalid output_schema: {exc.message}") from exc


def _hist(row: dict, entry: dict) -> str:
    history = loads(row["history_json"], []) if row else []
    history.append({"at": now(), **entry})
    return dumps(history[-200:])


def _level_spec(spec: dict, level: int) -> dict | None:
    if level == 0:
        return dict(spec["assignee"])
    chain = spec.get("escalation") or []
    return dict(chain[level - 1]) if level - 1 < len(chain) else None


def _candidates(tx: Tx, tenant_id: str, spec: dict, level: int, previous: list[str], refused: list[str],
                t: float) -> list[str] | None:
    lvl = _level_spec(spec, level)
    if lvl is None:
        return None
    if lvl.pop("manager", False):
        lvl["manager_of"] = list(previous)
    lvl["exclude"] = list(refused) + list(spec.get("_exclude") or [])
    return [p["entity_id"] for p in resolve_people(tx, tenant_id, lvl, t)]


def _notify(tx: Tx, row: dict, topic: str, extra: dict) -> None:
    from ..distributed.control import outbox

    outbox(tx, topic, ordering_key=row["workflow_id"], partition_id=row["partition_id"], tenant_id=row["tenant_id"],
           payload={"htask_id": row["htask_id"], "task_id": row["task_id"], "title": row["title"], **extra})


# ---------------------------------------------------------------------------- coordinator side
def create_for_task(tx: Tx, wf: dict, task: dict, meta: dict, t: float) -> str:
    spec = {"assignee": meta["assignee"], "escalation": meta.get("escalation") or [],
            "escalate_after_seconds": meta.get("escalate_after_seconds"),
            "complete_within_seconds": meta.get("complete_within_seconds"),
            "forbid_requester": bool(meta.get("forbid_requester", False))}
    if spec["forbid_requester"]:
        requester = person_for_principal(tx, wf["owner"])
        spec["_exclude"] = [requester["entity_id"]] if requester else []
    level, cands = 0, _candidates(tx, task["tenant_id"], spec, 0, [], [], t) or []
    skipped = []
    while not cands:
        nxt = _candidates(tx, task["tenant_id"], spec, level + 1, cands, [], t)
        if nxt is None:
            break
        skipped.append(level)
        level += 1
        cands = nxt
    state = "OFFERED" if cands else "UNASSIGNED"
    after = spec["escalate_after_seconds"]
    escalate_at = (t + float(after)) if (after and cands) else (t + RECHECK_SECONDS if not cands else None)
    htask_id = new_id("ht")
    history = [{"at": t, "event": "created", "level": level, "candidates": cands, "skipped_levels": skipped}]
    tx.execute(
        "INSERT INTO uao_human_tasks(htask_id, tenant_id, workflow_id, task_id, partition_id, title, instructions,"
        " spec_json, state, candidates_json, refused_json, level, escalate_at, output_schema_json, history_json,"
        " requested_by, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (htask_id, task["tenant_id"], task["workflow_id"], task["task_id"], task["partition_id"],
         str(meta.get("title") or task["step_id"])[:300], str(meta.get("instructions") or "")[:4000], dumps(spec),
         state, dumps(cands), "[]", level, escalate_at,
         dumps(meta["output_schema"]) if meta.get("output_schema") is not None else None, dumps(history),
         wf["owner"], t, t),
    )
    row = tx.query_one("SELECT * FROM uao_human_tasks WHERE htask_id=?", (htask_id,))
    _notify(tx, row, "human_task.offered" if cands else "human_task.unassigned", {"candidates": cands,
                                                                                   "level": level})
    audit(tx, actor="coordinator", action="human_task.create", resource_type="human_task", resource_id=htask_id,
          tenant_id=task["tenant_id"], detail={"task_id": task["task_id"], "level": level, "candidates": cands})
    return htask_id


def escalate_due(tx: Tx, pid: int, t: float) -> int:
    rows = tx.query("SELECT * FROM uao_human_tasks WHERE partition_id=? AND state IN ('OFFERED','ACCEPTED','UNASSIGNED')"
                    " AND escalate_at IS NOT NULL AND escalate_at <= ? ORDER BY escalate_at LIMIT 50", (pid, t))
    for row in rows:
        _escalate(tx, row, t)
    return len(rows)


def _escalate(tx: Tx, row: dict, t: float) -> None:
    spec = loads(row["spec_json"], {})
    refused = loads(row["refused_json"], [])
    # people offered so far (incl. those who refused) anchor "manager" escalation levels
    previous = loads(row["candidates_json"], []) or refused
    if row["state"] == "ACCEPTED":
        event = "completion_overdue"
        previous = [row["assigned_to"]] if row["assigned_to"] else previous
    elif row["state"] == "UNASSIGNED":
        event = "recheck"
    else:
        event = "escalated"
    level = int(row["level"])
    new_level, cands = level, None
    while True:
        nxt = _candidates(tx, row["tenant_id"], spec, new_level + 1, previous, refused, t)
        if nxt is None:
            break
        new_level += 1
        if nxt:
            cands = nxt
            break
    if cands is None:
        # chain exhausted: re-resolve the current level (shift change may bring people on duty)
        cands = _candidates(tx, row["tenant_id"], spec, level, previous, refused, t) or []
        if row["state"] == "ACCEPTED" and row["assigned_to"]:
            cands = sorted(set(cands) | {row["assigned_to"]})
        new_level = level
        exhausted = True
    else:
        if row["state"] == "ACCEPTED" and row["assigned_to"] and row["assigned_to"] not in cands:
            cands = cands + [row["assigned_to"]]
        exhausted = False
    after = spec.get("escalate_after_seconds")
    if cands:
        state = "OFFERED"
        escalate_at = (t + float(after)) if (after and not exhausted) else None
    else:
        state = "UNASSIGNED"
        escalate_at = t + RECHECK_SECONDS
    if event == "recheck" and not cands:
        tx.execute("UPDATE uao_human_tasks SET escalate_at=?, updated_at=? WHERE htask_id=?",
                   (escalate_at, t, row["htask_id"]))
        return
    tx.execute("UPDATE uao_human_tasks SET state=?, candidates_json=?, assigned_to=NULL, level=?, escalate_at=?,"
               " history_json=?, updated_at=?, row_version=row_version+1 WHERE htask_id=?",
               (state, dumps(cands), new_level, escalate_at,
                _hist(row, {"event": event, "from_level": level, "to_level": new_level, "candidates": cands,
                            "exhausted": exhausted}), t, row["htask_id"]))
    topic = "human_task.escalation_exhausted" if exhausted and event != "recheck" else "human_task.escalated"
    _notify(tx, row, topic, {"level": new_level, "candidates": cands, "reason": event})
    audit(tx, actor="coordinator", action="human_task." + event, resource_type="human_task",
          resource_id=row["htask_id"], tenant_id=row["tenant_id"],
          detail={"from_level": level, "to_level": new_level, "candidates": cands, "exhausted": exhausted})


def cancel_for_workflow(tx: Tx, workflow_id: str, t: float, reason: str) -> None:
    for row in tx.query("SELECT * FROM uao_human_tasks WHERE workflow_id=? AND state IN ('OFFERED','ACCEPTED',"
                        "'UNASSIGNED')", (workflow_id,)):
        tx.execute("UPDATE uao_human_tasks SET state='CANCELED', escalate_at=NULL, history_json=?, updated_at=?,"
                   " row_version=row_version+1 WHERE htask_id=?",
                   (_hist(row, {"event": "canceled", "reason": reason}), t, row["htask_id"]))


# ---------------------------------------------------------------------------- API side
def view(row: dict, tx: Tx | None = None) -> dict:
    out = {k: v for k, v in row.items() if not k.endswith("_json")}
    out.update({"spec": {k: v for k, v in loads(row["spec_json"], {}).items() if not k.startswith("_")},
                "candidates": loads(row["candidates_json"], []), "refused": loads(row["refused_json"], []),
                "output_schema": loads(row["output_schema_json"]), "output": loads(row["output_json"]),
                "history": loads(row["history_json"], [])})
    return out


class HumanTaskAPI:
    def __init__(self, store: SqlStore) -> None:
        self.store = store

    def _person(self, tx: Tx, actor: Principal) -> dict:
        person = person_for_principal(tx, actor.principal_id)
        if person is None:
            raise Forbidden("principal is not linked to a Person entity")
        return person

    def _load(self, tx: Tx, actor: Principal, htask_id: str) -> dict:
        row = tx.query_one("SELECT * FROM uao_human_tasks WHERE htask_id=?" + tx.store.for_update, (htask_id,))
        if (not row or not actor.can_access_tenant(row["tenant_id"])
                or not site_scope.workflow_visible(tx, actor, row["workflow_id"])):
            raise NotFound("human task not found")
        return row

    def mine(self, actor: Principal, *, include_closed: bool = False) -> list[dict]:
        def _tx(tx: Tx) -> list[dict]:
            person = self._person(tx, actor)
            rows = tx.query("SELECT * FROM uao_human_tasks WHERE tenant_id=? ORDER BY created_at",
                            (person["tenant_id"],))
            pid = person["entity_id"]
            out = []
            for r in rows:
                if not include_closed and r["state"] not in OPEN_STATES:
                    continue
                if r["assigned_to"] == pid or (r["state"] == "OFFERED" and pid in loads(r["candidates_json"], [])):
                    out.append(view(r))
            return out

        return self.store.run_tx(_tx)

    def list(self, actor: Principal, *, state: str | None = None, workflow_id: str | None = None) -> list[dict]:
        if not actor.has("admin", "operator", "auditor", "viewer", "approver"):
            raise Forbidden("viewer role required")
        sql, params = "SELECT * FROM uao_human_tasks WHERE 1=1", []
        if actor.tenant_id != "*":
            sql += " AND tenant_id=?"
            params.append(actor.tenant_id)
        if state:
            sql += " AND state=?"
            params.append(state)
        if workflow_id:
            sql += " AND workflow_id=?"
            params.append(workflow_id)
        lbls = site_scope.labels(self.store, actor)
        if lbls is not None:
            if not lbls:
                return []
            clause, extra = site_scope.workflow_clause(lbls, "uao_human_tasks.workflow_id")
            sql += " AND " + clause
            params.extend(extra)
        return [view(r) for r in self.store.query(sql + " ORDER BY created_at", params)]

    def get(self, actor: Principal, htask_id: str) -> dict:
        row = self.store.query_one("SELECT * FROM uao_human_tasks WHERE htask_id=?", (htask_id,))
        if (not row or not actor.can_access_tenant(row["tenant_id"])
                or not site_scope.workflow_visible(self.store, actor, row["workflow_id"])):
            raise NotFound("human task not found")
        return view(row)

    def accept(self, actor: Principal, htask_id: str, *, if_version: int | None = None) -> dict:
        def _tx(tx: Tx) -> dict:
            row = self._load(tx, actor, htask_id)
            person = self._person(tx, actor)
            if row["state"] != "OFFERED":
                raise Conflict(f"human task is {row['state']}")
            if if_version is not None and int(if_version) != int(row["row_version"]):
                raise Conflict("human task changed since it was displayed")
            if person["entity_id"] not in loads(row["candidates_json"], []):
                raise Forbidden("not a candidate for this task")
            t = now()
            spec = loads(row["spec_json"], {})
            within = spec.get("complete_within_seconds")
            tx.execute("UPDATE uao_human_tasks SET state='ACCEPTED', assigned_to=?, escalate_at=?, history_json=?,"
                       " updated_at=?, row_version=row_version+1 WHERE htask_id=?",
                       (person["entity_id"], (t + float(within)) if within else None,
                        _hist(row, {"event": "accepted", "by": person["entity_id"], "principal": actor.principal_id}),
                        t, htask_id))
            audit(tx, actor=actor.principal_id, action="human_task.accept", resource_type="human_task",
                  resource_id=htask_id, tenant_id=row["tenant_id"], detail={"person": person["entity_id"]})
            return view(tx.query_one("SELECT * FROM uao_human_tasks WHERE htask_id=?", (htask_id,)))

        return self.store.run_tx(_tx)

    def refuse(self, actor: Principal, htask_id: str, *, reason: str) -> dict:
        if not isinstance(reason, str) or len(reason.strip()) < 3:
            raise DistError("a refusal needs a reason (min 3 characters)")

        def _tx(tx: Tx) -> dict:
            row = self._load(tx, actor, htask_id)
            person = self._person(tx, actor)
            pid = person["entity_id"]
            cands = loads(row["candidates_json"], [])
            if row["state"] == "ACCEPTED" and row["assigned_to"] == pid:
                pass
            elif row["state"] == "OFFERED" and pid in cands:
                pass
            else:
                raise Forbidden("only a candidate or the assignee can refuse")
            refused = loads(row["refused_json"], []) + [pid]
            cands = [c for c in cands if c != pid]
            t = now()
            escalate_at = row["escalate_at"] if cands and row["state"] == "OFFERED" else t
            tx.execute("UPDATE uao_human_tasks SET state='OFFERED', assigned_to=NULL, candidates_json=?,"
                       " refused_json=?, escalate_at=?, history_json=?, updated_at=?, row_version=row_version+1"
                       " WHERE htask_id=?",
                       (dumps(cands), dumps(refused), escalate_at,
                        _hist(row, {"event": "refused", "by": pid, "reason": reason.strip()[:500]}), t, htask_id))
            audit(tx, actor=actor.principal_id, action="human_task.refuse", resource_type="human_task",
                  resource_id=htask_id, tenant_id=row["tenant_id"],
                  detail={"person": pid, "reason": reason.strip()[:500]})
            return view(tx.query_one("SELECT * FROM uao_human_tasks WHERE htask_id=?", (htask_id,)))

        return self.store.run_tx(_tx)

    def complete(self, actor: Principal, htask_id: str, output: Any, *, note: str = "") -> dict:
        def _tx(tx: Tx) -> dict:
            row = self._load(tx, actor, htask_id)
            person = self._person(tx, actor)
            if row["state"] != "ACCEPTED" or row["assigned_to"] != person["entity_id"]:
                raise Conflict("accept the task before completing it")
            schema = loads(row["output_schema_json"])
            if schema is not None:
                errors = sorted(jsonschema.Draft202012Validator(schema).iter_errors(output), key=lambda e: e.path)
                if errors:
                    raise DistError("output does not match the task's output_schema",
                                    detail={"errors": [e.message for e in errors[:10]]})
            t = now()
            tx.execute("UPDATE uao_human_tasks SET state='COMPLETED', output_json=?, escalate_at=NULL, history_json=?,"
                       " updated_at=?, row_version=row_version+1 WHERE htask_id=?",
                       (dumps(output), _hist(row, {"event": "completed", "by": person["entity_id"],
                                                   "note": note[:500]}), t, htask_id))
            tx.execute("INSERT INTO uao_commands(command_id, workflow_id, tenant_id, partition_id, kind, payload_json,"
                       " actor, created_at) VALUES (?,?,?,?,?,?,?,?)",
                       (new_id("cmd"), row["workflow_id"], row["tenant_id"], row["partition_id"], "human_completed",
                        dumps({"task_id": row["task_id"], "htask_id": htask_id, "output": output,
                               "completed_by": entity_view(person)["ref"], "principal": actor.principal_id}),
                        actor.principal_id, t))
            audit(tx, actor=actor.principal_id, action="human_task.complete", resource_type="human_task",
                  resource_id=htask_id, tenant_id=row["tenant_id"], detail={"person": person["entity_id"]})
            return view(tx.query_one("SELECT * FROM uao_human_tasks WHERE htask_id=?", (htask_id,)))

        return self.store.run_tx(_tx)

    def reassign(self, actor: Principal, htask_id: str, person_ref: str, *, reason: str) -> dict:
        if not actor.has("admin", "operator"):
            raise Forbidden("operator role required to reassign")
        if not isinstance(reason, str) or len(reason.strip()) < 3:
            raise DistError("reassignment needs a reason")

        def _tx(tx: Tx) -> dict:
            row = self._load(tx, actor, htask_id)
            if row["state"] not in OPEN_STATES:
                raise Conflict(f"human task is {row['state']}")
            ref = person_ref if ":" in person_ref or person_ref.startswith("ent_") else f"Person:{person_ref}"
            person = resolve(tx, row["tenant_id"], ref)
            if person["type"] != "Person" or person["status"] != "ACTIVE":
                raise DistError("reassignment target must be an active Person")
            t = now()
            tx.execute("UPDATE uao_human_tasks SET state='OFFERED', assigned_to=NULL, candidates_json=?,"
                       " escalate_at=NULL, history_json=?, updated_at=?, row_version=row_version+1 WHERE htask_id=?",
                       (dumps([person["entity_id"]]),
                        _hist(row, {"event": "reassigned", "to": person["entity_id"], "by": actor.principal_id,
                                    "reason": reason.strip()[:500]}), t, htask_id))
            _notify(tx, row, "human_task.offered", {"candidates": [person["entity_id"]], "reason": "reassigned"})
            audit(tx, actor=actor.principal_id, action="human_task.reassign", resource_type="human_task",
                  resource_id=htask_id, tenant_id=row["tenant_id"],
                  detail={"to": person["entity_id"], "reason": reason.strip()[:500]})
            return view(tx.query_one("SELECT * FROM uao_human_tasks WHERE htask_id=?", (htask_id,)))

        return self.store.run_tx(_tx)
