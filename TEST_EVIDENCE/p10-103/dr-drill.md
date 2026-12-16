# UAO-P10-103: backup and restore drill with measured RPO/RTO

Acceptance: "a real restore, with integrity checks and measured numbers". The test is `tests/distributed/test_dr_drill.py::test_dr_drill_backup_restore_rpo_rto`, parameterised over SQLite and PostgreSQL 16. The runbook is `OPERATIONS_RUNBOOKS/backup-restore.md`.

## What the drill does
Everything runs as real OS processes, through the same CLI an operator would use.

1. **Load.** Two control-plane replicas and one worker (4 slots) start. A client thread submits workflows continuously: an external side effect (`acme.payment` to an HTTP sink that counts every request), then a short stepper. For every submission the API acknowledged, it records the wall-clock time of the answer. The pause between submissions is 0.05 s, which gives about 18 workflows per second.
2. **Backups.** `uao dist --store URL backup FILE` runs in a separate process every 3 s, three times, while the load keeps running.
3. **Disaster.** 3 s after the last backup ends, every replica and the worker are killed with SIGKILL. The store is then destroyed: the SQLite file and its `-wal`/`-shm` are deleted, or the PostgreSQL database is dropped `WITH (FORCE)`.
4. **Recovery.** A fresh empty store is created, `uao dist restore <last backup>` runs, and a new replica starts. The worker reconnects with its credential from before the disaster (restored along with the store), and a probe workflow is submitted.

## What is measured and asserted
**RPO.** The drill measures the acknowledged workflows missing after the restore, as a count and as a time window.
- The snapshot falls between the start and end of the backup command, so the window has two bounds: lower `t_fail − backup_end`, upper `t_fail − backup_start`.
- Asserted: nothing acknowledged before the last backup started is lost.
- Asserted: everything acknowledged more than 1.5 s after the backup ended is absent, because the snapshot was already taken.

**RTO.** Each interval is measured from the disaster instant `t_fail` to:
- the end of the restore;
- a replica that is ready and owns all 8 partitions;
- the first new workflow that SUCCEEDED end to end.

Failure-detection and operator-decision time are not included.

**Integrity.** The drill asserts:
- The restore itself checks the sha256 over every record and the per-table row counts. The restored row count equals the backup row count.
- `/v1/audit/verify` passes on the restored chain.
- Every restored workflow reaches SUCCEEDED, including those still open at the snapshot.
- Every effect receipt recorded in UAO matches a receipt issued by the external system, with one receipt per idempotency key.
- A backup with one changed record is refused (`checksum mismatch`), and restoring into a non-empty store is refused (`not empty`).

## Local runs
- **Base commit:** `befd90f`, the head of PR #27, plus the changes of this item. `src/` and `tests/` are identical to the commit that adds this file. The `git diff HEAD` hash in `raw/diff.sha256` covers tracked files only. The new test file was untracked during the run and has not changed since; its sha256 is `1bb2b95e00dbe07d656f30c9bfe4a0ec8b0dcfdaf01f84d726a7f8268eb167b4`.
- **Environment:** Linux 6.1.155, Python 3.12.15 / 3.14.8, PostgreSQL 16.16, a single host.
- **Script:** `raw/run.sh`.

| Run | Command | Tests | Passed | Failed | Errors | Skipped |
|---|---|---|---|---|---|---|
| full py3.12 | `UAO_REQUIRE_SANDBOX=1 /opt/uao/v3.12/bin/python -m pytest -p no:cacheprovider -rfE` | 568 | 382 | 0 | 0 | 186 |
| full py3.14 | same with `/opt/uao/v3.14` | 568 | 382 | 0 | 0 | 186 |
| PG16 `tests/distributed` | `UAO_TEST_PG_URL=... UAO_REQUIRE_PG=1 UAO_TEST_STORE=postgresql ... tests/distributed` | 477 | 298 | 0 | 0 | 179 |
| drill repeat 1 / 2 / 3 | `UAO_TEST_PG_URL=... UAO_REQUIRE_PG=1 ... tests/distributed/test_dr_drill.py` (both stores) | 2 each | 2 each | 0 | 0 | 0 |

The previous head had 381/185 and 297/178. The extra test and the extra skip are the new drill: one store runs, and the other store's case skips.

## Measured numbers
There is one JSON report per drill in `raw/reports/`, nine in total: 5 on SQLite and 4 on PostgreSQL.

| Report | Store | Acked | Lost (RPO count) | RPO window lower / upper (s) | Backup (s) | Restore (s) | Ready, all partitions (s) | First new workflow OK (s) | Rows restored | Open at snapshot → SUCCEEDED | Effects re-sent with same key | Effects without record |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| py3.12 full | SQLite | 220 | 51 | 3.000 / 3.496 | 0.496 | 0.371 | 1.040 | 8.195 | 3821 | 83 | 43 | 0 |
| py3.14 full | SQLite | 224 | 52 | 3.000 / 3.542 | 0.542 | 0.413 | 1.020 | 7.908 | 4011 | 79 | 36 | 0 |
| repeat 1 | SQLite | 220 | 52 | 3.000 / 3.441 | 0.441 | 0.365 | 1.049 | 7.318 | 3980 | 73 | 39 | 0 |
| repeat 2 | SQLite | 221 | 52 | 3.000 / 3.484 | 0.484 | 0.364 | 1.053 | 7.522 | 3943 | 77 | 43 | 0 |
| repeat 3 | SQLite | 223 | 52 | 3.000 / 3.473 | 0.473 | 0.363 | 1.040 | 8.155 | 3924 | 81 | 42 | 0 |
| PG16 dist | PostgreSQL | 219 | 51 | 3.000 / 3.806 | 0.805 | 0.904 | 5.658 | 13.113 | 3855 | 80 | 42 | 0 |
| repeat 1 | PostgreSQL | 217 | 52 | 3.000 / 3.850 | 0.850 | 0.874 | 1.637 | 8.206 | 3892 | 72 | 38 | 0 |
| repeat 2 | PostgreSQL | 221 | 53 | 3.000 / 3.806 | 0.806 | 0.949 | 1.929 | 8.914 | 3956 | 74 | 39 | 0 |
| repeat 3 | PostgreSQL | 216 | 51 | 3.000 / 3.780 | 0.780 | 0.932 | 1.854 | 8.513 | 3888 | 74 | 37 | 0 |

In all 9 drills, `audit verify` was `ok: true`, all restored workflows SUCCEEDED, and both the corrupt backup and the non-empty target were refused.

Reading the numbers:
- **RPO.** In every run, the only data lost is what was acknowledged after the snapshot. The window is at most the backup interval plus the backup duration; here, 3 s after the last backup plus 0.36–0.85 s. Nothing acknowledged before a backup started was lost.
- **RTO.**
  - Restore: 0.36–0.41 s on SQLite and 0.87–0.95 s on PostgreSQL, for about 4,000 rows.
  - Ready with all partitions: about 1.0 s on SQLite. On PostgreSQL it was 1.6–1.9 s in the repeat runs and 5.7 s in the long PG16 suite run (reproduced in the re-run below; cause not investigated).
  - First new workflow succeeded: 7.3–13.1 s. This includes draining the 72–83 workflows that were open at the snapshot, with one 4-slot worker.
- **Effects.** 36–43 effects per run had been applied after the snapshot and were re-sent after the restore with the same `Idempotency-Key`. The external sink answered with the original receipt, so nothing was applied twice there. A receiver that does not deduplicate by key would apply these twice. This is documented as a risk in the runbook. No effect at the external system was left without a UAO record (`0` in every run). This is **measured but not asserted**, and it is not a guarantee. It is 0 here because, with this load, the lost workflows had not started executing before the disaster. With faster workers it can be above zero. The runbook now gives a reconciliation procedure (review note on #28).

## Mutation check
Disabling the PostgreSQL sequence reset in `restore()` (the `setval` block) makes the drill fail. The first new submission after the restore gets `POST /v1/workflows: 500`, a duplicate serial key. The change was reverted, and `src/uao/distributed/backup.py` is unchanged in this item.

## Not covered
- PostgreSQL PITR or WAL archiving.
- Stores of several GB: the export loads each table into memory, and on SQLite it holds the write lock for the whole backup.
- Restore on a separate host.
- Failure-detection time.
- External audit anchors after a restore: the restored chain is shorter than the last anchor, which is expected and must be recorded in the incident.

Raw JUnit, logs and reports are in `raw/`. Local paths are replaced with `{work}`, and hashes are in `raw/SHA256SUMS`.

## Re-run after merging the review fixes (head `8d66c55`)
- **Tree:** `befd90f` → `8d66c55`. This merges main with #25, the #26 certificate-binding fix and the #27 `tenant_usage` fix, plus the runbook note above.
- **Environment and script:** same as above. Raw files are in `raw/rerun-8d66c55/`, with their own `SHA256SUMS`.
- **The tree was clean during the run:** `tree-status.txt` is empty.

| Run | Tests | Passed | Failed | Skipped |
|---|---|---|---|---|
| full py3.12 | 569 | 383 | 0 | 186 |
| full py3.14 | 569 | 383 | 0 | 186 |
| PG16 `tests/distributed` | 478 | 299 | 0 | 179 |
| drill repeat 1 / 2 / 3 (both stores) | 2 each | 2 each | 0 | 0 |

**Measured ranges across these 9 drills:**

| Metric | SQLite | PostgreSQL |
|---|---|---|
| Lost acknowledged workflows | 50–52 | 50–52 |
| RPO window upper bound | 3.40–3.56 s | 3.75–3.90 s |
| Restore | 0.35–0.42 s | 0.88–1.01 s |
| Ready | 1.01–1.08 s | 1.74–1.94 s; 5.54 s inside the full PG16 suite |
| First new workflow | 7.7–8.4 s | 8.3–11.9 s |
| Effects re-sent with the same key | 34–40 | 35–40 |
| Effects without a record | 0 | 0 |
| `audit verify` | ok every run | ok every run |

**PostgreSQL readiness inside the full suite:** it was about 5.5 s in both full-suite runs (5.66 s and 5.54 s), against 1.6–1.9 s in every isolated run. This is now a reproduced pattern, not a single outlier. Its cause has not been investigated. A likely candidate is load left on the shared PostgreSQL server by the preceding tests.
