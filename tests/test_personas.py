"""UAO-P01-001: personas are consistent with the permission checks the code actually enforces.

Allowed roles per operation are read from the source with ast, not copied by hand: string literals and role-tuple
constants passed to Principal.has(), `actor.is_admin` guards, the platform-only `tenant_id == "*"` condition and
the default approver list. A guard counts only if it is a top-level `if <cond>: raise` with nothing before it that can return or swallow it,
and only if <cond> is definitely true (three-valued evaluation) when every role predicate is false. Otherwise the
test fails loudly (Unreadable). That covers an `or` with any non-role operand, a non-literal has() argument, a guard
that does not raise, and a guard hidden in try or a nested def. The predicate must be on the
function's Principal parameter. Statements before the guard are restricted, the guard must raise Forbidden, role
constants may not be rebound, and decorators other than routes are rejected. Definitions before the guard must run
no code when defined, and a route's principal must come from exactly Depends(principal). Principal.has semantics are checked
behaviourally, and the approval decision guard is pinned to its exact expression.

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
    return ast.parse(SOURCES[src].read_text(encoding="utf-8"))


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
    literal_sites = {id(t) for node in ast.walk(tree)
                     if isinstance(node, ast.Assign) and isinstance(node.value, (ast.Tuple, ast.Set, ast.List))
                     for t in node.targets if isinstance(t, (ast.Name, ast.Attribute))}
    for name, site in _bindings(tree):
        if name in out and id(site) not in literal_sites:
            raise Unreadable(f"role constant {name} is rebound at line {getattr(site, 'lineno', '?')}")
    return out


def _bindings(tree: ast.AST) -> list[tuple[str, ast.AST]]:
    """Every place a name (or attribute) is bound: assignment targets at any depth (tuple unpacking, starred,
    for/with/comprehension targets, walrus, del), imports, and def/class names."""
    out: list[tuple[str, ast.AST]] = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)):
            out.append((n.id, n))
        elif isinstance(n, ast.Attribute) and isinstance(n.ctx, (ast.Store, ast.Del)):
            out.append((n.attr, n))
        elif isinstance(n, ast.alias):
            out.append(((n.asname or n.name).split(".")[0], n))
        elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out.append((n.name, n))
        elif isinstance(n, ast.arg):
            out.append((n.arg, n))
    return out


def _check_module_bindings(src: str, tree: ast.AST, funcs: set[str]) -> None:
    """`Forbidden` must come only from the shared common module, and a listed function must not be rebound or
    wrapped after its definition (`name = wrapper(name)` is equivalent to a decorator)."""
    forbidden = [(nm, site) for nm, site in _bindings(tree) if nm == "Forbidden"]
    ok = [site for _, site in forbidden if isinstance(site, ast.alias) and site.name == "Forbidden"
          and site.asname is None]
    imports = [n for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and any(a in ok for a in n.names)]
    if len(forbidden) != 1 or len(imports) != 1 or not (imports[0].module or "").endswith("common"):
        raise Unreadable(f"{src}: Forbidden must be bound exactly once, by an import from the common module")
    for nm, site in _bindings(tree):
        if nm in funcs and not isinstance(site, (ast.FunctionDef, ast.AsyncFunctionDef)):
            raise Unreadable(f"{src}: listed function {nm} is rebound at line {getattr(site, 'lineno', '?')}")


def _has_roles(call: ast.Call, consts: dict[str, set[str]], func: str) -> set[str]:
    if call.keywords:
        raise Unreadable(f"{func}:{call.lineno}: keyword argument to has()")
    roles: set[str] = set()
    for a in call.args:
        if isinstance(a, ast.Constant) and isinstance(a.value, str):
            roles.add(a.value)
        elif isinstance(a, ast.Starred) and isinstance(a.value, (ast.Name, ast.Attribute)):
            name = a.value.attr if isinstance(a.value, ast.Attribute) else a.value.id
            if name not in consts:
                raise Unreadable(f"{func}:{call.lineno}: unknown role constant {name}")
            roles |= consts[name]
        else:
            raise Unreadable(f"{func}:{call.lineno}: has() argument is not a string literal or *CONSTANT")
    return roles


def _on(n: ast.AST, who: str | None) -> bool:
    """`n` is an attribute of the caller's principal (the function's Principal parameter), not of another object."""
    return who is None or (isinstance(n, ast.Name) and n.id == who)


def _is_has(n: ast.AST, who: str | None = None) -> bool:
    return (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "has"
            and _on(n.func.value, who))


def _is_admin(n: ast.AST, who: str | None = None) -> bool:
    return isinstance(n, ast.Attribute) and n.attr == "is_admin" and _on(n.value, who)


def _is_platform_tenant(n: ast.AST, who: str | None = None) -> bool:
    return (isinstance(n, ast.Compare) and isinstance(n.left, ast.Attribute) and n.left.attr == "tenant_id"
            and _on(n.left.value, who) and any(isinstance(c, ast.Constant) and c.value == "*" for c in n.comparators))


def _kleene(n: ast.AST, role: bool | None, platform: bool | None, who: str) -> bool | None:
    """Three-valued value of a guard condition: every has()/is_admin of the caller's principal `who` is `role`,
    `who.tenant_id == "*"` is `platform`, and anything else (including has() on another object) is unknown (None).
    So no other operand can make a guard look stricter than it is."""
    if _is_has(n, who) or _is_admin(n, who):
        return role
    if _is_platform_tenant(n, who):
        return platform
    if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.Not):
        v = _kleene(n.operand, role, platform, who)
        return None if v is None else not v
    if isinstance(n, ast.BoolOp):
        vals = [_kleene(v, role, platform, who) for v in n.values]
        if isinstance(n.op, ast.Or):
            return True if True in vals else (None if None in vals else False)
        return False if False in vals else (None if None in vals else True)
    return None


def _allowed(src: str, func: str) -> tuple[set[str], bool]:
    """(roles the code admits, platform-only) for one guarded function.

    A bounding guard is a top-level `if <cond>: raise` (body exactly one raise, not inside try, not in a nested
    def), and no statement before it can return. <cond> must be definitely true when every role predicate is
    false. A predicate function (`return <cond>`) bounds when <cond> is definitely false in that case.
    The admitted roles are the intersection over the bounding guards of the roles in their has() calls."""
    tree = _tree(src)
    consts = _constants(tree)
    _check_module_bindings(src, tree, {f for s_, f in FUNCTIONS.values() if s_ == src})
    fns = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == func]
    if len(fns) != 1:
        raise Unreadable(f"{func}: expected one definition, found {len(fns)}")
    fn = fns[0]
    who = [a.arg for a in fn.args.posonlyargs + fn.args.args + fn.args.kwonlyargs
           if isinstance(a.annotation, ast.Name) and a.annotation.id == "Principal"]
    if len(who) != 1:
        raise Unreadable(f"{func}: expected exactly one Principal parameter, found {who}")
    for d in fn.decorator_list:
        route = (isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute) and isinstance(d.func.value, ast.Name)
                 and d.func.value.id == "app" and d.func.attr in {"get", "post", "put", "patch", "delete"})
        if not (route or (isinstance(d, ast.Name) and d.id in {"staticmethod", "classmethod"})):
            raise Unreadable(f"{func}: decorator {ast.unparse(d)} could change what the guard protects")
    _check_principal_source(tree, fn, func, who[0])
    bounds, platform_only = _bounds(fn, consts, func, who[0])
    if not bounds:
        raise Unreadable(f"{func}: no bounding role guard found; the extractor or the code changed")
    out = set.intersection(*bounds)
    return out | ({"admin"} if out else set()), platform_only  # has() admits admin (gap G1, pinned below)


SAFE_PARAMS = {"Body", "Query", "Header", "Path"}  # FastAPI parameter markers that read the request, run no code


def _bound_only_by_fastapi_import(tree: ast.AST, name: str) -> bool:
    sites = [site for nm, site in _bindings(tree) if nm == name]
    if not sites:
        return False
    for site in sites:
        if not isinstance(site, ast.alias) or site.asname is not None:
            return False
    imports = [n for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and any(a in sites for a in n.names)]
    return len(imports) == len(sites) and all(n.module == "fastapi" and n.level == 0 for n in imports)


def _check_principal_source(tree: ast.AST, fn: ast.FunctionDef | ast.AsyncFunctionDef, func: str, who: str) -> None:
    """Where the principal comes from. A route's principal parameter must default to exactly
    `Depends(principal)`, with `principal` defined once as a function and `Depends` only imported; any other
    function's principal parameter must have no default (the caller passes the authenticated principal)."""
    a = fn.args
    pos = a.posonlyargs + a.args
    defaults = dict(zip([x.arg for x in pos[len(pos) - len(a.defaults):]], a.defaults))
    defaults.update({x.arg: d for x, d in zip(a.kwonlyargs, a.kw_defaults) if d is not None})
    route = any(isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute) and isinstance(d.func.value, ast.Name)
                and d.func.value.id == "app" for d in fn.decorator_list)
    d = defaults.get(who)
    if not route:
        if d is not None:
            raise Unreadable(f"{func}: principal parameter {who} has a default: {ast.unparse(d)}")
        return
    if not (isinstance(d, ast.Call) and isinstance(d.func, ast.Name) and d.func.id == "Depends" and not d.keywords
            and len(d.args) == 1 and isinstance(d.args[0], ast.Name) and d.args[0].id == "principal"):
        raise Unreadable(f"{func}: route principal {who} must come from exactly Depends(principal), "
                         f"found {ast.unparse(d) if d is not None else 'no default'}")
    sites = [site for nm, site in _bindings(tree) if nm == "principal"
             and not isinstance(site, ast.arg)]
    if len(sites) != 1 or not isinstance(sites[0], (ast.FunctionDef, ast.AsyncFunctionDef)):
        raise Unreadable(f"{func}: `principal` must be bound exactly once, as a function")
    if not _bound_only_by_fastapi_import(tree, "Depends"):
        raise Unreadable(f"{func}: `Depends` must be bound only by `from fastapi import Depends`")
    # review round 7, E1/E2: FastAPI caches Depends(principal) per request, so any other dependency of the same
    # route receives the same principal object and can change it before the guard runs. A guarded route may
    # therefore have no other dependency: no other Depends/Security default and no decorator keywords at all.
    for arg, dflt in defaults.items():
        if arg != who and any(isinstance(n, ast.Call) and isinstance(n.func, (ast.Name, ast.Attribute))
                              and (getattr(n.func, "id", None) or getattr(n.func, "attr", None)) not in SAFE_PARAMS
                              for n in ast.walk(dflt)):
            raise Unreadable(f"{func}: route parameter {arg} has a default that may run code per request: "
                             f"{ast.unparse(dflt)}")
    for marker in SAFE_PARAMS:
        used = any(isinstance(n, ast.Name) and n.id == marker for dflt in defaults.values() for n in ast.walk(dflt))
        if used and not _bound_only_by_fastapi_import(tree, marker):
            raise Unreadable(f"{func}: `{marker}` must be bound only by `from fastapi import {marker}`")
    for d in fn.decorator_list:
        if isinstance(d, ast.Call) and (d.keywords or len(d.args) != 1 or not isinstance(d.args[0], ast.Constant)):
            raise Unreadable(f"{func}: route decorator must be exactly app.<method>(\"<path>\"): {ast.unparse(d)}")
    for call in ast.walk(tree):
        if (isinstance(call, ast.Call) and isinstance(call.func, ast.Name) and call.func.id == "FastAPI"
                and any(k.arg == "dependencies" for k in call.keywords)):
            raise Unreadable(f"{func}: app-wide dependencies run on every route: {ast.unparse(call)[:80]}")
        if (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                and call.func.attr in {"include_router", "add_api_route", "api_route"}):
            raise Unreadable(f"{func}: routes added or wrapped outside decorators are not analysed: "
                             f"{ast.unparse(call)[:80]}")


def _def_time_code(fn: ast.AST) -> list[ast.AST]:
    """Expressions a def or lambda evaluates when it is defined (not when it is called): decorators, positional
    and keyword defaults, and annotations."""
    a = fn.args
    out: list[ast.AST] = list(getattr(fn, "decorator_list", [])) + list(a.defaults) + [d for d in a.kw_defaults if d]
    for arg in a.posonlyargs + a.args + a.kwonlyargs + [x for x in (a.vararg, a.kwarg) if x]:
        if arg.annotation is not None:
            out.append(arg.annotation)
    if getattr(fn, "returns", None) is not None:
        out.append(fn.returns)
    return out


def _inert_definition(fn: ast.AST) -> bool:
    """A nested def runs nothing at definition time only if it has no decorators and no defaults, and its
    annotations are plain names, attributes, subscripts or constants (no call, walrus or lambda)."""
    if getattr(fn, "decorator_list", None) or fn.args.defaults or any(fn.args.kw_defaults):
        return False
    return not any(isinstance(n, (ast.Call, ast.NamedExpr, ast.Lambda, ast.Await, ast.Yield, ast.YieldFrom))
                   for e in _def_time_code(fn) for n in ast.walk(e))


def _harmless_prelude(stmt: ast.stmt, who: str) -> bool:
    if any(isinstance(n, ast.NamedExpr) for n in ast.walk(stmt)):
        return False  # a walrus can rebind the principal without a call
    if any((isinstance(n, ast.Attribute) and n.attr in {"__setattr__", "__dict__", "__class__"})
           or (isinstance(n, ast.Name) and n.id in {"setattr", "delattr", "vars"}) for n in ast.walk(stmt)):
        return False  # reflective mutation of the principal
    if any(isinstance(n, ast.Lambda) and not _inert_definition(n) for n in ast.walk(stmt)):
        return False  # lambda defaults run when the lambda is created
    """Statements allowed before the role guard: docstring, import, a validation `if <no calls>: raise`, or an
    assignment to a plain local name other than the principal (its right-hand side may call code: see Limits)."""
    if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str):
        return True
    if isinstance(stmt, (ast.Import, ast.ImportFrom)):
        return True
    if (isinstance(stmt, ast.If) and not stmt.orelse and len(stmt.body) == 1 and isinstance(stmt.body[0], ast.Raise)
            and not any(isinstance(n, ast.Call) for n in ast.walk(stmt.test))):
        return True
    if (isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name)
            and stmt.targets[0].id != who
            and not any(isinstance(n, ast.Attribute) and n.attr == "roles" for n in ast.walk(stmt.value))):
        return True
    return False


def _bounds(fn: ast.FunctionDef | ast.AsyncFunctionDef, consts: dict[str, set[str]],
            func: str, who: str) -> tuple[list[set[str]], bool]:
    bounds: list[set[str]] = []
    platform_only = False
    nested = {n.name: n for n in fn.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    for stmt in fn.body:
        if isinstance(stmt, ast.If) and len(stmt.body) == 1 and isinstance(stmt.body[0], ast.Raise):
            cond, raises_when = stmt.test, True
        elif isinstance(stmt, ast.Return) and stmt.value is not None and stmt is fn.body[-1]:
            cond, raises_when = stmt.value, False
        else:
            cond = None
        if cond is not None and any(_is_has(n) or _is_admin(n) for n in ast.walk(cond)):
            if raises_when and not (isinstance(stmt.body[0].exc, ast.Call) and isinstance(stmt.body[0].exc.func, ast.Name)
                                    and stmt.body[0].exc.func.id == "Forbidden"):
                raise Unreadable(f"{func}:{stmt.lineno}: role guard does not raise Forbidden")
            if any(isinstance(n, ast.NamedExpr) for n in ast.walk(cond)):
                raise Unreadable(f"{func}:{stmt.lineno}: assignment expression inside the role guard")
            if _kleene(cond, role=False, platform=None, who=who) is not raises_when:
                raise Unreadable(f"{func}:{stmt.lineno}: role guard does not refuse every principal without a "
                                 f"listed role: {ast.unparse(cond)}")
            roles: set[str] = {"admin"} if any(_is_admin(n, who) for n in ast.walk(cond)) else set()
            for n in ast.walk(cond):
                if _is_has(n, who):
                    roles |= _has_roles(n, consts, func)
            bounds.append(roles)
            platform_only |= _kleene(cond, role=True, platform=False, who=who) is raises_when
            continue
        if bounds:
            break  # access is already bounded; later code can only narrow it
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if isinstance(stmt, ast.ClassDef) or not _inert_definition(stmt):
                raise Unreadable(f"{func}:{stmt.lineno}: definition before the role guard runs code when it is "
                                 f"defined (decorator, default or annotation): {stmt.name}")
            continue  # an inert definition executes nothing
        # `[return] self.store.run_tx(_tx)` as the last statement: the transaction body is the guarded code
        if (isinstance(stmt, (ast.Return, ast.Expr)) and isinstance(stmt.value, ast.Call) and stmt is fn.body[-1]
                and isinstance(stmt.value.func, ast.Attribute) and stmt.value.func.attr == "run_tx"
                and len(stmt.value.args) == 1 and isinstance(stmt.value.args[0], ast.Name)
                and stmt.value.args[0].id in nested):
            inner = nested[stmt.value.args[0].id]
            if not _inert_definition(inner):
                raise Unreadable(f"{func}: transaction body {inner.name} runs code when it is defined "
                                 f"(decorator, default or annotation)")
            if who in {n.arg for n in ast.walk(inner.args) if isinstance(n, ast.arg)} or any(
                    nm == who for nm, _ in _bindings(inner)):
                raise Unreadable(f"{func}: transaction body {inner.name} shadows or rebinds the principal {who}")
            return _bounds(inner, consts, func, who)
        if not _harmless_prelude(stmt, who):
            raise Unreadable(f"{func}:{stmt.lineno}: statement before the role guard could return, swallow it, "
                             f"rebind or change the principal: {ast.unparse(stmt).splitlines()[0][:80]}")
    return bounds, platform_only


def _default_generic_approvers() -> set[str]:
    """Default approver roles of a generic approval step ("approvers": s.get(...) or [...] in control.py), with
    the decision guard pinned to `not (actor.is_admin or actor.roles & roles)`."""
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
    guards = [n for n in ast.walk(tree) if isinstance(n, ast.If) and len(n.body) == 1
              and isinstance(n.body[0], ast.Raise) and "approver role required" in ast.unparse(n.body[0])]
    if len(guards) != 1 or ast.unparse(guards[0].test) != "not (actor.is_admin or actor.roles & roles)":
        raise Unreadable("approval decision guard changed: " + "; ".join(ast.unparse(g.test) for g in guards))
    return found[0] | {"admin"}


_EXTRACTED = {op: _allowed(*sf) for op, sf in FUNCTIONS.items()}
ALLOWED = {op: r for op, (r, _) in _EXTRACTED.items()}
PLATFORM_ONLY = {op for op, (_, p) in _EXTRACTED.items() if p}  # also needs tenant "*"
ALLOWED["decide_approval_generic"] = _default_generic_approvers()
ALLOWED["decide_approval_ot"] = set(OT_WRITE_APPROVERS)  # admin's roles do not cover OT approver roles


def _doc():
    return yaml.safe_load((ROOT / "governance/personas.yaml").read_text(encoding="utf-8"))


PERSONAS = _doc()["personas"]


@pytest.mark.parametrize("role", sorted(ROLES))
def test_principal_has_semantics_assumed_by_the_extractor(role):
    # the extractor assumes has(*R) == admin or roles & R, and is_admin == "admin" in roles (gap G1)
    from uao.distributed.common import Principal

    p = Principal(principal_id="p", tenant_id="acme", kind="user", name="p", roles={role})
    assert p.is_admin is (role == "admin")
    for other in sorted(ROLES):
        assert p.has(other) is (role == "admin" or role == other)
    assert p.has() is (role == "admin")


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
