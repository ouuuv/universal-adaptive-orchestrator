"""Evaluation suite (UAO-P11-009): benchmark cases, quality metrics, replay evidence.

Beyond "the suites pass", these tests check that the metrics *discriminate*: a wrong implementation, a
non-deterministic one, a slow one and a validator that accepts everything must each be caught.
"""

from __future__ import annotations

import copy
import json
import random
import sys
from pathlib import Path

import jsonschema
import pytest

from uao import evaluation as ev
from uao.config import Settings
from uao.connectors import builtin as builtin_mod
from uao.models import CapabilityManifest
from uao.seed import BUILTIN_MANIFESTS

ROOT = Path(__file__).resolve().parents[1]
SUITES = ROOT / "evaluation" / "suites"
BUILTIN = {m["capability_id"]: m for m in BUILTIN_MANIFESTS}
BUILTIN_SUITES = {
    "builtin-text-normalizer.yaml": "uao.builtin.text-normalizer",
    "builtin-word-counter.yaml": "uao.builtin.word-counter",
    "builtin-json-validator.yaml": "uao.builtin.json-validator",
    "builtin-failure-semantics.yaml": "uao.builtin.failing-tool",
}


@pytest.fixture()
def settings(tmp_path: Path) -> Settings:
    s = Settings(db_path=tmp_path / "e.db", store_root=tmp_path / "store")
    s.ensure_dirs()
    return s


def _manifest(capability_id: str, **overrides) -> CapabilityManifest:
    data = {k: v for k, v in copy.deepcopy(BUILTIN[capability_id]).items() if v is not None}
    data.update(overrides)
    return CapabilityManifest.model_validate(data)


def _run(name: str, settings: Settings, manifest: CapabilityManifest | None = None, **kw):
    suite = ev.load_suite(SUITES / name)
    return ev.run_suite(suite, manifest or _manifest(BUILTIN_SUITES[name]), settings, **kw)


# ------------------------------------------------------------------ suites and schema
def test_every_suite_file_is_schema_valid_and_has_unique_case_ids():
    files = sorted(SUITES.glob("*.yaml"))
    assert len(files) >= 5
    total = 0
    for f in files:
        suite = ev.load_suite(f)
        total += len(suite["cases"])
        assert suite["acceptance"], f"{f.name} declares no acceptance thresholds"
    assert total >= 20


def test_suite_schema_rejects_unknown_check_and_extra_fields(tmp_path):
    bad = tmp_path / "bad.yaml"
    bad.write_text("schema: uao-eval-suite/1\nsuite_id: x\nversion: 1.0.0\ncapability_id: a.b.c\n"
                   "description: d\ncases:\n  - {id: c1, operation: o, input: {}, checks: [{type: vibes}]}\n")
    with pytest.raises(jsonschema.ValidationError):
        ev.load_suite(bad)
    bad.write_text("schema: uao-eval-suite/1\nsuite_id: x\nversion: 1.0.0\ncapability_id: a.b.c\n"
                   "description: d\nsurprise: 1\ncases:\n  - {id: c1, operation: o, input: {}, "
                   "checks: [{type: output_schema}]}\n")
    with pytest.raises(jsonschema.ValidationError):
        ev.load_suite(bad)


def test_duplicate_case_ids_are_rejected(tmp_path):
    dup = tmp_path / "dup.yaml"
    case = "  - {id: same, operation: o, input: {}, checks: [{type: output_schema}]}\n"
    dup.write_text("schema: uao-eval-suite/1\nsuite_id: x\nversion: 1.0.0\ncapability_id: a.b.c\n"
                   "description: d\ncases:\n" + case + case)
    with pytest.raises(ValueError, match="duplicate case ids"):
        ev.load_suite(dup)


def test_missing_suite_schema_fails_closed(tmp_path):
    with pytest.raises(FileNotFoundError):
        ev.load_suite(SUITES / "builtin-word-counter.yaml", schema_dir=tmp_path)


def test_suite_capability_mismatch_is_refused(settings):
    with pytest.raises(ValueError, match="suite targets"):
        _run("builtin-word-counter.yaml", settings, _manifest("uao.builtin.uppercase"))


# ------------------------------------------------------------------ the reference capabilities pass
@pytest.mark.parametrize("name", sorted(BUILTIN_SUITES))
def test_builtin_suite_passes_with_full_metrics(name, settings):
    report = _run(name, settings)
    m = report["metrics"]
    assert report["verdict"]["result"] == "PASS", report["verdict"]
    assert m["pass_rate"] == 1.0 and m["weighted_score"] == 1.0 and m["consistency_rate"] == 1.0
    assert m["attempts"] == m["cases"] * report["environment"]["repeats"]
    assert m["latency_ms"]["p50"] is not None and m["latency_ms"]["p95"] >= m["latency_ms"]["p50"]
    assert report["review"]["status"] == "PENDING_INDEPENDENT_REVIEW"
    assert report["result_digest"] == ev.result_digest(report)


def test_expected_failures_are_measured_as_error_categories(settings):
    m = _run("builtin-failure-semantics.yaml", settings)["metrics"]
    assert m["non_success_rate"] == 1.0
    assert m["error_categories"] == {"TRANSIENT_UNAVAILABLE": 3, "UNSUPPORTED_OPERATION": 3}


@pytest.mark.parametrize("suite,manifest,tool,protocol", [
    ("process-echo.yaml", "process-echo.yaml", "echo_tool.py", "process-json-stdio"),
    ("mcp-echo.yaml", "mcp-echo.yaml", "mcp_server.py", "mcp"),
])
def test_external_protocol_suites_run_a_real_subprocess(suite, manifest, tool, protocol, settings, monkeypatch):
    monkeypatch.chdir(ROOT)
    data = ev.yaml.safe_load((ROOT / "examples/capabilities" / manifest).read_text())
    data["entrypoint"]["command"] = [sys.executable, str(ROOT / "examples/tools" / tool)]
    report = ev.run_suite(ev.load_suite(SUITES / suite), CapabilityManifest.model_validate(data), settings)
    assert report["verdict"]["result"] == "PASS", report["verdict"]
    assert report["capability"]["protocol"] == protocol


# ------------------------------------------------------------------ discrimination (mutation tests)
def test_wrong_implementation_is_caught(settings):
    """Point the normalizer manifest at the uppercase implementation: the suite must fail it."""
    wrong = _manifest("uao.builtin.text-normalizer", entrypoint={"builtin": "uao.builtin.uppercase"})
    report = _run("builtin-text-normalizer.yaml", settings, wrong)
    assert report["verdict"]["result"] == "FAIL"
    assert report["metrics"]["pass_rate"] <= 0.2
    assert report["metrics"]["check_pass_rate"]["output_schema"] == 0.0


def test_accept_everything_validator_is_caught_and_weighted(settings, monkeypatch):
    monkeypatch.setitem(builtin_mod.BUILTINS, "uao.builtin.json-validator",
                        {"validate": lambda payload: {"valid": True, "errors": []}})
    report = _run("builtin-json-validator.yaml", settings)
    m = report["metrics"]
    assert report["verdict"]["result"] == "FAIL"
    assert m["tag_pass_rate"]["reject"] == 0.0 and m["tag_pass_rate"]["accept"] == 1.0
    # the five false accepts (three invalid documents, since review F12 an invalid schema, and since the PR #49
    # review follow-up an unresolvable $ref) carry weight 2 each: weighted score 2/12 is below the pass rate 2/7
    assert m["pass_rate"] == pytest.approx(2 / 7) and m["weighted_score"] == pytest.approx(2 / 12)


def test_off_by_one_counter_is_caught(settings, monkeypatch):
    original = builtin_mod.BUILTINS["uao.builtin.word-counter"]["count"]
    monkeypatch.setitem(builtin_mod.BUILTINS, "uao.builtin.word-counter",
                        {"count": lambda p: {**original(p), "words": original(p)["words"] + 1}})
    assert _run("builtin-word-counter.yaml", settings)["metrics"]["pass_rate"] == 0.0


def test_non_determinism_is_caught_by_consistency(settings, monkeypatch):
    rng = random.Random(7)
    original = builtin_mod.BUILTINS["uao.builtin.word-counter"]["count"]
    monkeypatch.setitem(builtin_mod.BUILTINS, "uao.builtin.word-counter",
                        {"count": lambda p: {**original(p), "nonce": rng.random()}})
    report = _run("builtin-word-counter.yaml", settings)
    assert report["metrics"]["pass_rate"] == 1.0  # each check still passes ...
    assert report["metrics"]["consistency_rate"] == 0.0  # ... but outputs differ between repeats
    assert report["verdict"]["result"] == "FAIL" and "consistency_rate" in report["verdict"]["reasons"][0]


def test_crashing_capability_is_a_measured_failure_not_a_harness_crash(settings, monkeypatch):
    def boom(_):
        raise ZeroDivisionError("bug")
    monkeypatch.setitem(builtin_mod.BUILTINS, "uao.builtin.word-counter", {"count": boom})
    m = _run("builtin-word-counter.yaml", settings)["metrics"]
    assert m["pass_rate"] == 0.0 and m["non_success_rate"] == 1.0
    assert m["error_categories"] == {"HARNESS_EXCEPTION": m["attempts"]}


def test_latency_threshold_and_latency_check(settings, tmp_path):
    suite = tmp_path / "slow.yaml"
    suite.write_text("schema: uao-eval-suite/1\nsuite_id: slow\nversion: 1.0.0\n"
                     "capability_id: uao.builtin.slow-tool\ndescription: latency\nrepeats: 2\n"
                     "acceptance: {min_pass_rate: 0.5, max_p95_latency_ms: 20}\ncases:\n"
                     "  - {id: s, operation: sleep, input: {seconds: 0.05}, "
                     "checks: [{type: max_latency_ms, value: 20}, {type: number_close, path: slept, "
                     "value: 0.05, tolerance: 0.0001}]}\n")
    report = ev.run_suite(ev.load_suite(suite), _manifest("uao.builtin.slow-tool"), settings)
    assert report["metrics"]["check_pass_rate"] == {"max_latency_ms": 0.0, "number_close": 1.0}
    assert report["verdict"]["result"] == "FAIL" and "p95" in report["verdict"]["reasons"][-1]


# ------------------------------------------------------------------ replay evidence
def test_replay_reproduces_the_digest_and_detects_a_change(settings, monkeypatch):
    first = _run("builtin-text-normalizer.yaml", settings)
    second = _run("builtin-text-normalizer.yaml", settings)
    same = ev.compare_reports(first, second)
    assert same["same"] and same["differences"] == [] and first["result_digest"] == second["result_digest"]

    original = builtin_mod.BUILTINS["uao.builtin.text-normalizer"]["normalize"]
    monkeypatch.setitem(builtin_mod.BUILTINS, "uao.builtin.text-normalizer",
                        {"normalize": lambda p: {**original(p), "normalized_text": original(p)["normalized_text"] + "."}})
    changed = ev.compare_reports(first, _run("builtin-text-normalizer.yaml", settings))
    assert not changed["same"] and len(changed["differences"]) >= 7


def test_digest_covers_suite_and_manifest(settings):
    report = _run("builtin-word-counter.yaml", settings)
    for key in ("suite", "capability"):
        tampered = copy.deepcopy(report)
        tampered[key]["sha256" if key == "suite" else "manifest_sha256"] = "0" * 64
        assert ev.result_digest(tampered) != report["result_digest"]
        assert not ev.compare_reports(report, {**tampered, "result_digest": ev.result_digest(tampered)})["same"]


def test_percentile_nearest_rank():
    assert ev.percentile([], 95) is None
    assert ev.percentile([5.0], 50) == 5.0
    data = [float(i) for i in range(1, 101)]
    assert ev.percentile(data, 50) == 50.0 and ev.percentile(data, 95) == 95.0 and ev.percentile(data, 100) == 100.0


def test_cli_run_and_compare_exit_codes(tmp_path, monkeypatch):
    a, b = tmp_path / "a.json", tmp_path / "b.json"
    args = ["run", "--suite", str(SUITES / "builtin-word-counter.yaml"),
            "--manifest", "builtin:uao.builtin.word-counter"]
    assert ev.main(args + ["--out", str(a)]) == 0
    assert ev.main(args + ["--out", str(b)]) == 0
    assert ev.main(["compare", str(a), str(b)]) == 0
    doc = json.loads(b.read_text())
    doc["cases"][0]["output_sha256"] = ["f" * 64]
    doc["result_digest"] = ev.result_digest(doc)
    b.write_text(json.dumps(doc))
    assert ev.main(["compare", str(a), str(b)]) == 1


def test_suites_reproduce_the_pinned_baseline_digests(tmp_path, monkeypatch):
    """Replay against the committed baseline: every CI Python version must reproduce the same digests."""
    sys.path.insert(0, str(ROOT / "tools"))
    import eval_suite

    monkeypatch.chdir(ROOT)
    monkeypatch.setattr(sys, "argv", ["eval_suite.py", "--out", str(tmp_path)])
    assert eval_suite.main() == 0
    summary = json.loads((tmp_path / "summary.json").read_text())
    pinned = json.loads((ROOT / "evaluation" / "baseline_digests.json").read_text())["digests"]
    assert {r["suite"]: r["result_digest"] for r in summary["suites"]} == pinned
