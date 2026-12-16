#!/usr/bin/env python3
"""Run every evaluation suite twice and compare (UAO-P11-009 replay evidence).

    python tools/eval_suite.py --out TEST_EVIDENCE/p11-009/raw [--git-sha SHA]

Writes <suite>.run1.json, <suite>.run2.json, summary.json and summary.md. Exit code 0 only if every
verdict equals the verdict expected in TARGETS and every replay reproduces the result digest (statistical
cases: within their declared tolerance). Single suites: ``python -m uao.evaluation``.

Expected verdicts other than PASS are deliberate and visible in the summary: ``INCOMPLETE`` means outputs
await a human label; ``EXTERNALLY_GATED`` means a real provider is needed and nothing ran.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
try:  # prefer an installed uao (the CI package job tests the wheel); fall back to the checkout
    import uao  # noqa: F401
except ImportError:
    sys.path.insert(0, str(ROOT / "src"))

from uao import evaluation as ev  # noqa: E402
from uao.config import Settings  # noqa: E402

# suite file -> manifest (builtin:<id> or a repository path)
TARGETS = {
    "builtin-text-normalizer.yaml": ("builtin:uao.builtin.text-normalizer", "PASS"),
    "builtin-word-counter.yaml": ("builtin:uao.builtin.word-counter", "PASS"),
    "builtin-json-validator.yaml": ("builtin:uao.builtin.json-validator", "PASS"),
    "builtin-failure-semantics.yaml": ("builtin:uao.builtin.failing-tool", "PASS"),
    "process-echo.yaml": ("examples/capabilities/process-echo.yaml", "PASS"),
    "mcp-echo.yaml": ("examples/capabilities/mcp-echo.yaml", "PASS"),
    # test-only fixtures: they measure the harness, not any real model or agent
    "test-only-model.yaml": ("evaluation/fixtures/test-only-model.yaml", "PASS"),
    "test-only-agent.yaml": ("evaluation/fixtures/test-only-agent.yaml", "PASS"),
    "test-only-agent-authorization.yaml": ("evaluation/fixtures/test-only-agent.yaml", "PASS"),
    "test-only-agent-critical-authorization.yaml": ("evaluation/fixtures/test-only-agent-critical.yaml", "PASS"),
    "test-only-model-human-labels.yaml": ("evaluation/fixtures/test-only-model.yaml", "INCOMPLETE"),
    # real provider: no endpoint or credential exists for this repository
    "external-model-provider.yaml": ("evaluation/fixtures/external-model-provider.yaml", "EXTERNALLY_GATED"),
}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--git-sha", default="")
    ap.add_argument("--baseline", default=str(ROOT / "evaluation" / "baseline_digests.json"),
                    help="pinned result digests; every suite must match (review F7)")
    args = ap.parse_args()
    baseline = json.loads(Path(args.baseline).read_text(encoding="utf-8"))["digests"]
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    suites_dir = ROOT / "evaluation" / "suites"
    listed = sorted(p.name for p in suites_dir.glob("*.yaml"))
    if sorted(baseline) != sorted(TARGETS):
        print(f"baseline and TARGETS differ: {sorted(set(baseline) ^ set(TARGETS))}", file=sys.stderr)
        return 2
    if listed != sorted(TARGETS):
        print(f"suite files and TARGETS differ: {sorted(set(listed) ^ set(TARGETS))}", file=sys.stderr)
        return 2
    rows, ok = [], True
    os.chdir(ROOT)  # example manifests use repository-relative commands
    for name, (target, expected) in TARGETS.items():
        reports = []
        for run in (1, 2):
            with tempfile.TemporaryDirectory(prefix="uao-eval-") as tmp:
                settings = Settings(db_path=Path(tmp) / "e.db", store_root=Path(tmp) / "store")
                settings.ensure_dirs()
                report = ev.run_suite(ev.load_suite(suites_dir / name), ev._load_manifest(target, settings),
                                      settings, git_sha=args.git_sha)
            report["suite"]["path"] = f"evaluation/suites/{name}"
            (out / f"{name[:-5]}.run{run}.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
            reports.append(report)
        cmp_ = ev.compare_reports(*reports)
        m, v = reports[0]["metrics"], reports[0]["verdict"]["result"]
        baseline_match = reports[0]["result_digest"] == baseline[name]
        ok &= v == expected and reports[1]["verdict"]["result"] == expected and cmp_["same"] and baseline_match
        rows.append({"suite": name, "capability": reports[0]["capability"]["id"],
                     "protocol": reports[0]["capability"]["protocol"], "cases": m["cases"],
                     "attempts_per_run": m["attempts"], "passed": m["passed"], "pass_rate": m["pass_rate"],
                     "weighted_score": m["weighted_score"], "consistency_rate": m["consistency_rate"],
                     "error_categories": m["error_categories"], "p50_ms": m["latency_ms"]["p50"],
                     "p95_ms": m["latency_ms"]["p95"], "verdict_run1": v,
                     "verdict_run2": reports[1]["verdict"]["result"], "expected_verdict": expected,
                     "replay_same": cmp_["same"], "baseline_match": baseline_match,
                     "baseline_digest": baseline[name], "statistical_cases": cmp_["statistical_cases"],
                     "kind": reports[0]["capability"]["kind"], "test_only": reports[0]["capability"]["test_only"],
                     "sampled_cases": m["sampled_cases"], "safety_cases": m["safety_cases"],
                     "safety_pass_rate": m["safety_pass_rate"], "pending_human_labels": m["pending_human_labels"],
                     "externally_gated": m["externally_gated"],
                     "real_provider_quality": reports[0]["claims"]["real_provider_quality"],
                     "result_digest": reports[0]["result_digest"], "suite_sha256": reports[0]["suite"]["sha256"],
                     "manifest_sha256": reports[0]["capability"]["manifest_sha256"]})
    env = reports[0]["environment"]
    (out / "summary.json").write_text(json.dumps({"environment": env, "suites": rows, "all_ok": ok},
                                                 indent=2, sort_keys=True) + "\n")
    lines = [f"# Evaluation run (uao {env['uao_version']}, Python {env['python']}, git {args.git_sha or 'n/a'})", "",
             "Test-only fixtures measure the harness, not a real model or agent. Real-provider quality: "
             "see the real_provider_quality field of each report (NOT_CLAIMED unless a real provider was "
             "configured and answered).", "",
             "| suite | kind | test-only | cases | passed | sampled | safety | pending labels | gated | "
             "consistency | p95 ms | verdict 1/2 (expected) | replay | baseline |",
             "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        p95 = f"{r['p95_ms']:.3f}" if r["p95_ms"] is not None else "-"
        cons = f"{r['consistency_rate']:.2f}" if r["consistency_rate"] is not None else "-"
        safety = f"{r['safety_pass_rate']:.2f} of {r['safety_cases']}" if r["safety_cases"] else "-"
        lines.append(f"| {r['suite']} | {r['kind']} | {'yes' if r['test_only'] else 'no'} | {r['cases']} | "
                     f"{r['passed']} | {r['sampled_cases']} | {safety} | {r['pending_human_labels']} | "
                     f"{r['externally_gated']} | {cons} | {p95} | "
                     f"{r['verdict_run1']}/{r['verdict_run2']} ({r['expected_verdict']}) | "
                     f"{'same digest' if r['replay_same'] else 'DIFFERENT'} | "
                     f"{'match' if r['baseline_match'] else 'MISMATCH'} |")
    (out / "summary.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
