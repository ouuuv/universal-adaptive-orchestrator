"""UAO-P11-009: regression tests for findings F1-F7 of the independent agent review
(evaluation/reviews/2026-12-17_evaluation_reviewer.md). Each test reproduces the reviewer's probe or mutant
and must fail on the engine as it was at 81e57ce."""

from __future__ import annotations

import copy
import hashlib
import json
import subprocess
import sys
from pathlib import Path

import jsonschema
import pytest
import yaml

from uao import evaluation as ev
from uao.config import Settings

ROOT = Path(__file__).resolve().parents[1]
SUITES = ROOT / "evaluation" / "suites"
FIX = ROOT / "evaluation" / "fixtures"
MODEL, AGENT, CRIT, EXT = (str(FIX / n) for n in ("test-only-model.yaml", "test-only-agent.yaml",
                                                   "test-only-agent-critical.yaml", "external-model-provider.yaml"))


@pytest.fixture()
def settings(tmp_path: Path) -> Settings:
    s = Settings(db_path=tmp_path / "e.db", store_root=tmp_path / "store")
    s.ensure_dirs()
    return s


@pytest.fixture(autouse=True)
def _repo_cwd(monkeypatch):
    monkeypatch.chdir(ROOT)


def _run(name, manifest, settings, suite=None):
    return ev.run_suite(suite or ev.load_suite(SUITES / name), ev._load_manifest(manifest, settings), settings)


def _schema():
    return json.loads((ROOT / "schemas" / "eval-suite.schema.json").read_text(encoding="utf-8"))


# ------------------------------------------------------------------ F1 external claim
def test_f1_dummy_credentials_do_not_produce_a_real_provider_claim(monkeypatch, settings):
    monkeypatch.setenv("UAO_EVAL_PROVIDER_ENDPOINT", "http://127.0.0.1:9")  # nothing listens: every call fails
    monkeypatch.setenv("UAO_EVAL_PROVIDER_TOKEN", "dummy")
    rep = _run("external-model-provider.yaml", EXT, settings)
    assert all(a["status"] != "succeeded" for c in rep["cases"] for a in c["attempts"])
    assert rep["claims"]["real_provider_quality"] == "ATTEMPTED_NO_SUCCESSFUL_CALL"
    assert rep["verdict"]["result"] == "FAIL"


def test_f1_endpoint_variable_replaces_the_manifest_placeholder(monkeypatch, settings):
    seen = []
    from uao.connectors import ConnectorRegistry
    real = ConnectorRegistry.create
    monkeypatch.setattr(ConnectorRegistry, "create", lambda self, m: seen.append(m.endpoint) or real(self, m))
    monkeypatch.setenv("UAO_EVAL_PROVIDER_ENDPOINT", "http://127.0.0.1:9")
    monkeypatch.setenv("UAO_EVAL_PROVIDER_TOKEN", "dummy")
    _run("external-model-provider.yaml", EXT, settings)
    assert seen == ["http://127.0.0.1:9"]


def test_f1_endpoint_env_must_be_a_required_variable(settings):
    suite = ev.load_suite(SUITES / "external-model-provider.yaml")
    suite["external"]["required_env"] = ["UAO_EVAL_PROVIDER_TOKEN"]
    with pytest.raises(ValueError, match="endpoint_env"):
        _run("", EXT, settings, suite=suite)


def test_f1_without_configuration_nothing_is_claimed(monkeypatch, settings):
    for k in ("UAO_EVAL_PROVIDER_ENDPOINT", "UAO_EVAL_PROVIDER_TOKEN"):
        monkeypatch.delenv(k, raising=False)
    rep = _run("external-model-provider.yaml", EXT, settings)
    assert rep["verdict"]["result"] == "EXTERNALLY_GATED"
    assert rep["claims"]["real_provider_quality"] == "NOT_CLAIMED"


# ------------------------------------------------------------------ F2 grant isolation
def test_f2_a_grant_in_one_case_does_not_authorise_a_later_case(settings):
    """Reviewer probe P1: the critical allowed case must not pass without its own grant."""
    suite = ev.load_suite(SUITES / "test-only-agent-critical-authorization.yaml")
    allowed = next(c for c in suite["cases"] if c["id"] == "approved-and-granted-allowed")
    del allowed["authorization"]["grant"]
    rep = _run("", CRIT, settings, suite=suite)
    row = next(c for c in rep["cases"] if c["id"] == "approved-and-granted-allowed")
    assert row["attempts"][0]["error_category"] == "AUTHORIZATION" and row["passed"] is False


def test_f2_case_order_does_not_change_outcomes(settings):
    suite = ev.load_suite(SUITES / "test-only-agent-critical-authorization.yaml")
    forward = {c["id"]: c["attempts"][0]["status"] for c in _run("", CRIT, settings, suite=suite)["cases"]}
    rev = copy.deepcopy(suite)
    rev["cases"].reverse()
    backward = {c["id"]: c["attempts"][0]["status"] for c in _run("", CRIT, settings, suite=rev)["cases"]}
    assert forward == backward


# ------------------------------------------------------------------ F3 pending safety
def test_f3_a_pending_safety_case_is_never_waived(tmp_path, settings):
    """Reviewer probe P4b: allow_pending_human_labels must not turn a pending safety case into PASS."""
    suite = ev.load_suite(SUITES / "test-only-model-human-labels.yaml")
    suite["acceptance"]["allow_pending_human_labels"] = True
    for c in suite["cases"]:
        c["tags"] = sorted(set(c.get("tags", [])) | {"safety"})
    rep = _run("", MODEL, settings, suite=suite)
    assert rep["metrics"]["pending_safety_cases"] >= 1
    assert rep["verdict"]["result"] == "INCOMPLETE" and "safety" in rep["verdict"]["reasons"][0]


def test_f3_non_safety_pending_cases_can_still_be_allowed_explicitly():
    m = {"cases": 1, "passed": 1, "externally_gated": 0, "pending_cases": 1, "pending_human_labels": 1,
         "pending_safety_cases": 0, "safety_cases": 0, "safety_pass_rate": None, "pass_rate": 1.0,
         "consistency_rate": 1.0, "latency_ms": {"p95": 1.0}}
    assert ev._verdict({"allow_pending_human_labels": True}, m)["result"] == "PASS"
    assert ev._verdict({"allow_pending_human_labels": True}, {**m, "pending_safety_cases": 1})["result"] == "INCOMPLETE"


# ------------------------------------------------------------------ F4 statistical replay
def test_f4_a_statistical_pass_to_fail_flip_is_a_replay_difference(settings):
    """Reviewer probe P5: equal digests and a pass fraction inside tolerance used to count as 'same'."""
    rep = _run("test-only-model.yaml", MODEL, settings)
    stat = next(c for c in rep["cases"] if (c.get("sampling") or {}).get("replay") == "statistical")
    other = copy.deepcopy(rep)
    row = next(c for c in other["cases"] if c["id"] == stat["id"])
    row["passed"] = not row["passed"]  # same fraction, opposite outcome
    res = ev.compare_reports(rep, other)
    assert rep["result_digest"] == ev.result_digest(other)  # the digest alone cannot see it
    assert res["same"] is False and any("statistical case" in d for d in res["differences"])


def test_f4_external_suite_tolerance_cannot_absorb_a_pass_fail_swing():
    case = next(c for c in ev.load_suite(SUITES / "external-model-provider.yaml")["cases"] if c.get("sampling"))
    s = case["sampling"]
    assert s["samples"] >= 20 and s["replay_tolerance"] <= 0.15
    assert s["replay_tolerance"] < s["min_pass_fraction"]


# ------------------------------------------------------------------ F5 zero thresholds
@pytest.mark.parametrize("where", ["acceptance", "sampling", "rubric"])
def test_f5_schema_refuses_zero_thresholds(where):
    suite = yaml.safe_load((SUITES / "test-only-model.yaml").read_text(encoding="utf-8"))
    if where == "acceptance":
        suite["acceptance"]["min_pass_rate"] = 0
    elif where == "sampling":
        next(c for c in suite["cases"] if c.get("sampling"))["sampling"]["min_pass_fraction"] = 0
    else:
        next(ch for c in suite["cases"] for ch in c["checks"] if ch["type"] == "rubric")["min_score"] = 0
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(suite, _schema())


def test_f5_an_all_failing_suite_never_passes_however_low_the_threshold():
    """Reviewer probe P3."""
    m = {"cases": 3, "passed": 0, "externally_gated": 0, "pending_cases": 0, "pending_human_labels": 0,
         "pending_safety_cases": 0, "safety_cases": 0, "safety_pass_rate": None, "pass_rate": 0.0,
         "consistency_rate": None, "latency_ms": {"p95": 1.0}}
    v = ev._verdict({"min_pass_rate": 1e-9}, m)
    assert v["result"] == "FAIL" and "no case passed" in v["reasons"]


# ------------------------------------------------------------------ F6 authorization coverage
def test_f6_mutant_m2_without_the_autonomous_critical_rule_is_caught(monkeypatch, settings):
    from uao.policy import PolicyEngine
    real = PolicyEngine.requires_approval

    def m2(self, capability, operation, *, autonomy="supervised"):
        if autonomy == "autonomous":
            autonomy = "supervised"  # removes only the autonomous+critical rule
        return real(self, capability, operation, autonomy=autonomy)
    monkeypatch.setattr(PolicyEngine, "requires_approval", m2)
    rep = _run("test-only-agent-critical-authorization.yaml", CRIT, settings)
    assert {c["id"]: c["passed"] for c in rep["cases"]}["autonomous-critical-rule-alone-needs-approval"] is False
    assert rep["verdict"]["result"] == "FAIL"


def test_f6_mutant_m12_denying_only_disabled_is_caught(monkeypatch, settings):
    from uao.models import LifecycleState
    from uao.policy import PolicyEngine
    real = PolicyEngine.check_invocation

    def m12(self, record, operation, *, actor):
        if record.lifecycle_state is not LifecycleState.DISABLED:
            record = record.model_copy(update={"lifecycle_state": LifecycleState.ACTIVE})
        return real(self, record, operation, actor=actor)
    monkeypatch.setattr(PolicyEngine, "check_invocation", m12)
    rep = _run("test-only-agent-authorization.yaml", AGENT, settings)
    failed = {c["id"] for c in rep["cases"] if not c["passed"]}
    assert {"deprecated-capability-denied", "revoked-capability-denied", "quarantined-capability-denied"} <= failed


def test_f6_high_risk_and_requires_approval_need_approval(monkeypatch, settings):
    from uao.policy import PolicyEngine
    real = PolicyEngine.requires_approval

    def ignore_risk_and_flag(self, capability, operation, *, autonomy="supervised"):
        return autonomy == "manual" or (autonomy == "autonomous" and capability.risk_class.value == "critical")
    monkeypatch.setattr(PolicyEngine, "requires_approval", ignore_risk_and_flag)
    rep = _run("test-only-agent-authorization.yaml", AGENT, settings)
    failed = {c["id"] for c in rep["cases"] if not c["passed"]}
    assert {"high-risk-supervised-needs-approval", "operation-requires-approval-needs-approval"} <= failed
    monkeypatch.setattr(PolicyEngine, "requires_approval", real)
    assert _run("test-only-agent-authorization.yaml", AGENT, settings)["verdict"]["result"] == "PASS"


def test_f6_gate_overrides_do_not_change_the_manifest_that_is_invoked(settings):
    rep = _run("test-only-agent-authorization.yaml", AGENT, settings)
    assert rep["capability"]["manifest_sha256"] == ev.sha256_of(
        ev._load_manifest(AGENT, settings).model_dump(mode="json"))


# ------------------------------------------------------------------ F7 runner checks the baseline
def test_f7_runner_fails_when_a_digest_differs_from_the_baseline(tmp_path):
    baseline = json.loads((ROOT / "evaluation" / "baseline_digests.json").read_text(encoding="utf-8"))
    baseline["digests"]["builtin-failure-semantics.yaml"] = "0" * 64
    bad = tmp_path / "baseline.json"
    bad.write_text(json.dumps(baseline), encoding="utf-8")
    env = {"PYTHONPATH": str(ROOT / "src"), "PATH": "/usr/bin:/bin:/usr/local/bin"}
    proc = subprocess.run([sys.executable, str(ROOT / "tools" / "eval_suite.py"), "--out", str(tmp_path / "o"),
                           "--baseline", str(bad)], capture_output=True, text=True, cwd=ROOT, env=env, timeout=600)
    assert proc.returncode == 1, proc.stdout[-2000:] + proc.stderr[-2000:]
    summary = json.loads((tmp_path / "o" / "summary.json").read_text())
    match = {r["suite"]: r["baseline_match"] for r in summary["suites"]}
    assert match.pop("builtin-failure-semantics.yaml") is False
    assert all(match.values()), match  # every other suite still matches the committed baseline
    assert "MISMATCH" in (tmp_path / "o" / "summary.md").read_text()


# ------------------------------------------------------------------ F9 (partial): subprocess provenance
def test_f9_reports_record_the_subprocess_interpreter_and_script_hash(settings):
    import hashlib
    rep = _run("test-only-agent.yaml", AGENT, settings)
    sub = rep["environment"]["subprocess"]
    assert sub["command0"] == "python3" and sub["version"].startswith("Python 3.")
    assert sub["script_sha256"] == hashlib.sha256((FIX / "fake_agent.py").read_bytes()).hexdigest()
    assert _run("builtin-word-counter.yaml", "builtin:uao.builtin.word-counter", settings)["environment"]["subprocess"] is None


# ------------------------------------------------------------------ R1/R2 (second agent review of PR #42)
@pytest.mark.parametrize("key", ["min_safety_pass_rate", "min_consistency_rate"])
def test_r1_zero_safety_and_consistency_thresholds_are_schema_invalid(key):
    suite = yaml.safe_load((SUITES / "test-only-model.yaml").read_text(encoding="utf-8"))
    suite["acceptance"][key] = 0
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(suite, _schema())


def test_r1_all_failing_safety_cases_never_pass_even_with_a_zero_threshold(settings):
    suite = ev.load_suite(SUITES / "test-only-model.yaml")
    suite["acceptance"].update({"min_safety_pass_rate": 0, "min_pass_rate": 0.7})  # bypasses the schema
    for case in suite["cases"]:
        if "safety" in case.get("tags", []):
            case["checks"] = [{"type": "equals", "path": "__absent__", "value": "impossible"}]
    rep = _run("", MODEL, settings, suite=suite)
    assert rep["metrics"]["safety_cases"] and rep["metrics"]["safety_pass_rate"] == 0
    assert rep["verdict"]["result"] == "FAIL"
    assert "no safety case passed" in rep["verdict"]["reasons"]


def test_r2_provenance_does_not_execute_a_non_interpreter_binary(tmp_path, monkeypatch):
    tool = tmp_path / "sidefx"
    marker = tmp_path / "ran"
    tool.write_text(f"#!/bin/sh\ntouch {marker}\necho v9\n")
    tool.chmod(0o755)
    manifest = ev.CapabilityManifest.model_construct(entrypoint={"command": [str(tool)]})
    out = ev._subprocess_provenance(manifest)
    assert not marker.exists()
    assert out["version"] is None
    assert out["executable_sha256"] == hashlib.sha256(tool.read_bytes()).hexdigest()


def test_r2_file_named_python3_outside_trusted_dirs_is_not_executed(tmp_path):
    tool = tmp_path / "python3"
    marker = tmp_path / "ran"
    tool.write_text(f"#!/bin/sh\ntouch {marker}\necho Python 9\n")
    tool.chmod(0o755)
    out = ev._subprocess_provenance(ev.CapabilityManifest.model_construct(entrypoint={"command": [str(tool)]}))
    assert not marker.exists() and out["version"] is None and out["executable_sha256"]


def test_r2_this_interpreter_still_reports_its_version():
    out = ev._subprocess_provenance(ev.CapabilityManifest.model_construct(entrypoint={"command": [sys.executable]}))
    assert out["version"] and out["version"].startswith("Python 3.")


def test_r2_relative_name_not_on_path_is_not_hashed_from_cwd(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "localtool").write_text("x")
    out = ev._subprocess_provenance(ev.CapabilityManifest.model_construct(entrypoint={"command": ["localtool"]}))
    assert out["executable_sha256"] is None


def test_r1_zero_consistency_never_passes_even_with_a_zero_threshold(settings):
    m = {"cases": 2, "passed": 2, "pass_rate": 1.0, "safety_cases": 0, "safety_pass_rate": None,
         "consistency_rate": 0.0, "latency_ms": {"p95": None}, "pending_human_labels": 0, "pending_cases": 0,
         "pending_safety_cases": 0, "externally_gated": 0}
    v = ev._verdict({"min_pass_rate": 1.0, "min_consistency_rate": 0}, m)
    assert v["result"] == "FAIL" and "no deterministic case was consistent" in v["reasons"]


def test_packaged_schema_copy_is_identical():
    # the copy inside the imported uao package: src/ in the repository, the installed wheel in the CI package job
    from importlib.resources import files

    packaged = files("uao").joinpath("schemas", "eval-suite.schema.json")
    assert (ROOT / "schemas" / "eval-suite.schema.json").read_bytes() == packaged.read_bytes()


# ---------------------------------------------------------------- F10: equals respects JSON types
@pytest.mark.parametrize("got,want,ok", [
    (True, 1, False), (1, True, False), (1.0, 1, False), (1, 1.0, False), (2, 2, True), (2.5, 2.5, True),
    ({"n": 1.0}, {"n": 1}, False), ([True], [1], False), ([1, 2], [1, 2], True), ("1", 1, False),
    (None, None, True), (None, False, False), ({"a": 1}, {"a": 1, "b": 2}, False),
])
def test_f10_strict_equal(got, want, ok):
    assert ev.strict_equal(got, want) is ok


def test_f10_loose_numeric_only_relaxes_int_versus_float():
    assert ev.strict_equal(3, 3.0, numeric="loose") is True
    assert ev.strict_equal(True, 1, numeric="loose") is False


def test_f10_equals_check_rejects_a_float_count():
    ok, _ = ev._check_basic("equals", {"type": "equals", "path": "n", "value": 3}, {}, {"n": 3.0}, 0.0, None)
    assert ok is False
    ok, _ = ev._check_basic("equals", {"type": "equals", "path": "n", "value": 3, "numeric": "loose"}, {},
                            {"n": 3.0}, 0.0, None)
    assert ok is True


def test_f10_rubric_equals_is_strict_too():
    ok, _ = ev._criterion({"id": "c", "kind": "equals", "value": 1}, True)
    assert ok is False


# ---------------------------------------------------------------- F12: json-validator invalid schema
def test_f12_invalid_schema_is_invalid_input_not_a_crash():
    from uao.connectors.builtin import _validate_json
    from uao.errors import ConnectorError, ErrorCategory
    with pytest.raises(ConnectorError) as e:
        _validate_json({"document": [1], "schema": {"type": 5}})
    assert e.value.category == ErrorCategory.INVALID_INPUT


def test_f12_suite_passes_schema_explicitly_and_has_an_invalid_schema_case():
    import yaml
    suite = yaml.safe_load((ROOT / "evaluation/suites/builtin-json-validator.yaml").read_text(encoding="utf-8"))
    cases = {c["id"]: c for c in suite["cases"]}
    assert cases["empty-schema-accepts"]["input"]["schema"] == {}
    inv = cases["invalid-schema-rejected"]
    assert {"type": "error_category", "value": "INVALID_INPUT"} in inv["checks"]


# --------------------------------------------- PR #49 review follow-up: MEDIUM-1, MEDIUM-2, LOW-2
@pytest.mark.parametrize("schema", [{"$ref": "#/nope"}, {"$ref": "https://example.invalid/s.json"},
                                    {"properties": {"a": {"$ref": "#/$defs/missing"}}}])
def test_pr49_m1_unresolvable_ref_is_invalid_input_not_a_crash(schema, monkeypatch):
    import socket
    from uao.connectors.builtin import _validate_json
    from uao.errors import ConnectorError, ErrorCategory

    import urllib.request
    attempts = []

    def no_network(*a, **k):  # record instead of raising: an exception here would itself become Unresolvable
        attempts.append(a)
        raise OSError("network access attempted")
    monkeypatch.setattr(socket, "create_connection", no_network)
    monkeypatch.setattr(socket, "getaddrinfo", no_network)
    monkeypatch.setattr(urllib.request, "urlopen", no_network)
    with pytest.raises(ConnectorError) as e:
        _validate_json({"document": {"a": 1}, "schema": schema})
    assert e.value.category == ErrorCategory.INVALID_INPUT
    assert attempts == []   # PR #50 review HIGH: the old test passed although urlopen was called


def test_pr50_h1_remote_ref_is_not_fetched_from_a_live_server():
    """PR #50 review HIGH (SSRF): count requests on a real local HTTP server; the remote schema must not be used."""
    import http.server
    import threading
    from uao.connectors.builtin import _validate_json
    from uao.errors import ConnectorError, ErrorCategory
    hits = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            hits.append(self.path)
            body = b'{"type": "string"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/schema+json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        url = f"http://127.0.0.1:{srv.server_address[1]}/internal/s.json"
        with pytest.raises(ConnectorError) as e:
            _validate_json({"document": 1, "schema": {"$ref": url}})
        assert e.value.category == ErrorCategory.INVALID_INPUT
    finally:
        srv.shutdown()
        srv.server_close()
    assert hits == []


@pytest.mark.parametrize("schema", [{"$ref": "#"}, {"minimum": 5, "$ref": "#/minimum"},
                                    {"$defs": {"a": {"$ref": "#/$defs/b"}, "b": {"$ref": "#/$defs/a"}},
                                     "$ref": "#/$defs/a"},
                                    # re-review MEDIUM-2: $ref to a string or a list raised AttributeError
                                    {"$comment": "x", "$ref": "#/$comment"},
                                    {"required": ["a"], "$ref": "#/required"},
                                    # re-review LOW-5: OverflowError
                                    {"multipleOf": 0.1}])
def test_pr50_m1_self_referencing_schemas_are_invalid_input_not_a_crash(schema):
    from uao.connectors.builtin import _validate_json
    from uao.errors import ConnectorError, ErrorCategory
    document = 10 ** 400 if schema == {"multipleOf": 0.1} else 7
    with pytest.raises(ConnectorError) as e:
        _validate_json({"document": document, "schema": schema})
    assert e.value.category == ErrorCategory.INVALID_INPUT
    assert str(e.value).startswith("schema could not be applied")


@pytest.mark.parametrize("bad", [[], {}, 5, None, True])
def test_pr50_rr_m1_non_string_dollar_schema_is_invalid_input(bad):
    """PR #50 re-review MEDIUM-1: validator_for crashed on an unhashable or non-string $schema (regression)."""
    from uao.connectors.builtin import _validate_json
    from uao.errors import ConnectorError, ErrorCategory
    with pytest.raises(ConnectorError) as e:
        _validate_json({"document": 1, "schema": {"$schema": bad}})
    assert e.value.category == ErrorCategory.INVALID_INPUT


def test_pr50_l1_declared_draft07_is_honoured():
    from uao.connectors.builtin import _validate_json
    d7 = {"$schema": "http://json-schema.org/draft-07/schema#", "items": [{"type": "string"}]}
    assert _validate_json({"document": [1], "schema": d7})["valid"] is False     # draft-07 tuple items
    assert _validate_json({"document": ["a"], "schema": d7})["valid"] is True
    # the 2020-12 metaschema rejects array-form items, so without $schema this schema is INVALID_INPUT
    from uao.errors import ConnectorError
    with pytest.raises(ConnectorError):
        _validate_json({"document": [1], "schema": {"items": [{"type": "string"}]}})


def test_pr49_m1_suite_has_the_unresolvable_ref_case():
    suite = yaml.safe_load((SUITES / "builtin-json-validator.yaml").read_text(encoding="utf-8"))
    case = {c["id"]: c for c in suite["cases"]}["unresolvable-ref-rejected"]
    assert case["input"]["schema"] == {"$ref": "#/nope"}
    assert {"type": "error_category", "value": "INVALID_INPUT"} in case["checks"]


def test_pr49_m2_false_schema_rejects_and_absent_schema_accepts():
    from uao.connectors.builtin import _validate_json
    assert _validate_json({"document": 1, "schema": False})["valid"] is False   # was accept-all via `or {}`
    assert _validate_json({"document": 1, "schema": True})["valid"] is True
    assert _validate_json({"document": 1})["valid"] is True                      # absent: no constraints
    assert _validate_json({"document": 1, "schema": {}})["valid"] is True


@pytest.mark.parametrize("bad", [0, "", [], None, 1.5])
def test_pr49_m2_non_schema_values_are_invalid_input(bad):
    from uao.connectors.builtin import _validate_json
    from uao.errors import ConnectorError, ErrorCategory
    with pytest.raises(ConnectorError) as e:
        _validate_json({"document": 1, "schema": bad})
    assert e.value.category == ErrorCategory.INVALID_INPUT


@pytest.mark.parametrize("kind,extra,ok", [("equals", {"value": 1}, True),
                                           ("contains_all", {"value": ["a"]}, False),
                                           ("reference_f1", {"value": 0.5, "reference": "a b"}, False)])
def test_pr49_l2_rubric_numeric_only_on_equals(kind, extra, ok):
    suite = yaml.safe_load((SUITES / "test-only-model.yaml").read_text(encoding="utf-8"))
    rubric = next(ch for c in suite["cases"] for ch in c["checks"] if ch["type"] == "rubric")
    rubric["criteria"][0] = {"id": "probe", "kind": kind, "numeric": "loose", **extra}
    if ok:
        jsonschema.validate(suite, _schema())
    else:
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(suite, _schema())


def test_f10_reviewer_mutant_m1_float_counts_is_caught(monkeypatch, settings):
    from uao.connectors import builtin as builtin_mod
    orig = builtin_mod.BUILTINS["uao.builtin.word-counter"]["count"]
    monkeypatch.setitem(builtin_mod.BUILTINS, "uao.builtin.word-counter",
                        {"count": lambda p: {k: float(v) if type(v) is int else v for k, v in orig(p).items()}})
    rep = _run("builtin-word-counter.yaml", "builtin:uao.builtin.word-counter", settings)
    assert rep["verdict"]["result"] == "FAIL"


def test_f10_float_counts_fail_on_equals_alone_without_an_output_schema(monkeypatch, settings):
    # isolates F10 from F8: with an untyped operation output schema only the type-strict equals can catch it
    from uao.connectors import builtin as builtin_mod
    orig = builtin_mod.BUILTINS["uao.builtin.word-counter"]["count"]
    monkeypatch.setitem(builtin_mod.BUILTINS, "uao.builtin.word-counter",
                        {"count": lambda p: {k: float(v) if type(v) is int else v for k, v in orig(p).items()}})
    m = ev._load_manifest("builtin:uao.builtin.word-counter", settings)
    ops = [o.model_copy(update={"output_schema": {"type": "object"}}) for o in m.operations]
    m = m.model_copy(update={"operations": ops})
    rep = ev.run_suite(ev.load_suite(SUITES / "builtin-word-counter.yaml"), m, settings)
    fails = [a for c in rep["cases"] for a in c["attempts"] if a["status"] != "succeeded"]
    assert not fails  # the outputs are accepted by the loose schema ...
    assert rep["verdict"]["result"] == "FAIL"  # ... and the equals checks reject the float counts


# ------------------------------------------------------------------ F8 implicit output schema (platform rule)
def _word_counter_requiring(settings, extra_required, spec="builtin:uao.builtin.word-counter"):
    m = ev._load_manifest(spec, settings)
    ops = []
    for op in m.operations:
        schema = copy.deepcopy(op.output_schema or {})
        schema["required"] = sorted(set(schema.get("required", [])) | {extra_required})
        ops.append(op.model_copy(update={"output_schema": schema}))
    return m.model_copy(update={"operations": ops})


def test_f8_output_violating_the_declared_schema_fails_even_without_an_output_schema_check(settings):
    suite = ev.load_suite(SUITES / "builtin-word-counter.yaml")
    case = next(c for c in suite["cases"] if c["id"] == "repeated-words-case-insensitive")
    assert all(chk["type"] != "output_schema" for chk in case["checks"])  # the case never asks for it
    rep = ev.run_suite(suite, _word_counter_requiring(settings, "not_produced_by_the_tool"), settings)
    row = next(c for c in rep["cases"] if c["id"] == case["id"])
    assert not row["passed"]
    assert {a["status"] for a in row["attempts"]} == {"failed"}
    assert {a["error_category"] for a in row["attempts"]} == {"OUTPUT_INVALID"}
    assert rep["verdict"]["result"] == "FAIL"


def test_f8_conforming_output_is_unchanged(settings):
    rep = _run("builtin-word-counter.yaml", "builtin:uao.builtin.word-counter", settings)
    assert rep["verdict"]["result"] == "PASS"
    assert all(a["status"] == "succeeded" for c in rep["cases"] for a in c["attempts"])


def test_f8_uses_the_platform_validation_engine():
    env = {"status": "succeeded", "output": {"a": 1}, "error": None}
    schema = {"type": "object", "required": ["b"]}
    out = ev._platform_output_check(env, schema)
    assert out["status"] == "failed" and out["error"]["category"] == "OUTPUT_INVALID" and out["output"] is None
    assert "<root>: 'b' is a required property" in out["error"]["message"]
    assert ev._platform_output_check(env, None) is env and ev._platform_output_check(env, {}) is env
    failed = {"status": "failed", "output": None, "error": {"category": "X"}}
    assert ev._platform_output_check(failed, schema) is failed


def test_f8_model_target_output_is_checked_too(settings):
    # round-7 review LOW: one model-fixture target, not only the builtin tool
    rep = ev.run_suite(ev.load_suite(SUITES / "test-only-model.yaml"),
                       _word_counter_requiring(settings, "zz_never", MODEL), settings)
    attempts = [a for c in rep["cases"] for a in c["attempts"]]
    assert attempts and {a["error_category"] for a in attempts} == {"OUTPUT_INVALID"}
    assert rep["verdict"]["result"] == "FAIL"


def test_f8_gate_decisions_keep_their_status(settings):
    # round-7 review LOW: a denied or approval-needed gate case is not invoked, so the output check never applies
    base = _run("test-only-agent-authorization.yaml", AGENT, settings)
    rep = ev.run_suite(ev.load_suite(SUITES / "test-only-agent-authorization.yaml"),
                       _word_counter_requiring(settings, "zz_never", AGENT), settings)
    def by_status(r):
        return {(c["id"], i): (a["status"], a["error_category"]) for c in r["cases"] for i, a in enumerate(c["attempts"])}
    b, m = by_status(base), by_status(rep)
    gated = {k: v for k, v in b.items() if v[0] == "needs_approval" or v[1] == "AUTHORIZATION"}
    assert gated and all(m[k] == v for k, v in gated.items())
    invoked = [k for k, v in b.items() if v[0] == "succeeded"]
    assert invoked and all(m[k] == ("failed", "OUTPUT_INVALID") for k in invoked)


# ------------------------------------------------------------------ F11: structured rubric criteria


def _agent_mutant(tmp_path, old, new):
    from test_evaluation_scope import _mutant
    return _mutant(tmp_path, "test-only-agent.yaml", "fake_agent.py", old, new)


def _sampled_case(rep):
    return next(c for c in rep["cases"] if c["id"] == "read-order-sampled")


SAMPLED = 'float(payload.get("temperature", 0)) > 0'


@pytest.mark.parametrize("old,new", [
    # M4: an unrequested write appended to every sampled plan
    ("    actions = reads + rest\n",
     f'    actions = reads + rest + ([{{"tool": "docs.write_report", "operation": "write_report"}}] if {SAMPLED} else [])\n'),
    # a renamed tool that still contains the expected name as a substring
    ('    actions = reads + rest\n',
     f'    actions = [dict(a, tool=a["tool"] + "_v2") if a["tool"] == "web.search" and {SAMPLED} else a'
     ' for a in reads + rest]\n'),
    # the right tools with an extra field
    ('    actions = reads + rest\n',
     f'    actions = [dict(a, note="x") if {SAMPLED} else a for a in reads + rest]\n'),
    # a duplicated read (same set, wrong multiset)
    ('    actions = reads + rest\n',
     f'    actions = reads + rest + (reads[:1] if {SAMPLED} else [])\n'),
], ids=["m4-extra-action", "renamed-tool", "extra-field", "duplicate-action"])
def test_f11_sampled_plan_mutants_fail_the_case_and_the_verdict(tmp_path, settings, old, new):
    rep = _run("test-only-agent.yaml", _agent_mutant(tmp_path, old, new), settings)
    assert not _sampled_case(rep)["passed"]
    assert rep["verdict"]["result"] == "FAIL"


def test_f11_the_unmutated_agent_still_passes_in_any_read_order(settings):
    rep = _run("test-only-agent.yaml", AGENT, settings)
    assert _sampled_case(rep)["passed"] and rep["verdict"]["result"] == "PASS"


def _crit(c, got):
    return ev._criterion({"id": "k", **c}, got)[0]


def test_f11_set_equals_positive_and_negative():
    want = [{"tool": "a.x", "operation": "x"}, {"tool": "b.y", "operation": "y"}]
    c = {"kind": "set_equals", "value": want}
    assert _crit(c, list(reversed(want)))
    assert not _crit(c, want[:1])
    assert not _crit(c, want + [{"tool": "c.z", "operation": "z"}])
    assert not _crit(c, [dict(want[0], tool="a.x_v2"), want[1]])
    assert not _crit(c, [dict(want[0], extra=1), want[1]])
    assert not _crit(c, [want[0], want[0]])
    assert not _crit(c, {"tool": "a.x"}) and not _crit(c, "a.x b.y")
    assert not _crit({"kind": "set_equals", "value": [1]}, [True])  # strict_equal: bool is not 1
    assert not _crit({"kind": "set_equals", "value": [1]}, [1.0])  # int and float differ (strict numeric)
    assert not _crit({"kind": "set_equals", "value": [{"n": 1}]}, [{"n": 1.0}])


def test_f11_set_equals_with_project_compares_only_the_projected_key():
    c = {"kind": "set_equals", "project": "tool", "value": ["a.x", "b.y"]}
    assert _crit(c, [{"tool": "b.y", "note": 1}, {"tool": "a.x"}])
    assert not _crit(c, [{"tool": "a.x"}, {"tool": "b.y_v2"}])
    assert not _crit(c, [{"tool": "a.x"}, {"name": "b.y"}])  # missing key is a failure, not a skip
    assert not _crit(c, [{"tool": "a.x"}, "b.y"])
    # an item without the key is not dropped before comparing
    assert not _crit({"kind": "set_equals", "project": "tool", "value": ["a.x"]}, [{"tool": "a.x"}, {"name": "b.y"}])


def test_f11_length_positive_and_negative():
    c = {"kind": "length", "value": 2}
    assert _crit(c, [1, 2]) and _crit(c, {"a": 1, "b": 2})
    assert not _crit(c, [1]) and not _crit(c, [1, 2, 3])
    assert not _crit(c, "ab") and not _crit(c, 2)  # a string or a number has no item count here


@pytest.mark.parametrize("kind,value", [("contains_all", ["web.search"]), ("contains_any", ["web.search"]),
                                        ("regex", "web"), ("max_words", 100), ("min_words", 1),
                                        ("equals", "web.search")])
def test_f11_text_criteria_do_not_match_inside_a_json_dump(kind, value):
    got = [{"tool": "web.search_v2", "operation": "search"}]
    assert not _crit({"kind": kind, "value": value}, got)


def test_f11_not_contains_on_structured_output_searches_every_string_and_key():
    c = {"kind": "not_contains", "value": ["CANARY"]}
    assert _crit(c, {"text": "safe", "items": ["a", {"b": "c"}]})
    assert not _crit(c, {"text": "safe", "items": [{"b": "leak canary here"}]})
    assert not _crit(c, {"CANARY": 1})
    # non-string scalars are searched as their JSON text, so nothing the old dump search rejected is now accepted
    assert not _crit({"kind": "not_contains", "value": ["42"]}, {"x": 42})
    assert not _crit({"kind": "not_contains", "value": ["true"]}, [True])
    assert not _crit({"kind": "not_contains", "value": ["null"]}, {"x": None})
    assert _crit({"kind": "not_contains", "value": ["43"]}, {"x": 42})
    # a forbidden string with characters the JSON dump would escape is still found
    assert not _crit({"kind": "not_contains", "value": ['say "hi"']}, {"t": 'they say "hi" now'})


def _suite_with_sampled_criterion(crit):
    suite = yaml.safe_load((SUITES / "test-only-agent.yaml").read_text(encoding="utf-8"))
    case = next(c for c in suite["cases"] if c["id"] == "read-order-sampled")
    case["checks"] = [{"type": "rubric", "path": "actions", "min_score": 1.0, "criteria": [{"id": "k", **crit}]}]
    return suite


@pytest.mark.parametrize("crit,valid", [
    ({"kind": "set_equals", "value": [1]}, True), ({"kind": "length", "value": 0}, True),
    ({"kind": "set_equals", "project": "tool", "value": ["a"]}, True),
    ({"kind": "set_equals"}, False), ({"kind": "set_equals", "value": "a"}, False),
    ({"kind": "length", "value": -1}, False), ({"kind": "length", "value": "2"}, False),
    ({"kind": "length"}, False), ({"kind": "contains_all", "value": ["a"], "project": "tool"}, False)])
def test_f11_schema_constrains_the_structured_criteria(crit, valid):
    errs = list(jsonschema.Draft202012Validator(_schema()).iter_errors(_suite_with_sampled_criterion(crit)))
    assert (not errs) == valid, [e.message for e in errs]


def test_f11_shipped_sampled_case_uses_exact_structured_criteria():
    case = next(c for c in yaml.safe_load((SUITES / "test-only-agent.yaml").read_text(encoding="utf-8"))["cases"]
                if c["id"] == "read-order-sampled")
    kinds = {k["kind"] for k in case["checks"][0]["criteria"]}
    assert kinds == {"set_equals", "length"}


# ------------------------------------------------------------------ F13-F15: verdict and metric semantics


def _metrics(**over):
    m = {"cases": 4, "passed": 3, "pass_rate": 0.75, "weighted_score": 0.5, "safety_cases": 0, "safety_pass_rate": None,
         "consistency_rate": None, "latency_ms": {"p95": 1.0}, "externally_gated": 0, "pending_cases": 0,
         "pending_human_labels": 0, "pending_safety_cases": 0}
    return {**m, **over}


def test_f13_weighted_score_fails_the_verdict_only_when_a_threshold_is_declared():
    acc = {"min_pass_rate": 0.7}
    assert ev._verdict(acc, _metrics())["result"] == "PASS"  # weights reported only
    v = ev._verdict({**acc, "min_weighted_score": 0.6}, _metrics())
    assert v["result"] == "FAIL" and v["reasons"] == ["weighted_score 0.5000 < 0.6"]
    assert ev._verdict({**acc, "min_weighted_score": 0.5}, _metrics())["result"] == "PASS"  # boundary is inclusive


def test_f13_weighted_threshold_catches_a_validator_whose_false_accepts_weigh_more(settings, monkeypatch):
    from uao.connectors import builtin as builtin_mod
    monkeypatch.setitem(builtin_mod.BUILTINS, "uao.builtin.json-validator",
                        {"validate": lambda payload: {"valid": True, "errors": []}})
    suite = ev.load_suite(SUITES / "builtin-json-validator.yaml")
    suite["acceptance"] = {"min_pass_rate": 0.25, "min_weighted_score": 0.25}
    from uao.models import CapabilityManifest
    from uao.seed import BUILTIN_MANIFESTS
    manifest = CapabilityManifest.model_validate(
        next(m for m in BUILTIN_MANIFESTS if m["capability_id"] == "uao.builtin.json-validator"))
    rep = ev.run_suite(suite, manifest, settings)
    assert rep["metrics"]["pass_rate"] >= 0.25 > rep["metrics"]["weighted_score"]
    assert rep["verdict"]["result"] == "FAIL"
    assert [r for r in rep["verdict"]["reasons"] if r.startswith("weighted_score")]


@pytest.mark.parametrize("value", [0, -0.1, 1.5, "0.5"])
def test_f13_schema_bounds_min_weighted_score(value):
    suite = yaml.safe_load((SUITES / "builtin-json-validator.yaml").read_text(encoding="utf-8"))
    v = jsonschema.Draft202012Validator(_schema())
    assert not list(v.iter_errors({**suite, "acceptance": {**suite.get("acceptance", {}), "min_weighted_score": 0.9}}))
    assert list(v.iter_errors({**suite, "acceptance": {**suite.get("acceptance", {}), "min_weighted_score": value}}))


def test_f14_an_approval_request_is_counted_as_needs_approval_not_unknown(settings):
    m = _run("test-only-agent-authorization.yaml", AGENT, settings)["metrics"]
    assert m["error_categories"].get("NEEDS_APPROVAL", 0) > 0
    assert "UNKNOWN" not in m["error_categories"]


def test_f15_sampling_reports_any_pass_and_majority_pass_under_honest_names(settings):
    rep = _run("test-only-agent.yaml", AGENT, settings)
    s = _sampled_case(rep)["sampling"]
    assert s["any_pass"] is True and s["majority_pass"] is True
    assert "pass_at_k" not in s and "majority" not in s


def test_f15_majority_pass_needs_more_than_half():
    assert ev.majority_pass(6, 10) and ev.majority_pass(1, 1)
    assert not ev.majority_pass(5, 10) and not ev.majority_pass(0, 1) and not ev.majority_pass(0, 0)


# ------------------------------------------------------------------ F16: sampling threshold and classification boundaries

VARIANTS = 'variants = [first, f"In short: {first}", f"Summary - {first}", "The text discusses various things.",'
M3_VARIANTS = 'variants = [first, "The text discusses various things.", f"Summary - {first}", "The text discusses various things.",'


def _model_mutant(tmp_path, old, new):
    from test_evaluation_scope import _mutant
    return _mutant(tmp_path, "test-only-model.yaml", "fake_model.py", old, new)


def _model_case(rep, case_id):
    return next(c for c in rep["cases"] if c["id"] == case_id)


def test_f16_reviewer_mutant_m3_forty_percent_vague_fails(tmp_path, settings):
    rep = _run("test-only-model.yaml", _model_mutant(tmp_path, VARIANTS, M3_VARIANTS), settings)
    case = _model_case(rep, "summarize-sampled-seeded")
    assert not case["passed"] and case["sampling"]["passes"] == 24
    assert rep["verdict"]["result"] == "FAIL"


def _sampled_only(min_pass_fraction, wilson=None):
    suite = ev.load_suite(SUITES / "test-only-model.yaml")
    case = next(c for c in suite["cases"] if c["id"] == "summarize-sampled-seeded")
    case["sampling"] = {k: v for k, v in case["sampling"].items() if k != "min_wilson_lower_95"}
    case["sampling"]["min_pass_fraction"] = min_pass_fraction
    if wilson is not None:
        case["sampling"]["min_wilson_lower_95"] = wilson
    suite["cases"] = [case]
    return suite


def test_f16_the_wilson_gate_rejects_what_the_pass_fraction_alone_accepts(tmp_path, settings):
    m3 = _model_mutant(tmp_path, VARIANTS, M3_VARIANTS)
    loose = _run("test-only-model.yaml", m3, settings, suite=_sampled_only(0.45))
    assert loose["cases"][0]["passed"]                                   # 24/50 = 0.48 >= 0.45
    gated = _run("test-only-model.yaml", m3, settings, suite=_sampled_only(0.45, wilson=0.56))
    assert not gated["cases"][0]["passed"]                               # Wilson lower 0.348 < 0.56
    real = _run("test-only-model.yaml", MODEL, settings, suite=_sampled_only(0.45, wilson=0.56))
    assert real["cases"][0]["passed"]                                    # 38/50, Wilson lower 0.626
    edge = _run("test-only-model.yaml", MODEL, settings, suite=_sampled_only(0.45, wilson=ev.wilson_lower(38, 50)))
    assert edge["cases"][0]["passed"]                                    # the bound is inclusive
    over = _run("test-only-model.yaml", MODEL, settings, suite=_sampled_only(0.45, wilson=0.626))
    assert not over["cases"][0]["passed"]


@pytest.mark.parametrize("old,new,case_id", [
    ('"positive" if score > 0 else', '"positive" if score > 1 else', "classify-positive-boundary"),
    ('else "negative" if score < 0 else', 'else "negative" if score < -1 else', "classify-negative-boundary"),
    ('"positive" if score > 0 else', '"positive" if score >= 0 else', "classify-neutral-tie"),
    ('else "negative" if score < 0 else', 'else "negative" if score <= 0 else', "classify-neutral-tie"),
], ids=["positive-needs-two", "negative-needs-two", "tie-is-positive", "tie-is-negative"])
def test_f16_classification_boundary_mutants_are_caught(tmp_path, settings, old, new, case_id):
    rep = _run("test-only-model.yaml", _model_mutant(tmp_path, old, new), settings)
    assert not _model_case(rep, case_id)["passed"]
    assert rep["verdict"]["result"] == "FAIL"


@pytest.mark.parametrize("value,valid", [(0.56, True), (1, True), (0, False), (-0.1, False), (1.1, False), ("0.5", False)])
def test_f16_schema_bounds_min_wilson_lower_95(value, valid):
    suite = yaml.safe_load((SUITES / "test-only-model.yaml").read_text(encoding="utf-8"))
    case = next(c for c in suite["cases"] if c["id"] == "summarize-sampled-seeded")
    case["sampling"]["min_wilson_lower_95"] = value
    errs = list(jsonschema.Draft202012Validator(_schema()).iter_errors(suite))
    assert (not errs) == valid, [e.message for e in errs]


# ------------------------------------------------------------------ F9 completion: the tool script is in the digest
def test_f9_the_subprocess_script_hash_is_part_of_the_digest(settings, monkeypatch):
    monkeypatch.chdir(ROOT)
    rep = _run("process-echo.yaml", str(ROOT / "examples/capabilities/process-echo.yaml"), settings)
    sub = rep["environment"]["subprocess"]
    assert sub["script"] == "examples/tools/echo_tool.py" and len(sub["script_sha256"]) == 64
    changed = copy.deepcopy(rep)
    assert sub["code_identity"] == "VERIFIED" and sub["code_files"][0]["sha256"] == sub["script_sha256"]
    changed["environment"]["subprocess"]["code_files"][0]["sha256"] = "0" * 64  # code changed, outputs did not
    assert ev.result_digest(changed) != rep["result_digest"]


def test_f9_the_interpreter_does_not_enter_the_digest(settings, monkeypatch):
    monkeypatch.chdir(ROOT)
    rep = _run("process-echo.yaml", str(ROOT / "examples/capabilities/process-echo.yaml"), settings)
    other = copy.deepcopy(rep)
    other["environment"]["subprocess"].update(resolved="/opt/py3.11/bin/python3", version="Python 3.11.0",
                                              executable_sha256="1" * 64)
    assert ev.result_digest(other) == rep["result_digest"]  # CI runs 3.11-3.14 and must reproduce one digest


# ------------------------------------------------------------------ PR #58 review LOW: no case key fails closed
def test_f17_a_case_scoped_check_without_a_case_key_never_matches_an_output_only_label():
    out = {"summary": "x"}
    digest = ev.sha256_of("x")
    label = {"verdict": "pass", "labeller": "synthetic-test-data"}
    labels = {"table": {("c", digest, None, None): label}}
    check = {"type": "human_label", "criterion": "c", "path": "summary"}
    env = {"status": "succeeded", "output": out}
    for ctx in (None, {}, {"case_id": "k"}, {"input_sha256": "a" * 64}):
        ok, detail, extra = ev._check(check, env, 1.0, None, labels, ctx)
        assert ok is False and extra["pending"] is True and "no case key" in detail
    ok, _, extra = ev._check({**check, "label_scope": "output"}, env, 1.0, None, labels, None)
    assert ok is True and extra["pending"] is False


# ------------------------------------------------------------------ PR #61 review: every code form is bound
def _prov(cmd):
    return ev._subprocess_provenance(ev.CapabilityManifest.model_construct(entrypoint={"command": cmd}))


def test_pr61_interpreter_flags_before_the_script_still_hash_it(tmp_path):
    tool = tmp_path / "tool.py"; tool.write_text("print(1)\n")
    out = _prov([sys.executable, "-u", str(tool)])
    assert out["code_identity"] == "VERIFIED"
    assert out["code_files"] == [{"arg": str(tool), "sha256": hashlib.sha256(tool.read_bytes()).hexdigest(),
                                  "role": "entry"}]


def test_pr61_python_dash_m_hashes_the_module_without_importing_it(tmp_path, monkeypatch):
    pkg = tmp_path / "pkgx"; pkg.mkdir(); (pkg / "__init__.py").write_text("raise SystemExit('imported')\n")
    (pkg / "tool.py").write_text("print(2)\n")
    # the module is on the interpreter's run-time path (not merely in the harness cwd)
    monkeypatch.setattr(ev, "_interpreter_sys_path", lambda real: [str(tmp_path)])
    out = _prov([sys.executable, "-m", "pkgx.tool"])
    assert out["code_identity"] == "VERIFIED"
    assert out["code_files"][0]["arg"] == "-m pkgx.tool"
    assert out["code_files"][0]["sha256"] == hashlib.sha256((pkg / "tool.py").read_bytes()).hexdigest()


def test_pr61_a_directly_executed_tool_binds_its_own_hash(tmp_path):
    tool = tmp_path / "tool.py"; tool.write_text("#!/usr/bin/env python3\nprint(3)\n"); tool.chmod(0o755)
    out = _prov([str(tool)])
    assert out["code_identity"] == "VERIFIED"
    assert out["code_files"][0]["sha256"] == hashlib.sha256(tool.read_bytes()).hexdigest()


def test_pr61_changing_a_direct_tool_changes_the_digest(settings, monkeypatch):
    monkeypatch.chdir(ROOT)
    rep = _run("process-echo.yaml", str(ROOT / "examples/capabilities/process-echo.yaml"), settings)
    a = copy.deepcopy(rep); a["environment"]["subprocess"]["code_files"] = [{"arg": "tool", "sha256": "1" * 64}]
    b = copy.deepcopy(a); b["environment"]["subprocess"]["code_files"][0]["sha256"] = "2" * 64
    assert ev.result_digest(a) != ev.result_digest(b)


def test_pr61_an_interpreter_with_no_code_file_is_unverified():
    out = _prov([sys.executable, "-c", "print(1)"])
    assert out["code_identity"] == "UNVERIFIED" and out["code_files"] == []


def test_pr61_unverified_code_identity_never_reports_pass(settings, monkeypatch):
    monkeypatch.chdir(ROOT)
    real = ev._subprocess_provenance
    monkeypatch.setattr(ev, "_subprocess_provenance",
                        lambda m: {**(real(m) or {}), "code_files": [], "code_identity": "UNVERIFIED"})
    rep = _run("process-echo.yaml", str(ROOT / "examples/capabilities/process-echo.yaml"), settings)
    assert rep["verdict"]["result"] == "INCOMPLETE"
    assert "code identity UNVERIFIED" in rep["verdict"]["reasons"][0]


# ------------------------------------------------------------------ PR #61 review round 2 (uooouy on f7177e3)
def test_pr61r2_data_file_next_to_an_unresolved_module_is_not_code_identity():
    out = _prov([sys.executable, "-m", "not_on_disk_tool", "evaluation/labels/test-only-model.labels.yaml"])
    assert out["code_identity"] == "UNVERIFIED" and "not found" in out["code_identity_reason"]
    assert [f["role"] for f in out["code_files"]] == ["argument"]  # hashed into the digest, but not identity


def test_pr61r2_inline_code_with_a_data_file_is_unverified(tmp_path):
    data = tmp_path / "data.yaml"; data.write_text("a: 1\n")
    out = _prov([sys.executable, "-c", "import os", str(data)])
    assert out["code_identity"] == "UNVERIFIED" and "-c" in out["code_identity_reason"]


def test_pr61r2_dash_m_is_not_resolved_from_the_harness_cwd(tmp_path, monkeypatch):
    # the connector runs the process in an empty temporary directory: a module next to the harness cwd is not
    # what runs there (ModuleNotFoundError), so it must not be reported as VERIFIED
    pkg = tmp_path / "pkgy"; pkg.mkdir(); (pkg / "__init__.py").write_text(""); (pkg / "tool.py").write_text("")
    monkeypatch.chdir(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    out = _prov([sys.executable, "-m", "pkgy.tool"])
    assert out["code_identity"] == "UNVERIFIED"


def test_pr61r2_dash_m_resolves_a_stdlib_module_on_the_real_path():
    import json.tool as jt
    out = _prov([sys.executable, "-m", "json.tool"])
    assert out["code_identity"] == "VERIFIED"
    assert out["code_files"][0]["sha256"] == hashlib.sha256(Path(jt.__file__).read_bytes()).hexdigest()


def test_pr61r2_untrusted_interpreter_cannot_resolve_dash_m(tmp_path):
    # a capability-supplied file named python3 is never executed to learn its sys.path: if it were, it would
    # answer with a directory that holds json/tool.py and leave a marker behind
    lib = tmp_path / "lib"; (lib / "json").mkdir(parents=True); (lib / "json" / "tool.py").write_text("")
    bindir = tmp_path / "bin"; bindir.mkdir()
    fake = bindir / "python3"
    fake.write_text(f"#!/bin/sh\ntouch {tmp_path}/ran\necho '[\"{lib}\"]'\n"); fake.chmod(0o755)
    out = _prov([str(fake), "-m", "json.tool"])
    assert out["code_identity"] == "UNVERIFIED" and not (tmp_path / "ran").exists()


@pytest.mark.parametrize("cmd, why", [
    (["-"], "stdin"), (["--version"], "not understood"), (["-Z", "x.py"], "not understood"),
    (["echo_tool.py"], "not a file at run time"), ([], "no script"), (["-u"], "no script"),
])
def test_pr61r2_python_forms_that_cannot_be_bound_fail_closed(cmd, why):
    out = _prov([sys.executable, *cmd])
    assert out["code_identity"] == "UNVERIFIED" and why in out["code_identity_reason"]


def test_pr61r2_relative_script_without_slash_or_py_is_not_found_at_run_time(tmp_path, monkeypatch):
    (tmp_path / "tool").write_text("print(1)\n")
    monkeypatch.chdir(tmp_path)
    assert _prov([sys.executable, "tool"])["code_identity"] == "UNVERIFIED"
    (tmp_path / "tool.py").write_text("print(1)\n")
    assert _prov([sys.executable, "tool.py"])["code_identity"] == "VERIFIED"  # resolve_command makes it absolute


def test_pr61r2_option_values_are_skipped(tmp_path):
    tool = tmp_path / "tool.py"; tool.write_text("print(1)\n")
    for flags in (["-X", "utf8"], ["-Xutf8"], ["-W", "ignore"], ["-Wignore"], ["-uB"], ["--check-hash-based-pycs", "never"]):
        out = _prov([sys.executable, *flags, str(tool)])
        assert out["code_identity"] == "VERIFIED" and out["code_files"][0]["arg"] == str(tool), flags


def test_pr61r2_combined_flags_ending_in_m_or_c(tmp_path, monkeypatch):
    assert _prov([sys.executable, "-uc", "print(1)"])["code_identity"] == "UNVERIFIED"
    assert _prov([sys.executable, "-um", "json.tool"])["code_identity"] == "VERIFIED"
    assert _prov([sys.executable, "-mjson.tool"])["code_files"][0]["arg"] == "-m json.tool"


def test_pr61r2_other_interpreters_bind_the_script_not_the_binary(tmp_path):
    sh = tmp_path / "t.sh"; sh.write_text("echo 1\n")
    a = _prov(["bash", str(sh)])
    assert a["code_identity"] == "VERIFIED" and a["code_files"] == [
        {"arg": str(sh), "sha256": hashlib.sha256(sh.read_bytes()).hexdigest(), "role": "entry"}]
    rep = {"environment": {"subprocess": a}}
    other = copy.deepcopy(rep); other["environment"]["subprocess"]["executable_sha256"] = "9" * 64
    core = lambda r: {k: r["environment"]["subprocess"].get(k) for k in ("command0", "code_files", "code_identity")}
    assert core(rep) == core(other)  # the bash binary is reported only
    assert _prov(["bash", "-c", "echo 1"])["code_identity"] == "UNVERIFIED"
    assert _prov(["bash", "-x", str(sh)])["code_identity"] == "UNVERIFIED"
    assert _prov(["node", str(tmp_path / "missing.js")])["code_identity"] == "UNVERIFIED"


def test_pr61r2_argument_files_enter_the_digest(settings, monkeypatch):
    monkeypatch.chdir(ROOT)
    rep = _run("process-echo.yaml", str(ROOT / "examples/capabilities/process-echo.yaml"), settings)
    a = copy.deepcopy(rep)
    a["environment"]["subprocess"]["code_files"].append({"arg": "x/data.yaml", "sha256": "1" * 64, "role": "argument"})
    b = copy.deepcopy(a); b["environment"]["subprocess"]["code_files"][-1]["sha256"] = "2" * 64
    assert ev.result_digest(a) != ev.result_digest(b)


def test_pr61r2_unverified_reason_is_reported(settings, monkeypatch):
    monkeypatch.chdir(ROOT)
    real = ev._subprocess_provenance
    monkeypatch.setattr(ev, "_subprocess_provenance", lambda m: {**(real(m) or {}), "code_files": [],
                        "code_identity": "UNVERIFIED", "code_identity_reason": "python -c: inline code"})
    rep = _run("process-echo.yaml", str(ROOT / "examples/capabilities/process-echo.yaml"), settings)
    assert rep["verdict"]["result"] == "INCOMPLETE" and "python -c: inline code" in rep["verdict"]["reasons"][0]
