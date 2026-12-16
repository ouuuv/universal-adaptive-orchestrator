"""P10-103: disaster-recovery drill with measured RPO/RTO (real processes, real CLI).

Timeline of one drill (per store dialect):

1. A 2-replica cluster plus one worker runs a continuous load: a client thread
   submits workflows (external side effect + short stepper) and records, for
   every acknowledged submission, the wall-clock time the API answered.
2. While the load runs, the operator path ``uao dist --store URL backup FILE``
   is executed every ``BACKUP_INTERVAL`` seconds (separate OS process).
3. Disaster: every replica and worker is SIGKILLed and the store is destroyed
   (SQLite file deleted / PostgreSQL database dropped WITH (FORCE)).
4. Recovery: a fresh empty store, ``uao dist restore <latest backup>``, a new
   replica, the *same* worker credential reconnecting, and a probe workflow.

Measured, not assumed:

* RPO -- data acknowledged to clients but absent after restore.  Reported as a
  count and as a time window; the window is bounded by the backup snapshot
  interval ``[backup_start, backup_end]``.  Asserted: nothing acknowledged
  before the snapshot began is lost.
* RTO -- from the disaster instant to (a) restore finished, (b) a replica
  ready with all partitions owned, (c) a new workflow SUCCEEDED end to end.
  Failure-detection time is operator dependent and is *not* included.
* Integrity -- checksum + per-table counts (verified by restore itself),
  ``/v1/audit/verify`` on the restored chain, every restored workflow reaches
  a terminal state, every effect receipt matches the external system, a
  corrupted copy and a non-empty target are both refused.

Set ``UAO_DR_REPORT=<dir>`` to write the measured numbers as JSON.
"""

from __future__ import annotations

import gzip
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
import requests
from harness import SRC, Cluster, _env, new_store_url, pg_admin_url, wait_until

from uao.distributed.builtin_manifests import effect_manifest
from uao.store import SqlStore

BACKUP_INTERVAL = 3.0
BACKUPS = 3
LOAD_AFTER_LAST_BACKUP = 3.0
SUBMIT_PAUSE = 0.05


def _cli(*args: str) -> subprocess.CompletedProcess:
    env = _env()
    env["PYTHONPATH"] = str(SRC) + os.pathsep + env.get("PYTHONPATH", "")
    return subprocess.run([sys.executable, "-m", "uao.cli", "dist", *args], capture_output=True, text=True,
                          env=env, timeout=120)


def _steps(i: int) -> list[dict]:
    return [{"id": "pay", "capability": "acme.payment", "operation": "post", "input": {"data": i}},
            {"id": "s", "capability": "uao.builtin.stepper", "operation": "run", "depends_on": ["pay"],
             "input": {"steps": 2, "step_seconds": 0.05}}]


class Load:
    def __init__(self, api_urls: list[str], token: str) -> None:
        self.urls, self.token = api_urls, token
        self.acked: list[tuple[str, float]] = []
        self.errors = 0
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        i = 0
        while not self.stop.is_set():
            url = self.urls[i % len(self.urls)]
            i += 1
            try:
                r = requests.post(url + "/v1/workflows", timeout=5,
                                  headers={"Authorization": f"Bearer {self.token}"},
                                  json={"goal": f"dr-{i}", "tenant_id": "acme", "steps": _steps(i)})
                if r.status_code in (200, 201, 202):
                    self.acked.append((r.json()["workflow_id"], time.time()))
                else:
                    self.errors += 1
            except requests.RequestException:
                self.errors += 1
            time.sleep(SUBMIT_PAUSE)


def _destroy(kind: str, url: str) -> None:
    if kind == "sqlite":
        path = Path(url.removeprefix("sqlite:///"))
        for p in (path, Path(str(path) + "-wal"), Path(str(path) + "-shm")):
            p.unlink(missing_ok=True)
        assert not path.exists()
        return
    import psycopg

    name = url.rsplit("/", 1)[1].split("?", 1)[0]
    with psycopg.connect(pg_admin_url(), autocommit=True) as conn:
        conn.execute(f"DROP DATABASE {name} WITH (FORCE)")


def _all_owned(url: str, partitions: int = 8) -> bool:
    try:
        r = requests.get(url + "/v1/ready", timeout=1)
        return r.ok and len(r.json().get("owned_partitions", [])) == partitions
    except requests.RequestException:
        return False


def test_dr_drill_backup_restore_rpo_rto(store_kind, store_url, tmp_path, sink):
    env = {"UAO_EGRESS_ALLOWLIST": f"127.0.0.1:{sink.port}"}
    primary = Cluster(store_url, tmp_path, env=env)
    recovered: Cluster | None = None
    try:
        primary.start_replica("p0")
        primary.start_replica("p1")
        api = primary.api()
        api.post("/v1/admin/tenants", {"tenant_id": "acme", "name": "Acme"})
        api.post("/v1/capabilities", {"manifest": effect_manifest("acme.payment", sink.url), "tenant_id": "*"})
        for target in ("quarantined", "inspected", "tested", "approved", "active"):
            api.post("/v1/capabilities/acme.payment/transition", {"target": target})
        primary.start_worker("w1", slots=4)
        wait_until(lambda: sum(len(requests.get(u + "/v1/ready", timeout=1).json()["owned_partitions"])
                               for u in primary.urls) == 8, 20, msg="all partitions owned")

        load = Load(primary.urls, primary.token_file.read_text().strip())
        load.thread.start()
        backups: list[dict] = []
        for n in range(BACKUPS):
            time.sleep(BACKUP_INTERVAL)
            out = tmp_path / f"backup-{n}.jsonl.gz"
            t0 = time.time()
            res = _cli("--store", store_url, "backup", str(out))
            t1 = time.time()
            assert res.returncode == 0, res.stderr
            backups.append({"file": out.name, "start": t0, "end": t1, "info": json.loads(res.stdout)})
        time.sleep(LOAD_AFTER_LAST_BACKUP)

        # ------------------------------------------------------------ disaster
        t_fail = time.time()
        for proc in primary.workers.values():
            proc.kill()
        for proc, _ in primary.replicas:
            proc.kill()
        load.stop.set()
        load.thread.join(10)
        _destroy(store_kind, store_url)
        acked = list(load.acked)
        assert len(acked) > 50, f"load too small: {len(acked)}"

        # ------------------------------------------------------------ recovery
        last = backups[-1]
        new_dir = tmp_path / "dr"
        new_dir.mkdir()
        new_url = new_store_url(store_kind, new_dir)
        t_r0 = time.time()
        res = _cli("--store", new_url, "restore", str(tmp_path / last["file"]))
        t_restored = time.time()
        assert res.returncode == 0, res.stderr
        restored = json.loads(res.stdout)
        assert restored["restored_rows"] == last["info"]["rows"]
        store = SqlStore(new_url)
        try:  # state as restored, before any replica touches it
            at_restore = {r["workflow_id"]: r["status"] for r in
                          store.query("SELECT workflow_id, status FROM uao_workflows")}
            effect_states = {r["state"]: int(r["n"]) for r in
                             store.query("SELECT state, COUNT(*) AS n FROM uao_effects GROUP BY state")}
        finally:
            store.close()

        recovered = Cluster(new_url, tmp_path, env=env)  # same admin token file + worker credential
        url = recovered.start_replica("dr0")
        wait_until(lambda: _all_owned(url), 30, msg="restored replica owns all partitions")
        t_ready = time.time()
        recovered.start_worker("w1", slots=4)  # credential from before the disaster, restored with the store
        rapi = recovered.api()
        probe = rapi.post("/v1/workflows", {"goal": "probe", "tenant_id": "acme", "steps": _steps(-1)})["workflow_id"]
        rapi.wait_workflow(probe, timeout=60)
        t_service = time.time()

        # ------------------------------------------------------------ RPO
        present = set(at_restore)
        lost = [(w, t) for w, t in acked if w not in present]
        survived = [(w, t) for w, t in acked if w in present]
        # nothing acknowledged before the snapshot began may be missing
        assert all(t >= last["start"] for _, t in lost), [t - last["start"] for _, t in lost if t < last["start"]]
        # everything acknowledged after the backup ended is necessarily missing (snapshot already taken)
        assert all(w not in present for w, t in acked if t > last["end"] + 1.5)
        newest_survivor = max(t for _, t in survived)

        # ------------------------------------------------------------ integrity
        verify = rapi.get("/v1/audit/verify")
        assert verify["ok"], verify
        was_open = [w for w, s in at_restore.items() if s not in ("SUCCEEDED", "FAILED", "CANCELED")]
        final = {w: rapi.wait_workflow(w, statuses=("SUCCEEDED", "FAILED", "CANCELED"), timeout=90)
                 for w, _ in survived}
        assert all(wf["status"] == "SUCCEEDED" for wf in final.values()), \
            {w: wf["status"] for w, wf in final.items() if wf["status"] != "SUCCEEDED"}
        receipts = set(sink.receipts.values())
        recorded = set()
        for wf in [*final.values(), rapi.workflow(probe)]:
            pay = next(t for t in wf["tasks"] if t["step_id"] == "pay")
            assert pay["output"]["receipt"] in receipts
            recorded.add(pay["output"]["receipt"])
        # effects the external system applied for workflows the restore no longer knows about
        orphan_effects = len(receipts - recorded)
        redelivered = sum(1 for n in sink.posts.values() if n > 1)
        assert len(sink.receipts) == len(sink.posts)  # one receipt per idempotency key at the external side

        # corrupted copy refused, non-empty target refused
        bad = tmp_path / "corrupt.jsonl.gz"
        with gzip.open(tmp_path / last["file"], "rt", encoding="utf-8") as fh:
            lines = fh.read().splitlines()
        lines[1] = lines[1][:-1] + " }"  # one byte-level change inside a data record
        with gzip.open(bad, "wt", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
        scratch = tmp_path / "scratch"
        scratch.mkdir()
        res_bad = _cli("--store", new_store_url(store_kind, scratch), "restore", str(bad))
        assert res_bad.returncode != 0 and "checksum mismatch" in res_bad.stderr, res_bad.stderr[-500:]
        res_again = _cli("--store", new_url, "restore", str(tmp_path / last["file"]))
        assert res_again.returncode != 0 and "not empty" in res_again.stderr, res_again.stderr[-500:]

        report = {
            "store": store_kind,
            "load": {"acknowledged": len(acked), "client_errors": load.errors, "submit_pause_s": SUBMIT_PAUSE},
            "backups": [{"file": b["file"], "rows": b["info"]["rows"], "seconds": round(b["end"] - b["start"], 3),
                         "bytes": (tmp_path / b["file"]).stat().st_size} for b in backups],
            "backup_interval_s": BACKUP_INTERVAL,
            "rpo": {
                "lost_acknowledged_workflows": len(lost),
                "window_upper_bound_s": round(t_fail - last["start"], 3),
                "window_lower_bound_s": round(t_fail - last["end"], 3),
                "newest_surviving_ack_before_failure_s": round(t_fail - newest_survivor, 3),
                "lost_before_snapshot_start": 0,
            },
            "rto": {
                "restore_s": round(t_restored - t_r0, 3),
                "restore_internal_s": restored["seconds"],
                "to_ready_all_partitions_s": round(t_ready - t_fail, 3),
                "to_first_new_workflow_succeeded_s": round(t_service - t_fail, 3),
                "excludes": "failure detection / operator decision time",
            },
            "integrity": {
                "restored_rows": restored["restored_rows"], "backup_rows": last["info"]["rows"],
                "checksum_and_counts_verified_by_restore": True, "audit_verify": verify,
                "restored_workflows": len(survived), "open_at_restore_then_succeeded": len(was_open),
                "all_restored_succeeded": True, "effect_keys": len(sink.posts),
                "effect_keys_redelivered_after_restore": redelivered,
                "effect_states_at_restore": effect_states,
                "external_effects_without_record_after_restore": orphan_effects,
                "corrupt_backup_refused": True, "non_empty_target_refused": True,
            },
        }
        print("DR-REPORT " + json.dumps(report, sort_keys=True))
        out_dir = os.environ.get("UAO_DR_REPORT")
        if out_dir:
            Path(out_dir).mkdir(parents=True, exist_ok=True)
            (Path(out_dir) / f"dr-{store_kind}.json").write_text(json.dumps(report, indent=2, sort_keys=True))
            shutil.copy(tmp_path / last["file"], Path(out_dir) / f"dr-{store_kind}-last-backup.jsonl.gz")
    finally:
        if recovered:
            recovered.close()
            print(recovered.logs())
        primary.close()
        print(primary.logs())
