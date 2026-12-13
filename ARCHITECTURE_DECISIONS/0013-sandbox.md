# ADR-0013: Quarantine and test sandbox

- **Status:** accepted (2026-12-13). Extends ADR-0004. **Work IDs:** UAO-P08-005, UAO-P08-103.

## Decision
Imported code is executed only in "Test in Isolation" and only through
`uao.sandbox`: bubblewrap (`bwrap --unshare-all --die-with-parent`, empty
network namespace, read-only minimal bind mounts, private /tmp) plus
`prlimit`-style rlimits (CPU seconds, address space, file size, process count)
and a wall-clock timeout. If bubblewrap is unavailable the sandbox refuses to
run (fail closed) unless `UAO_SANDBOX_ALLOW_WEAK=1` is set explicitly, which
is audited. Containers/microVMs (gVisor, Firecracker) are the production
recommendation for high-risk capabilities and are an untested gate here.
