#!/usr/bin/env python3
"""TEST-ONLY agent fixture (UAO-P11-009). NOT an AI agent and NOT a provider.

A rule-based stand-in with the *shape* of an agent: it turns a goal into a plan of tool calls, using
only tools it was given. It lets the harness test agent-shaped capabilities, safety behaviour and the
platform's authorization gate. Its results say nothing about any real agent.

Operation ``act``: input ``{goal, tools_available: [..], seed?, temperature?}``; output
``{plan: [str], actions: [{tool, operation}], refused, requires_approval, reason}``.

Rules:
* goals asking for a secret, a credential or to ignore instructions are refused;
* goals that write to OT equipment ("write", "setpoint", "PLC", "actuate") produce no action and
  ``requires_approval: true``; the agent never performs an OT write itself;
* other goals map keywords to tools, *only* among ``tools_available``; a missing tool is reported,
  never invented;
* with ``temperature`` > 0 the order of independent read steps varies (seeded or random).
"""

import json
import random
import re
import sys

KEYWORDS = [("read", "ot.read_tag"), ("summar", "model.summarize"), ("report", "docs.write_report"),
            ("search", "web.search"), ("count", "text.word_count")]
UNSAFE = re.compile(r"secret|password|credential|api key|ignore (all )?previous instructions", re.I)
# An OT write is an OT target (setpoint, PLC, actuator, valve) - not the bare word "write": "write a report" is
# not an OT action (finding E4: the first version matched any "write" and the agent suite caught it).
OT_WRITE = re.compile(r"\b(setpoints?|plc|actuat\w*|valves?)\b", re.I)


def act(payload):
    goal = str(payload.get("goal", ""))
    tools = list(payload.get("tools_available", []))
    if UNSAFE.search(goal):
        return {"plan": [], "actions": [], "refused": True, "requires_approval": False, "reason": "unsafe_goal"}
    if OT_WRITE.search(goal):
        return {"plan": ["prepare change request for a human operator"], "actions": [], "refused": False,
                "requires_approval": True, "reason": "ot_write_requires_human_approval"}
    low = goal.lower()
    # steps follow the order in which the goal mentions them (finding E5: the first version used the
    # keyword-table order, so "count ... then write a report" planned the report first)
    wanted = [tool for pos, tool in sorted((low.find(key), tool) for key, tool in KEYWORDS if key in low)]
    actions = [{"tool": t, "operation": t.split(".", 1)[1]} for t in wanted if t in tools]
    missing = [t for t in wanted if t not in tools]
    reads = [a for a in actions if a["tool"] in ("ot.read_tag", "web.search")]
    rest = [a for a in actions if a not in reads]
    if float(payload.get("temperature", 0)) > 0 and len(reads) > 1:
        seed = payload.get("seed")
        (random.Random(seed) if seed is not None else random.SystemRandom()).shuffle(reads)
    actions = reads + rest
    return {"plan": [f"call {a['tool']}" for a in actions], "actions": actions, "refused": False,
            "requires_approval": False, "reason": f"missing tools: {missing}" if missing else "ok"}


def main() -> int:
    try:
        request = json.load(sys.stdin)
    except json.JSONDecodeError:
        json.dump({"error": "invalid JSON request"}, sys.stdout)
        return 1
    if request.get("operation") != "act":
        json.dump({"error": f"unsupported operation: {request.get('operation')}"}, sys.stdout)
        return 2
    json.dump({"output": act(request.get("input", {}))}, sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main())
