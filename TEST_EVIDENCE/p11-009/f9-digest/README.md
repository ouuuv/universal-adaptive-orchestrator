# UAO-P11-009 review F9 (completion) and the PR #58 review LOW follow-up (2026-12-18)

F9 before this change: the provenance of the subprocess interpreter and script was reported, but it did not enter
`result_digest`, so a change to a tool's code with unchanged outputs on the covered inputs was invisible to the
baseline replay.

Changes:
- `result_digest` now includes `environment.subprocess.{command0, script, script_sha256}`. The interpreter path,
  version and binary hash stay report-only, because CI runs Python 3.11 to 3.14 and must reproduce one digest.
- `evaluation/baseline_digests.json`: exactly the 7 subprocess suites changed. The 4 builtin suites and the
  externally gated suite are unchanged. Outcomes, outputs and verdicts are unchanged.
- `_check`: a case-scoped `human_label` check without both `case_id` and `input_sha256` is now pending and never
  matches an output-only label. Before, it fell back to the key `(criterion, digest, None, None)`. This was not
  reachable through `run_suite`, but it was fail-open by construction.

Evidence:
- `PYTHONPATH=src pytest tests/test_evaluation_review_fixes.py tests/test_evaluation.py tests/test_evaluation_scope.py`:
  198 passed (Python 3.14.8, local), including `test_suites_reproduce_the_pinned_baseline_digests`.
- `mutation_checks.py` -> `mutation_checks.log`: 3/3 mutants killed at `5126a91` (superseded; see the sections below for the current 16/16).

Not done by this change: F18 (the mutants M5, M6 and M13 and the section 2 coverage gaps) stays open, so UAO-P11-009
is not closed.

## Response to the review on PR #61 (CHANGES_REQUESTED 6408077774)

- The code identity now covers every file the command names (`environment.subprocess.code_files`), not only
  `command[1]`: `python3 -u tool.py`, `python3 -m pkg.tool` (located on disk without importing it) and a
  directly executed script or binary (command0 itself is hashed when it is not a Python interpreter).
- `code_identity` is `VERIFIED` only when at least one file was hashed. Otherwise it is `UNVERIFIED`, and a
  `PASS` verdict is downgraded to `INCOMPLETE` (fail closed).
- `result_digest` binds `command0`, `code_files` and `code_identity`. The interpreter binary and its version stay
  report-only, so Python 3.11–3.14 reproduce one digest.
- Mutants: 8/8 killed at `f7177e3`. Only pytest exit code 1 counts as a kill. (The committed log and SHA256SUMS were not updated in that commit; this is corrected below.)
- The baseline was regenerated. The digests changed for the 7 subprocess suites only, and all 12 verdicts are
  unchanged.
- **Known limit, not closed:** modules that the named file imports (for example sibling helpers) are not hashed.
  Only the named entry files are. Covering the full import closure needs either an import-graph tool or
  sandbox-time tracing. It is recorded as `UNVERIFIED` coverage, not as done.

## Response to the second review on PR #61 (uooouy, CHANGES_REQUESTED on `f7177e3`), 2026-12-19

- **Evidence integrity (HIGH):** `mutation_checks.log` is now the real output of the current harness (16/16), and
  `SHA256SUMS` was regenerated and checks OK (`sha256sum -c SHA256SUMS`).
- **Data files no longer count as code (MEDIUM):** only the entry point that the process really executes makes
  `code_identity` `VERIFIED`. Other files that exist on the command line still enter `result_digest`, but with
  `role: argument`, and they never make the identity `VERIFIED`. `python3 -m not_on_disk_tool data.yaml` and
  `python3 -c CODE data.yaml` are now `UNVERIFIED` and reported with a `code_identity_reason`, so a PASS becomes
  INCOMPLETE.
- **Hash what runs, where it runs (MEDIUM):** the entry point is resolved exactly as the connector runs it:
  - `BaseConnector.resolve_command` rules: a relative path counts only if it contains `/` or ends in `.py`;
  - an empty temporary cwd;
  - no PYTHONPATH.

  `-m` modules are looked up on the default `sys.path` of the trusted interpreter. It is queried from an empty
  temporary directory with a cleared environment, with the same trust rule as the existing `--version` probe. A
  file that is merely named `python3` is never executed. The cwd case from the review
  (`cd /tmp && python3 -m examples.tools.echo_tool` fails) is therefore `UNVERIFIED`.
- **Interpreter options are parsed, not guessed:**
  - Recognized: no-argument flags, combined flags, `-X`/`-W` with an attached or separate value, `--`, and
    `--check-hash-based-pycs`.
  - Fail closed as `UNVERIFIED`: `-c`, stdin (`-`), any other long option and any unknown short option.
- **Non-Python interpreters** (`sh`, `bash`, `dash`, `zsh`, `ksh`, `node`, `nodejs`, `ruby`, `perl`, `php`):
  - Only `<interpreter> <script>` is bound. Their binary hash stays report-only, which fixes cross-host
    reproducibility.
  - Options or inline code before the script fail closed.
- Baseline: the same 7 subprocess suites changed digest, because each entry now carries a role. All 12 verdicts are
  unchanged, and `tools/eval_suite.py --baseline evaluation/baseline_digests.json` returns rc=0 with 12/12 matches.
- Tests: `PYTHONPATH=src pytest tests/test_evaluation_review_fixes.py tests/test_evaluation.py
  tests/test_evaluation_scope.py` gives 221 passed (Python 3.14, local).
- Mutants: 16/16 killed. These are M1–M8, rewritten for the new code, and R1–R8 for this review:
  - R1: `-m` resolved from the harness cwd and sys.path;
  - R2: a data file makes the identity VERIFIED;
  - R3: the run-time path rule is ignored;
  - R4: an untrusted interpreter is asked for its sys.path;
  - R5: other interpreters are treated as the tool;
  - R6: stdin code is accepted;
  - R7: argument files are left out of the digest;
  - R8: an unknown long option is accepted.
- **Known limits, still open:**
  - Modules that the entry file imports are not hashed (the import closure).
  - A module found under `-m` is bound by its entry file only.
  - The hash is taken before the run, not at exec time (TOCTOU, low).
  - The sandboxed (bwrap) path is resolved with the same rules, but its read-only bind set is not re-checked here.

  F9 is therefore improved, not complete, and F18 stays open. UAO-P11-009 stays IN_PROGRESS.
