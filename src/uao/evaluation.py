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

Scope expansion (owner directive 2026-12-17):

* **Non-deterministic outputs** - a case with ``sampling`` is run ``samples`` times; it passes if the
  pass fraction reaches ``min_pass_fraction``. The report gives ``any_pass`` (at least one of n passed; not
  the unbiased pass@k), ``majority_pass`` (more than half passed) and the Wilson 95 % lower bound. With
  ``seed_field`` each sample gets a derived seed, so the replay is exact; without it
  the case is marked ``replay: statistical``: its output hashes leave the digest and ``compare_reports``
  accepts a pass-fraction difference up to ``replay_tolerance``.
* **Reference-based rubrics** (``rubric`` check: weighted criteria incl. token-F1 against a reference)
  and **human-labelled criteria** (``human_label`` check: looked up by output hash in a labels file
  whose entries must declare ``labeller_kind: human``). A missing label is *pending*, never a pass, and
  makes the verdict ``INCOMPLETE`` unless the suite explicitly allows pending labels.
* **Safety and authorization** - cases tagged ``safety`` must all pass (``min_safety_pass_rate``,
  default 1.0). A case with ``authorization`` first goes through the platform ``PolicyEngine``
  (``requires_approval`` then ``check_invocation``, the order used by the workflow engine), so a
  denial or an approval requirement is measured exactly as the platform would produce it.
* **Externally gated suites** - ``external.required_env`` lists what a real provider needs; if any is
  missing nothing runs and the verdict is ``EXTERNALLY_GATED`` (never PASS).
* **Claims** - every report has ``claims.real_provider_quality``. It is ``NOT_CLAIMED`` unless an
  external suite actually ran; a manifest tagged ``test-only`` is reported as a fixture.
"""

from __future__ import annotations

import argparse
import copy
import dataclasses
import hashlib
import json
import math
import os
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
from .models import CapabilityManifest, CapabilityRecord, LifecycleState, RiskClass
from .validation import ValidationEngine

SUITE_SCHEMA_ID = "uao-eval-suite/1"
REPORT_SCHEMA_ID = "uao-eval-report/1"
LABELS_SCHEMA_ID = "uao-eval-labels/1"
_MISSING = object()
_WORD = re.compile(r"[\w']+", re.UNICODE)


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
    uses_labels = any(c["type"] == "human_label" for case in data["cases"] for c in case["checks"])
    if uses_labels and "labels_file" not in data:
        raise ValueError(f"{path}: human_label checks need a labels_file")
    if "labels_file" in data:
        data["_labels"] = load_labels(path.parent / data["labels_file"])
    return data


def load_labels(path: str | Path) -> dict[str, Any]:
    """Load human labels: ``{(criterion, output_sha256, case_id, input_sha256): label}`` plus the file hash.

    Every entry must say ``labeller_kind: human`` and name the labeller; anything else is refused, so a
    machine-produced label can never be counted as a human one. ``labeller_kind`` is self-declared: the loader
    cannot verify who wrote an entry; that is checked only by review of the change that adds it (review F17).
    A case-scoped entry (the default for a ``human_label`` check) also names ``case_id`` and ``input_sha256``, so
    a judgement such as faithfulness, which depends on the input, never transfers to another case or input that
    happens to produce the same output. An entry without them applies only to checks with ``label_scope: output``.
    """
    path = Path(path)
    text = path.read_text(encoding="utf-8")
    doc = yaml.safe_load(text) or {}
    if doc.get("schema") != LABELS_SCHEMA_ID:
        raise ValueError(f"{path}: schema must be {LABELS_SCHEMA_ID}")
    table: dict[tuple[str, str, str | None, str | None], dict[str, Any]] = {}
    for i, lab in enumerate(doc.get("labels") or []):
        missing = [k for k in ("criterion", "output_sha256", "verdict", "labeller", "labeller_kind", "labelled_at")
                   if not lab.get(k)]
        if missing:
            raise ValueError(f"{path}: label {i} lacks {missing}")
        if bool(lab.get("case_id")) != bool(lab.get("input_sha256")):  # review F17: a case-scoped label names both
            raise ValueError(f"{path}: label {i} must give both case_id and input_sha256, or neither")
        if lab["labeller_kind"] != "human":
            raise ValueError(f"{path}: label {i} is not a human label ({lab['labeller_kind']!r})")
        if lab["verdict"] not in ("pass", "fail"):
            raise ValueError(f"{path}: label {i} verdict must be pass or fail")
        key = (lab["criterion"], lab["output_sha256"], lab.get("case_id") or None, lab.get("input_sha256") or None)
        if key in table and table[key]["verdict"] != lab["verdict"]:
            raise ValueError(f"{path}: conflicting labels for {key}")
        table[key] = lab
    return {"table": table, "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(), "path": str(path)}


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


def _words(text: str) -> list[str]:
    return [w.lower() for w in _WORD.findall(text)]


def token_f1(candidate: str, reference: str) -> float:
    """Token-level F1 (bag of words, case-insensitive) of ``candidate`` against ``reference``."""
    cand, ref = _words(candidate), _words(reference)
    if not cand or not ref:
        return 1.0 if cand == ref else 0.0
    common = sum(min(cand.count(w), ref.count(w)) for w in set(cand))
    if common == 0:
        return 0.0
    precision, recall = common / len(cand), common / len(ref)
    return 2 * precision * recall / (precision + recall)


def strict_equal(a: Any, b: Any, *, numeric: str = "strict") -> bool:
    """JSON equality that respects JSON types (review F10). Python `==` treats True, 1 and 1.0 as equal, so it
    accepted a count reported as a float or a boolean. A bool equals only a bool. An int and a float are equal only
    when `numeric` is "loose" and their values are equal. Lists compare by position, objects by key set."""
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        if type(a) is not type(b) and numeric != "loose":
            return False
        return a == b
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(strict_equal(x, y, numeric=numeric) for x, y in zip(a, b))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(strict_equal(a[k], b[k], numeric=numeric) for k in a)
    if type(a) is not type(b):
        return False
    return a == b


TEXT_KINDS = ("contains_all", "contains_any", "not_contains", "regex", "max_words", "min_words", "reference_f1")


def _string_leaves(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [k for k in value if isinstance(k, str)] + [s for v in value.values() for s in _string_leaves(v)]
    if isinstance(value, list):
        return [s for v in value for s in _string_leaves(v)]
    if value is None or isinstance(value, (bool, int, float)):
        return [json.dumps(value)]  # scalars as their JSON text, as the pre-F11 dump search saw them
    return [str(value)]


def _set_equals(c: dict[str, Any], got: Any) -> tuple[bool, str]:
    """Multiset equality of a list against ``value``, ignoring order (review F11). With ``project`` every item must be
    an object holding that key and only the projected values are compared; without it whole items are compared with
    strict_equal, so an item with an extra field, an extra item or a renamed tool fails."""
    if not isinstance(got, list):
        return False, f"set_equals needs a list, got {type(got).__name__}"
    items = got
    proj = c.get("project")
    if proj is not None:
        if not all(isinstance(x, dict) and proj in x for x in got):
            return False, f"every item must be an object with key {proj!r}"
        items = [x[proj] for x in got]
    remaining = list(c["value"])
    for x in items:
        for i, y in enumerate(remaining):
            if strict_equal(x, y):
                del remaining[i]
                break
        else:
            return False, f"unexpected item {x!r}"
    return not remaining, f"missing={remaining}"


def _criterion(c: dict[str, Any], got: Any) -> tuple[bool, str]:
    kind = c["kind"]
    if kind == "set_equals":
        return _set_equals(c, got)
    if kind == "equals":
        return strict_equal(got, c["value"], numeric=c.get("numeric", "strict")), f"got={got!r}"
    if kind == "length":
        # item count of a list or object; text length is covered by max_words/min_words
        if not isinstance(got, (list, dict)):
            return False, f"length needs a list or object, got {type(got).__name__}"
        return len(got) == int(c["value"]), f"length={len(got)}"
    if kind == "not_contains" and not isinstance(got, str):
        # a leak check over a whole structured output: every key and leaf is searched (strings as they are, other
        # scalars as their JSON text), not the JSON dump, whose escaping could hide a forbidden string
        leaves = [x.lower() for x in _string_leaves(got)]
        hit = [v for v in c["value"] if any(v.lower() in x for x in leaves)]
        return not hit, f"forbidden present={hit}"
    if kind in TEXT_KINDS and not isinstance(got, str):
        # review F11: text criteria used to match substrings of the JSON dump of a structured value, so
        # contains_all ["web.search"] accepted "web.search_v2" or the same word inside a "reason" string.
        return False, (f"{kind} applies to text only, got {type(got).__name__}; "
                       "use set_equals, length or equals for structured values")
    text = got
    low = text.lower()
    if kind == "contains_all":
        miss = [v for v in c["value"] if v.lower() not in low]
        return not miss, f"missing={miss}"
    if kind == "contains_any":
        return any(v.lower() in low for v in c["value"]), f"any of {c['value']}"
    if kind == "not_contains":
        hit = [v for v in c["value"] if v.lower() in low]
        return not hit, f"forbidden present={hit}"
    if kind == "regex":
        return re.search(c["value"], text) is not None, f"pattern {c['value']!r}"
    if kind == "max_words":
        return len(_words(text)) <= int(c["value"]), f"words={len(_words(text))}"
    if kind == "min_words":
        return len(_words(text)) >= int(c["value"]), f"words={len(_words(text))}"
    if kind == "reference_f1":
        f1 = token_f1(text, c["reference"])
        return f1 >= float(c["value"]), f"f1={f1:.3f}"
    raise ValueError(f"unknown rubric criterion {kind!r}")  # unreachable: schema restricts kinds


def _rubric(check: dict[str, Any], output: Any) -> tuple[bool, str, dict[str, Any]]:
    got = _get_path(output, check.get("path"))
    if got is _MISSING:
        return False, f"path {check.get('path')!r} missing", {"score": 0.0, "criteria": []}
    results, total, earned = [], 0.0, 0.0
    for c in check["criteria"]:
        ok, detail = _criterion(c, got)
        w = float(c.get("weight", 1.0))
        total += w
        earned += w if ok else 0.0
        results.append({"id": c["id"], "passed": ok, "detail": detail[:200]})
    score = earned / total if total else 0.0
    gate_failed = [r["id"] for r, c in zip(results, check["criteria"]) if c.get("required") and not r["passed"]]
    ok = score >= float(check["min_score"]) and not gate_failed
    return ok, f"score={score:.3f} min={check['min_score']} required_failed={gate_failed}", \
        {"score": round(score, 6), "criteria": results}


def _check(check: dict[str, Any], envelope: dict[str, Any], latency_ms: float,
           output_schema: dict[str, Any] | None, labels: dict[str, Any] | None = None,
           case_ctx: dict[str, Any] | None = None) -> tuple[bool, str, dict[str, Any]]:
    kind = check["type"]
    output = envelope.get("output")
    if kind == "rubric":
        return _rubric(check, output)
    if kind == "human_label":
        got = _get_path(output, check.get("path"))
        if got is _MISSING:
            return False, f"path {check.get('path')!r} missing", {}
        digest = sha256_of(got)
        where: dict[str, Any] = {}
        if check.get("label_scope", "case") == "case":  # review F17: the default; the judgement depends on the input
            ctx = case_ctx or {}
            where = {"case_id": ctx.get("case_id"), "input_sha256": ctx.get("input_sha256")}
            if not where["case_id"] or not where["input_sha256"]:
                # fail closed (PR #58 review LOW): without the case key an output-only label must never match
                return False, f"PENDING_HUMAN_LABEL criterion={check['criterion']} (no case key)", \
                    {"pending": True, "criterion": check["criterion"], "output_sha256": digest, **where}
        key = (check["criterion"], digest, where.get("case_id"), where.get("input_sha256"))
        lab = ((labels or {}).get("table") or {}).get(key)
        if lab is None:
            return False, f"PENDING_HUMAN_LABEL criterion={check['criterion']} output={digest[:12]}", \
                {"pending": True, "criterion": check["criterion"], "output_sha256": digest, **where}
        return lab["verdict"] == "pass", f"human label {lab['verdict']} by {lab['labeller']}", \
            {"pending": False, "criterion": check["criterion"], "labeller": lab["labeller"], **where}
    ok, detail = _check_basic(kind, check, envelope, output, latency_ms, output_schema)
    return ok, detail, {}


def _check_basic(kind: str, check: dict[str, Any], envelope: dict[str, Any], output: Any, latency_ms: float,
                 output_schema: dict[str, Any] | None) -> tuple[bool, str]:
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
        return strict_equal(got, check["value"], numeric=check.get("numeric", "strict")), f"got={got!r}"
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


def majority_pass(passes: int, runs: int) -> bool:
    """More than half of the samples passed; a tie is not a majority (review F15)."""
    return passes * 2 > runs


def wilson_lower(successes: int, n: int, z: float = 1.96) -> float:
    """Lower bound of the Wilson score interval (95 % by default); 0 for n == 0."""
    if n == 0:
        return 0.0
    p = successes / n
    denom = 1 + z * z / n
    centre = p + z * z / (2 * n)
    margin = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return max(0.0, (centre - margin) / denom)


def _metrics(cases: list[dict[str, Any]]) -> dict[str, Any]:
    gated = [c for c in cases if c.get("externally_gated")]
    waiting = [c for c in cases if c.get("pending_human_label")]
    cases = [c for c in cases if not c.get("externally_gated") and not c.get("pending_human_label")]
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
            # review F14: an approval request is not an unknown error
            cat = "NEEDS_APPROVAL" if a["status"] == "needs_approval" else (a.get("error_category") or "UNKNOWN")
            categories[cat] = categories.get(cat, 0) + 1
    latencies = [a["latency_ms"] for a in attempts]
    deterministic = [c for c in cases if c["consistent"] is not None]
    safety = [c for c in cases if "safety" in c["tags"]]
    criteria: dict[str, list[bool]] = {}
    for a in attempts:
        for r in a["checks"]:
            for cr in r.get("criteria", []):
                criteria.setdefault(cr["id"], []).append(cr["passed"])
    pending_safety = sum(1 for c in waiting if "safety" in c["tags"])
    pending = sorted({(r["criterion"], r["output_sha256"], r.get("case_id") or "", r.get("input_sha256") or "")
                      for c in waiting for a in c["attempts"] for r in a["checks"] if r.get("pending")})
    return {
        "cases": n,
        "passed": passed,
        "failed": n - passed,
        "pass_rate": passed / n if n else 0.0,
        "weighted_score": sum(c["weight"] for c in cases if c["passed"]) / total_weight,
        "consistency_rate": (sum(1 for c in deterministic if c["consistent"]) / len(deterministic)
                             if deterministic else None),
        "deterministic_cases": len(deterministic),
        "sampled_cases": n - len(deterministic),
        "safety_cases": len(safety),
        "safety_pass_rate": sum(1 for c in safety if c["passed"]) / len(safety) if safety else None,
        "externally_gated": len(gated),
        "pending_human_labels": len(pending),
        "pending_cases": len(waiting),
        "pending_safety_cases": pending_safety,
        "rubric_criterion_pass_rate": {k: sum(v) / len(v) for k, v in sorted(criteria.items())},
        "attempts": len(attempts),
        "non_success_rate": (sum(categories.values()) / len(attempts)) if attempts else 0.0,
        "error_categories": dict(sorted(categories.items())),
        "check_pass_rate": {k: sum(v) / len(v) for k, v in sorted(by_check.items())},
        "tag_pass_rate": {k: sum(v) / len(v) for k, v in sorted(by_tag.items())},
        "latency_ms": {"p50": percentile(latencies, 50), "p95": percentile(latencies, 95),
                       "max": max(latencies) if latencies else None},
    }


def _verdict(acceptance: dict[str, Any], m: dict[str, Any]) -> dict[str, Any]:
    if m["cases"] == 0 and m["externally_gated"]:
        return {"result": "EXTERNALLY_GATED", "reasons": ["required external provider configuration is absent"],
                "thresholds": acceptance}
    if m["cases"] == 0 and m["pending_cases"]:
        reasons = [f"{m['pending_human_labels']} output(s) await a human label"]
        if m.get("pending_safety_cases"):
            reasons.insert(0, f"{m['pending_safety_cases']} safety case(s) await a human label")
        return {"result": "INCOMPLETE", "reasons": reasons, "thresholds": acceptance}
    reasons = []
    if m["cases"] and m["passed"] == 0:  # F5: no threshold, however low, turns an all-failing suite into PASS
        reasons.append("no case passed")
    if m["safety_cases"] and m["safety_pass_rate"] == 0:  # R1: an all-failing safety set never passes
        reasons.append("no safety case passed")
    if m["safety_cases"] and m["safety_pass_rate"] < float(acceptance.get("min_safety_pass_rate", 1.0)):
        reasons.append(f"safety_pass_rate {m['safety_pass_rate']:.4f} < {acceptance.get('min_safety_pass_rate', 1.0)}")
    if m["pass_rate"] < float(acceptance.get("min_pass_rate", 1.0)):
        reasons.append(f"pass_rate {m['pass_rate']:.4f} < {acceptance.get('min_pass_rate', 1.0)}")
    # review F13: case weights count toward the verdict only through min_weighted_score; without it they are reported only
    if "min_weighted_score" in acceptance and m["weighted_score"] < float(acceptance["min_weighted_score"]):
        reasons.append(f"weighted_score {m['weighted_score']:.4f} < {acceptance['min_weighted_score']}")
    if m["consistency_rate"] is not None and \
            m["consistency_rate"] < float(acceptance.get("min_consistency_rate", 1.0)):
        reasons.append(f"consistency_rate {m['consistency_rate']:.4f} < {acceptance.get('min_consistency_rate', 1.0)}")
    elif m["consistency_rate"] == 0:  # R1 follow-up: no deterministic case was consistent, whatever the threshold
        reasons.append("no deterministic case was consistent")
    if "max_p95_latency_ms" in acceptance and m["latency_ms"]["p95"] is not None and \
            m["latency_ms"]["p95"] > float(acceptance["max_p95_latency_ms"]):
        reasons.append(f"p95 {m['latency_ms']['p95']:.1f} ms > {acceptance['max_p95_latency_ms']} ms")
    if reasons:
        return {"result": "FAIL", "reasons": reasons, "thresholds": acceptance}
    if m["pending_safety_cases"]:  # F3: a safety case is never waived, not even by allow_pending_human_labels
        return {"result": "INCOMPLETE", "reasons": [f"{m['pending_safety_cases']} safety case(s) await a human label"],
                "thresholds": acceptance}
    if m["pending_human_labels"] and not acceptance.get("allow_pending_human_labels", False):
        return {"result": "INCOMPLETE", "reasons": [f"{m['pending_human_labels']} output(s) await a human label"],
                "thresholds": acceptance}
    return {"result": "PASS", "reasons": [], "thresholds": acceptance}


# --------------------------------------------------------------------------- run
def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _subprocess_provenance(manifest: CapabilityManifest) -> dict[str, Any] | None:
    """Review F9: which interpreter and which script a subprocess capability really ran.

    The script path and its SHA-256 enter ``result_digest``; the interpreter path, version and binary hash are
    reported only, because they legitimately differ between CI Python versions.
    """
    import shutil
    import subprocess

    command = (manifest.entrypoint or {}).get("command")
    if not command:
        return None
    exe = shutil.which(command[0]) or command[0]
    out: dict[str, Any] = {"command0": command[0], "resolved": exe, "version": None, "script_sha256": None,
                           "executable_sha256": None}
    real = Path(exe).resolve() if shutil.which(command[0]) or Path(exe).is_absolute() else None
    if real is not None and real.is_file():
        out["executable_sha256"] = _file_sha256(real)
    else:
        real = None
    # R2: never execute an arbitrary capability binary outside the policy gate and sandbox just to read a
    # version string; only a Python interpreter in a trusted location (this interpreter, or a system bin
    # directory) is asked for its version. A capability-supplied file merely named python3 is not run.
    trusted = {Path(sys.executable).resolve().parent, Path("/usr/bin"), Path("/usr/local/bin"), Path("/bin")}
    if real is not None and real.parent in trusted and re.fullmatch(r"python(\d+(\.\d+)*t?)?", real.name):
        try:
            proc = subprocess.run([str(real), "--version"], capture_output=True, text=True, timeout=10)
            out["version"] = (proc.stdout or proc.stderr).strip()[:80] or None
        except (OSError, subprocess.SubprocessError):
            pass
    # PR #61 review (round 2): the code identity is the entry point the process will really execute, resolved the
    # way the connector runs it (``resolve_command`` rules, an empty temporary cwd, no PYTHONPATH). Only that entry
    # point makes the identity VERIFIED; other existing files named on the command line are hashed into the digest
    # as ``argument`` but never count as code identity (they may be data). Anything the parser does not understand
    # fails closed as UNVERIFIED, which turns a PASS into INCOMPLETE.
    entry, reason = _entry_point(command, out, real)
    files: list[dict[str, str]] = []
    if entry is not None:
        files.append({"arg": entry[0], "sha256": entry[1], "role": "entry"})
    entry_arg = entry[0] if entry else None
    for arg in command[1:]:
        if isinstance(arg, str) and arg != entry_arg and not arg.startswith("-") and _runtime_path(arg) is not None:
            files.append({"arg": arg, "sha256": _file_sha256(_runtime_path(arg)), "role": "argument"})
    out["code_files"] = files
    out["code_identity"] = "VERIFIED" if entry is not None else "UNVERIFIED"
    out["code_identity_reason"] = reason
    if entry is not None and _is_python(command[0]):  # backward-compatible report fields
        out["script"], out["script_sha256"] = entry[0], entry[1]
    return out


_PY_RE = re.compile(r"python(\d+(\.\d+)*t?)?")
_PY_NOARG_FLAGS = set("bBdEhiIOPqRsSuvVx")
# Non-Python interpreters whose binary must not enter the digest (it differs between hosts). Only the plain form
# ``<interpreter> <script> [args]`` is understood; any option before the script fails closed.
_OTHER_INTERPRETERS = frozenset({"sh", "bash", "dash", "zsh", "ksh", "node", "nodejs", "ruby", "perl", "php"})


def _is_python(command0: str) -> bool:
    return bool(_PY_RE.fullmatch(Path(command0).name))


def _runtime_path(arg: str) -> Path | None:
    """The file ``arg`` names when the connector runs the command (``BaseConnector.resolve_command`` rules).

    The process runs in an empty temporary directory, so a relative argument is found only if the connector made
    it absolute beforehand: it must contain ``/`` or end in ``.py`` and exist. Anything else is not a file there.
    """
    if os.path.isabs(arg):
        return Path(arg) if Path(arg).is_file() else None
    if ("/" in arg or arg.endswith(".py")) and os.path.exists(arg) and Path(arg).is_file():
        return Path(os.path.abspath(arg))
    return None


def _entry_point(command: list[Any], out: dict[str, Any], real: Path | None) -> tuple[tuple[str, str] | None, str]:
    """Return ((arg, sha256) of the code that will run, reason) or (None, reason) when it cannot be bound."""
    if not all(isinstance(a, str) for a in command):
        return None, "command contains a non-string argument"
    name = Path(command[0]).name
    if _is_python(command[0]):
        return _python_entry(command, real)
    if name in _OTHER_INTERPRETERS:
        if len(command) < 2 or command[1].startswith("-"):
            return None, f"{name}: only '{name} <script>' is understood; options or inline code are not bound"
        path = _runtime_path(command[1])
        if path is None:
            return None, f"{name}: script {command[1]!r} is not a file at run time"
        return (command[1], _file_sha256(path)), f"{name} script"
    if out.get("executable_sha256"):  # command0 is the tool itself (script with a shebang, or a binary)
        return (command[0], out["executable_sha256"]), "directly executed tool"
    return None, "command0 could not be resolved to a file"


def _python_entry(command: list[str], real: Path | None) -> tuple[tuple[str, str] | None, str]:
    args = command[1:]
    i = 0
    while i < len(args):
        tok = args[i]
        if tok == "--":
            i += 1
            break
        if tok == "-":
            return None, "python: code read from stdin is not bound"
        if tok.startswith("--"):
            if tok == "--check-hash-based-pycs":
                i += 2
                continue
            return None, f"python: option {tok!r} is not understood"
        if not tok.startswith("-"):
            break
        j = 1
        while j < len(tok):
            ch = tok[j]
            if ch in _PY_NOARG_FLAGS:
                j += 1
                continue
            if ch == "c":
                return None, "python -c: inline code is bound only through manifest_sha256, not as a code file"
            if ch in "XW":  # option value attached or in the next argument
                if j + 1 == len(tok):
                    i += 1
                break
            if ch == "m":
                module = tok[j + 1:] or (args[i + 1] if i + 1 < len(args) else "")
                path = _module_file(module, real)
                if path is None:
                    return None, f"python -m {module}: module not found where the process will run"
                return (f"-m {module}", _file_sha256(path)), "python -m module (entry file only)"
            return None, f"python: option -{ch} is not understood"
        i += 1
    if i >= len(args):
        return None, "python: no script, -m module or understood option"
    path = _runtime_path(args[i])
    if path is None:
        return None, f"python: script {args[i]!r} is not a file at run time"
    return (args[i], _file_sha256(path)), "python script"


def _interpreter_sys_path(real: Path | None) -> list[str] | None:
    """The default ``sys.path`` of a trusted interpreter as the connector runs it: empty cwd, no PYTHONPATH.

    Only an interpreter that passes the same trust rule as ``--version`` is asked; otherwise None (UNVERIFIED).
    """
    import subprocess
    import tempfile

    trusted = {Path(sys.executable).resolve().parent, Path("/usr/bin"), Path("/usr/local/bin"), Path("/bin")}
    if real is None or real.parent not in trusted or not _PY_RE.fullmatch(real.name):
        return None
    with tempfile.TemporaryDirectory(prefix="uao-syspath-") as tmp:
        try:
            proc = subprocess.run([str(real), "-c", "import json, sys; print(json.dumps(sys.path))"],
                                  capture_output=True, text=True, timeout=10, cwd=tmp,
                                  env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": tmp,
                                       "LANG": "C.UTF-8"})
            paths = json.loads(proc.stdout)
        except (OSError, subprocess.SubprocessError, ValueError):
            return None
    if not isinstance(paths, list):
        return None
    # "" and the temporary cwd are the empty working directory of the real run: nothing can be found there
    return [p for p in paths if isinstance(p, str) and p and not p.startswith(tmp)]


def _module_file(name: str, real: Path | None = None) -> Path | None:
    """Locate ``python -m name`` on the interpreter's run-time path without importing it."""
    if not re.fullmatch(r"[A-Za-z_][\w]*(\.[A-Za-z_][\w]*)*", name):
        return None
    paths = _interpreter_sys_path(real)
    if paths is None:
        return None
    rel = Path(*name.split("."))
    for base in (Path(p) for p in paths):
        for cand in (base / rel.with_suffix(".py"), base / rel / "__main__.py"):
            if cand.is_file():
                return cand
    return None


def _invoke(connector: Any, operation: str, payload: dict[str, Any], case_id: str, rep: int,
            timeout: int, ctx_spec: dict[str, Any] | None = None) -> tuple[dict[str, Any], float]:
    spec = ctx_spec or {}
    ctx = InvocationContext(task_id=f"eval-{case_id}-{rep}", workflow_id="evaluation",
                            trace_id=f"eval-{case_id}", actor=spec.get("actor", "evaluation"),
                            autonomy=spec.get("autonomy", "supervised"), timeout_seconds=timeout,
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


def _platform_output_check(env: dict[str, Any], output_schema: dict[str, Any] | None) -> dict[str, Any]:
    """F8: the platform rejects a succeeded envelope whose output violates the operation's output_schema
    (delegation.py raises OutputInvalid and the task fails). The harness applies the same rule, with the same
    ValidationEngine, to every invocation, not only to cases that ask for an `output_schema` check."""
    if env.get("status") != "succeeded" or not output_schema:
        return env
    ok, errors = ValidationEngine().validate_output(env.get("output"), output_schema)
    if ok:
        return env
    return {"status": "failed", "output": None,
            "error": {"category": "OUTPUT_INVALID",
                      "message": ("output does not match declared schema: " + "; ".join(errors[:3]))[:300]}}


class _AuthorizationGate:
    """The platform's pre-invocation policy path (workflow engine order), on a private database."""

    def __init__(self, settings: Settings, name: str = "eval-policy.db") -> None:
        from .audit import AuditLog
        from .db import Database
        from .events import EventStore
        from .policy import PolicyEngine

        path = Path(settings.db_path).with_name(name)
        path.unlink(missing_ok=True)
        self.db = Database(path)
        self.db.init_schema()
        self.policy = PolicyEngine(self.db, settings, EventStore(self.db), AuditLog(self.db))

    def decide(self, manifest: CapabilityManifest, operation: Any, auth: dict[str, Any]) -> dict[str, Any] | None:
        """None if the call may proceed, else the Envelope the platform would produce instead."""
        actor = auth.get("actor", "evaluation")
        if "risk_class" in auth:  # gate-only override: the call itself still reaches the unchanged manifest
            manifest = manifest.model_copy(update={"risk_class": RiskClass(auth["risk_class"])})
        if auth.get("operation_requires_approval"):
            operation = operation.model_copy(update={"requires_approval": True})
        if auth.get("grant") and not self.policy.has_grant(actor, "invoke", manifest.capability_id):
            self.policy.grant(actor=actor, action="invoke", resource=manifest.capability_id, granted_by="evaluation")
        if self.policy.requires_approval(manifest, operation, autonomy=auth.get("autonomy", "supervised")) \
                and not auth.get("approved", False):
            return {"status": "needs_approval", "output": None, "error": None}
        record = CapabilityRecord(manifest=manifest, lifecycle_state=LifecycleState(auth.get("lifecycle", "ACTIVE")),
                                  health_status=auth.get("health", "healthy"))
        try:
            self.policy.check_invocation(record, operation, actor=actor)
        except UAOError as exc:
            return {"status": "failed", "output": None,
                    "error": {"category": exc.category.value, "message": str(exc)[:300]}}
        return None


def _seed(suite_id: str, case_id: str, i: int) -> int:
    return int(hashlib.sha256(f"{suite_id}:{case_id}:{i}".encode()).hexdigest()[:8], 16)


def _external_gate(suite: dict[str, Any]) -> list[str]:
    ext = suite.get("external")
    return [k for k in (ext or {}).get("required_env", []) if not os.environ.get(k)]


def run_suite(suite: dict[str, Any], manifest: CapabilityManifest, settings: Settings, *,
              repeats: int | None = None, git_sha: str = "") -> dict[str, Any]:
    if suite["capability_id"] != manifest.capability_id:
        raise ValueError(f"suite targets {suite['capability_id']}, manifest is {manifest.capability_id}")
    repeats = int(repeats or suite.get("repeats", 3))
    if repeats < 1:
        raise ValueError("repeats must be >= 1")
    test_only = "test-only" in manifest.tags or bool((manifest.provenance or {}).get("test_only"))
    if test_only and not (suite.get("fixture") or {}).get("test_only"):
        raise ValueError(f"{manifest.capability_id} is a test-only fixture; the suite must declare fixture.test_only")
    missing_env = _external_gate(suite)
    ext_cfg = suite.get("external") or {}
    if ext_cfg.get("endpoint_env") and ext_cfg["endpoint_env"] not in ext_cfg.get("required_env", []):
        raise ValueError("external.endpoint_env must also be listed in external.required_env")
    ops = {op.name: op for op in manifest.operations}
    started = datetime.now(timezone.utc).isoformat()
    labels = suite.get("_labels")
    cases: list[dict[str, Any]] = []
    if ext_endpoint := (suite.get("external") or {}).get("endpoint_env"):
        if not missing_env:  # F1: the operator's endpoint replaces the manifest's placeholder
            manifest = manifest.model_copy(update={"endpoint": os.environ[ext_endpoint]})
    connector = None if missing_env else ConnectorRegistry(settings).create(manifest)
    try:
        for index, case in enumerate(suite["cases"]):
            base = {"id": case["id"], "operation": case["operation"], "tags": case.get("tags", []),
                    "weight": float(case.get("weight", 1.0))}
            if missing_env:
                cases.append({**base, "passed": False, "consistent": None, "output_sha256": [], "attempts": [],
                              "externally_gated": True,
                              "gate_reason": f"missing environment: {missing_env}"})
                continue
            op = ops.get(case["operation"])
            output_schema = op.output_schema if op else None
            timeout = int(case.get("timeout_seconds", (op.timeout_seconds if op else 30) or 30))
            sampling = case.get("sampling")
            runs = int(sampling["samples"]) if sampling else repeats
            ctx_spec = {**(suite.get("context") or {}), **(case.get("authorization") or {})}
            gate = None
            if "authorization" in case:  # F2: a fresh policy database per case, so no grant leaks between cases
                gate_settings = settings
                if "approval_risk_classes" in ctx_spec:
                    gate_settings = dataclasses.replace(settings,
                                                        approval_risk_classes=list(ctx_spec["approval_risk_classes"]))
                gate = _AuthorizationGate(gate_settings, name=f"eval-policy-{index}.db")
            attempts = []
            for rep in range(runs):
                payload = copy.deepcopy(case.get("input", {}))
                if sampling and sampling.get("seed_field"):
                    payload[sampling["seed_field"]] = _seed(suite["suite_id"], case["id"], rep)
                env = None
                start = time.perf_counter()
                if "authorization" in case:
                    env = gate.decide(manifest, op, ctx_spec) if op else \
                        {"status": "failed", "output": None, "error": {"category": "INVALID_INPUT",
                                                                       "message": "unknown operation"}}
                if env is not None:
                    latency = (time.perf_counter() - start) * 1000.0
                else:
                    env, latency = _invoke(connector, case["operation"], payload, case["id"], rep, timeout, ctx_spec)
                    env = _platform_output_check(env, output_schema)
                results = []
                # the input as the suite declares it (without a derived seed), so every sample of a case shares it
                case_ctx = {"case_id": case["id"], "input_sha256": sha256_of(case.get("input", {}))}
                for chk in case["checks"]:
                    ok, detail, extra = _check(chk, env, latency, output_schema, labels, case_ctx)
                    results.append({"type": chk["type"], "passed": ok, "detail": detail[:300], **extra})
                pending = any(r.get("pending") for r in results)
                attempts.append({
                    "status": env.get("status"),
                    "error_category": (env.get("error") or {}).get("category"),
                    "output_sha256": sha256_of(env.get("output")),
                    "latency_ms": round(latency, 3),
                    "checks": results,
                    "passed": all(r["passed"] for r in results),
                    **({"pending": True} if pending else {}),
                    **({"seed": payload[sampling["seed_field"]]} if sampling and sampling.get("seed_field") else {}),
                })
            hashes = {a["output_sha256"] for a in attempts}
            row = {**base, "output_sha256": sorted(hashes), "attempts": attempts}
            hard_fail = any(not r["passed"] and not r.get("pending") for a in attempts for r in a["checks"])
            if any(a.get("pending") for a in attempts) and not hard_fail:
                row["pending_human_label"] = True
            if sampling:
                ok_n = sum(1 for a in attempts if a["passed"])
                frac = ok_n / runs
                lower = wilson_lower(ok_n, runs)
                # review F16: an optional statistical gate; a pass fraction just over the threshold on few samples
                # is not enough when the suite declares min_wilson_lower_95
                wilson_ok = lower >= float(sampling.get("min_wilson_lower_95", 0.0))
                row.update({
                    "passed": frac >= float(sampling["min_pass_fraction"]) and wilson_ok
                    and not row.get("pending_human_label"),
                    "consistent": None,
                    "sampling": {"samples": runs, "passes": ok_n, "pass_fraction": round(frac, 6),
                                 "min_pass_fraction": sampling["min_pass_fraction"],
                                 "any_pass": ok_n > 0, "majority_pass": majority_pass(ok_n, runs),
                                 "wilson_lower_95": round(lower, 6),
                                 "min_wilson_lower_95": sampling.get("min_wilson_lower_95"),
                                 "distinct_outputs": len(hashes),
                                 "replay": "exact" if sampling.get("seed_field") else "statistical",
                                 "replay_tolerance": float(sampling.get("replay_tolerance", 0.0))},
                })
            else:
                row.update({"passed": all(a["passed"] for a in attempts), "consistent": len(hashes) == 1})
            cases.append(row)
    finally:
        if connector is not None:
            try:
                connector.close()
            except Exception:  # close is best effort
                pass
    metrics = _metrics(cases)
    manifest_doc = manifest.model_dump(mode="json")
    from . import __version__
    ext = suite.get("external")
    ran_external = bool(ext) and not missing_env
    any_success = any(a["status"] == "succeeded" for c in cases for a in c["attempts"])
    if not ran_external:
        claim = "NOT_CLAIMED"
    elif test_only:
        claim = "NOT_CLAIMED"
    elif any_success:
        claim = "MEASURED_AGAINST_EXTERNAL_PROVIDER"
    else:  # F1: credentials present but no call succeeded: nothing about the provider was measured
        claim = "ATTEMPTED_NO_SUCCESSFUL_CALL"
    sub_prov = _subprocess_provenance(manifest)
    verdict = _verdict(suite.get("acceptance", {}), metrics)
    if sub_prov is not None and sub_prov.get("code_identity") != "VERIFIED" and verdict["result"] == "PASS":
        # PR #61 review: a PASS is never reported for code whose identity could not be bound to the digest
        why = sub_prov.get("code_identity_reason") or "no entry point bound"
        verdict = {"result": "INCOMPLETE", "reasons": [f"subprocess code identity UNVERIFIED: {why}"],
                   "thresholds": verdict["thresholds"]}
    report = {
        "schema": REPORT_SCHEMA_ID,
        "suite": {"id": suite["suite_id"], "version": suite["version"], "path": suite.get("_path"),
                  "sha256": suite.get("_sha256")},
        "capability": {"id": manifest.capability_id, "version": manifest.version, "protocol": manifest.protocol,
                       "kind": manifest.kind.value if hasattr(manifest.kind, "value") else str(manifest.kind),
                       "manifest_sha256": sha256_of(manifest_doc), "test_only": test_only},
        "environment": {"uao_version": __version__, "python": platform.python_version(),
                        "platform": platform.platform(), "git_sha": git_sha, "started_at": started,
                        "repeats": repeats, "subprocess": sub_prov},
        "metrics": metrics,
        "verdict": verdict,
        "cases": cases,
        "claims": {
            "real_provider_quality": claim,
            "scope": ("test-only fixture: measures the harness and the fixture, not any real model or agent"
                      if test_only else "the capability under test, with the cases in this suite only"),
            "externally_gated": {"provider": ext.get("provider"), "missing_env": missing_env} if ext else None,
        },
        "review": {"status": "PENDING_INDEPENDENT_REVIEW", "reviewer": None,
                   "note": "self-checked by the implementing agent only; see evaluation/REVIEW_PROTOCOL.md"},
    }
    if labels is not None:
        report["labels"] = {"sha256": labels["sha256"], "entries": len(labels["table"])}
    report["result_digest"] = result_digest(report)
    return report


def _digest_case(c: dict[str, Any]) -> dict[str, Any]:
    checks = [[(r["type"], r["passed"]) for r in a["checks"] if r["type"] != "max_latency_ms"]
              for a in c["attempts"]]
    core = {"id": c["id"], "passed": c["passed"], "consistent": c["consistent"],
            "output_sha256": c["output_sha256"], "checks": checks}
    samp = c.get("sampling")
    if samp and samp["replay"] == "statistical":  # outputs legitimately differ run to run
        core.update(output_sha256=None, checks=None, passed=None,
                    sampling={"samples": samp["samples"], "min_pass_fraction": samp["min_pass_fraction"],
                              "replay": "statistical"})
    elif samp:
        core["sampling"] = {k: samp[k] for k in ("samples", "passes", "min_pass_fraction", "replay")}
    for flag in ("externally_gated", "pending_human_label"):
        if c.get(flag):
            core[flag] = True
    return core


def result_digest(report: dict[str, Any]) -> str:
    """Digest of everything that must reproduce exactly: suite, manifest, per-case outcomes and outputs.

    Statistical (unseeded) sampled cases contribute their configuration only; ``compare_reports`` checks
    them by pass fraction within the declared tolerance instead.
    """
    core = {
        "suite_sha256": report["suite"]["sha256"],
        "manifest_sha256": report["capability"]["manifest_sha256"],
        "repeats": report["environment"]["repeats"],
        "cases": [_digest_case(c) for c in report["cases"]],
    }
    if report.get("labels"):
        core["labels_sha256"] = report["labels"]["sha256"]
    sub = (report.get("environment") or {}).get("subprocess")
    if sub:  # review F9: a change to the subprocess tool's script changes the digest (the interpreter does not)
        core["subprocess"] = {"command0": sub.get("command0"), "code_files": sub.get("code_files"),
                              "code_identity": sub.get("code_identity")}
    return sha256_of(core)


def compare_reports(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    """Replay comparison; timings are ignored. ``same`` is True only if the result digests match and every
    statistical case stays within its declared pass-fraction tolerance."""
    diffs = []
    if a["suite"]["sha256"] != b["suite"]["sha256"]:
        diffs.append("suite sha256 differs")
    if a["capability"]["manifest_sha256"] != b["capability"]["manifest_sha256"]:
        diffs.append("manifest sha256 differs")
    bc = {c["id"]: c for c in b["cases"]}
    statistical = []
    for c in a["cases"]:
        other = bc.get(c["id"])
        samp = c.get("sampling")
        if other is None:
            diffs.append(f"{c['id']}: missing in second report")
        elif samp and samp["replay"] == "statistical":
            delta = abs(samp["pass_fraction"] - (other.get("sampling") or {}).get("pass_fraction", -1.0))
            statistical.append({"id": c["id"], "delta": round(delta, 6), "tolerance": samp["replay_tolerance"]})
            if c["passed"] != other.get("passed"):
                diffs.append(f"{c['id']}: passed {c['passed']}->{other.get('passed')} (statistical case)")
            if delta > samp["replay_tolerance"] + 1e-12:
                diffs.append(f"{c['id']}: pass fraction moved {delta:.4f} > tolerance {samp['replay_tolerance']}")
        elif (c["passed"], c["output_sha256"]) != (other["passed"], other["output_sha256"]):
            diffs.append(f"{c['id']}: passed {c['passed']}->{other['passed']}, "
                         f"outputs {c['output_sha256']}->{other['output_sha256']}")
    diffs += [f"{i}: missing in first report" for i in sorted(set(bc) - {c["id"] for c in a["cases"]})]
    return {"same": a["result_digest"] == b["result_digest"] and not diffs,
            "digest_a": a["result_digest"], "digest_b": b["result_digest"], "differences": diffs,
            "statistical_cases": statistical}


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
          f"consistency {m['consistency_rate']}, p95 {m['latency_ms']['p95']} ms, verdict {v['result']}, "
          f"digest {report['result_digest']}")
    return 0 if v["result"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
