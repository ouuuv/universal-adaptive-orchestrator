#!/usr/bin/env python3
"""Run every evaluation suite twice and compare (UAO-P11-009 replay evidence).

    python tools/eval_suite.py --out TEST_EVIDENCE/p11-009/raw [--git-sha SHA]

Writes <suite>.run1.json, <suite>.run2.json, summary.json and summary.md. Exit code 0 only if every
verdict is PASS and every replay reproduces the result digest. Single suites: ``python -m uao.evaluation``.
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
    "builtin-text-normalizer.yaml": "builtin:uao.builtin.text-normalizer",
    "builtin-word-counter.yaml": "builtin:uao.builtin.word-counter",
    "builtin-json-validator.yaml": "builtin:uao.builtin.json-validator",
    "builtin-failure-semantics.yaml": "builtin:uao.builtin.failing-tool",
    "process-echo.yaml": "examples/capabilities/process-echo.yaml",
    "mcp-echo.yaml": "examples/capabilities/mcp-echo.yaml",
}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--git-sha", default="")
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    suites_dir = ROOT / "evaluation" / "suites"
    listed = sorted(p.name for p in suites_dir.glob("*.yaml"))
    if listed != sorted(TARGETS):
        print(f"suite files and TARGETS differ: {sorted(set(listed) ^ set(TARGETS))}", file=sys.stderr)
        return 2
    rows, ok = [], True
    os.chdir(ROOT)  # example manifests use repository-relative commands
    for name, target in TARGETS.items():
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
        ok &= v == "PASS" and reports[1]["verdict"]["result"] == "PASS" and cmp_["same"]
        rows.append({"suite": name, "capability": reports[0]["capability"]["id"],
                     "protocol": reports[0]["capability"]["protocol"], "cases": m["cases"],
                     "attempts_per_run": m["attempts"], "passed": m["passed"], "pass_rate": m["pass_rate"],
                     "weighted_score": m["weighted_score"], "consistency_rate": m["consistency_rate"],
                     "error_categories": m["error_categories"], "p50_ms": m["latency_ms"]["p50"],
                     "p95_ms": m["latency_ms"]["p95"], "verdict_run1": v,
                     "verdict_run2": reports[1]["verdict"]["result"], "replay_same": cmp_["same"],
                     "result_digest": reports[0]["result_digest"], "suite_sha256": reports[0]["suite"]["sha256"],
                     "manifest_sha256": reports[0]["capability"]["manifest_sha256"]})
    env = reports[0]["environment"]
    (out / "summary.json").write_text(json.dumps({"environment": env, "suites": rows, "all_ok": ok},
                                                 indent=2, sort_keys=True) + "\n")
    lines = [f"# Evaluation run (uao {env['uao_version']}, Python {env['python']}, git {args.git_sha or 'n/a'})", "",
             "| suite | protocol | cases | passed | pass rate | weighted | consistency | p50 ms | p95 ms | verdict 1/2 | replay |",
             "|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        lines.append(f"| {r['suite']} | {r['protocol']} | {r['cases']} | {r['passed']} | {r['pass_rate']:.2f} | "
                     f"{r['weighted_score']:.2f} | {r['consistency_rate']:.2f} | {r['p50_ms']:.3f} | {r['p95_ms']:.3f} | "
                     f"{r['verdict_run1']}/{r['verdict_run2']} | {'same digest' if r['replay_same'] else 'DIFFERENT'} |")
    (out / "summary.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
