"""Transactional outbox publisher (ADR-0008).

Messages are written to ``uao_outbox`` in the same transaction as the state
change they describe. The owner of a partition publishes that partition's
messages in ``seq`` order; a failing message blocks later messages with the
same ``ordering_key`` (per-workflow ordering) but not other keys. Delivery is
**at-least-once**: a message may be delivered again if the publisher loses its
partition between delivery and the fenced "mark published" transaction, so
consumers must deduplicate on ``message_id`` (``uao_inbox`` does this for UAO's
own consumers). After ``max_attempts`` a message goes to the dead-letter table
and can be replayed by an admin.
"""

from __future__ import annotations

import logging
import os
import random
from typing import Any, Callable

from ..store import Tx, dumps, loads
from .common import now

log = logging.getLogger("uao.outbox")

Sink = Callable[[dict], None]


def webhook_sink(url: str, timeout: float = 5.0) -> Sink:
    import requests

    from ..security.egress import check_egress

    def _send(message: dict) -> None:
        check_egress(url)
        response = requests.post(url, json=message, timeout=timeout, allow_redirects=False,
                                 headers={"X-UAO-Message-Id": message["message_id"],
                                          "Idempotency-Key": message["message_id"]})
        if response.status_code >= 300:
            raise RuntimeError(f"sink returned HTTP {response.status_code}")

    return _send


class OutboxPublisher:
    def __init__(self, sinks: list[Sink] | None = None, *, max_attempts: int = 8, batch: int = 100) -> None:
        self.sinks = sinks or []
        self.max_attempts = max_attempts
        self.batch = batch
        self.delivered = 0

    @classmethod
    def from_env(cls) -> "OutboxPublisher":
        urls = [u.strip() for u in os.environ.get("UAO_OUTBOX_WEBHOOKS", "").split(",") if u.strip()]
        max_attempts = max(1, int(os.environ.get("UAO_OUTBOX_MAX_ATTEMPTS", "8")))
        return cls([webhook_sink(u) for u in urls], max_attempts=max_attempts)

    def publish(self, coordinator: Any, pid: int, epoch: int) -> int:
        store = coordinator.store
        t = now()
        rows = store.query(
            "SELECT * FROM uao_outbox WHERE partition_id=? AND published_at IS NULL AND dead=0 ORDER BY seq LIMIT ?",
            (pid, self.batch),
        )
        blocked: set[str] = set()
        results: list[tuple[dict, str | None]] = []
        for row in rows:
            if row["ordering_key"] in blocked:
                continue
            if row["next_attempt_at"] > t:
                blocked.add(row["ordering_key"])
                continue
            message = {"message_id": row["message_id"], "topic": row["topic"], "tenant_id": row["tenant_id"],
                       "ordering_key": row["ordering_key"], "seq": row["seq"], "created_at": row["created_at"],
                       "payload": loads(row["payload_json"], {})}
            error = None
            for sink in self.sinks:
                try:
                    sink(message)
                except Exception as exc:  # delivery failure is data, not a crash
                    error = str(exc)[:500]
                    break
            if error:
                blocked.add(row["ordering_key"])
            results.append((row, error))
        if not results:
            return 0

        def _mark(tx: Tx) -> int:
            coordinator.fence(tx, pid, epoch)
            done = 0
            for row, error in results:
                if error is None:
                    tx.execute("UPDATE uao_outbox SET published_at=?, attempts=attempts+1 WHERE seq=?", (now(), row["seq"]))
                    done += 1
                    continue
                attempts = int(row["attempts"]) + 1
                if attempts >= self.max_attempts:
                    tx.execute("UPDATE uao_outbox SET attempts=?, last_error=?, dead=1 WHERE seq=?",
                               (attempts, error, row["seq"]))
                    tx.execute(
                        "INSERT INTO uao_dead_letters(message_id, source, topic, payload_json, error, attempts, created_at)"
                        " VALUES (?,?,?,?,?,?,?)",
                        (row["message_id"], "outbox", row["topic"],
                         dumps({"tenant_id": row["tenant_id"], "payload": loads(row["payload_json"], {})}), error,
                         attempts, now()),
                    )
                else:
                    delay = min(60.0, 0.2 * (2 ** attempts)) * (0.5 + random.random() / 2)
                    tx.execute("UPDATE uao_outbox SET attempts=?, last_error=?, next_attempt_at=? WHERE seq=?",
                               (attempts, error, now() + delay, row["seq"]))
            return done

        done = store.run_tx(_mark)
        self.delivered += done
        return done
