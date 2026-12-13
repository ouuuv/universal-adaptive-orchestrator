"""Distributed runtime: control-plane replicas, partition leases with fencing,
pull-based worker nodes, durable dispatch, effect ledger, outbox/inbox and a
hash-chained audit log (ADR-0006 .. ADR-0010).

The legacy single-process engine in :mod:`uao.workflow` is kept as "local
mode" (ADR-0015); nothing here depends on it.
"""
