"""Enterprise / factory entity model (UAO-DOC-02 domain plane, ADR-0017).

A single typed, validated, versioned entity graph covers the organisation,
governance, physical plant, planning and operational-event vocabularies the
mandate requires. Every entity and fact carries provenance (source, source
version, owner, observation time, scope, trust); see :func:`normalize_provenance`.

The schema is deliberately declarative so it can be exported, diffed and
extended per tenant without code changes to the storage layer.
"""

from __future__ import annotations

import re
import time
from typing import Any

# ---------------------------------------------------------------------------- vocabulary
CATEGORIES: dict[str, list[str]] = {
    "organization": ["Org", "BusinessUnit", "Site", "Department", "Team", "Role", "Person"],
    "governance": ["Process", "Policy", "KPI", "SLA", "Schedule", "Shift", "WorkOrder", "Approval"],
    "physical": ["Asset", "Machine", "Line", "Cell", "WorkCenter", "Inventory", "Material", "Supplier"],
    "planning": ["Workflow", "Task", "Dependency", "Resource", "Constraint", "Budget", "Risk"],
    "operational": ["Event", "Alarm", "Incident", "MaintenanceRequest", "QualityCase", "Delivery"],
}

_ANY = ["*"]

# attrs: name -> type spec ("str", "num", "int", "bool", "list", "dict", "time" (HH:MM), "enum:a|b")
ENTITY_TYPES: dict[str, dict[str, Any]] = {
    "Org": {"parents": [], "attrs": {"legal_name": "str", "country": "str"}},
    "BusinessUnit": {"parents": ["Org"], "parent_required": True, "attrs": {}},
    "Site": {"parents": ["Org", "BusinessUnit"], "attrs": {"timezone": "str", "utc_offset_minutes": "int",
                                                           "kind": "enum:plant|warehouse|office|lab"}},
    "Department": {"parents": ["Org", "BusinessUnit", "Site"], "attrs": {"function": "str"}},
    "Team": {"parents": ["Department", "Site"], "attrs": {}},
    "Role": {"parents": ["Org", "Department", "Site"], "attrs": {"permissions": "list", "safety_critical": "bool"}},
    "Person": {"parents": ["Team", "Department", "Site"], "attrs": {"email_ref": "str", "skills": "list",
                                                                   "available": "bool"}},
    "Process": {"parents": ["Department", "Site", "Org"], "attrs": {"steps": "list", "owner_role": "str"}},
    "Policy": {"parents": ["Org", "Department", "Site"], "attrs": {"rules": "list", "effective_from": "num"}},
    "KPI": {"parents": _ANY, "attrs": {"unit": "str", "target": "num", "direction": "enum:higher|lower",
                                       "value": "num"}, "required": ["unit", "target"]},
    "SLA": {"parents": _ANY, "attrs": {"target_seconds": "num", "metric": "str"}, "required": ["target_seconds"]},
    "Schedule": {"parents": _ANY, "attrs": {"slots": "list", "horizon_days": "int"}},
    "Shift": {"parents": ["Site", "Team", "Department"], "attrs": {"start": "time", "end": "time", "days": "list",
                                                                  "utc_offset_minutes": "int"},
              "required": ["start", "end"]},
    "WorkOrder": {"parents": ["Site", "Line", "WorkCenter", "Department"],
                  "attrs": {"quantity": "num", "material": "str", "due_at": "num", "state": "str"},
                  "required": ["quantity"],
                  "states": {"PLANNED": ["RELEASED", "CANCELED"], "RELEASED": ["IN_PROGRESS", "ON_HOLD", "CANCELED"],
                             "IN_PROGRESS": ["ON_HOLD", "COMPLETED"], "ON_HOLD": ["IN_PROGRESS", "CANCELED"],
                             "COMPLETED": [], "CANCELED": []}},
    "Approval": {"parents": _ANY, "attrs": {"subject": "str", "decision": "enum:pending|approved|rejected"}},
    "Asset": {"parents": ["Site", "Line", "Cell", "WorkCenter", "Department"], "attrs": {"serial": "str",
                                                                                     "criticality": "enum:low|medium|high"}},
    "Machine": {"parents": ["Line", "Cell", "WorkCenter"], "parent_required": True,
                "attrs": {"vendor": "str", "model": "str", "ot_tags": "list", "criticality": "enum:low|medium|high",
                          "state": "str"},
                "states": {"RUNNING": ["STOPPED", "FAULT", "MAINTENANCE"], "STOPPED": ["RUNNING", "MAINTENANCE", "FAULT"],
                           "FAULT": ["MAINTENANCE", "STOPPED"], "MAINTENANCE": ["STOPPED", "RUNNING"]}},
    "Line": {"parents": ["Site"], "parent_required": True, "attrs": {"product": "str", "rate_per_hour": "num"}},
    "Cell": {"parents": ["Line"], "parent_required": True, "attrs": {}},
    "WorkCenter": {"parents": ["Line", "Cell", "Site"], "attrs": {"capacity_per_hour": "num"}},
    "Inventory": {"parents": ["Site"], "parent_required": True,
                  "attrs": {"material": "str", "quantity": "num", "unit": "str", "reorder_point": "num"},
                  "required": ["material", "quantity", "unit"]},
    "Material": {"parents": [], "attrs": {"unit": "str", "hazardous": "bool"}, "required": ["unit"]},
    "Supplier": {"parents": [], "attrs": {"country": "str", "rating": "num", "approved": "bool"}},
    "Workflow": {"parents": _ANY, "attrs": {"workflow_id": "str", "goal": "str"}},
    "Task": {"parents": _ANY, "attrs": {"task_id": "str", "state": "str"}},
    "Dependency": {"parents": _ANY, "attrs": {"from_key": "str", "to_key": "str", "kind": "str"}},
    "Resource": {"parents": _ANY, "attrs": {"kind": "str", "capacity": "num"}},
    "Constraint": {"parents": _ANY, "attrs": {"expression": "str", "hard": "bool"}},
    "Budget": {"parents": ["Org", "BusinessUnit", "Department", "Site"], "attrs": {"amount": "num", "currency": "str",
                                                                                   "spent": "num", "period": "str"},
               "required": ["amount", "currency"]},
    "Risk": {"parents": _ANY, "attrs": {"likelihood": "int", "impact": "int", "mitigation": "str"}},
    "Event": {"parents": _ANY, "attrs": {"kind": "str", "at": "num", "payload": "dict"}},
    "Alarm": {"parents": ["Machine", "Line", "Cell", "WorkCenter", "Asset", "Site"], "parent_required": True,
              "attrs": {"severity": "enum:info|warning|critical", "code": "str", "tag": "str", "value": "num",
                        "state": "str"}, "required": ["severity"],
              "states": {"RAISED": ["ACKNOWLEDGED", "CLEARED"], "ACKNOWLEDGED": ["CLEARED"], "CLEARED": []}},
    "Incident": {"parents": _ANY, "attrs": {"severity": "enum:low|medium|high|critical", "state": "str"},
                 "states": {"OPEN": ["MITIGATED", "CLOSED"], "MITIGATED": ["CLOSED", "OPEN"], "CLOSED": []}},
    "MaintenanceRequest": {"parents": ["Machine", "Asset", "Line", "Site"], "parent_required": True,
                           "attrs": {"priority": "enum:low|medium|high|urgent", "symptom": "str", "state": "str"},
                           "states": {"OPEN": ["ASSIGNED", "CANCELED"], "ASSIGNED": ["IN_PROGRESS", "OPEN", "CANCELED"],
                                      "IN_PROGRESS": ["DONE", "ASSIGNED"], "DONE": [], "CANCELED": []}},
    "QualityCase": {"parents": _ANY, "attrs": {"disposition": "enum:pending|release|rework|scrap", "state": "str",
                                               "defects": "int"},
                    "states": {"OPEN": ["INSPECTING"], "INSPECTING": ["RELEASED", "REWORK", "SCRAPPED"],
                               "REWORK": ["INSPECTING"], "RELEASED": [], "SCRAPPED": []}},
    "Delivery": {"parents": _ANY, "attrs": {"quantity": "num", "customer_ref": "str", "state": "str"},
                 "states": {"PLANNED": ["SHIPPED", "CANCELED"], "SHIPPED": ["DELIVERED"], "DELIVERED": [],
                            "CANCELED": []}},
}

for _cat, _types in CATEGORIES.items():
    for _t in _types:
        ENTITY_TYPES[_t]["category"] = _cat

# relation type -> (allowed source types, allowed destination types)
RELATION_TYPES: dict[str, tuple[list[str], list[str]]] = {
    "member_of": (["Person"], ["Team", "Department"]),
    "holds_role": (["Person"], ["Role"]),
    "reports_to": (["Person"], ["Person"]),
    "works_shift": (["Person", "Team"], ["Shift"]),
    "owns": (["Person", "Team", "Department", "Role"], _ANY),
    "governs": (["Policy"], _ANY),
    "measures": (["KPI"], _ANY),
    "covers": (["SLA"], _ANY),
    "follows": (["WorkOrder", "Task"], ["Process", "Schedule"]),
    "depends_on": (_ANY, _ANY),
    "consumes": (["WorkOrder", "Line", "Process", "Machine"], ["Material", "Resource"]),
    "produces": (["WorkOrder", "Line", "Process", "Machine"], ["Material"]),
    "supplies": (["Supplier"], ["Material"]),
    "stocks": (["Inventory"], ["Material"]),
    "located_at": (["Asset", "Machine", "Inventory", "Person", "Resource"], ["Site", "Line", "Cell", "WorkCenter"]),
    "affects": (["Alarm", "Incident", "Risk", "Event"], _ANY),
    "requests": (["MaintenanceRequest"], ["Machine", "Asset"]),
    "inspects": (["QualityCase"], ["WorkOrder", "Material", "Delivery", "Machine"]),
    "fulfills": (["Delivery"], ["WorkOrder"]),
    "funds": (["Budget"], _ANY),
    "constrains": (["Constraint"], _ANY),
    "uses": (["Process", "WorkOrder", "Task"], ["Resource", "Machine", "Asset", "WorkCenter", "Line"]),
    "assigned_to": (["WorkOrder", "MaintenanceRequest", "Task", "Incident", "QualityCase"], ["Person", "Team", "Role"]),
    "raised_from": (["Alarm", "Incident", "MaintenanceRequest", "QualityCase"], ["Alarm", "Incident", "Event", "Machine"]),
}

# relations along which an outage/change propagates in impact analysis: (relation, direction)
# "in" = sources of the relation are impacted when the destination is impacted.
IMPACT_EDGES = [("depends_on", "in"), ("uses", "in"), ("consumes", "in"), ("fulfills", "in"), ("stocks", "in")]

TRUST_LEVELS = ["untrusted", "external", "internal", "verified"]
TRUST_RANK = {t: i for i, t in enumerate(TRUST_LEVELS)}
_KEY = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$")
_TIME = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


class DomainValidationError(ValueError):
    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


def _check_value(name: str, spec: str, value: Any) -> str | None:
    if value is None:
        return None
    if spec == "str" and not isinstance(value, str):
        return f"{name} must be a string"
    if spec == "num" and (isinstance(value, bool) or not isinstance(value, (int, float))):
        return f"{name} must be a number"
    if spec == "int" and (isinstance(value, bool) or not isinstance(value, int)):
        return f"{name} must be an integer"
    if spec == "bool" and not isinstance(value, bool):
        return f"{name} must be a boolean"
    if spec == "list" and not isinstance(value, list):
        return f"{name} must be a list"
    if spec == "dict" and not isinstance(value, dict):
        return f"{name} must be an object"
    if spec == "time" and not (isinstance(value, str) and _TIME.match(value)):
        return f"{name} must be HH:MM"
    if spec.startswith("enum:") and value not in spec[5:].split("|"):
        return f"{name} must be one of {spec[5:].split('|')}"
    return None


def validate_entity(etype: str, key: str, name: str, attrs: dict, parent_type: str | None) -> list[str]:
    problems: list[str] = []
    spec = ENTITY_TYPES.get(etype)
    if spec is None:
        return [f"unknown entity type {etype!r}"]
    if not isinstance(key, str) or not _KEY.match(key):
        problems.append("key must match [A-Za-z0-9][A-Za-z0-9._:/-]{0,127}")
    if not isinstance(name, str) or not name.strip() or len(name) > 300:
        problems.append("name must be a non-empty string (max 300)")
    if not isinstance(attrs, dict):
        return problems + ["attrs must be an object"]
    if len(str(attrs)) > 64_000:
        problems.append("attrs too large (max ~64KB)")
    for field_name in spec.get("required", []):
        if attrs.get(field_name) is None:
            problems.append(f"{etype}.{field_name} is required")
    for field_name, fspec in spec["attrs"].items():
        err = _check_value(f"{etype}.{field_name}", fspec, attrs.get(field_name))
        if err:
            problems.append(err)
    states = spec.get("states")
    if states and attrs.get("state") is not None and attrs["state"] not in states:
        problems.append(f"{etype}.state must be one of {sorted(states)}")
    if etype == "Shift" and attrs.get("days") is not None:
        if not all(isinstance(d, int) and 0 <= d <= 6 for d in attrs["days"]):
            problems.append("Shift.days must be integers 0 (Mon) .. 6 (Sun)")
    parents = spec["parents"]
    if parent_type is None:
        if spec.get("parent_required"):
            problems.append(f"{etype} requires a parent of type {parents}")
    elif parents != _ANY and parent_type not in parents:
        problems.append(f"{etype} cannot be a child of {parent_type} (allowed: {parents})")
    return problems


def initial_state(etype: str) -> str | None:
    states = ENTITY_TYPES.get(etype, {}).get("states")
    return next(iter(states)) if states else None


def check_transition(etype: str, current: str | None, target: str) -> None:
    states = ENTITY_TYPES[etype].get("states")
    if not states:
        raise DomainValidationError([f"{etype} has no state machine"])
    if target not in states:
        raise DomainValidationError([f"{etype}: unknown state {target}"])
    if current is not None and target not in states.get(current, []):
        raise DomainValidationError([f"{etype}: illegal transition {current} -> {target}"])


def validate_relation(rtype: str, src_type: str, dst_type: str) -> list[str]:
    spec = RELATION_TYPES.get(rtype)
    if spec is None:
        return [f"unknown relation type {rtype!r}"]
    srcs, dsts = spec
    problems = []
    if srcs != _ANY and src_type not in srcs:
        problems.append(f"{rtype}: source must be one of {srcs}, got {src_type}")
    if dsts != _ANY and dst_type not in dsts:
        problems.append(f"{rtype}: destination must be one of {dsts}, got {dst_type}")
    return problems


def normalize_provenance(prov: dict | None, *, actor: str, may_verify: bool) -> dict:
    """Fill defaults and enforce trust rules for the provenance of a fact/entity.

    * ``source`` defaults to ``manual:<actor>``; ``owner`` to the actor.
    * ``trust`` defaults to ``internal``; only data stewards/admins may assert
      ``verified``; anything else is capped at ``internal``.
    * ``observed_at`` defaults to now; ``scope`` to ``tenant``.
    """
    prov = dict(prov or {})
    problems = []
    trust = prov.get("trust", "internal")
    if trust not in TRUST_RANK:
        problems.append(f"provenance.trust must be one of {TRUST_LEVELS}")
    elif trust == "verified" and not may_verify:
        trust = "internal"
    for name in ("source", "source_version", "owner", "scope"):
        if name in prov and not isinstance(prov[name], str):
            problems.append(f"provenance.{name} must be a string")
    observed = prov.get("observed_at", time.time())
    if isinstance(observed, bool) or not isinstance(observed, (int, float)):
        problems.append("provenance.observed_at must be an epoch number")
    if problems:
        raise DomainValidationError(problems)
    return {
        "source": prov.get("source") or f"manual:{actor}",
        "source_version": prov.get("source_version") or "",
        "owner": prov.get("owner") or actor,
        "observed_at": float(observed),
        "scope": prov.get("scope") or "tenant",
        "trust": trust,
        "recorded_by": actor,
    }


def describe_schema() -> dict:
    """Machine-readable schema (served at /v1/domain/schema)."""
    return {"categories": CATEGORIES,
            "entity_types": {k: {kk: vv for kk, vv in v.items()} for k, v in ENTITY_TYPES.items()},
            "relation_types": {k: {"sources": v[0], "destinations": v[1]} for k, v in RELATION_TYPES.items()},
            "trust_levels": TRUST_LEVELS}
