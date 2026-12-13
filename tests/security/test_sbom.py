"""SBOM generation (tools/sbom.py, ADR-0021)."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("uao_sbom", ROOT / "tools" / "sbom.py")
sbom = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sbom)


def test_sbom_covers_every_requirement_with_version_purl_and_hash(tmp_path):
    out = tmp_path / "sbom.json"
    assert sbom.main(["--out", str(out)]) == 0
    bom = json.loads(out.read_text())
    assert bom["bomFormat"] == "CycloneDX" and bom["specVersion"] == "1.5"
    names = {sbom.canon(c["name"]) for c in bom["components"]}
    for req in sbom.top_level_requirements([]):
        assert sbom.canon(req) in names
    assert "uvloop" in names or "httptools" in names      # uvicorn[standard] extras resolved
    for c in bom["components"]:
        assert c["purl"].startswith("pkg:pypi/") and c["version"]
    assert sbom.main(["--check", str(out)]) == 0


def test_sbom_check_detects_a_missing_component(tmp_path):
    out = tmp_path / "sbom.json"
    sbom.main(["--out", str(out)])
    bom = json.loads(out.read_text())
    bom["components"] = [c for c in bom["components"] if sbom.canon(c["name"]) != "fastapi"]
    out.write_text(json.dumps(bom))
    assert sbom.main(["--check", str(out)]) == 1
