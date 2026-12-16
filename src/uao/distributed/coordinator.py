"""Partition coordinator (ADR-0007): leases, fencing and orchestration decisions.

Every control-plane replica runs one :class:`Coordinator`. Workflows are
hashed onto ``P`` partitions. A replica may only take decisions for a
partition while it holds that partition's lease, and every decision is made
inside a *fenced transaction*: the transaction first locks the partition row
and re-checks ``owner_id``/``epoch``/``lease_until``. A replica that was paused
(GC, SIGSTOP, network) and lost its lease therefore cannot commit anything for
that partition, even if it still believes it is the owner — the new owner
acquired the lease with ``epoch + 1``.

Clock assumption: replicas' wall clocks are synchronised (NTP) with skew well
below ``partition_ttl``; lease *expiry* uses wall time, but *safety* rests on
the epoch check under the row lock, not on clocks.
"""

from __future__ import annotations

import logging
import math
import os
import random
import re
import signal
import threading
import time
from typing import Any

from ..store import SqlStore, Tx, dumps, loads
from .audit import audit
from .common import (
    TERMINAL_TASK,
    Fenced,
    new_id,
    new_span_id,
    now,
    traceparent,
)
from .control import RuntimeConfig, event, outbox, scope_hash, stored_quotas
from ..domain import humantasks
from ..domain.service import execute_domain_op
from .common import DistError

log = logging.getLogger("uao.coordinator")

# Extra dispatches allowed beyond max_attempts when leases are lost (node crash, partition).
LEASE_LOSS_BUDGET = 5

TEMPLATE = re.compile(r"\$\{([A-Za-z0-9_\-]+)\.output((?:\.[A-Za-z0-9_\-]+)*)\}")


def resolve_templates(value: Any, outputs: dict[str, Any]) -> Any:
    if isinstance(value, str):
        full = TEMPLATE.fullmatch(value)
        if full:
            return _lookup(outputs.get(full.group(1)), full.group(2))
        return TEMPLATE.sub(lambda m: str(_lookup(outputs.get(m.group(1)), m.group(2))), value)
    if isinstance(value, dict):
        return {k: resolve_templates(v, outputs) for k, v in value.items()}
    if isinstance(value, list):
        return [resolve_templates(v, outputs) for v in value]
    return value


def _lookup(obj: Any, path: str) -> Any:
    for part in [p for p in path.split(".") if p]:
        if isinstance(obj, dict):
            obj = obj.get(part)
        else:
            return None
    return obj


class Coordinator:
    def __init__(self, store: SqlStore, config: RuntimeConfig, replica_id: str, *, publisher: Any = None) -> None:
        self.store = store
        self.config = config
        self.replica_id = replica_id
        self.publisher = publisher
        self._grant_signer = None
        if config.approval_signing_key_file:
            from ..security.approval_grant import GrantSigner

            self._grant_signer = GrantSigner.from_file(config.approval_signing_key_file)   # fail fast on a bad key
        self.owned: dict[int, int] = {}
        self.local_deadline: dict[int, float] = {}
        self.started_at = now()
        self.stats = {"ticks": 0, "fenced": 0, "acquired": 0, "released": 0, "lost": 0, "errors": 0}
        self._cursor: dict[int, float] = {}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        # Test-only fault injection (never enabled unless UAO_ENABLE_FAULT_INJECTION=1).
        self._fault = os.environ.get("UAO_FAULT", "") if os.environ.get("UAO_ENABLE_FAULT_INJECTION") == "1" else ""
        self._fault_trigger = os.environ.get("UAO_FAULT_TRIGGER_FILE", "")

    # ================================================================== loop
    def start(self) -> None:
        self._thread = threading.Thread(target=self.run, name=f"coordinator-{self.replica_id}", daemon=True)
        self._thread.start()

    def stop(self, *, release: bool = True) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=10)
        if release:
            self.release_all()

    def run(self) -> None:
        while not self._stop.is_set():
            started = time.monotonic()
            try:
                self.tick()
            except Exception:  # pragma: no cover - logged and retried next tick
                self.stats["errors"] += 1
                log.exception("coordinator tick failed")
            elapsed = time.monotonic() - started
            self._stop.wait(max(0.0, self.config.tick_interval - elapsed))

    def tick(self) -> None:
        self.stats["ticks"] += 1
        live = self._membership()
        self._renew()
        self._rebalance(live)
        for pid in sorted(self.owned):
            if time.monotonic() >= self.local_deadline.get(pid, 0):
                self._drop(pid, "local lease deadline passed")
                continue
            epoch = self.owned[pid]
            try:
                self.store.run_tx(lambda tx, pid=pid, epoch=epoch: self._process_partition(tx, pid, epoch))
                if self.publisher is not None:
                    self.publisher.publish(self, pid, epoch)
            except Fenced:
                self.stats["fenced"] += 1
                self._drop(pid, "fenced")
        if 0 in self.owned:
            try:
                self.store.run_tx(lambda tx: self._singleton_duties(tx, self.owned.get(0, -1)))
            except Fenced:
                self._drop(0, "fenced")

    # ================================================================== membership & leases
    def _membership(self) -> int:
        t = now()

        def _tx(tx: Tx) -> int:
            n = tx.execute("UPDATE uao_replicas SET last_seen=? WHERE replica_id=?", (t, self.replica_id))
            if not n:
                tx.execute("INSERT INTO uao_replicas(replica_id, started_at, last_seen, info_json) VALUES (?,?,?,?)"
                           " ON CONFLICT (replica_id) DO UPDATE SET last_seen=excluded.last_seen",
                           (self.replica_id, self.started_at, t, dumps({})))
            return int(tx.scalar("SELECT COUNT(*) FROM uao_replicas WHERE last_seen > ?",
                                 (t - self.config.partition_ttl,)))

        return max(1, self.store.run_tx(_tx))

    def _renew(self) -> None:
        for pid, epoch in list(self.owned.items()):
            mono = time.monotonic()
            t = now()
            rows = self.store.run_tx(lambda tx, pid=pid, epoch=epoch: tx.query(
                "UPDATE uao_partitions SET lease_until=? WHERE partition_id=? AND owner_id=? AND epoch=?"
                " AND lease_until > ? RETURNING epoch",
                (t + self.config.partition_ttl, pid, self.replica_id, epoch, t)))
            if rows:
                self.local_deadline[pid] = mono + self.config.partition_ttl * 0.8
            else:
                self._drop(pid, "renew failed")

    def _rebalance(self, live: int) -> None:
        target = math.ceil(self.config.partitions / live)
        while len(self.owned) > target:
            pid = max(self.owned)
            epoch = self.owned[pid]
            self.store.run_tx(lambda tx: tx.execute(
                "UPDATE uao_partitions SET owner_id=NULL, lease_until=0 WHERE partition_id=? AND owner_id=? AND epoch=?",
                (pid, self.replica_id, epoch)))
            self.owned.pop(pid, None)
            self.local_deadline.pop(pid, None)
            self.stats["released"] += 1
        if len(self.owned) >= target:
            return
        t = now()
        free = self.store.query(
            "SELECT partition_id FROM uao_partitions WHERE owner_id IS NULL OR lease_until < ? ORDER BY partition_id",
            (t,),
        )
        candidates = [r["partition_id"] for r in free]
        random.shuffle(candidates)
        for pid in candidates:
            if len(self.owned) >= target:
                break
            mono = time.monotonic()
            t = now()
            rows = self.store.run_tx(lambda tx, pid=pid: tx.query(
                "UPDATE uao_partitions SET owner_id=?, epoch=epoch+1, lease_until=?, acquired_at=?"
                " WHERE partition_id=? AND (owner_id IS NULL OR lease_until < ?) RETURNING epoch",
                (self.replica_id, t + self.config.partition_ttl, t, pid, t)))
            if rows:
                self.owned[pid] = int(rows[0]["epoch"])
                self.local_deadline[pid] = mono + self.config.partition_ttl * 0.8
                self.stats["acquired"] += 1
                log.info("replica %s acquired partition %s epoch %s", self.replica_id, pid, self.owned[pid])

    def _drop(self, pid: int, reason: str) -> None:
        if pid in self.owned:
            log.warning("replica %s lost partition %s: %s", self.replica_id, pid, reason)
            self.stats["lost"] += 1
        self.owned.pop(pid, None)
        self.local_deadline.pop(pid, None)

    def release_all(self) -> None:
        for pid, epoch in list(self.owned.items()):
            try:
                self.store.run_tx(lambda tx, pid=pid, epoch=epoch: tx.execute(
                    "UPDATE uao_partitions SET owner_id=NULL, lease_until=0 WHERE partition_id=? AND owner_id=?"
                    " AND epoch=?", (pid, self.replica_id, epoch)))
            except Exception:  # pragma: no cover - best effort on shutdown
                pass
        self.owned.clear()
        self.local_deadline.clear()
        try:
            self.store.run_tx(lambda tx: tx.execute("UPDATE uao_replicas SET last_seen=0 WHERE replica_id=?",
                                                    (self.replica_id,)))
        except Exception:  # pragma: no cover
            pass

    def fence(self, tx: Tx, pid: int, epoch: int) -> None:
        row = tx.query_one(
            "SELECT owner_id, epoch, lease_until FROM uao_partitions WHERE partition_id=?" + self.store.for_update,
            (pid,),
        )
        if not row or row["owner_id"] != self.replica_id or int(row["epoch"]) != epoch or row["lease_until"] < now():
            raise Fenced(f"partition {pid} epoch {epoch} no longer owned by {self.replica_id}")

    # ================================================================== partition processing
    def process_partition_once(self, pid: int) -> None:
        """Test helper: run one fenced pass for ``pid`` with the epoch we believe we own."""
        epoch = self.owned.get(pid, -1)
        self.store.run_tx(lambda tx: self._process_partition(tx, pid, epoch))

    def _maybe_fault(self, point: str) -> None:
        """Fault injection: freeze this whole process (SIGSTOP) at point.

        stop_in_tx freezes *inside* a fenced write transaction, i.e. while the
        process holds the SQLite write lock / the PostgreSQL partition row lock. It
        fires once, when the trigger file exists (the file is consumed first).
        """
        if self._fault != point:
            return
        if self._fault_trigger:
            try:
                os.remove(self._fault_trigger)
            except FileNotFoundError:
                return
        log.error("fault injection: SIGSTOP at %s (replica %s holds the store write lock)", point, self.replica_id)
        for h in logging.getLogger().handlers:
            h.flush()
        # Thread-directed, so the *calling* thread takes the stop before returning: a process-directed
        # os.kill(getpid(), SIGSTOP) is delivered via the main thread and this thread could commit first.
        signal.pthread_kill(threading.get_ident(), signal.SIGSTOP)

    def _process_partition(self, tx: Tx, pid: int, epoch: int) -> None:
        self.fence(tx, pid, epoch)
        self._maybe_fault("stop_in_tx")
        t = now()
        self._apply_commands(tx, pid, t)
        self._apply_reports(tx, pid, t)
        humantasks.escalate_due(tx, pid, t)
        self._reclaim_expired(tx, pid, t)
        self._advance_workflows(tx, pid, t)

    # ------------------------------------------------------------------ commands
    def _apply_commands(self, tx: Tx, pid: int, t: float) -> None:
        cmds = tx.query("SELECT * FROM uao_commands WHERE partition_id=? AND applied=0 ORDER BY created_at LIMIT 100",
                        (pid,))
        for c in cmds:
            wf = tx.query_one("SELECT * FROM uao_workflows WHERE workflow_id=?", (c["workflow_id"],))
            outcome = "applied"
            payload = loads(c["payload_json"], {})
            if wf is None:
                outcome = "unknown_workflow"
            elif c["kind"] == "pause":
                if wf["status"] in ("RUNNING", "COMPENSATING"):
                    self._touch(tx, wf["workflow_id"], t, paused=1)
                    event(tx, "workflow.paused", tenant_id=wf["tenant_id"], workflow_id=wf["workflow_id"],
                          actor=c["actor"], trace_id=wf["trace_id"])
                else:
                    outcome = "ignored_terminal"
            elif c["kind"] == "resume":
                self._touch(tx, wf["workflow_id"], t, paused=0)
                event(tx, "workflow.resumed", tenant_id=wf["tenant_id"], workflow_id=wf["workflow_id"],
                      actor=c["actor"], trace_id=wf["trace_id"])
            elif c["kind"] == "cancel":
                if wf["status"] in ("RUNNING", "COMPENSATING"):
                    self._cancel_workflow(tx, wf, t, actor=c["actor"], reason=payload.get("reason", "canceled"))
                else:
                    outcome = "ignored_terminal"
            elif c["kind"] == "approval_decided":
                outcome = self._apply_approval(tx, wf, payload, t)
            elif c["kind"] == "human_completed":
                outcome = self._apply_human_completed(tx, wf, payload, t)
            else:
                outcome = "unknown_command"
            tx.execute("UPDATE uao_commands SET applied=1, applied_at=?, outcome=? WHERE command_id=?",
                       (t, outcome, c["command_id"]))

    def _apply_human_completed(self, tx: Tx, wf: dict, payload: dict, t: float) -> str:
        task = tx.query_one("SELECT * FROM uao_tasks WHERE task_id=?", (payload.get("task_id"),))
        if not task:
            return "unknown_task"
        if task["status"] != "WAITING_HUMAN":
            return "ignored_state"
        self._complete_task(tx, wf, task, {"output": payload.get("output"), "completed_by": payload.get("completed_by"),
                                           "htask_id": payload.get("htask_id")}, t)
        return "applied"

    def _run_domain_step(self, tx: Tx, wf: dict, task: dict, tasks: list[dict], t: float) -> None:
        """Execute a ``kind: domain`` step atomically inside the fenced coordinator transaction."""
        outputs = {x["step_id"]: loads(x["output_json"]) for x in tasks if x["status"] == "SUCCEEDED"}
        data = resolve_templates(loads(task["input_json"], {}), outputs)
        tx.execute("UPDATE uao_tasks SET attempt=attempt+1, started_at=COALESCE(started_at, ?), updated_at=?"
                   " WHERE task_id=?", (t, t, task["task_id"]))
        tx.execute("SAVEPOINT uao_domain_step")
        try:
            out = execute_domain_op(tx, task["tenant_id"], f"workflow:{wf['workflow_id']}", task["operation"], data)
        except DistError as exc:
            tx.execute("ROLLBACK TO SAVEPOINT uao_domain_step")
            tx.execute("RELEASE SAVEPOINT uao_domain_step")
            self._fail_task(tx, wf, task, {"code": f"DOMAIN_{exc.code}", "message": exc.message[:300],
                                           "detail": exc.detail, "retryable": False}, t)
            return
        tx.execute("RELEASE SAVEPOINT uao_domain_step")
        self._complete_task(tx, wf, task, out, t)

    def _apply_approval(self, tx: Tx, wf: dict, payload: dict, t: float) -> str:
        task = tx.query_one("SELECT * FROM uao_tasks WHERE task_id=?", (payload.get("task_id"),))
        if not task:
            return "unknown_task"
        status, kind = payload.get("status"), payload.get("kind")
        if kind == "reconcile":
            if task["status"] != "NEEDS_RECONCILIATION":
                return "ignored_state"
            if status == "APPROVED" and payload.get("resolution") == "applied":
                self._set_effect(tx, task["idempotency_key"], "APPLIED", {"reconciled_by": "human"})
                self._complete_task(tx, wf, task, {"reconciled": True, "resolution": "applied"}, t)
            elif status == "APPROVED":
                self._set_effect(tx, task["idempotency_key"], "ABSENT", None)
                self._schedule_retry(tx, task, t, delay=0)
            else:
                self._fail_task(tx, wf, task, {"code": "RECONCILIATION_REJECTED", "retryable": False}, t)
            return "applied"
        if task["status"] != "WAITING_APPROVAL":
            return "ignored_state"
        if status == "APPROVED":
            meta = loads(task["assignee_json"], {})
            meta["approved"] = True
            meta["approval_id"] = payload.get("approval_id")
            if kind == "human" or task["kind"] in ("approval", "human"):
                decision = tx.query_one("SELECT decisions_json FROM uao_approvals WHERE approval_id=?",
                                        (payload.get("approval_id"),))
                self._complete_task(tx, wf, task, {"approved": True, "approval_id": payload.get("approval_id"),
                                                   "decisions": loads(decision["decisions_json"], []) if decision
                                                   else []}, t)
            else:
                tx.execute("UPDATE uao_tasks SET status='PENDING', assignee_json=?, updated_at=? WHERE task_id=?",
                           (dumps(meta), t, task["task_id"]))
        else:
            self._fail_task(tx, wf, task, {"code": "APPROVAL_REJECTED", "retryable": False}, t)
        return "applied"

    # ------------------------------------------------------------------ reports
    def _apply_reports(self, tx: Tx, pid: int, t: float) -> None:
        reps = tx.query("SELECT * FROM uao_reports WHERE partition_id=? AND applied=0 ORDER BY received_at LIMIT 200",
                        (pid,))
        for r in reps:
            d = tx.query_one("SELECT * FROM uao_dispatch WHERE dispatch_id=?", (r["dispatch_id"],))
            task = tx.query_one("SELECT * FROM uao_tasks WHERE task_id=?", (r["task_id"],))
            valid = (d is not None and task is not None and d["state"] == "LEASED"
                     and d["lease_token"] == r["lease_token"] and d["node_id"] == r["node_id"])
            if not valid:
                tx.execute("UPDATE uao_reports SET applied=1, applied_at=?, outcome='stale' WHERE report_id=?",
                           (t, r["report_id"]))
                if task is not None:
                    event(tx, "task.report_stale", tenant_id=task["tenant_id"], workflow_id=task["workflow_id"],
                          task_id=task["task_id"], node_id=r["node_id"],
                          data={"kind": r["kind"], "dispatch_state": d["state"] if d else None})
                continue
            payload = loads(r["payload_json"], {})
            wf = tx.query_one("SELECT * FROM uao_workflows WHERE workflow_id=?", (task["workflow_id"],))
            if r["kind"] == "checkpoint":
                tx.execute("UPDATE uao_tasks SET checkpoint_json=?, status=CASE WHEN status='QUEUED' THEN 'RUNNING'"
                           " ELSE status END, started_at=COALESCE(started_at, ?), updated_at=? WHERE task_id=?",
                           (dumps(payload.get("checkpoint")), t, t, task["task_id"]))
                outcome = "checkpoint"
            else:
                tx.execute("UPDATE uao_dispatch SET state='DONE', closed_at=? WHERE dispatch_id=?", (t, d["dispatch_id"]))
                self._close_attempt(tx, d, "SUCCEEDED" if r["kind"] == "result" else "FAILED", payload, t)
                self._record_attempt_span(tx, wf, task, d, r, payload, t)
                self._update_stats(tx, task["capability_id"], r["kind"] == "result", payload, t)
                if task["status"] in TERMINAL_TASK:
                    outcome = "late_after_terminal"
                elif d["kind"] == "reconcile":
                    outcome = self._apply_reconcile_report(tx, wf, task, r["kind"], payload, t)
                elif r["kind"] == "result":
                    self._complete_task(tx, wf, task, payload.get("output"), t)
                    outcome = "succeeded"
                else:
                    outcome = self._apply_failure(tx, wf, task, payload, t)
            tx.execute("UPDATE uao_reports SET applied=1, applied_at=?, outcome=? WHERE report_id=?",
                       (t, outcome, r["report_id"]))

    def _apply_failure(self, tx: Tx, wf: dict, task: dict, payload: dict, t: float) -> str:
        error = payload.get("error") or {"code": "UNKNOWN"}
        if not task["idempotent"]:
            eff = tx.query_one("SELECT state FROM uao_effects WHERE idempotency_key=?", (task["idempotency_key"],))
            if eff and eff["state"] in ("PENDING", "UNKNOWN"):
                self._begin_reconcile(tx, wf, task, t, reason="failure with unknown effect")
                return "reconciling"
            if eff and eff["state"] == "APPLIED":
                result = tx.scalar("SELECT result_json FROM uao_effects WHERE idempotency_key=?",
                                   (task["idempotency_key"],))
                self._complete_task(tx, wf, task, loads(result, {}), t)
                return "succeeded_from_ledger"
        if error.get("retryable") and task["attempt"] < task["max_attempts"]:
            self._schedule_retry(tx, task, t, error=error)
            return "retry_scheduled"
        self._fail_task(tx, wf, task, error, t)
        return "failed"

    def _apply_reconcile_report(self, tx: Tx, wf: dict, task: dict, kind: str, payload: dict, t: float) -> str:
        if kind == "result" and isinstance(payload.get("output"), dict):
            out = payload["output"]
            if out.get("applied"):
                self._set_effect(tx, task["idempotency_key"], "APPLIED", out)
                self._complete_task(tx, wf, task, {**out, "reconciled": True}, t)
                return "reconciled_applied"
            self._set_effect(tx, task["idempotency_key"], "ABSENT", None)
            self._schedule_retry(tx, task, t, delay=0)
            return "reconciled_absent"
        self._needs_human_reconciliation(tx, wf, task, t, reason="reconcile operation failed")
        return "needs_reconciliation"

    # ------------------------------------------------------------------ reclaim
    def _reclaim_expired(self, tx: Tx, pid: int, t: float) -> None:
        rows = tx.query(
            "SELECT * FROM uao_dispatch WHERE partition_id=? AND state='LEASED' AND lease_until + offline_grace < ?"
            " LIMIT 100", (pid, t))
        for d in rows:
            n = tx.execute("UPDATE uao_dispatch SET state='EXPIRED', closed_at=? WHERE dispatch_id=? AND state='LEASED'"
                           " AND lease_until + offline_grace < ?", (t, d["dispatch_id"], t))
            if n != 1:
                continue
            task = tx.query_one("SELECT * FROM uao_tasks WHERE task_id=?", (d["task_id"],))
            self._close_attempt(tx, d, "LOST", {"error": {"code": "LEASE_EXPIRED"}}, t)
            if task is None or task["status"] in TERMINAL_TASK:
                continue
            wf = tx.query_one("SELECT * FROM uao_workflows WHERE workflow_id=?", (task["workflow_id"],))
            event(tx, "task.lease_expired", tenant_id=task["tenant_id"], workflow_id=task["workflow_id"],
                  task_id=task["task_id"], node_id=d["node_id"], trace_id=wf["trace_id"],
                  data={"attempt": d["attempt_no"], "kind": d["kind"]})
            # Every branch below re-dispatches, and each dispatch bumps task.attempt, so the same
            # lease-loss budget bounds all of them (UAO-P06-108: no unbounded loops).
            exhausted = int(task["attempt"]) >= int(task["max_attempts"]) + LEASE_LOSS_BUDGET
            if d["kind"] == "reconcile":
                if exhausted:
                    # the effect is UNKNOWN: failing could hide an applied effect, so a human decides
                    self._needs_human_reconciliation(tx, wf, task, t, reason="reconcile lease lost repeatedly")
                else:
                    self._enqueue(tx, wf, task, t, kind="reconcile")
            elif task["idempotent"]:
                if exhausted:
                    self._fail_task(tx, wf, task, {"code": "TOO_MANY_LEASE_LOSSES", "retryable": False}, t)
                else:
                    self._schedule_retry(tx, task, t, delay=0)
            else:
                eff = tx.query_one("SELECT * FROM uao_effects WHERE idempotency_key=?", (task["idempotency_key"],))
                if eff is None or eff["state"] == "ABSENT":
                    if exhausted:   # effect never began: failing is safe
                        self._fail_task(tx, wf, task, {"code": "TOO_MANY_LEASE_LOSSES", "retryable": False}, t)
                    else:
                        self._schedule_retry(tx, task, t, delay=0)
                elif eff["state"] == "APPLIED":
                    self._complete_task(tx, wf, task, loads(eff["result_json"], {}), t)
                else:
                    self._begin_reconcile(tx, wf, task, t, reason="lease expired during effect")

    def _begin_reconcile(self, tx: Tx, wf: dict, task: dict, t: float, *, reason: str) -> None:
        self._set_effect(tx, task["idempotency_key"], "UNKNOWN", None, keep_result=True)
        manifest = loads(tx.scalar("SELECT manifest_json FROM uao_capabilities WHERE capability_id=?",
                                   (task["capability_id"],)), {})
        op = next((o for o in manifest.get("operations", []) if o["name"] == task["operation"]), {})
        if op.get("reconcile_operation"):
            tx.execute("UPDATE uao_tasks SET status='RECONCILING', updated_at=? WHERE task_id=?", (t, task["task_id"]))
            event(tx, "task.reconciling", tenant_id=task["tenant_id"], workflow_id=task["workflow_id"],
                  task_id=task["task_id"], trace_id=wf["trace_id"], data={"reason": reason})
            self._enqueue(tx, wf, dict(task, status="RECONCILING"), t, kind="reconcile")
        else:
            self._needs_human_reconciliation(tx, wf, task, t, reason=reason)

    def _needs_human_reconciliation(self, tx: Tx, wf: dict, task: dict, t: float, *, reason: str) -> None:
        tx.execute("UPDATE uao_tasks SET status='NEEDS_RECONCILIATION', updated_at=? WHERE task_id=?",
                   (t, task["task_id"]))
        ctx = {"reason": reason, "capability_id": task["capability_id"], "operation": task["operation"],
               "idempotency_key": task["idempotency_key"]}
        self._create_approval(tx, wf, task, kind="reconcile", action="reconcile_effect",
                              roles=["operator", "approver"], required=1, context=ctx, t=t)
        event(tx, "task.needs_reconciliation", tenant_id=task["tenant_id"], workflow_id=task["workflow_id"],
              task_id=task["task_id"], trace_id=wf["trace_id"], data=ctx)
        outbox(tx, "alert.needs_reconciliation", ordering_key=task["workflow_id"], partition_id=task["partition_id"],
               tenant_id=task["tenant_id"], payload={"task_id": task["task_id"], **ctx})

    # ------------------------------------------------------------------ workflow advancement
    def _advance_workflows(self, tx: Tx, pid: int, t: float) -> None:
        cursor = self._cursor.get(pid, 0.0)
        wfs = tx.query("SELECT * FROM uao_workflows WHERE partition_id=? AND status IN ('RUNNING','COMPENSATING')"
                       " AND created_at > ? ORDER BY created_at LIMIT 100", (pid, cursor))
        if len(wfs) < 100:
            self._cursor[pid] = 0.0
        else:
            self._cursor[pid] = wfs[-1]["created_at"]
        if not wfs:
            return
        ids = [w["workflow_id"] for w in wfs]
        all_tasks = tx.query("SELECT * FROM uao_tasks WHERE workflow_id IN (" + ",".join("?" for _ in ids) + ")"
                             " ORDER BY created_at", ids)
        by_wf: dict[str, list[dict]] = {}
        for task in all_tasks:
            by_wf.setdefault(task["workflow_id"], []).append(task)
        inflight_cache: dict[str, int] = {}
        quota_cache: dict[str, dict] = {}
        for wf in wfs:
            self._advance_one(tx, wf, by_wf.get(wf["workflow_id"], []), t, inflight_cache, quota_cache)

    def _advance_one(self, tx: Tx, wf: dict, tasks: list[dict], t: float, inflight_cache: dict[str, int],
                     quota_cache: dict[str, dict]) -> None:
        if wf["deadline"] and t > wf["deadline"]:
            self._fail_workflow(tx, wf, t, {"code": "DEADLINE_EXCEEDED", "retryable": False})
            return
        by_step = {task["step_id"]: task for task in tasks if not task["compensates"]}
        changed = False
        for task in tasks:
            status = task["status"]
            if status in TERMINAL_TASK:
                continue
            if task["deadline"] and t > task["deadline"]:
                self._fail_task(tx, wf, task, {"code": "TASK_DEADLINE_EXCEEDED", "retryable": False}, t)
                return
            if wf["paused"]:
                continue
            if status == "PENDING":
                deps = [by_step.get(d) for d in loads(task["depends_on_json"], [])]
                if task["compensates"]:
                    deps = [next((x for x in tasks if x["task_id"] == d), None)
                            for d in loads(task["depends_on_json"], [])]
                if any(dep is None or dep["status"] in ("FAILED", "CANCELED", "SKIPPED") for dep in deps):
                    tx.execute("UPDATE uao_tasks SET status='SKIPPED', finished_at=?, updated_at=? WHERE task_id=?",
                               (t, t, task["task_id"]))
                    changed = True
                    continue
                if all(dep["status"] in ("SUCCEEDED", "COMPENSATED") for dep in deps):
                    self._start_task(tx, wf, task, tasks, t, inflight_cache, quota_cache)
                    changed = True
            elif status == "RETRY_SCHEDULED" and task["next_run_at"] <= t:
                self._start_task(tx, wf, task, tasks, t, inflight_cache, quota_cache, retry=True)
                changed = True
        if changed:
            tasks = tx.query("SELECT * FROM uao_tasks WHERE workflow_id=?", (wf["workflow_id"],))
        if all(task["status"] in TERMINAL_TASK for task in tasks):
            self._finalize(tx, wf, tasks, t)

    def _start_task(self, tx: Tx, wf: dict, task: dict, tasks: list[dict], t: float,
                    inflight_cache: dict[str, int], quota_cache: dict[str, dict], *,
                    retry: bool = False) -> None:
        meta = loads(task["assignee_json"], {})
        if task["kind"] == "domain":
            self._run_domain_step(tx, wf, task, tasks, t)
            return
        if task["kind"] == "human" and humantasks.is_domain_assignee(meta.get("assignee")):
            htask_id = humantasks.create_for_task(tx, wf, task, meta, t)
            tx.execute("UPDATE uao_tasks SET status='WAITING_HUMAN', started_at=COALESCE(started_at, ?), updated_at=?"
                       " WHERE task_id=?", (t, t, task["task_id"]))
            event(tx, "task.waiting_human", tenant_id=task["tenant_id"], workflow_id=task["workflow_id"],
                  task_id=task["task_id"], trace_id=wf["trace_id"], data={"htask_id": htask_id})
            return
        if task["kind"] in ("approval", "human") or (meta.get("requires_approval") and not meta.get("approved")):
            kind = "human" if task["kind"] == "human" else "step"
            roles = meta.get("approvers") or ["approver"]
            if task["kind"] == "human":
                assignee = meta.get("assignee") or {}
                roles = [assignee] if isinstance(assignee, str) else list(assignee.get("roles") or roles)
            ctx = {"step_id": task["step_id"], "capability_id": task["capability_id"], "operation": task["operation"],
                   "input": loads(task["input_json"], {}), "assignee": meta.get("assignee")}
            if meta.get("require_each_role"):
                ctx["require_each_role"] = True
            task_site = loads(task["requirements_json"], {}).get("site")
            if task_site and task_site != "*":
                ctx["site"] = task_site            # approvals are site-scoped for ABAC (ADR-0023)
            self._create_approval(tx, wf, task, kind=kind, action=task["kind"] if task["kind"] != "capability"
                                  else f"{task['capability_id']}.{task['operation']}", roles=roles,
                                  required=int(meta.get("required_approvals", 1)), context=ctx, t=t)
            tx.execute("UPDATE uao_tasks SET status='WAITING_APPROVAL', updated_at=? WHERE task_id=?",
                       (t, task["task_id"]))
            event(tx, "task.waiting_approval", tenant_id=task["tenant_id"], workflow_id=task["workflow_id"],
                  task_id=task["task_id"], trace_id=wf["trace_id"], data={"kind": kind})
            return
        # quotas / back-pressure: tenant in-flight limit
        tenant_id = task["tenant_id"]
        if tenant_id not in quota_cache:
            quota_cache[tenant_id] = self._read_quotas(tx, tenant_id)
        quotas = quota_cache[tenant_id]
        if tenant_id not in inflight_cache:
            limit = quotas.get("max_inflight_tasks")
            inflight_cache[tenant_id] = -1 if limit is None else self._tenant_remaining(tx, tenant_id, int(limit))
        if inflight_cache[tenant_id] == 0:
            return  # back-pressure: stays PENDING/RETRY_SCHEDULED until capacity frees up
        # per-workflow in-flight limit: one large DAG cannot occupy all tenant capacity.
        # A workflow belongs to one partition, and the fenced transaction guarantees a
        # single coordinator owner, so this count needs no cross-partition lock.
        wf_limit = quotas.get("max_inflight_tasks_per_workflow")
        if wf_limit is not None:
            wf_inflight = int(tx.scalar(
                "SELECT COUNT(*) FROM uao_dispatch d JOIN uao_tasks x ON x.task_id=d.task_id"
                " WHERE x.workflow_id=? AND d.state IN ('QUEUED','LEASED')",
                (task["workflow_id"],)))
            if wf_inflight >= int(wf_limit):
                return  # back-pressure: other workflows keep progressing
        # per-capability in-flight limit: a noisy capability cannot occupy the tenant's whole capacity
        cap_limit = quotas.get("max_inflight_tasks_per_capability")
        if cap_limit is not None and not self._capability_admits(tx, tenant_id, task["capability_id"], int(cap_limit)):
            return  # back-pressure: other capabilities of the tenant keep progressing
        # circuit breaker
        stats = tx.query_one("SELECT circuit_open_until FROM uao_capability_stats WHERE capability_id=?",
                             (task["capability_id"],))
        if stats and stats["circuit_open_until"] > t:
            return
        # budget
        budget = loads(wf["budget_json"], {})
        usage = loads(wf["usage_json"], {})
        cost, max_cost = _budget_numbers(loads(task["resources_json"], {}), budget)
        if max_cost is not None and usage.get("cost", 0) + cost > max_cost:
            self._fail_task(tx, wf, task, {"code": "BUDGET_EXCEEDED", "retryable": False,
                                           "detail": {"max_cost": budget.get("max_cost"),
                                                      "cost": cost if math.isfinite(cost) else None,
                                                      "used": usage.get("cost", 0)}}, t)
            return
        usage["cost"] = usage.get("cost", 0) + cost
        tx.execute("UPDATE uao_workflows SET usage_json=?, updated_at=? WHERE workflow_id=?",
                   (dumps(usage), t, wf["workflow_id"]))
        if inflight_cache[tenant_id] > 0:
            inflight_cache[tenant_id] -= 1
        self._enqueue(tx, wf, task, t, kind="execute", tasks=tasks)

    def _read_quotas(self, tx: Tx, tenant_id: str) -> dict:
        """Tenant quotas for admission; malformed stored values fail closed (see ``stored_quotas``)."""
        return stored_quotas(tenant_id, tx.scalar("SELECT quotas_json FROM uao_tenants WHERE tenant_id=?", (tenant_id,)))

    def _tenant_remaining(self, tx: Tx, tenant_id: str, limit: int) -> int:
        """Remaining tenant-wide in-flight capacity (``max_inflight_tasks``, UAO-P06-108).

        Called at most once per tenant per partition transaction; the caller then
        decrements ``inflight_cache`` locally for the dispatches this transaction adds.
        That cache is not a cross-coordinator mechanism: coordinators owning different
        partitions run concurrent transactions, and under PostgreSQL READ COMMITTED
        both could count the same committed rows and admit past the limit. A
        transaction-scoped advisory lock per tenant serialises those admissions; the
        COUNT is a later statement, so it sees every dispatch committed by the previous
        holder. The single-bigint key form lives in a different lock space from the
        two-int tenant+capability lock, so the two never alias. The lock is only taken
        when the tenant has a ``max_inflight_tasks`` limit. Lock order is tenant, then
        tenant+capability; two partition transactions touching several tenants in
        different orders can still deadlock, which PostgreSQL detects and
        ``SqlStore.run_tx`` retries as a transient error.
        """
        if self.store.dialect == "postgresql":
            tx.execute("SELECT pg_advisory_xact_lock(hashtextextended(?, 0))", ("uao.tenant_inflight:" + tenant_id,))
        inflight = int(tx.scalar(
            "SELECT COUNT(*) FROM uao_dispatch WHERE tenant_id=? AND state IN ('QUEUED','LEASED')", (tenant_id,)))
        return max(0, limit - inflight)

    def _capability_admits(self, tx: Tx, tenant_id: str, capability_id: str | None, limit: int) -> bool:
        """Per-capability in-flight admission (UAO-P06-108).

        Admission is check-then-insert. SQLite's BEGIN IMMEDIATE serialises the
        whole write transaction, but PostgreSQL READ COMMITTED does not: two
        coordinators can both see capacity and enqueue into different partitions.
        Serialise only admissions for the same tenant+capability; unrelated
        capabilities remain concurrent. The advisory lock is transaction-scoped and
        is held until the partition transaction commits, so a long tick delays other
        admissions for the same tenant+capability (documented in the P06-108 evidence).
        """
        if self.store.dialect == "postgresql":
            tx.execute("SELECT pg_advisory_xact_lock(hashtext(?), hashtext(?))", (tenant_id, capability_id or ""))
        inflight = int(tx.scalar(
            "SELECT COUNT(*) FROM uao_dispatch d JOIN uao_tasks x ON x.task_id=d.task_id"
            " WHERE d.tenant_id=? AND d.state IN ('QUEUED','LEASED') AND x.capability_id=?",
            (tenant_id, capability_id)))
        return inflight < limit

    def _enqueue(self, tx: Tx, wf: dict, task: dict, t: float, *, kind: str, tasks: list[dict] | None = None) -> None:
        if tasks is None:
            tasks = tx.query("SELECT * FROM uao_tasks WHERE workflow_id=?", (task["workflow_id"],))
        outputs = {x["step_id"]: loads(x["output_json"]) for x in tasks if x["status"] == "SUCCEEDED"}
        if task["compensates"]:
            original = next((x for x in tasks if x["task_id"] == task["compensates"]), None)
            if original is not None:
                outputs["original"] = loads(original["output_json"])
        manifest = loads(tx.scalar("SELECT manifest_json FROM uao_capabilities WHERE capability_id=?",
                                   (task["capability_id"],)), {})
        operation = task["operation"]
        if kind == "reconcile":
            op = next((o for o in manifest.get("operations", []) if o["name"] == task["operation"]), {})
            operation = op.get("reconcile_operation") or operation
        attempt = int(task["attempt"]) + 1
        req = loads(task["requirements_json"], {})
        meta = loads(task["assignee_json"], {})
        span_id = new_span_id()
        dispatch_id = new_id("dsp")
        payload = {
            "task_id": task["task_id"], "workflow_id": task["workflow_id"], "tenant_id": task["tenant_id"],
            "step_id": task["step_id"], "capability_id": task["capability_id"], "operation": operation,
            "manifest": manifest, "input": resolve_templates(loads(task["input_json"], {}), outputs),
            "idempotency_key": task["idempotency_key"], "idempotent": bool(task["idempotent"]) or kind == "reconcile",
            "checkpoint": loads(task["checkpoint_json"]), "offline_policy": task["offline_policy"],
            "timeout_seconds": int(meta.get("timeout_seconds", 30)), "deadline": task["deadline"],
            "traceparent": traceparent(wf["trace_id"], span_id),
            "approval_id": meta.get("approval_id"),
        }
        grant = self._approval_grant(tx, task, payload, req, t) if kind == "execute" else None
        if grant:
            payload["approval_grant"] = grant
        grace = float(meta.get("offline_grace_seconds", 0)) if task["offline_policy"] == "store_and_forward" else 0.0
        tx.execute(
            "INSERT INTO uao_dispatch(dispatch_id, task_id, tenant_id, partition_id, attempt_no, pool, site,"
            " requirements_json, priority, enqueued_at, state, payload_json, kind, offline_grace)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (dispatch_id, task["task_id"], task["tenant_id"], task["partition_id"], attempt, req.get("pool", "default"),
             req.get("site", "*"), dumps(req), min(int(task["priority"]), int(wf["priority"])), t, "QUEUED",
             dumps(payload), kind, grace),
        )
        tx.execute(
            "INSERT INTO uao_attempts(attempt_id, task_id, attempt_no, status, started_at) VALUES (?,?,?,?,?)",
            (dispatch_id, task["task_id"], attempt, "QUEUED", t),
        )
        new_status = "RECONCILING" if kind == "reconcile" else "QUEUED"
        tx.execute("UPDATE uao_tasks SET status=?, attempt=?, span_id=?, updated_at=? WHERE task_id=?",
                   (new_status, attempt, span_id, t, task["task_id"]))
        event(tx, "task.queued", tenant_id=task["tenant_id"], workflow_id=task["workflow_id"], task_id=task["task_id"],
              trace_id=wf["trace_id"], data={"attempt": attempt, "kind": kind, "pool": req.get("pool")})

    # ------------------------------------------------------------------ task state helpers
    def _complete_task(self, tx: Tx, wf: dict, task: dict, output: Any, t: float) -> None:
        final = "SUCCEEDED"
        tx.execute("UPDATE uao_tasks SET status=?, output_json=?, error_json=NULL, finished_at=?, updated_at=?,"
                   " started_at=COALESCE(started_at, ?) WHERE task_id=?",
                   (final, dumps(output), t, t, t, task["task_id"]))
        event(tx, "task.succeeded", tenant_id=task["tenant_id"], workflow_id=task["workflow_id"],
              task_id=task["task_id"], trace_id=wf["trace_id"], data={"attempt": task["attempt"]})
        outbox(tx, "task.succeeded", ordering_key=task["workflow_id"], partition_id=task["partition_id"],
               tenant_id=task["tenant_id"], payload={"task_id": task["task_id"], "step_id": task["step_id"]})

    def _schedule_retry(self, tx: Tx, task: dict, t: float, *, error: dict | None = None,
                        delay: float | None = None) -> None:
        if delay is None:
            base = self.config.retry_base * (2 ** max(0, int(task["attempt"]) - 1))
            delay = min(self.config.retry_cap, base) * (0.5 + random.random() / 2)
        tx.execute("UPDATE uao_tasks SET status='RETRY_SCHEDULED', next_run_at=?, error_json=?, updated_at=?"
                   " WHERE task_id=?", (t + delay, dumps(error) if error else task["error_json"], t, task["task_id"]))
        event(tx, "task.retry_scheduled", tenant_id=task["tenant_id"], workflow_id=task["workflow_id"],
              task_id=task["task_id"], data={"delay": round(delay, 3), "attempt": task["attempt"],
                                             "error": (error or {}).get("code")})

    def _fail_task(self, tx: Tx, wf: dict, task: dict, error: dict, t: float) -> None:
        tx.execute("UPDATE uao_tasks SET status='FAILED', error_json=?, finished_at=?, updated_at=? WHERE task_id=?",
                   (dumps(error), t, t, task["task_id"]))
        self._cancel_dispatches(tx, [task["task_id"]], t)
        event(tx, "task.failed", tenant_id=task["tenant_id"], workflow_id=task["workflow_id"],
              task_id=task["task_id"], trace_id=wf["trace_id"], data={"error": error.get("code")})
        if task["compensates"]:
            return  # compensation failure is reported at finalisation
        self._fail_workflow(tx, wf, t, {"code": "TASK_FAILED", "task": task["step_id"], "cause": error.get("code"),
                                        "retryable": False}, failed_task=task["task_id"])

    def _fail_workflow(self, tx: Tx, wf: dict, t: float, error: dict, *, failed_task: str | None = None) -> None:
        if wf["status"] != "RUNNING":
            return
        tasks = tx.query("SELECT * FROM uao_tasks WHERE workflow_id=?", (wf["workflow_id"],))
        open_ids = [x["task_id"] for x in tasks if x["status"] not in TERMINAL_TASK and x["task_id"] != failed_task]
        for task_id in open_ids:
            tx.execute("UPDATE uao_tasks SET status='CANCELED', finished_at=?, updated_at=? WHERE task_id=?",
                       (t, t, task_id))
        self._cancel_dispatches(tx, open_ids, t)
        tx.execute("UPDATE uao_approvals SET status='CANCELED' WHERE workflow_id=? AND status='PENDING'",
                   (wf["workflow_id"],))
        done = sorted([x for x in tasks if x["status"] == "SUCCEEDED" and x["compensation_json"]],
                      key=lambda x: x["finished_at"] or 0, reverse=True)
        if done:
            previous: str | None = None
            for original in done:
                comp = loads(original["compensation_json"], {})
                comp_id = new_id("task")
                tx.execute(
                    "INSERT INTO uao_tasks(task_id, workflow_id, tenant_id, partition_id, step_id, kind, capability_id,"
                    " operation, status, max_attempts, priority, input_json, depends_on_json, requirements_json,"
                    " resources_json, idempotent, idempotency_key, offline_policy, compensates, assignee_json,"
                    " created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (comp_id, wf["workflow_id"], wf["tenant_id"], original["partition_id"],
                     f"compensate:{original['step_id']}", "capability", comp.get("capability"), comp.get("operation"),
                     "PENDING", 5, 0, dumps(comp.get("input") or {}), dumps([previous] if previous else []),
                     original["requirements_json"], "{}", 0, original["idempotency_key"] + ":compensate",
                     "safe_stop", original["task_id"], dumps({"timeout_seconds": 30}), t, t),
                )
                previous = comp_id
            tx.execute("UPDATE uao_workflows SET status='COMPENSATING', error_json=?, updated_at=? WHERE workflow_id=?",
                       (dumps(error), t, wf["workflow_id"]))
            event(tx, "workflow.compensating", tenant_id=wf["tenant_id"], workflow_id=wf["workflow_id"],
                  trace_id=wf["trace_id"], data={"compensations": len(done), "error": error.get("code")})
            return
        self._finish_workflow(tx, wf, "FAILED", t, error=error)

    def _cancel_workflow(self, tx: Tx, wf: dict, t: float, *, actor: str, reason: str) -> None:
        tasks = tx.query("SELECT task_id, status FROM uao_tasks WHERE workflow_id=?", (wf["workflow_id"],))
        open_ids = [x["task_id"] for x in tasks if x["status"] not in TERMINAL_TASK]
        for task_id in open_ids:
            tx.execute("UPDATE uao_tasks SET status='CANCELED', finished_at=?, updated_at=? WHERE task_id=?",
                       (t, t, task_id))
        self._cancel_dispatches(tx, open_ids, t)
        tx.execute("UPDATE uao_approvals SET status='CANCELED' WHERE workflow_id=? AND status='PENDING'",
                   (wf["workflow_id"],))
        self._finish_workflow(tx, wf, "CANCELED", t, error={"code": "CANCELED", "reason": reason, "by": actor})

    def _cancel_dispatches(self, tx: Tx, task_ids: list[str], t: float) -> None:
        for task_id in task_ids:
            tx.execute("UPDATE uao_dispatch SET state='CANCELED', closed_at=? WHERE task_id=? AND state='QUEUED'",
                       (t, task_id))
            tx.execute("UPDATE uao_dispatch SET state='CANCELED', cancel_requested=1, closed_at=? WHERE task_id=?"
                       " AND state='LEASED'", (t, task_id))

    def _finalize(self, tx: Tx, wf: dict, tasks: list[dict], t: float) -> None:
        if wf["status"] == "COMPENSATING":
            comps = [x for x in tasks if x["compensates"]]
            ok = all(x["status"] == "SUCCEEDED" for x in comps)
            for x in comps:
                if x["status"] == "SUCCEEDED":
                    tx.execute("UPDATE uao_tasks SET status='COMPENSATED', updated_at=? WHERE task_id=?",
                               (t, x["compensates"]))
            err = loads(wf["error_json"], {}) or {}
            if not ok:
                err["compensation"] = "FAILED"
            self._finish_workflow(tx, wf, "COMPENSATED" if ok else "FAILED", t, error=err)
            return
        primaries = [x for x in tasks if not x["compensates"]]
        if all(x["status"] == "SUCCEEDED" for x in primaries):
            self._finish_workflow(tx, wf, "SUCCEEDED", t)
        else:
            self._finish_workflow(tx, wf, "FAILED", t, error=loads(wf["error_json"]) or {"code": "TASKS_NOT_SUCCEEDED"})

    def _finish_workflow(self, tx: Tx, wf: dict, status: str, t: float, *, error: dict | None = None) -> None:
        humantasks.cancel_for_workflow(tx, wf["workflow_id"], t, reason=f"workflow {status.lower()}")
        tx.execute("UPDATE uao_workflows SET status=?, error_json=?, finished_at=?, updated_at=?,"
                   " row_version=row_version+1 WHERE workflow_id=?",
                   (status, dumps(error) if error else None, t, t, wf["workflow_id"]))
        tx.execute("UPDATE uao_spans SET end_time=?, status=? WHERE span_id=?",
                   (t, "OK" if status == "SUCCEEDED" else "ERROR", wf["root_span_id"]))
        event(tx, f"workflow.{status.lower()}", tenant_id=wf["tenant_id"], workflow_id=wf["workflow_id"],
              trace_id=wf["trace_id"], data={"error": (error or {}).get("code")})
        outbox(tx, f"workflow.{status.lower()}", ordering_key=wf["workflow_id"], partition_id=wf["partition_id"],
               tenant_id=wf["tenant_id"], payload={"workflow_id": wf["workflow_id"], "status": status})
        audit(tx, actor=f"coordinator:{self.replica_id}", action="workflow.finish", resource_type="workflow",
              resource_id=wf["workflow_id"], tenant_id=wf["tenant_id"], outcome=status.lower(), trace_id=wf["trace_id"])

    def _touch(self, tx: Tx, workflow_id: str, t: float, **fields: Any) -> None:
        sets = ", ".join(f"{k}=?" for k in fields)
        tx.execute(f"UPDATE uao_workflows SET {sets}, updated_at=? WHERE workflow_id=?",
                   (*fields.values(), t, workflow_id))

    def _approval_grant(self, tx: Tx, task: dict, payload: dict, req: dict, t: float) -> str | None:
        """Signed grant binding the approval to exactly this dispatch (ADR-0027); only for APPROVED approvals
        of this task, re-checked here rather than trusting the task metadata alone."""
        approval_id = payload.get("approval_id")
        if not approval_id or self._grant_signer is None:
            return None
        row = tx.query_one("SELECT status, task_id, tenant_id FROM uao_approvals WHERE approval_id=?", (approval_id,))
        if not row or row["status"] != "APPROVED" or row["task_id"] != task["task_id"] \
                or row["tenant_id"] != task["tenant_id"]:
            return None
        claims = {"approval_id": approval_id, "tenant_id": task["tenant_id"], "workflow_id": task["workflow_id"],
                  "task_id": task["task_id"], "capability_id": task["capability_id"], "operation": payload["operation"],
                  "site": req.get("site", "*"), "request_id": payload["idempotency_key"], "input": payload["input"]}
        return self._grant_signer.issue(claims, ttl=self.config.approval_grant_ttl, now=t)

    def _create_approval(self, tx: Tx, wf: dict, task: dict, *, kind: str, action: str, roles: list[str],
                         required: int, context: dict, t: float) -> str:
        approval_id = new_id("apr")
        resources = [task["task_id"], task["capability_id"] or ""]
        tx.execute(
            "INSERT INTO uao_approvals(approval_id, tenant_id, workflow_id, task_id, action, resources_json, risk,"
            " requested_by, approver_roles_json, required_count, scope_hash, status, created_at, kind, partition_id,"
            " context_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (approval_id, task["tenant_id"], task["workflow_id"], task["task_id"], action, dumps(resources),
             "high" if kind == "reconcile" else "medium", wf["owner"], dumps(roles), max(1, required),
             scope_hash(action, resources, context), "PENDING", t, kind, task["partition_id"], dumps(context)),
        )
        return approval_id

    def _set_effect(self, tx: Tx, key: str, state: str, result: Any, *, keep_result: bool = False) -> None:
        row = tx.query_one("SELECT history_json FROM uao_effects WHERE idempotency_key=?", (key,))
        if row is None:
            return
        hist = loads(row["history_json"], [])
        hist.append({"at": now(), "event": state.lower(), "by": f"coordinator:{self.replica_id}"})
        if keep_result:
            tx.execute("UPDATE uao_effects SET state=?, history_json=? WHERE idempotency_key=?",
                       (state, dumps(hist), key))
        else:
            tx.execute("UPDATE uao_effects SET state=?, result_json=?, history_json=?, finished_at=?"
                       " WHERE idempotency_key=?", (state, dumps(result) if result is not None else None, dumps(hist),
                                                     now(), key))

    def _close_attempt(self, tx: Tx, d: dict, status: str, payload: dict, t: float) -> None:
        tx.execute("UPDATE uao_attempts SET status=?, node_id=?, lease_token=?, finished_at=?, error_json=?,"
                   " output_json=? WHERE attempt_id=?",
                   (status, d["node_id"], (d["lease_token"] or "")[:12], t, dumps(payload.get("error")),
                    dumps(payload.get("output")), d["dispatch_id"]))

    def _record_attempt_span(self, tx: Tx, wf: dict, task: dict, d: dict, r: dict, payload: dict, t: float) -> None:
        span_id = loads(d["payload_json"], {}).get("traceparent", "00-x-" + new_span_id()).split("-")[2]
        tx.execute(
            "INSERT INTO uao_spans(span_id, trace_id, parent_span_id, name, service, start_time, end_time, status,"
            " attrs_json) VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT (span_id) DO NOTHING",
            (span_id, wf["trace_id"], wf["root_span_id"], f"task {task['step_id']}", "uao-control-plane",
             d["claimed_at"] or d["enqueued_at"], t, "OK" if r["kind"] == "result" else "ERROR",
             dumps({"uao.task_id": task["task_id"], "uao.attempt": d["attempt_no"], "uao.node_id": d["node_id"],
                    "uao.capability_id": task["capability_id"], "uao.dispatch_kind": d["kind"]})),
        )
        for span in (payload.get("spans") or [])[:50]:
            try:
                tx.execute(
                    "INSERT INTO uao_spans(span_id, trace_id, parent_span_id, name, service, start_time, end_time,"
                    " status, attrs_json) VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT (span_id) DO NOTHING",
                    (str(span["span_id"])[:16], wf["trace_id"], span_id, str(span.get("name", "work"))[:120],
                     "uao-worker", float(span["start"]), float(span["end"]), str(span.get("status", "OK"))[:10],
                     dumps({k: v for k, v in (span.get("attributes") or {}).items()})),
                )
            except (KeyError, TypeError, ValueError):
                continue

    def _update_stats(self, tx: Tx, capability_id: str | None, ok: bool, payload: dict, t: float) -> None:
        if not capability_id:
            return
        tx.execute("INSERT INTO uao_capability_stats(capability_id, updated_at) VALUES (?,?)"
                   " ON CONFLICT (capability_id) DO NOTHING", (capability_id, t))
        latency = float((payload.get("usage") or {}).get("duration_ms", 0) or 0)
        if ok:
            tx.execute("UPDATE uao_capability_stats SET successes=successes+1, total_latency_ms=total_latency_ms+?,"
                       " consecutive_failures=0, updated_at=? WHERE capability_id=?", (latency, t, capability_id))
        else:
            tx.execute("UPDATE uao_capability_stats SET failures=failures+1, consecutive_failures=consecutive_failures+1,"
                       " circuit_open_until=CASE WHEN consecutive_failures+1 >= 5 THEN ? ELSE circuit_open_until END,"
                       " updated_at=? WHERE capability_id=?", (t + 10.0, t, capability_id))

    # ------------------------------------------------------------------ singleton duties (owner of partition 0)
    def _singleton_duties(self, tx: Tx, epoch: int) -> None:
        self.fence(tx, 0, epoch)
        t = now()
        lost = tx.query("SELECT node_id, tenant_id FROM uao_nodes WHERE status IN ('ACTIVE','DRAINING')"
                        " AND last_heartbeat < ?", (t - self.config.node_ttl,))
        for node in lost:
            tx.execute("UPDATE uao_nodes SET status='LOST' WHERE node_id=?", (node["node_id"],))
            tx.execute("INSERT INTO uao_node_events(node_id, type, actor, detail_json, at) VALUES (?,?,?,?,?)",
                       (node["node_id"], "lost", f"coordinator:{self.replica_id}", dumps({"ttl": self.config.node_ttl}),
                        t))
            audit(tx, actor=f"coordinator:{self.replica_id}", action="node.lost", resource_type="node",
                  resource_id=node["node_id"], tenant_id=node["tenant_id"])


def _budget_numbers(resources: Any, budget: Any) -> tuple[float, float | None]:
    """Task cost and workflow cost cap for admission, failing closed on malformed stored values.

    Submit-time validation (``limits.validate_budget`` / ``validate_resources``) rejects
    these, but rows stored before it existed are read here. A malformed cost counts as
    infinite and a malformed cap as 0, so the task fails with BUDGET_EXCEEDED instead of
    raising inside the tick (which would retry the same failing tick forever) or being
    treated as free / unlimited. A negative cost can no longer refund a budget.
    """
    def finite(value: Any) -> float | None:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
            return None
        return float(value)

    cost = finite(resources.get("cost", 1)) if isinstance(resources, dict) else None
    if not isinstance(budget, dict):
        cap: float | None = 0.0
    elif budget.get("max_cost") is None:
        cap = None
    else:
        cap = finite(budget["max_cost"])
        cap = 0.0 if cap is None else cap
    if cost is None:
        # malformed cost: blocks a capped workflow; without a cap it is accounted as the default 1
        cost = math.inf if cap is not None else 1.0
    return cost, cap
