#!/usr/bin/env python3
"""Validate governance sources and render their Markdown views (UAO-P00-002, UAO-P01-001).

    python tools/build_governance.py           # validate and write governance/*.md
    python tools/build_governance.py --check   # validate and fail if a .md is stale

Sources are YAML; the Markdown is generated so it cannot drift. Validation fails closed:
unknown roles, more or fewer than one accountable role per decision, unknown platform roles,
escalation paths through undefined roles, personas without goals/tasks/permissions/context.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
GOV = ROOT / "governance"



def uao_source(rel: str) -> Path:
    """Path of a uao module's source file, e.g. uao_source("distributed/common.py").

    The repository's src/ copy when present; otherwise the installed package (the CI package job runs the suite
    on a repository copy without src/). find_spec("uao") locates the top-level package without executing it.
    """
    local = ROOT / "src" / "uao" / rel
    if local.is_file():
        return local
    import importlib.util

    spec = importlib.util.find_spec("uao")
    if spec is None or not spec.submodule_search_locations:
        raise GovernanceError(f"uao source {rel} not found: no src/ and no installed uao package")
    path = Path(next(iter(spec.submodule_search_locations))) / rel
    if not path.is_file():
        raise GovernanceError(f"uao source {rel} not found at {path}")
    return path


def _platform_roles() -> set[str]:
    """ROLES from src/uao/distributed/common.py, loaded by file path.

    Importing it as `uao.distributed.common` runs the package __init__ chain (pydantic, jsonschema, ...), so the
    tool failed wherever only PyYAML is installed (the reported 'jsonschema' error). common.py itself uses the
    standard library only; the ROLES literal is read with ast, without executing any code.
    """
    import ast

    tree = ast.parse(uao_source("distributed/common.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "ROLES" for t in node.targets):
            return set(ast.literal_eval(node.value))
    raise GovernanceError("ROLES not found in uao/distributed/common.py")


RACI_KEYS = ("A", "R", "C", "I")


class GovernanceError(ValueError):
    pass


PLATFORM_ROLES = _platform_roles()


def validate_matrix(doc: dict) -> list[str]:
    errors: list[str] = []
    if doc.get("schema") != "uao-responsibility-matrix/1":
        errors.append("schema must be uao-responsibility-matrix/1")
    roles = doc.get("roles") or {}
    for rid, r in roles.items():
        unknown = sorted(set(r.get("platform_roles") or []) - PLATFORM_ROLES)
        if unknown:
            errors.append(f"role {rid}: unknown platform roles {unknown}")
        if not r.get("title"):
            errors.append(f"role {rid}: no title")
        h = r.get("holder_until_assigned")
        if r.get("holder") is None and h is not None and h not in roles:
            errors.append(f"role {rid}: holder_until_assigned {h!r} is not a role")
    seen = set()
    for d in doc.get("decisions") or []:
        area = d.get("area", "?")
        if area in seen:
            errors.append(f"decision {area}: duplicate area")
        seen.add(area)
        if not isinstance(d.get("A"), str):
            errors.append(f"decision {area}: exactly one accountable role (A) is required")
        for key in RACI_KEYS:
            vals = ([d.get("A")] if isinstance(d.get("A"), str) else []) if key == "A" else (d.get(key) or [])
            for v in vals:
                if not isinstance(v, str) or v not in roles:
                    errors.append(f"decision {area}: {key} references undefined role {v!r}")
        if not d.get("R"):
            errors.append(f"decision {area}: no responsible role (R)")
        if not d.get("record"):
            errors.append(f"decision {area}: no record location")
    for e in doc.get("escalation") or []:
        if len(e.get("path") or []) < 2:
            errors.append(f"escalation {e.get('id')}: path needs at least two levels")
        for v in e.get("path") or []:
            if v not in roles:
                errors.append(f"escalation {e.get('id')}: undefined role {v!r}")
        if not e.get("time_limit"):
            errors.append(f"escalation {e.get('id')}: no time limit")
    if not doc.get("decisions"):
        errors.append("no decisions")
    if not doc.get("escalation"):
        errors.append("no escalation paths")
    return errors


def _who(roles: dict, rid: str) -> str:
    r = roles[rid]
    if r.get("holder"):
        return f"{r['title']} ({r['holder']})"
    h = r.get("holder_until_assigned")
    if h:
        return f"{r['title']} (غير معيّن؛ يشغله مؤقتاً: {roles[h]['title']})"
    return f"{r['title']} (**غير معيّن — لا يوجد بديل؛ القرار متوقف حتى التعيين**)"


def render_matrix(doc: dict) -> str:
    roles = doc["roles"]
    t = lambda rid: roles[rid]["title"]  # noqa: E731
    out = [
        "# مصفوفة المسؤوليات ومسارات التصعيد (UAO-P00-002)", "",
        f"> مولّدة من `governance/responsibility_matrix.yaml` بواسطة `tools/build_governance.py`؛ لا تُحرَّر يدوياً.",
        f"> **الحالة: {doc['status']}** — مسودة تنتظر اعتماد مالك المشروع؛ لا تُعد معتمدة قبل تسجيل القرار في `roadmap/decisions/`.",
        "", "R = منفذ، A = صاحب القرار (واحد فقط)، C = يُستشار، I = يُبلَّغ.", "",
        "## الأدوار وشاغلوها", "", "| الدور | الشاغل | أدوار المنصة | قيود |", "|---|---|---|---|"]
    for rid, r in roles.items():
        holder = r.get("holder") or (f"غير معيّن؛ يشغله مؤقتاً: {roles[r['holder_until_assigned']]['title']}"
                                     if r.get("holder_until_assigned") else "**غير معيّن — لا بديل**")
        out.append(f"| {r['title']} | {holder} | "
                   f"{', '.join(f'`{p}`' for p in r.get('platform_roles') or []) or '-'} | {r.get('limits', '-')} |")
    out += ["", "## مصفوفة القرارات", "", "| القرار | A | R | C | I | السجل |", "|---|---|---|---|---|---|"]
    for d in doc["decisions"]:
        out.append(f"| {d['title']} | **{t(d['A'])}** | {', '.join(map(t, d['R']))} | {', '.join(map(t, d.get('C') or [])) or '-'} | "
                   f"{', '.join(map(t, d.get('I') or [])) or '-'} | {d['record']}{' — ' + d['note'] if d.get('note') else ''} |")
    out += ["", "## مسارات التصعيد", "", "| المعرف | المحفز | المسار | المهلة |", "|---|---|---|---|"]
    for e in doc["escalation"]:
        out.append(f"| {e['id']} | {e['trigger']} | {' ← '.join(map(t, e['path']))} | {e['time_limit']} |")
    out += ["", "## فصل المهام", ""] + [f"- {s}" for s in doc.get("separation_of_duties") or []]
    gaps = [rid for rid, r in roles.items() if not r.get("holder")]
    out += ["", "## فجوات معلنة", "",
            "الأدوار التالية بلا شاغل مسمى؛ لا تُخترع أسماء:", ""] + [f"- {_who(roles, rid)}" for rid in gaps]
    questions = doc.get("open_questions") or []
    if questions:
        out += ["", "## أسئلة مفتوحة للمالك", ""]
        out += [f"- **{q['id']}**: {q['question']} — الأثر: {q['impact']}" for q in questions]
    return "\n".join(out) + "\n"


PERSONA_KEYS = ("id", "role", "goals", "tasks", "permissions", "context", "information_needs", "risks",
                "success_metrics")


def validate_personas(doc: dict, matrix: dict | None = None) -> list[str]:
    errors: list[str] = []
    if doc.get("schema") != "uao-personas/1":
        errors.append("schema must be uao-personas/1")
    ids = set()
    for p in doc.get("personas") or []:
        pid = p.get("id", "?")
        if pid in ids:
            errors.append(f"persona {pid}: duplicate id")
        ids.add(pid)
        for k in PERSONA_KEYS:
            if not p.get(k):
                errors.append(f"persona {pid}: missing {k}")
        perms = p.get("permissions") or {}
        unknown = sorted(set(perms.get("platform_roles") or []) - PLATFORM_ROLES)
        if unknown:
            errors.append(f"persona {pid}: unknown platform roles {unknown}")
        if not perms.get("denied"):
            errors.append(f"persona {pid}: permissions.denied must list what the persona may NOT do")
        if matrix is not None and p.get("governance_role") and p["governance_role"] not in matrix.get("roles", {}):
            errors.append(f"persona {pid}: governance_role {p['governance_role']!r} not in the responsibility matrix")
        for k in ("goals", "tasks"):
            if len(p.get(k) or []) > 5:
                errors.append(f"persona {pid}: {k} must be concise (at most 5)")
    if len(ids) < 3:
        errors.append("at least three personas are required")
    return errors


def render_personas(doc: dict) -> str:
    out = ["# شخصيات الاستخدام (UAO-P01-001)", "",
           "> مولّدة من `governance/personas.yaml` بواسطة `tools/build_governance.py`؛ لا تُحرَّر يدوياً.",
           f"> **الحالة: {doc['status']}** — مسودة تنتظر اعتماد مالك المنتج/المشروع.", ""]
    for p in doc["personas"]:
        perms = p["permissions"]
        out += [f"## {p['name']} (`{p['id']}`)", "", f"**الدور:** {p['role']}  ", f"**سياق الاستخدام:** {p['context']}", "",
                "**الأهداف:** " + "؛ ".join(p["goals"]), "", "**المهام:** " + "؛ ".join(p["tasks"]), "",
                "**الصلاحيات:** أدوار المنصة " + (", ".join(f"`{r}`" for r in perms.get("platform_roles") or []) or "لا شيء")
                + (" — " + perms["allowed"] if perms.get("allowed") else ""), "",
                "**ممنوع عليه:** " + "؛ ".join(perms["denied"]), "",
                "**المعلومات التي يحتاجها:** " + "؛ ".join(p["information_needs"]), "",
                "**حالات الموافقة:** " + ("؛ ".join(p.get("approvals") or []) or "لا شيء"), "",
                "**المخاطر:** " + "؛ ".join(p["risks"]), "",
                "**مؤشرات النجاح:** " + "؛ ".join(p["success_metrics"]), ""]
    if doc.get("gaps"):
        out += ["## فجوات بين الميثاق والشيفرة", ""] + [f"- **{k}:** {v}" for k, v in doc["gaps"].items()] + [""]
    return "\n".join(out)


def build(check: bool) -> int:
    targets = []
    matrix = None
    mp = GOV / "responsibility_matrix.yaml"
    if mp.exists():
        matrix = yaml.safe_load(mp.read_text(encoding="utf-8"))
        errs = validate_matrix(matrix)
        if errs:
            print("\n".join(f"ERROR {e}" for e in errs), file=sys.stderr)
            return 1
        targets.append((GOV / "RESPONSIBILITY_MATRIX.md", render_matrix(matrix)))
    pp = GOV / "personas.yaml"
    if pp.exists():
        personas = yaml.safe_load(pp.read_text(encoding="utf-8"))
        errs = validate_personas(personas, matrix)
        if errs:
            print("\n".join(f"ERROR {e}" for e in errs), file=sys.stderr)
            return 1
        targets.append((GOV / "PERSONAS.md", render_personas(personas)))
    stale = []
    for path, text in targets:
        if check:
            if not path.exists() or path.read_text(encoding="utf-8") != text:
                stale.append(path.name)
        else:
            path.write_text(text, encoding="utf-8")
            print(f"wrote {path.relative_to(ROOT)}")
    if stale:
        print(f"stale (run tools/build_governance.py): {stale}", file=sys.stderr)
        return 1
    if check:
        print("governance views up to date")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    sys.exit(build(ap.parse_args().check))
