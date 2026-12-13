"""Integrity of the original architecture package and the roadmap registry.

Work IDs: UAO-P01-007, UAO-P00-004. These tests guard mandate A-3/A-5:
the original ZIP is stored byte-for-byte, the baseline roadmap is never
edited, and the active roadmap keeps every baseline Work ID and is acyclic.
"""
from __future__ import annotations

import csv
import hashlib
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ZIP = ROOT / "spec" / "baseline" / "UAO_Architecture_Package_v0.1.0.zip"
EXPECTED = "b18175a25d6bb08547284a8031d73bed61e522b04c9cf789a5a561c452d9f2f2"
UNPACKED = ROOT / "spec" / "baseline" / "unpacked" / "UAO_Architecture_Package_v0.1.0"

sys.path.insert(0, str(ROOT / "tools"))
from roadmap_audit import audit  # noqa: E402


def test_original_zip_hash():
    assert hashlib.sha256(ZIP.read_bytes()).hexdigest() == EXPECTED


def test_zip_has_17_files_and_unpacked_copy_matches():
    with zipfile.ZipFile(ZIP) as zf:
        names = [n for n in zf.namelist() if not n.endswith("/")]
        assert len(names) == 17
        for name in names:
            assert (UNPACKED.parent / name).read_bytes() == zf.read(name), name


def test_baseline_roadmap_identical_to_package():
    assert (ROOT / "roadmap" / "ROADMAP.csv").read_bytes() == (UNPACKED / "ROADMAP.csv").read_bytes()


def test_baseline_roadmap_audit_reports_known_cycles():
    rep = audit(ROOT / "roadmap" / "ROADMAP.csv")
    assert rep["rows"] == 119 and rep["phase_count"] == 14
    assert rep["duplicate_ids"] == [] and rep["missing_dependencies"] == []
    assert sorted(map(tuple, rep["cycles_scc"])) == [
        ("UAO-P04-002", "UAO-P08-005"),
        ("UAO-P04-009", "UAO-P08-003"),
        ("UAO-P07-006", "UAO-P11-009"),
    ]


def test_active_roadmap_up_to_date_superset_and_acyclic():
    proc = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "build_active_roadmap.py"), "--check"],
        capture_output=True, text=True,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    base_ids = {r["work_id"] for r in csv.DictReader(
        (ROOT / "roadmap" / "ROADMAP.csv").read_text(encoding="utf-8-sig").splitlines())}
    rows = list(csv.DictReader((ROOT / "roadmap" / "ROADMAP.active.csv").read_text(encoding="utf-8").splitlines()))
    active_ids = [r["work_id"] for r in rows]
    assert len(active_ids) == len(set(active_ids))
    assert base_ids <= set(active_ids)
    # baseline dependencies are preserved verbatim in dependencies_baseline
    for r in rows:
        if r["origin"].startswith("baseline"):
            soft = set(filter(None, r["soft_dependencies"].split(";")))
            active = set(filter(None, r["dependencies_active"].split(";")))
            base = set(filter(None, r["dependencies_baseline"].split(";")))
            assert active | soft == base
    rep = audit_active(rows)
    assert rep == []


def audit_active(rows):
    from roadmap_audit import tarjan
    graph = {r["work_id"]: [d for d in r["dependencies_active"].split(";") if d] for r in rows}
    return tarjan(graph)


def test_traceability_matrix_current_and_paths_exist():
    proc = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "build_traceability.py"), "--check"],
        capture_output=True, text=True,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
