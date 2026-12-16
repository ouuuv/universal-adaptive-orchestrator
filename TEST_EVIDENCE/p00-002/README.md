# UAO-P00-002 evidence: responsibility matrix and escalation paths (DRAFT)

Status: **IN_PROGRESS (60%)**. The acceptance criterion is "مصفوفة مسؤوليات ومسارات تصعيد **معتمدة**" (an **approved** responsibility matrix and escalation paths), and the matrix is a draft awaiting the project owner's approval. This evidence shows that the draft is well-formed and consistent with the code. It does not show approval.

## What exists

| file | role |
|---|---|
| `governance/responsibility_matrix.yaml` | source: 9 roles, 12 decision areas (R/A/C/I, exactly one A), 5 escalation paths with time limits, separation of duties, open questions |
| `governance/RESPONSIBILITY_MATRIX.md` | generated view (Arabic); never edited by hand |
| `tools/build_governance.py` | validator and renderer; `--check` fails if the view is stale or the source is invalid |
| `tests/test_governance_matrix.py` | 19 tests, 10 of them negative |

## Results

| command | interpreter | result |
|---|---|---|
| `pytest -o addopts="" -v tests/test_governance_matrix.py tests/test_governance_records.py` | 3.11 / 3.13 / 3.14 | 28 passed, 0 failed, 0 skipped each (`pytest-py3.*.txt`) |
| `python tools/build_governance.py --check` | 3.13 | governance views up to date |
| `tools/build_active_roadmap.py --check`, `tools/build_traceability.py --check` | 3.13 | up to date |

The 10 negative cases are: two accountable roles, an undefined role, no responsible role, no record location, a duplicate area, an unknown platform role, an escalation with one level, an escalation without a time limit, a stand-in that is not a role, and no escalation paths. A stale generated view is a further negative test.

## Critical self-review

- **Validator bug found by a test (fixed):** when `A` held a list, the validator crashed with a `TypeError` instead of reporting "exactly one accountable role".
- **Open question Q1 (not resolved by the implementer):**
  - `GOVERNANCE.md` and `.github/CODEOWNERS` name `@uooouy` as project owner, but `@uooouy` is also the account the implementing agent commits from.
  - `EXECUTION_STATUS.md` records `xuuux-voox` as the owner's account.
  - `ouuuv` is an organization (GitHub API: `type: Organization`), not a person.
  - Until the owner answers, nothing in this matrix treats an action by `@uooouy` as separation of duties.
- **The existing `GOVERNANCE.md` decision-rights table was not edited.** The matrix is a proposal; superseding that table is part of the owner's approval.
- **Roles without a named holder:** 7 of 9. Five are held by the project owner until assigned. The independent reviewer and the OT site owner have no stand-in, so OT write approval is impossible until the site owner is named. This matches the code, which requires `site_owner` and `safety_officer`.
- **Merge act:** the merge act is delegated to the implementing agent under directive v5.0 §15.4 conditions. Accountability stays with the owner, as noted in the matrix.
- **A test was narrowed:**
  - `tests/test_governance_records.py` asserted that only P00-001 carries the change id prefix `ST-OWNER-2026-12-17`.
  - P00-002 now uses that prefix as IN_PROGRESS.
  - The test now asserts that only P00-001 is **DONE** under that prefix, and that every other item under it is not DONE. This is the property the directive states ("Do not close any other Work ID").
- **Full-suite note:**
  - A local full run with heavy parallel load had two failures in `tests/distributed/test_perf_bench_smoke.py`: no warm-up workflows discarded, and a negative `task_dispatch_wait` minimum of −3.93 ms.
  - Rerun alone, the same tests passed 2/2.
  - The negative wait is a real anomaly (it looks like a clock comparison between processes), recorded here rather than hidden. It is outside this PR and untouched by it.
  - CI on the PR head is the authoritative full run.

## Not done here

- Owner approval.
- Assigning holders.
- Replacing the `GOVERNANCE.md` table.
