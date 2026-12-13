# ADR-0021: bubblewrap sandbox for process connectors and the importer; CycloneDX SBOM

- **Status:** accepted (2026-12-13). Amends ADR-0013. **Work IDs:** UAO-P08-005, UAO-P08-103, UAO-P08-003.

## Decision
- `uao.security.sandbox.run_sandboxed(argv, SandboxPolicy)` wraps a command in
  `bwrap --unshare-all --die-with-parent --new-session --clearenv`: empty network namespace, private PID/IPC/UTS,
  a private tmpfs `/tmp` mounted first, read-only binds of system paths only (`/usr`, `/lib*`, `/etc` subsets via
  merged-usr symlinks), the interpreter prefix of every symlink hop, the policy's `ro_paths`, and a private
  writable `/work`. Host home directories and the repository are not visible unless explicitly bound read-only.
- rlimits are applied in the child before exec: `RLIMIT_CPU`, `RLIMIT_AS`, `RLIMIT_FSIZE`, `RLIMIT_NOFILE`,
  `RLIMIT_CORE=0`; a wall-clock timeout kills the whole process group. **`RLIMIT_NPROC` is not used** (it is
  per-UID host-wide and would break unrelated processes); fork bombs are contained only by the PID namespace and
  the CPU/AS limits. seccomp filters are **not** installed. Both are recorded residual risks.
- Fail closed: if bubblewrap cannot create namespaces, `SandboxUnavailable` is raised. `UAO_SANDBOX_ALLOW_WEAK=1`
  (or `allow_weak=True`) runs with rlimits only and marks the result `isolation: weak` in provenance.
- `process-json-stdio` connectors run sandboxed when `permissions.sandbox` is true or `UAO_PROCESS_SANDBOX=1`
  (set by default by `uao worker`). Network permission other than `deny`/`none` is refused with
  `SECURITY_BLOCK` because the sandbox has no network.
- The importer's `test_in_isolation` (`POST /api/imports/{id}/test`) requires state INSPECTED, always uses the
  sandbox with only the quarantine directory bound read-only, audits every run and moves to TESTED on success.
- `tools/sbom.py` emits a CycloneDX 1.5 SBOM of the installed requirement closure (purl, licence, SHA-256 of
  the wheel RECORD); `--check` validates structure. CI generates and uploads one per Python version.

## Consequences
- Tests in `tests/security/test_sandbox.py` prove: no network egress, host files unreadable, writes outside
  `/work` fail, CPU/memory/time limits enforced, fail-closed without bubblewrap. CI installs bubblewrap and sets
  `UAO_REQUIRE_SANDBOX=1` so those tests cannot silently skip.
- Containers/microVMs (gVisor, Firecracker) remain the recommendation for hostile code; **untested** here.
- Vulnerability scanning of the SBOM (e.g. against OSV) is **not** a gate yet.
