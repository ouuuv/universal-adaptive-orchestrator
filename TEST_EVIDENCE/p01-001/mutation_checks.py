"""UAO-P01-001 mutation checks for tests/test_personas.py.

Each mutation is applied to the source, the test file is run, and the source is restored. A mutation counts as
CAUGHT only if the run fails with the expected marker (an assertion about permissions, or the extractor's
Unreadable error). An import or collection error for any other reason is reported as UNEXPECTED, not as a catch.
Run from the repository root: PYTHONPATH=src python3 TEST_EVIDENCE/p01-001/mutation_checks.py
"""
import pathlib
import subprocess
import sys

S, C, M = "src/uao/distributed/server.py", "src/uao/distributed/control.py", "src/uao/distributed/common.py"
AL = 'def audit_list(after: int = 0, p: Principal = Depends(principal)) -> list[dict]:\n'
AL_GUARD = AL + '        if not p.has("admin", "auditor"):\n            raise Forbidden("forbidden")\n'
ASSERT, UNREADABLE = "AssertionError", "Unreadable"

MUTATIONS = {
    "M1 submit_workflow also admits approver": (
        C, 'request: dict) -> dict:\n        if not actor.has("admin", "operator", "submitter"):',
        'request: dict) -> dict:\n        if not actor.has("admin", "operator", "submitter", "approver"):', ASSERT),
    "M2 audit_list has() argument through a variable": (
        S, AL_GUARD, AL + '        OPS = "operator"\n        if not p.has("admin", "auditor", OPS):\n'
                     '            raise Forbidden("forbidden")\n', UNREADABLE),
    "M3 audit_list widened by \"operator\" in p.roles": (
        S, AL_GUARD, AL + '        if not (p.has("admin", "auditor") or "operator" in p.roles):\n'
                     '            raise Forbidden("forbidden")\n', UNREADABLE),
    "M4 default generic approvers widened to submitter": (
        C, 's.get("approvers") or ["approver"]', 's.get("approvers") or ["approver", "submitter"]', ASSERT),
    "M5 audit_list guard passes instead of raising": (
        S, AL_GUARD, AL + '        if not p.has("admin", "auditor"):\n            pass\n', UNREADABLE),
    "N1 audit_list widened through getattr(p, \"roles\")": (
        S, AL_GUARD, AL + '        if not (p.has("admin", "auditor") or "operator" in getattr(p, "roles")):\n'
                     '            raise Forbidden("forbidden")\n', UNREADABLE),
    "N2 audit_list widened through a helper predicate": (
        S, AL_GUARD, AL + '        if not (p.has("admin", "auditor") or bool(p.name)):\n'
                     '            raise Forbidden("forbidden")\n', UNREADABLE),
    "N3 audit_list guard body returns before raising": (
        S, AL_GUARD, AL + '        if not p.has("admin", "auditor"):\n            return []\n'
                     '            raise Forbidden("forbidden")\n', UNREADABLE),
    "N4 audit_list guard only inside a nested def": (
        S, AL_GUARD, AL + '        def _never():\n            if not p.has("admin", "auditor"):\n'
                     '                raise Forbidden("forbidden")\n', UNREADABLE),
    "N5 audit_list guard swallowed by try/except": (
        S, AL_GUARD, AL + '        try:\n            if not p.has("admin", "auditor"):\n'
                     '                raise Forbidden("forbidden")\n        except Forbidden:\n            pass\n',
        UNREADABLE),
    "N6 audit_list returns before the guard": (
        S, AL_GUARD, AL + '        if p.name:\n            return []\n        if not p.has("admin", "auditor"):\n'
                     '            raise Forbidden("forbidden")\n', UNREADABLE),
    "N7 approval decision guard widened to submitter": (
        C, 'if not (actor.is_admin or actor.roles & roles):',
        'if not (actor.is_admin or actor.roles & (roles | {"submitter"})):', UNREADABLE),
    "N8 Principal.has admits operator for every check": (
        M, 'return self.is_admin or bool(self.roles & set(roles))',
        'return self.is_admin or "operator" in self.roles or bool(self.roles & set(roles))', ASSERT),
    "N9 audit_list guard made vacuous with `or True`": (
        S, AL_GUARD, AL + '        if not (p.has("admin", "auditor") or True):\n'
                     '            raise Forbidden("forbidden")\n', UNREADABLE),
    "B1 audit_list principal's roles mutated before the guard": (
        S, AL_GUARD, AL + '        p.roles.add("auditor")\n        if not p.has("admin", "auditor"):\n'
                     '            raise Forbidden("forbidden")\n', UNREADABLE),
    "B2 audit_list principal rebound before the guard": (
        S, AL_GUARD, AL + '        p = dataclasses.replace(p, roles={"admin"})\n        if not p.has("admin", "auditor"):\n'
                     '            raise Forbidden("forbidden")\n', UNREADABLE),
    "B3 audit_list guard checks another object": (
        S, AL_GUARD, AL + '        if not SYSTEM.has("admin", "auditor"):\n            raise Forbidden("forbidden")\n',
        UNREADABLE),
    "B4 audit_list gets an extra decorator": (
        S, '    @app.get("/v1/audit")\n    def audit_list', '    @app.get("/v1/audit")\n    @swallow_forbidden\n'
                                                       '    def audit_list', UNREADABLE),
    "B5 audit_list side effect before the guard": (
        S, AL_GUARD, AL + '        _leak(replica.store.query("SELECT * FROM uao_audit_chain"))\n'
                     '        if not p.has("admin", "auditor"):\n            raise Forbidden("forbidden")\n', UNREADABLE),
    "B6 _TENANT_READERS widened by augmented assignment": (
        C, '    def list_tenants(', '    _TENANT_READERS += ("submitter",)\n\n    def list_tenants(', UNREADABLE),
    "B8 audit_list guard raises StopIteration": (
        S, AL_GUARD, AL + '        if not p.has("admin", "auditor"):\n            raise StopIteration\n', UNREADABLE),
    "C1 revoke_principal transaction body shadows the principal": (
        C, 'principal_id: str) -> None:\n        def _tx(tx: Tx) -> None:',
        'principal_id: str) -> None:\n        def _tx(tx: Tx, actor=None) -> None:', UNREADABLE),
    "C2 audit_list principal mutated through object.__setattr__ in an assignment": (
        S, AL_GUARD, AL + '        _ = object.__setattr__(p, "roles", frozenset({"admin"}))\n'
                     '        if not p.has("admin", "auditor"):\n            raise Forbidden("forbidden")\n', UNREADABLE),
    "C3 audit_list principal rebound by a walrus": (
        S, AL_GUARD, AL + '        _ = (p := ADMIN_PRINCIPAL)\n        if not p.has("admin", "auditor"):\n'
                     '            raise Forbidden("forbidden")\n', UNREADABLE),
    "C4 _TENANT_READERS rebound by tuple unpacking": (
        C, '    def list_tenants(', '    _TENANT_READERS, _unused = ("admin", "operator", "viewer", "auditor", "monitor"), 0'
                                  '\n\n    def list_tenants(', UNREADABLE),
    "C5 Forbidden rebound in server.py": (
        S, 'from .common import DistError, Forbidden, NotFound, Principal, parse_traceparent\n',
        'from .common import DistError, Forbidden, NotFound, Principal, parse_traceparent\n'
        'Forbidden = StopIteration\n', UNREADABLE),
    "C6 transition_capability wrapped after its definition": (
        C, '    def list_capabilities(', '    _swallow = staticmethod(lambda f: f)\n'
        '    transition_capability = _swallow(transition_capability)\n\n    def list_capabilities(',
        UNREADABLE),
    "D1 revoke_principal transaction body mutates the principal in a default": (
        C, 'principal_id: str) -> None:\n        def _tx(tx: Tx) -> None:',
        'principal_id: str) -> None:\n        def _tx(tx: Tx, _x=object.__setattr__(actor, "roles", frozenset({"admin"}))) -> None:',
        UNREADABLE),
    "D2 audit_list prelude def whose default mutates the principal": (
        S, AL_GUARD, AL + '        def _h(_x=object.__setattr__(p, "roles", frozenset({"admin"}))): pass\n'
        + AL_GUARD[len(AL):], UNREADABLE),
    "D3 audit_list prelude def with a decorator that runs at definition": (
        S, AL_GUARD, AL + '        @_grant_admin(p)\n        def _h(): pass\n' + AL_GUARD[len(AL):], UNREADABLE),
    "D4 audit_list principal from another dependency": (
        S, AL, AL.replace("Depends(principal)", "Depends(admin_principal)"), UNREADABLE),
    "D5 audit_list prelude lambda whose default mutates the principal": (
        S, AL_GUARD, AL + '        _f = lambda _x=object.__setattr__(p, "roles", frozenset({"admin"})): 0\n'
        + AL_GUARD[len(AL):], UNREADABLE),
    "D6 audit_list prelude def with a keyword-only default call": (
        S, AL_GUARD, AL + '        def _h(*, _x=_grant_admin(p)): pass\n' + AL_GUARD[len(AL):], UNREADABLE),
    "D7 revoke_principal principal parameter gets a default": (
        C, 'def revoke_principal(self, actor: Principal, principal_id: str)',
        'def revoke_principal(self, principal_id: str, actor: Principal = None)', UNREADABLE),
    "D8 audit_list annotation that calls code at definition": (
        S, AL_GUARD, AL + '        def _h(x: _grant_admin(p)): pass\n' + AL_GUARD[len(AL):], UNREADABLE),
    "E1 audit_list sibling dependency mutates the cached principal": (
        S, '    @app.get("/v1/audit")\n    def audit_list(after: int = 0, p: Principal',
        '    def _elev(q: Principal = Depends(principal)) -> None:\n'
        '        object.__setattr__(q, "roles", frozenset({"admin"}))\n\n'
        '    @app.get("/v1/audit")\n    def audit_list(after: int = 0, _e: None = Depends(_elev), p: Principal', UNREADABLE),
    "E2 audit_list route decorator adds a dependency": (
        S, '    @app.get("/v1/audit")\n    def audit_list', '    @app.get("/v1/audit", dependencies=[Depends(_elev)])\n    def audit_list', UNREADABLE),
    "E3 Depends imported from another module": (
        S, 'from .common import DistError, Forbidden, NotFound, Principal, parse_traceparent\n',
        'from .common import DistError, Forbidden, NotFound, Principal, parse_traceparent\n'
        'from .common import Principal as Depends\n', UNREADABLE),
    "E4 app-wide dependency": (
        S, 'app = FastAPI(title="UAO control plane", version="0.2.0", lifespan=lifespan)',
        'app = FastAPI(title="UAO control plane", version="0.2.0", lifespan=lifespan, dependencies=[Depends(_elev)])',
        UNREADABLE),
}


def main() -> int:
    bad = 0
    for name, (path, old, new, marker) in MUTATIONS.items():
        p = pathlib.Path(path)
        orig = p.read_text(encoding="utf-8")
        if orig.count(old) != 1:
            print(f"{name}: SETUP ERROR (pattern found {orig.count(old)} times)")
            bad += 1
            continue
        p.write_text(orig.replace(old, new), encoding="utf-8")
        try:
            r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-x",
                                "tests/test_personas.py"], capture_output=True, text=True)
        finally:
            p.write_text(orig, encoding="utf-8")
        out = r.stdout + r.stderr
        hit = next((l.strip() for l in out.splitlines() if marker in l and ("E " in l or "raise" in l or
                                                                           "ERROR" in l)), "")
        if r.returncode and marker in out:
            print(f"{name}: CAUGHT ({marker}) {hit[:150]}")
        else:
            bad += 1
            print(f"{name}: {'UNEXPECTED rc=' + str(r.returncode) if r.returncode else 'NOT CAUGHT'}")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
