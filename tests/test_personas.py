"""UAO-P01-001: personas are consistent with the permission checks the code actually enforces.

Allowed roles per operation are derived from the source (string literals and role-tuple constants passed to
Principal.has(), and `actor.is_admin` guards), not copied by hand, so a change in the code that widens or narrows
an operation makes this test fail until governance/personas.yaml is updated.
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

# the source that is actually imported (src/ in the repository, the installed wheel in the CI package job)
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
PLATFORM_ONLY = {"create_tenant"}  # needs admin AND tenant "*"


def _constants(tree: ast.AST) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and isinstance(node.value, (ast.Tuple, ast.Set, ast.List)):
            vals = [e.value for e in node.value.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)]
            for t in node.targets:
                name = t.id if isinstance(t, ast.Name) else t.attr if isinstance(t, ast.Attribute) else None
                if name and vals:
                    out[name] = set(vals)
    return out


def _allowed(src: str, func: str) -> set[str]:
    tree = ast.parse(SOURCES[src].read_text(encoding="utf-8"))
    consts = _constants(tree)
    fn = next(n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == func)
    roles: set[str] = set()
    admin_guard = False
    for n in ast.walk(fn):
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "has":
            for a in n.args:
                if isinstance(a, ast.Constant):
                    roles.add(a.value)
                elif isinstance(a, ast.Starred):
                    v = a.value
                    roles |= consts[v.attr if isinstance(v, ast.Attribute) else v.id]
        if isinstance(n, ast.Attribute) and n.attr == "is_admin":
            admin_guard = True
    assert roles or admin_guard, f"{func}: no role guard found; the extractor or the code changed"
    return roles | {"admin"}  # Principal.has() always admits admin (gap G1)


ALLOWED = {op: _allowed(*sf) for op, sf in FUNCTIONS.items()}
ALLOWED["decide_approval_generic"] = {"approver", "admin"}  # default approver roles (coordinator: ["approver"])
ALLOWED["decide_approval_ot"] = set(OT_WRITE_APPROVERS)  # admin's roles do not cover OT approver roles


def _doc():
    return yaml.safe_load((ROOT / "governance/personas.yaml").read_text(encoding="utf-8"))


PERSONAS = _doc()["personas"]


def test_extracted_guards_match_known_code_facts():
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
