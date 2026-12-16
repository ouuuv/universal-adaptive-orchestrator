"""Evaluation suite for agents, models and tools (UAO-P11-009).

A *suite* is a versioned file of benchmark cases for one capability operation set. Each case gives an
input and a list of checks on the connector's Envelope. ``run_suite`` invokes the capability through
the normal connector contract (the same code path the platform uses), repeats each case to measure
consistency, and produces a report with:

* quality metrics (pass rate, weighted score, per-check and per-tag pass rates, error rate and
  categories, consistency, latency p50/p95/max);
* an acceptance verdict against the thresholds declared in the suite;
* replay evidence: SHA-256 of the suite and of the manifest, a hash of every output and a
  ``result_digest`` over everything except timings, so a second run can be compared exactly
  (``compare_reports``).

The report never claims an independent review: ``review.status`` starts as
``PENDING_INDEPENDENT_REVIEW`` and the protocol for recording one is in ``evaluation/REVIEW_PROTOCOL.md``.
Latency is recorded but excluded from the digest because it is not reproducible.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import platform
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import jsonschema
import yaml

from .config import PACKAGED_SCHEMA_DIR, Settings
from .connectors import ConnectorRegistry, InvocationContext
from .errors import UAOError
from .models import CapabilityManifest

SUITE_SCHEMA_ID = "uao-eval-suite/1"
REPORT_SCHEMA_ID = "uao-eval-report/1"
_MISSING = object()


def canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str).encode()


def sha256_of(value: Any) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()


# --------------------------------------------------------------------------- loading
def load_suite(path: str | Path, schema_dir: Path | None = None) -> dict[str, Any]:
    """Load and validate a suite file (YAML or JSON). Fails closed if the suite schema is missing."""
    path = Path(path)
    text = path.read_text(encoding="utf-8")
    data = yaml.safe_load(text) if path.suffix.lower() in (".yaml", ".yml") else json.loads(text)
    schema_path = (schema_dir or PACKAGED_SCHEMA_DIR) / "eval-suite.schema.json"
    if not schema_path.is_file():
        raise FileNotFoundError(f"evaluation suite schema not found: {schema_path}")
    jsonschema.Draft202012Validator(json.loads(schema_path.read_text(encoding="utf-8"))).validate(data)
    ids = [c["id"] for c in data["cases"]]
    dupes = sorted({i for i in ids if ids.count(i) > 1})
    if dupes:
        raise ValueError(f"duplicate case ids in {path}: {dupes}")
    data["_sha256"] = hashlib.sha256(text.encode("utf-8")).hexdigest()
    data["_path"] = str(path)
    return data


# --------------------------------------------------------------------------- checks
def _get_path(value: Any, path: str | None) -> Any:
    if not path:
        return value
    for part in path.split("."):
        if isinstance(value, dict) and part in value:
            value = value[part]
        elif isinstance(value, list) and part.isdigit() and int(part) < len(value):
            value = value[int(part)]
        else:
            return _MISSING
    return value


def _check(check: dict[str, Any], envelope: dict[str, Any], latency_ms: float,
           output_schema: dict[str, Any] | None) -> tuple[bool, str]:
    kind = check["type"]
    output = envelope.get("output")
    if kind == "status":
        return envelope.get("status") == check["value"], f"status={envelope.get('status')}"
    if kind == "error_category":
        got = (envelope.get("error") or {}).get("category")
        return got == check["value"], f"category={got}"
    if kind == "max_latency_ms":
        return latency_ms <= float(check["value"]), f"latency_ms={latency_ms:.3f}"
    if kind in ("output_schema", "schema"):
        schema = output_schema if kind == "output_schema" else check["schema"]
        if not schema:
            return False, "no schema to check against"
        errors = [e.message for e in jsonschema.Draft202012Validator(schema).iter_errors(output)]
        return not errors, "; ".join(errors[:3]) or "valid"
    got = _get_path(output, check.get("path"))
    if got is _MISSING:
        return False, f"path {check.get('path')!r} missing"
    if kind == "equals":
        return got == check["value"], f"got={got!r}"
    if kind == "contains":
        return isinstance(got, (str, list)) and check["value"] in got, f"got={got!r}"
    if kind == "regex":
        return isinstance(got, str) and re.fullmatch(check["pattern"], got) is not None, f"got={got!r}"
    if kind == "number_close":
        ok = isinstance(got, (int, float)) and not isinstance(got, bool) and \
            abs(float(got) - float(check["value"])) <= float(check.get("tolerance", 0))
        return ok, f"got={got!r}"
    raise ValueError(f"unknown check type {kind!r}")  # unreachable: the suite schema restricts types


# --------------------------------------------------------------------------- metrics
def percentile(values: list[float], q: float) -> float | None:
    """Nearest-rank percentile (q in 0..100); None for an empty list."""
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil(q / 100.0 * len(ordered)))
    return ordered[rank - 1]


def _metrics(cases: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(cases)
    passed = sum(1 for c in cases if c["passed"])
    total_weight = sum(c["weight"] for c in cases) or 1.0
    attempts = [a for c in cases for a in c["attempts"]]
    by_check: dict[str, list[bool]] = {}
    by_tag: dict[str, list[bool]] = {}
    categories: dict[str, int] = {}
    for c in cases:
        for tag in c["tags"]:
            by_tag.setdefault(tag, []).append(c["passed"])
    for a in attempts:
        for r in a["checks"]:
            by_check.setdefault(r["type"], []).append(r["passed"])
        if a["status"] != "succeeded":
            cat = a.get("error_category") or "UNKNOWN"
            categories[cat] = categories.get(cat, 0) + 1
    latencies = [a["latency_ms"] for a in attempts]
    return {
        "cases": n,
        "passed": passed,
        "failed": n - passed,
        "pass_rate": passed / n if n else 0.0,
        "weighted_score": sum(c["weight"] for c in cases if c["passed"]) / total_weight,
        "consistency_rate": sum(1 for c in cases if c["consistent"]) / n if n else 0.0,
        "attempts": len(attempts),
        "non_success_rate": (sum(categories.values()) / len(attempts)) if attempts else 0.0,
        "error_categories": dict(sorted(categories.items())),
        "check_pass_rate": {k: sum(v) / len(v) for k, v in sorted(by_check.items())},
        "tag_pass_rate": {k: sum(v) / len(v) for k, v in sorted(by_tag.items())},
        "latency_ms": {"p50": percentile(latencies, 50), "p95": percentile(latencies, 95),
                       "max": max(latencies) if latencies else None},
    }


def _verdict(acceptance: dict[str, Any], m: dict[str, Any]) -> dict[str, Any]:
    reasons = []
    if m["pass_rate"] < float(acceptance.get("min_pass_rate", 1.0)):
        reasons.append(f"pass_rate {m['pass_rate']:.4f} < {acceptance.get('min_pass_rate', 1.0)}")
    if m["consistency_rate"] < float(acceptance.get("min_consistency_rate", 1.0)):
        reasons.append(f"consistency_rate {m['consistency_rate']:.4f} < {acceptance.get('min_consistency_rate', 1.0)}")
    if "max_p95_latency_ms" in acceptance and m["latency_ms"]["p95"] is not None and \
            m["latency_ms"]["p95"] > float(acceptance["max_p95_latency_ms"]):
        reasons.append(f"p95 {m['latency_ms']['p95']:.1f} ms > {acceptance['max_p95_latency_ms']} ms")
    return {"result": "FAIL" if reasons else "PASS", "reasons": reasons, "thresholds": acceptance}


# --------------------------------------------------------------------------- run
def _invoke(connector: Any, operation: str, payload: dict[str, Any], case_id: str, rep: int,
            timeout: int) -> tuple[dict[str, Any], float]:
    ctx = InvocationContext(task_id=f"eval-{case_id}-{rep}", workflow_id="evaluation",
                            trace_id=f"eval-{case_id}", actor="evaluation", timeout_seconds=timeout,
                            idempotency_key=f"eval:{case_id}:{rep}")
    start = time.perf_counter()
    try:
        env = connector.invoke(operation, payload, ctx).model_dump(mode="json")
    except UAOError as exc:
        env = {"status": "failed", "output": None,
               "error": {"category": getattr(getattr(exc, "category", None), "value", None) or type(exc).__name__,
                         "message": str(exc)[:300]}}
    except Exception as exc:  # a capability crash is a result to measure, not a harness crash
        env = {"status": "failed", "output": None, "error": {"category": "HARNESS_EXCEPTION",
                                                             "message": f"{type(exc).__name__}: {exc}"[:300]}}
    return env, (time.perf_counter() - start) * 1000.0


def run_suite(suite: dict[str, Any], manifest: CapabilityManifest, settings: Settings, *,
              repeats: int | None = None, git_sha: str = "") -> dict[str, Any]:
    if suite["capability_id"] != manifest.capability_id:
        raise ValueError(f"suite targets {suite['capability_id']}, manifest is {manifest.capability_id}")
    repeats = int(repeats or suite.get("repeats", 3))
    if repeats < 1:
        raise ValueError("repeats must be >= 1")
    connector = ConnectorRegistry(settings).create(manifest)
    ops = {op.name: op for op in manifest.operations}
    started = datetime.now(timezone.utc).isoformat()
    cases = []
    try:
        for case in suite["cases"]:
            op = ops.get(case["operation"])
            output_schema = op.output_schema if op else None
            timeout = int(case.get("timeout_seconds", (op.timeout_seconds if op else 30) or 30))
            attempts = []
            for rep in range(repeats):
                env, latency = _invoke(connector, case["operation"], case.get("input", {}), case["id"], rep, timeout)
                results = []
                for chk in case["checks"]:
                    ok, detail = _check(chk, env, latency, output_schema)
                    results.append({"type": chk["type"], "passed": ok, "detail": detail[:300]})
                attempts.append({
                    "status": env.get("status"),
                    "error_category": (env.get("error") or {}).get("category"),
                    "output_sha256": sha256_of(env.get("output")),
                    "latency_ms": round(latency, 3),
                    "checks": results,
                    "passed": all(r["passed"] for r in results),
                })
            hashes = {a["output_sha256"] for a in attempts}
            cases.append({
                "id": case["id"], "operation": case["operation"], "tags": case.get("tags", []),
                "weight": float(case.get("weight", 1.0)),
                "passed": all(a["passed"] for a in attempts),
                "consistent": len(hashes) == 1,
                "output_sha256": sorted(hashes),
                "attempts": attempts,
            })
    finally:
        try:
            connector.close()
        except Exception:  # close is best effort
            pass
    metrics = _metrics(cases)
    manifest_doc = manifest.model_dump(mode="json")
    from . import __version__
    report = {
        "schema": REPORT_SCHEMA_ID,
        "suite": {"id": suite["suite_id"], "version": suite["version"], "path": suite.get("_path"),
                  "sha256": suite.get("_sha256")},
        "capability": {"id": manifest.capability_id, "version": manifest.version, "protocol": manifest.protocol,
                       "manifest_sha256": sha256_of(manifest_doc)},
        "environment": {"uao_version": __version__, "python": platform.python_version(),
                        "platform": platform.platform(), "git_sha": git_sha, "started_at": started,
                        "repeats": repeats},
        "metrics": metrics,
        "verdict": _verdict(suite.get("acceptance", {}), metrics),
        "cases": cases,
        "review": {"status": "PENDING_INDEPENDENT_REVIEW", "reviewer": None,
                   "note": "self-checked by the implementing agent only; see evaluation/REVIEW_PROTOCOL.md"},
    }
    report["result_digest"] = result_digest(report)
    return report


def result_digest(report: dict[str, Any]) -> str:
    """Digest of everything that must reproduce exactly: suite, manifest, per-case outcomes and outputs."""
    core = {
        "suite_sha256": report["suite"]["sha256"],
        "manifest_sha256": report["capability"]["manifest_sha256"],
        "repeats": report["environment"]["repeats"],
        "cases": [{"id": c["id"], "passed": c["passed"], "consistent": c["consistent"],
                   "output_sha256": c["output_sha256"],
                   "checks": [[(r["type"], r["passed"]) for r in a["checks"] if r["type"] != "max_latency_ms"]
                              for a in c["attempts"]]}
                  for c in report["cases"]],
    }
    return sha256_of(core)


def compare_reports(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    """Replay comparison; timings are ignored. ``same`` is True only if the result digests match."""
    diffs = []
    if a["suite"]["sha256"] != b["suite"]["sha256"]:
        diffs.append("suite sha256 differs")
    if a["capability"]["manifest_sha256"] != b["capability"]["manifest_sha256"]:
        diffs.append("manifest sha256 differs")
    bc = {c["id"]: c for c in b["cases"]}
    for c in a["cases"]:
        other = bc.get(c["id"])
        if other is None:
            diffs.append(f"{c['id']}: missing in second report")
        elif (c["passed"], c["output_sha256"]) != (other["passed"], other["output_sha256"]):
            diffs.append(f"{c['id']}: passed {c['passed']}->{other['passed']}, "
                         f"outputs {c['output_sha256']}->{other['output_sha256']}")
    diffs += [f"{i}: missing in first report" for i in sorted(set(bc) - {c["id"] for c in a["cases"]})]
    return {"same": a["result_digest"] == b["result_digest"] and not diffs,
            "digest_a": a["result_digest"], "digest_b": b["result_digest"], "differences": diffs}


# --------------------------------------------------------------------------- CLI
def _load_manifest(arg: str, settings: Settings) -> CapabilityManifest:
    from .seed import BUILTIN_MANIFESTS

    builtin = {m["capability_id"]: m for m in BUILTIN_MANIFESTS}
    if arg.startswith("builtin:"):
        data = builtin[arg.split(":", 1)[1]]
    else:
        path = Path(arg)
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    schema = json.loads((settings.schema_dir / "capability-manifest.schema.json").read_text(encoding="utf-8"))
    data = {k: v for k, v in data.items() if v is not None}
    jsonschema.validate(instance=data, schema=schema)
    return CapabilityManifest.model_validate(data)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="uao-eval", description="UAO evaluation suite (UAO-P11-009)")
    sub = parser.add_subparsers(dest="cmd", required=True)
    run = sub.add_parser("run", help="run a suite against a capability")
    run.add_argument("--suite", required=True)
    run.add_argument("--manifest", required=True, help="manifest file, or builtin:<capability_id>")
    run.add_argument("--repeats", type=int)
    run.add_argument("--git-sha", default="")
    run.add_argument("--out", required=True)
    cmp_ = sub.add_parser("compare", help="compare two reports (replay check)")
    cmp_.add_argument("first")
    cmp_.add_argument("second")
    args = parser.parse_args(argv)
    if args.cmd == "compare":
        res = compare_reports(json.loads(Path(args.first).read_text()), json.loads(Path(args.second).read_text()))
        print(json.dumps(res, indent=2))
        return 0 if res["same"] else 1
    import tempfile
    with tempfile.TemporaryDirectory(prefix="uao-eval-") as tmp:
        settings = Settings(db_path=Path(tmp) / "eval.db", store_root=Path(tmp) / "store")
        settings.ensure_dirs()
        report = run_suite(load_suite(args.suite), _load_manifest(args.manifest, settings), settings,
                           repeats=args.repeats, git_sha=args.git_sha)
    Path(args.out).write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    m, v = report["metrics"], report["verdict"]
    print(f"{report['suite']['id']} on {report['capability']['id']}: {m['passed']}/{m['cases']} passed, "
          f"consistency {m['consistency_rate']:.2f}, p95 {m['latency_ms']['p95']} ms, verdict {v['result']}, "
          f"digest {report['result_digest']}")
    return 0 if v["result"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
