"""UAO-P01-001: personas are consistent with the permission checks the code actually enforces.

Allowed roles per operation are read from the source with ast, not copied by hand: string literals and role-tuple
constants passed to Principal.has(), `actor.is_admin` guards, the platform-only `tenant_id == "*"` condition and
the default approver list. The guard must have a readable shape (`if not ...: raise`, or a returned predicate).
Anything else fails loudly (Unreadable): a non-literal has() argument, a direct `.roles` test that could widen
access, a check that does not raise, or a role constant that is ambiguous.

This is static analysis, not a behavioural test. It does not see role logic outside the listed functions, such as
the callers of a returned predicate or helpers they delegate to. See the limits in TEST_EVIDENCE/p01-001/README.md.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import build_governance as bg  # noqa: E402

from uao.distributed.common import ROLES  # noqa: E402
from uao.distributed.control import OT_WRITE_APPROVERS  # noqa: E402

# src/ when it exists (the repository), otherwise the installed package (the CI package job has no src/)
SOURCES = {"control": bg.uao_source("distributed/control.py"), "server": bg.uao_source("distributed/server.py"),
           "domain": bg.uao_source("domain/service.py")}
# operation -> (source, function) ; the function's role guard is what is extracted
FUNCTIONS = {
    "create_tenant": ("control", "create_tenant"), "set_quotas": ("control", "set_quotas"),
    "list_tenants": ("control", "list_tenants"), "tenant_usage": ("control", "tenant_usage"),
    "observability_scope": ("control", "observability_scope"), "create_principal": ("control", "create_principal"),
    "revoke_principal": ("control", "revoke_principal"), "register_capability": ("control", "register_capability"),
    "transition_capability": ("control", "transition_capability"), "submit_workflow": ("control", "submit_workflow"),
    "command": ("control", "command"), "create_enrollment_token": ("control", "create_enrollment_token"),
    "node_admin": ("control", "node_admin"), "receive_event": ("control", "receive_event"),
    "dead_letters": ("control", "dead_letters"), "replay_dead_letter": ("control", "replay_dead_letter"),
    "audit_list": ("server", "audit_list"), "audit_verify": ("server", "audit_verify"),
    "domain_write": ("domain", "_writer"), "domain_verify": ("domain", "_may_verify"), "export": ("domain", "export"),
}


class Unreadable(AssertionError):
    """The extractor met a role check it cannot read soundly. It fails loudly instead of skipping the check."""


def _tree(src: str) -> ast.AST:
    tree = ast.parse(SOURCES[src].read_text(encoding="utf-8"))
    for n in ast.walk(tree):
        for c in ast.iter_child_nodes(n):
            c._parent = n  # type: ignore[attr-defined]
    return tree


def _constants(tree: ast.AST) -> dict[str, set[str]]:
    """Role-tuple constants by name. Two different values under one name are ambiguous and fail loudly."""
    out: dict[str, set[str]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and isinstance(node.value, (ast.Tuple, ast.Set, ast.List)):
            vals = {e.value for e in node.value.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)}
            for t in node.targets:
                name = t.id if isinstance(t, ast.Name) else t.attr if isinstance(t, ast.Attribute) else None
                if name and vals:
                    if name in out and out[name] != vals:
                        raise Unreadable(f"constant {name} is assigned two different role sets")
                    out[name] = vals
    return out


def _guard_polarity(node: ast.AST, func: str) -> str:
    """How a role predicate is used: 'deny-if-false' (if not ...: raise), 'and-narrowing' (if ... and ...: raise,
    which only narrows access) or 'returned' (a predicate function). Any other use fails loudly."""
    nots, ops, cur = 0, [], node
    while True:
        parent = cur._parent  # type: ignore[attr-defined]
        if isinstance(parent, ast.UnaryOp) and isinstance(parent.op, ast.Not):
            nots += 1
        elif isinstance(parent, ast.BoolOp):
            ops.append(type(parent.op).__name__)
        elif isinstance(parent, ast.Return) and nots == 0 and not ops:
            return "returned"
        elif isinstance(parent, ast.If) and parent.test is cur:
            if not any(isinstance(s, ast.Raise) for s in parent.body):
                raise Unreadable(f"{func}:{node.lineno}: role check does not raise when it fails")
            if nots % 2 == 1:
                return "deny-if-false"
            if nots == 0 and set(ops) <= {"And"}:
                return "and-narrowing"
            raise Unreadable(f"{func}:{node.lineno}: role check polarity cannot be read")
        else:
            raise Unreadable(f"{func}:{node.lineno}: role check used in an unsupported expression")
        cur = parent


def _allowed(src: str, func: str) -> tuple[set[str], bool]:
    """(roles the code admits, platform-only) for one guarded function."""
    tree = _tree(src)
    consts = _constants(tree)
    fn = next(n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == func)
    roles: set[str] = set()
    admin_guard = platform_only = False
    for n in ast.walk(fn):
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "has":
            if n.keywords:
                raise Unreadable(f"{func}:{n.lineno}: keyword argument to has()")
            for a in n.args:
                if isinstance(a, ast.Constant) and isinstance(a.value, str):
                    roles.add(a.value)
                elif isinstance(a, ast.Starred) and isinstance(a.value, (ast.Name, ast.Attribute)):
                    name = a.value.attr if isinstance(a.value, ast.Attribute) else a.value.id
                    if name not in consts:
                        raise Unreadable(f"{func}:{n.lineno}: unknown role constant {name}")
                    roles |= consts[name]
                else:
                    raise Unreadable(f"{func}:{n.lineno}: has() argument is not a string literal or *CONSTANT")
            if _guard_polarity(n, func) == "and-narrowing":
                raise Unreadable(f"{func}:{n.lineno}: has() used only as a narrowing condition")
        elif isinstance(n, ast.Attribute) and n.attr == "is_admin":
            _guard_polarity(n, func)
            admin_guard = True
        elif isinstance(n, ast.Attribute) and n.attr == "roles":
            # a direct membership test can widen access unseen; only a pure narrowing ("x" in roles and ...: raise)
            # is accepted
            cmp = n._parent  # type: ignore[attr-defined]
            if not (isinstance(cmp, ast.Compare) and _guard_polarity(cmp, func) == "and-narrowing"):
                raise Unreadable(f"{func}:{n.lineno}: direct .roles access the extractor cannot bound")
        elif (isinstance(n, ast.Compare) and isinstance(n.left, ast.Attribute) and n.left.attr == "tenant_id"
              and any(isinstance(c, ast.Constant) and c.value == "*" for c in n.comparators)):
            # a tenant "*" test that is not part of a raising guard is data scoping (list_tenants), not access
            try:
                platform_only = platform_only or _guard_polarity(n, func) == "deny-if-false"
            except Unreadable:
                pass
    if not (roles or admin_guard):
        raise Unreadable(f"{func}: no role guard found; the extractor or the code changed")
    return roles | {"admin"}, platform_only  # Principal.has() always admits admin (gap G1)


def _default_generic_approvers() -> set[str]:
    """Default approver roles of a generic approval step, from control.py ("approvers": s.get(...) or [...]),
    plus admin when the decision guard admits is_admin."""
    tree = _tree("control")
    found = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Dict):
            for k, v in zip(n.keys, n.values):
                if (isinstance(k, ast.Constant) and k.value == "approvers" and isinstance(v, ast.BoolOp)
                        and isinstance(v.values[-1], ast.List)):
                    found.append({e.value for e in v.values[-1].elts if isinstance(e, ast.Constant)})
    if len(found) != 1:
        raise Unreadable(f"expected one default 'approvers' list in control.py, found {len(found)}")
    roles = found[0]
    for n in ast.walk(tree):
        if (isinstance(n, ast.If) and any(isinstance(s, ast.Raise) and "approver role required" in ast.unparse(s)
                                          for s in n.body)):
            if any(isinstance(a, ast.Attribute) and a.attr == "is_admin" for a in ast.walk(n.test)):
                roles = roles | {"admin"}
            return roles
    raise Unreadable("approval decision guard ('approver role required') not found in control.py")


_EXTRACTED = {op: _allowed(*sf) for op, sf in FUNCTIONS.items()}
ALLOWED = {op: r for op, (r, _) in _EXTRACTED.items()}
PLATFORM_ONLY = {op for op, (_, p) in _EXTRACTED.items() if p}  # also needs tenant "*"
ALLOWED["decide_approval_generic"] = _default_generic_approvers()
ALLOWED["decide_approval_ot"] = set(OT_WRITE_APPROVERS)  # admin's roles do not cover OT approver roles


def _doc():
    return yaml.safe_load((ROOT / "governance/personas.yaml").read_text(encoding="utf-8"))


PERSONAS = _doc()["personas"]


def test_extracted_guards_match_known_code_facts():
    assert PLATFORM_ONLY == {"create_tenant"}
    assert ALLOWED["decide_approval_generic"] == {"approver", "admin"}
    assert ALLOWED["transition_capability"] == {"admin"}
    assert ALLOWED["domain_write"] == {"admin", "operator", "steward"}
    assert ALLOWED["observability_scope"] >= {"monitor"} and "monitor" not in ALLOWED["list_tenants"]
    assert ALLOWED["audit_list"] == {"admin", "auditor"}


def test_personas_validate_and_view_is_current():
    matrix = yaml.safe_load((ROOT / "governance/responsibility_matrix.yaml").read_text(encoding="utf-8"))
    assert bg.validate_personas(_doc(), matrix) == []
    assert bg.build(check=True) == 0


@pytest.mark.parametrize("p", PERSONAS, ids=[p["id"] for p in PERSONAS])
def test_operations_are_permitted_by_the_code(p):
    roles = set(p["permissions"]["platform_roles"])
    for op in p["permissions"]["operations"]:
        assert roles & ALLOWED[op], f"{p['id']}: code refuses {op} for roles {sorted(roles)}"


@pytest.mark.parametrize("p", PERSONAS, ids=[p["id"] for p in PERSONAS])
def test_denied_operations_are_refused_by_the_code(p):
    roles = set(p["permissions"]["platform_roles"])
    for op in p["permissions"]["denied_operations"]:
        if op in PLATFORM_ONLY and p["permissions"].get("scope", "").startswith("tenant-scoped"):
            continue  # tenant admins are refused by the tenant "*" condition, not by role
        assert not roles & ALLOWED[op], f"{p['id']}: code would allow denied operation {op}"


@pytest.mark.parametrize("p", PERSONAS, ids=[p["id"] for p in PERSONAS])
def test_no_platform_role_without_a_task_that_needs_it(p):
    roles = set(p["permissions"]["platform_roles"])
    needed = set()
    for op in p["permissions"]["operations"]:
        needed |= ALLOWED[op]
    surplus = roles - needed
    assert not surplus, f"{p['id']}: role(s) {sorted(surplus)} not needed by any listed operation"


def test_admin_only_for_owner_and_tenant_admin():
    holders = {p["id"] for p in PERSONAS if "admin" in p["permissions"]["platform_roles"]}
    assert holders == {"platform_owner", "tenant_admin"}


def test_every_platform_role_is_known_and_charter_personas_are_present():
    for p in PERSONAS:
        assert set(p["permissions"]["platform_roles"]) <= ROLES
    names = {p["id"] for p in PERSONAS}
    assert {"platform_owner", "tenant_admin", "task_owner", "connector_developer", "security_officer",
            "sre_operator", "quality_reviewer"} <= names  # charter §5


@pytest.mark.parametrize("key", ["information_needs", "risks", "success_metrics"])
def test_required_persona_fields(key):
    for p in PERSONAS:
        assert p.get(key), f"{p['id']}: missing {key}"
    bad = _doc()
    del bad["personas"][0][key]
    assert any(key in e for e in bg.validate_personas(bad))


def test_validator_rejects_unknown_role_and_missing_denied():
    bad = _doc()
    bad["personas"][0]["permissions"]["platform_roles"] = ["superuser"]
    bad["personas"][1]["permissions"]["denied"] = []
    errs = bg.validate_personas(bad)
    assert any("unknown platform roles" in e for e in errs) and any("denied" in e for e in errs)


def test_status_is_draft_not_approved():
    assert _doc()["status"] == "DRAFT_AWAITING_OWNER_APPROVAL"


def test_governance_tool_roles_equal_the_code_roles():
    # the tool reads ROLES without importing the uao package (it must run with PyYAML only)
    assert bg.PLATFORM_ROLES == ROLES


def test_governance_tool_does_not_import_the_uao_package():
    import subprocess
    code = ("import sys, runpy; sys.argv=['x','--check']; "
            "import builtins; real=builtins.__import__\n"
            "def guard(n,*a,**k):\n"
            "    if n=='uao' or n.startswith('uao.') or n in ('pydantic','jsonschema'): raise ImportError('blocked '+n)\n"
            "    return real(n,*a,**k)\n"
            "builtins.__import__=guard\n"
            "try:\n    runpy.run_path('tools/build_governance.py', run_name='__main__')\n"
            "except SystemExit as e:\n    sys.exit(e.code)\n")
    r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-400:]
