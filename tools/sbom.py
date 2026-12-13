#!/usr/bin/env python3
"""Generate a CycloneDX 1.5 JSON SBOM for the installed UAO runtime closure.

The component list is the transitive closure of the requirements in
``requirements.txt`` (plus optional extras given with ``--extra``) resolved
against the *installed* distributions of the running interpreter, so the SBOM
describes exactly what was tested in that environment. Each component carries
name, version, purl, declared license and a SHA-256 over the distribution's
RECORD file (a stable fingerprint of the installed files).

    python tools/sbom.py --out sbom.cdx.json
    python tools/sbom.py --check sbom.cdx.json   # every top-level requirement present

Standard library only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import uuid
from datetime import datetime, timezone
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_NAME = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)(\[[^\]]*\])?")


def canon(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _requested(extras: list[str]) -> list[tuple[str, tuple[str, ...]]]:
    out = []
    for line in (ROOT / "requirements.txt").read_text().splitlines() + extras:
        line = line.split("#", 1)[0].strip()
        m = _NAME.match(line)
        if m:
            ex = tuple(x.strip() for x in (m.group(2) or "[]")[1:-1].split(",") if x.strip())
            out.append((m.group(1), ex))
    return out


def top_level_requirements(extras: list[str]) -> list[str]:
    return [n for n, _ in _requested(extras)]


def _deps(dist: metadata.Distribution, extras: tuple[str, ...]) -> list[tuple[str, tuple[str, ...]]]:
    """Runtime dependencies of ``dist`` including those of the requested extras.

    Markers are evaluated with ``packaging`` for the running interpreter; when
    ``packaging`` is not installed, extra-only requirements are skipped unless
    the extra was requested and other markers are treated as true (superset).
    """
    try:
        from packaging.markers import Marker  # type: ignore
    except Exception:  # pragma: no cover
        Marker = None  # type: ignore
    out = []
    for req in dist.requires or []:
        spec, _, marker = req.partition(";")
        if marker.strip():
            if Marker is not None:
                envs = [{"extra": e} for e in extras] or [{"extra": ""}]
                try:
                    if not any(Marker(marker).evaluate(env) for env in envs):
                        continue
                except Exception:
                    pass
            elif "extra" in marker and not any(f'"{e}"' in marker or f"'{e}'" in marker for e in extras):
                continue
        m = _NAME.match(spec)
        if m:
            ex = tuple(x.strip() for x in (m.group(2) or "[]")[1:-1].split(",") if x.strip())
            out.append((m.group(1), ex))
    return out


def closure(requested: list[tuple[str, tuple[str, ...]]]) -> dict[str, metadata.Distribution]:
    found: dict[str, metadata.Distribution] = {}
    done: set[tuple[str, tuple[str, ...]]] = set()
    stack = list(requested)
    while stack:
        name, extras = stack.pop()
        key = (canon(name), tuple(sorted(extras)))
        if key in done:
            continue
        done.add(key)
        try:
            dist = metadata.distribution(name)
        except metadata.PackageNotFoundError:
            continue
        found[canon(name)] = dist
        stack.extend(_deps(dist, extras))
    return found


def _license(dist: metadata.Distribution) -> list[dict]:
    md = dist.metadata
    expr = md.get("License-Expression")
    if expr:
        return [{"expression": expr}]
    lic = (md.get("License") or "").strip()
    if lic and len(lic) < 120 and "\n" not in lic:
        return [{"license": {"name": lic}}]
    classifiers = [c.split("::")[-1].strip() for c in md.get_all("Classifier") or [] if c.startswith("License ::")]
    return [{"license": {"name": c}} for c in classifiers[:3]]


def _record_hash(dist: metadata.Distribution) -> str | None:
    try:
        text = dist.read_text("RECORD")
    except Exception:
        text = None
    return hashlib.sha256(text.encode()).hexdigest() if text else None


def build(extras: list[str]) -> dict:
    top = top_level_requirements(extras)
    comps = []
    for key, dist in sorted(closure(_requested(extras)).items()):
        name = dist.metadata["Name"]
        version = dist.version
        comp = {"type": "library", "bom-ref": f"pkg:pypi/{canon(name)}@{version}", "name": name,
                "version": version, "purl": f"pkg:pypi/{canon(name)}@{version}"}
        lic = _license(dist)
        if lic:
            comp["licenses"] = lic
        h = _record_hash(dist)
        if h:
            comp["hashes"] = [{"alg": "SHA-256", "content": h}]
            comp["properties"] = [{"name": "uao:hash-scope", "value": "installed RECORD file"}]
        comps.append(comp)
    project = {"type": "application", "bom-ref": "uao", "name": "universal-adaptive-orchestrator",
               "version": _project_version()}
    return {
        "bomFormat": "CycloneDX", "specVersion": "1.5", "serialNumber": f"urn:uuid:{uuid.uuid4()}", "version": 1,
        "metadata": {"timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                     "tools": [{"name": "tools/sbom.py"}], "component": project,
                     "properties": [{"name": "uao:python", "value": sys.version.split()[0]},
                                    {"name": "uao:top-level", "value": ",".join(top)}]},
        "components": comps,
        "dependencies": [{"ref": "uao", "dependsOn": [f"pkg:pypi/{canon(n)}@{metadata.version(n)}"
                                                      for n in top if _installed(n)]}],
    }


def _installed(name: str) -> bool:
    try:
        metadata.version(name)
        return True
    except metadata.PackageNotFoundError:
        return False


def _project_version() -> str:
    m = re.search(r'^version\s*=\s*"([^"]+)"', (ROOT / "pyproject.toml").read_text(), re.M)
    return m.group(1) if m else "0"


def check(path: Path, extras: list[str]) -> list[str]:
    bom = json.loads(path.read_text())
    problems = []
    if bom.get("bomFormat") != "CycloneDX" or bom.get("specVersion") != "1.5":
        problems.append("not a CycloneDX 1.5 document")
    names = {canon(c["name"]) for c in bom.get("components", [])}
    for req in top_level_requirements(extras):
        if canon(req) not in names:
            problems.append(f"requirement missing from SBOM: {req}")
    for c in bom.get("components", []):
        if not c.get("version") or not c.get("purl"):
            problems.append(f"component without version/purl: {c.get('name')}")
    return problems


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=None)
    ap.add_argument("--check", default=None, metavar="SBOM")
    ap.add_argument("--extra", action="append", default=[], help="additional top-level distribution")
    args = ap.parse_args(argv)
    if args.check:
        problems = check(Path(args.check), args.extra)
        for p in problems:
            print("PROBLEM:", p)
        print("sbom ok" if not problems else f"{len(problems)} problem(s)")
        return 1 if problems else 0
    bom = build(args.extra)
    text = json.dumps(bom, indent=2, sort_keys=False) + "\n"
    if args.out:
        Path(args.out).write_text(text)
        print(f"wrote {args.out} ({len(bom['components'])} components)")
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
