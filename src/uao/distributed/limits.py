"""Hard limits for workflows, tasks, budgets and node resources (UAO-P06-108).

Every numeric value that bounds work is validated here at the submit / register
boundary, so that runaway or malformed requests are rejected before they are
stored instead of being coerced (``int("x")`` crashes, negative costs that
*refund* a budget, ``max_attempts: 10**9``) or failing later inside a
coordinator tick.

Scope of node resources: ``cpu`` / ``memory_mb`` are *scheduling* reservations.
A node only claims a dispatch whose declared demand fits its declared capacity
minus the demand of the leases it already holds. They are not OS-level limits;
process isolation and cgroup-style enforcement belong to the sandbox
(UAO-P08-005).
"""

from __future__ import annotations

import math
from typing import Any

from .common import DistError

MAX_STEPS_PER_WORKFLOW = 500          # hard platform cap; tenants may set a lower one
MAX_ATTEMPTS = 20                     # per task, including the first attempt
MAX_TIMEOUT_SECONDS = 86_400          # one attempt never runs longer than a day
MAX_DEADLINE_SECONDS = 30 * 86_400    # workflow / step deadlines
MAX_COST = 1e12                       # budget and per-task cost upper bound
MAX_CPU = 1024.0                      # cores
MAX_MEMORY_MB = 16 * 1024 * 1024      # 16 TiB
RESOURCE_KEYS = ("cpu", "memory_mb")


class LimitExceeded(DistError):
    """A request exceeds a hard platform or tenant limit; retrying unchanged will not help."""

    status = 422
    code = "LIMIT_EXCEEDED"


def number(value: Any, name: str, *, lo: float, hi: float, integer: bool = False,
           lo_open: bool = False) -> float | int:
    """Validate a JSON number in ``[lo, hi]`` (``(lo, hi]`` with ``lo_open``).

    Booleans, strings, NaN and infinities are rejected. Values outside the range
    raise ``LimitExceeded``; values of the wrong type raise ``DistError``.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise DistError(f"{name} must be a number")
    if integer and not isinstance(value, int):
        raise DistError(f"{name} must be an integer")
    if not math.isfinite(value):
        raise DistError(f"{name} must be finite")
    if value < lo or (lo_open and value == lo) or value > hi:
        bound = f"({lo}, {hi}]" if lo_open else f"[{lo}, {hi}]"
        raise LimitExceeded(f"{name} must be in {bound}", detail={"field": name, "value": value,
                                                                 "min": lo, "max": hi})
    return value


def validate_budget(budget: Any) -> dict:
    if budget is None:
        return {}
    if not isinstance(budget, dict):
        raise DistError("budget must be an object")
    out = dict(budget)
    if out.get("max_cost") is not None:
        out["max_cost"] = number(out["max_cost"], "budget.max_cost", lo=0, hi=MAX_COST)
    return out


def validate_resources(resources: Any, where: str) -> dict:
    """Task resource declaration: ``cost`` (budget units), ``cpu`` (cores), ``memory_mb``."""
    if resources is None:
        return {}
    if not isinstance(resources, dict):
        raise DistError(f"{where}: resources must be an object")
    out = dict(resources)
    if "cost" in out:
        out["cost"] = number(out["cost"], f"{where}: resources.cost", lo=0, hi=MAX_COST)
    if "cpu" in out:
        out["cpu"] = number(out["cpu"], f"{where}: resources.cpu", lo=0, hi=MAX_CPU)
    if "memory_mb" in out:
        out["memory_mb"] = number(out["memory_mb"], f"{where}: resources.memory_mb", lo=0, hi=MAX_MEMORY_MB,
                                  integer=True)
    return out


def demand(resources: dict) -> dict:
    """The node-resource reservation a dispatch needs (only declared, positive dimensions)."""
    return {k: float(resources[k]) for k in RESOURCE_KEYS if resources.get(k)}


def node_capacity(resources: Any) -> dict:
    """Normalise a node's self-reported capacity. ``cpus`` is accepted as an alias of ``cpu``.

    Malformed or negative values are dropped, so the dimension counts as undeclared
    (and a dispatch that needs it will not be placed on this node).
    """
    if not isinstance(resources, dict):
        return {}
    raw = {"cpu": resources.get("cpu", resources.get("cpus")), "memory_mb": resources.get("memory_mb")}
    out = {}
    for key, value in raw.items():
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
            continue
        out[key] = float(value)
    return out


def fits(need: dict, capacity: dict, used: dict) -> bool:
    """True when ``need`` fits ``capacity - used`` on every dimension it declares.

    A dimension the dispatch needs but the node does not declare does not fit
    (fail closed: the scheduler cannot prove there is room).
    """
    for key, amount in need.items():
        if key not in capacity:
            return False
        if used.get(key, 0.0) + amount > capacity[key] + 1e-9:
            return False
    return True


def step_limits(step: dict, sid: str) -> dict:
    """Validate the per-task limits of one step and return their normalised values."""
    attempts = step.get("max_attempts", 3)
    timeout = step.get("timeout_seconds", 30)
    deadline = step.get("deadline_seconds")
    out = {
        "max_attempts": number(attempts, f"step {sid}: max_attempts", lo=1, hi=MAX_ATTEMPTS, integer=True),
        "timeout_seconds": number(timeout, f"step {sid}: timeout_seconds", lo=1, hi=MAX_TIMEOUT_SECONDS,
                                  integer=True),
        "deadline_seconds": None if deadline is None else number(
            deadline, f"step {sid}: deadline_seconds", lo=0, hi=MAX_DEADLINE_SECONDS, lo_open=True),
        "resources": validate_resources(step.get("resources"), f"step {sid}"),
    }
    return out


def workflow_limits(request: dict, quotas: dict, n_steps: int) -> dict:
    """Validate workflow-level limits against platform caps and the tenant's quotas.

    Tenant quotas used here (all optional):

    * ``max_steps_per_workflow`` - rejects larger DAGs (platform cap 500 still applies).
    * ``max_cost_per_workflow`` - a workflow without ``budget.max_cost`` inherits the cap;
      one that asks for more is rejected.

    Returns the normalised ``budget`` and ``deadline_seconds``.
    """
    max_steps = quotas.get("max_steps_per_workflow")
    if max_steps is not None and n_steps > int(max_steps):
        raise LimitExceeded("workflow has more steps than the tenant allows",
                            detail={"quota": "max_steps_per_workflow", "limit": max_steps, "steps": n_steps})
    budget = validate_budget(request.get("budget"))
    cap = quotas.get("max_cost_per_workflow")
    if cap is not None:
        asked = budget.get("max_cost")
        if asked is None:
            budget["max_cost"] = cap
        elif asked > cap:
            raise LimitExceeded("workflow budget exceeds the tenant's per-workflow cost cap",
                                detail={"quota": "max_cost_per_workflow", "limit": cap, "requested": asked})
    deadline = request.get("deadline_seconds")
    if deadline is not None:
        deadline = number(deadline, "deadline_seconds", lo=0, hi=MAX_DEADLINE_SECONDS, lo_open=True)
    return {"budget": budget, "deadline_seconds": deadline}
