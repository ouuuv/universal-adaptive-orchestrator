# UAO-P06-103: node runtime (pools, sites, drain, resource limits) local evidence

- Date: 2026-12-16
- Branch: `feat/p06-103-complete`
- Scope: **local results**. CI results are reported separately in the pull request.
- Full-suite counts: `../p08-101/raw/RESULTS.md`. Both items are tested on the same tree.

## Acceptance
Acceptance criterion: "workers in separate processes register, drain and deregister, with audit".

`tests/distributed/test_cluster_processes.py::test_node_drain_upgrade_and_deregister` runs on SQLite and
PostgreSQL 16, with real worker processes. It shows that:
- a worker that is draining finishes its in-flight task, takes no new work, and exits 0;
- after undrain, the same identity re-registers with a new version;
- deregister stops the worker and revokes its token (401/403);
- the node history is `registered → drain → … re-registered … → deregister`;
- **new:** the hash-chained audit log holds `node.register`, `node.drain`, `node.undrain`,
  `node.reregister` and `node.deregister` for that node, and `/v1/audit/verify` returns `ok: true`.

## Resource limits (ADR-0029)
| Limit | Where enforced | Tests |
|---|---|---|
| Scheduling (CPU/RAM reservations at claim) | control plane, at claim | `test_limits.py::test_node_cpu_reservation_limits_concurrent_claims`, `test_node_memory_reservation_and_unplaceable_demand`, `test_tasks_without_resource_demand_still_use_slots_only` |
| Lease to worker (the claimed item carries `resources`) | worker, passed to the connector context | `test_leased_dispatch_carries_its_resource_reservation`, `test_worker_passes_the_leased_reservation_to_the_connector` |
| OS limit (the declared `memory_mb` lowers the bubblewrap `RLIMIT_AS`, never above the manifest ceiling) | sandbox | `tests/security/test_sandbox.py::test_declared_task_memory_reservation_is_an_os_limit_in_the_sandbox`: 150 MB passes without a declaration and fails with `memory_mb=120` (MemoryError) |
| Cap calculation (unit) | — | `test_sandbox_memory_cap_takes_the_smaller_of_manifest_and_declared_demand` |

Mutation check: with the `min(manifest, declared)` line disabled, both the sandbox test and the unit test
fail (`../p08-101/raw/mutation-p06-103.log`).

## Pools and sites
`test_core_inproc.py::test_claim_matching_pool_site_labels_trust_and_tenant`

## Node identity
Node credentials can be bound to mTLS certificates (ADR-0030, UAO-P08-101).

## Not covered
- No cgroup CPU-share limits; CPU is capped only in CPU seconds.
- The OS memory limit applies only to sandboxed process connectors. In-process builtin and HTTP connectors
  have no OS limit beyond the worker process itself.
