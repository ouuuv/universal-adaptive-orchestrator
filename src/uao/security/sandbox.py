"""Process sandbox for untrusted / imported code (ADR-0013, ADR-0021).

``run_sandboxed`` executes a command inside bubblewrap:

* ``--unshare-all``: new user, PID, IPC, UTS, cgroup and **network** namespaces
  (the network namespace has no interfaces except a down loopback, so no
  egress and no access to host services on 127.0.0.1);
* a fresh root built only from read-only binds of the system runtime
  (``/usr``, ``/lib*``, ``/bin``, ``/etc/{ld.so.cache,alternatives,ssl}``), the
  interpreter prefix and explicitly listed read-only paths; the host ``/home``,
  ``/root``, ``/var`` and the orchestrator's state are not visible;
* a private writable ``/work`` (a host temp dir deleted afterwards) and a
  private ``/tmp`` tmpfs;
* ``--die-with-parent`` and ``--new-session`` (no TTY injection);
* a minimal environment (no inherited secrets);
* rlimits set before exec: CPU seconds, address space, file size, open files,
  core dumps disabled; plus a wall-clock timeout that kills the process group.

If bubblewrap is missing or cannot create namespaces the sandbox **fails
closed** (``SandboxUnavailable``). ``UAO_SANDBOX_ALLOW_WEAK=1`` explicitly
allows a weak fallback (rlimits + minimal env + scratch cwd only, no
namespaces); callers must audit that choice and the result is marked
``isolation="weak"``.

Not covered (residual risks, see ADR-0021): kernel exploits from inside the
namespaces; per-process-count limits (RLIMIT_NPROC is per real UID and would
interfere with the host user, so fork bombs are bounded only by the PID
namespace, CPU and address-space limits and the wall-clock kill); seccomp
syscall filtering; GPU/device isolation. Containers/microVMs (gVisor,
Firecracker) remain the recommendation for high-risk code and are untested.
"""

from __future__ import annotations

import os
import resource
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

__all__ = ["SandboxPolicy", "SandboxResult", "SandboxUnavailable", "run_sandboxed", "bwrap_available"]

_SYSTEM_RO = ["/usr", "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/libx32",
              "/etc/ld.so.cache", "/etc/ld.so.conf", "/etc/ld.so.conf.d", "/etc/alternatives",
              "/etc/ssl", "/etc/localtime"]


class SandboxUnavailable(RuntimeError):
    """bubblewrap is missing or unusable and the weak fallback is not allowed."""


@dataclass
class SandboxPolicy:
    cpu_seconds: int = 10
    memory_mb: int = 512
    file_size_mb: int = 16
    open_files: int = 256
    wall_timeout_seconds: float = 30.0
    max_output_bytes: int = 1_000_000
    ro_paths: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)


@dataclass
class SandboxResult:
    returncode: int
    stdout: str
    stderr: str
    duration_ms: float
    isolation: str          # "bwrap" | "weak"
    timed_out: bool = False
    killed_by_signal: int | None = None


_BWRAP_OK: bool | None = None


def bwrap_available() -> bool:
    """True when bubblewrap exists and can create the namespaces we need."""
    global _BWRAP_OK
    if _BWRAP_OK is not None:
        return _BWRAP_OK
    exe = shutil.which("bwrap")
    if not exe:
        _BWRAP_OK = False
        return False
    try:
        proc = subprocess.run([exe, "--unshare-all", "--die-with-parent", *_ro_args(_SYSTEM_RO),
                               "--proc", "/proc", "--dev", "/dev", "true"],
                              capture_output=True, timeout=10, check=False)
        _BWRAP_OK = proc.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        _BWRAP_OK = False
    return _BWRAP_OK


def _ro_args(paths: list[str]) -> list[str]:
    out: list[str] = []
    for p in paths:
        if os.path.lexists(p):
            if os.path.islink(p) and p.count("/") == 1:      # merged-usr symlinks such as /lib -> usr/lib
                out += ["--symlink", os.readlink(p), p]
            else:
                out += ["--ro-bind", p, p]
    return out


def _link_chain(path: str) -> list[str]:
    """Every path visited while resolving ``path`` (each symlink hop and the final file)."""
    seen: list[str] = []
    cur = os.path.abspath(path)
    for _ in range(40):
        seen.append(cur)
        if not os.path.islink(cur):
            break
        target = os.readlink(cur)
        cur = os.path.normpath(os.path.join(os.path.dirname(cur), target))
    return seen


def _interpreter_paths(command: list[str]) -> list[str]:
    paths = {sys.prefix, sys.base_prefix}
    exe = command[0] if command else ""
    resolved = shutil.which(exe) or exe
    if resolved and os.path.isabs(resolved):
        for hop in _link_chain(resolved):
            # bind the installation prefix of each hop (…/bin/python -> …) so the
            # interpreter, its stdlib and site-packages resolve inside the sandbox
            paths.add(str(Path(hop).parent.parent))
    return sorted(p for p in paths
                  if p and p != "/" and not p.startswith(("/usr", "/bin", "/lib", "/sbin")))


def _limits(policy: SandboxPolicy):
    def apply() -> None:
        os.setsid()
        mb = 1024 * 1024
        resource.setrlimit(resource.RLIMIT_CPU, (policy.cpu_seconds, policy.cpu_seconds + 1))
        resource.setrlimit(resource.RLIMIT_AS, (policy.memory_mb * mb, policy.memory_mb * mb))
        resource.setrlimit(resource.RLIMIT_FSIZE, (policy.file_size_mb * mb, policy.file_size_mb * mb))
        resource.setrlimit(resource.RLIMIT_NOFILE, (policy.open_files, policy.open_files))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    return apply


def run_sandboxed(command: list[str], *, stdin: str = "", policy: SandboxPolicy | None = None,
                  allow_weak: bool | None = None) -> SandboxResult:
    """Run ``command`` with no network, a private filesystem view and resource limits."""
    policy = policy or SandboxPolicy()
    if allow_weak is None:
        allow_weak = os.environ.get("UAO_SANDBOX_ALLOW_WEAK") == "1"
    strong = bwrap_available()
    if not strong and not allow_weak:
        raise SandboxUnavailable("bubblewrap unavailable; refusing to run untrusted code "
                                 "(set UAO_SANDBOX_ALLOW_WEAK=1 to accept a weak, audited fallback)")
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": "/work", "LANG": "C.UTF-8",
           "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1", "TMPDIR": "/tmp"}
    env.update(policy.env)
    with tempfile.TemporaryDirectory(prefix="uao-sbx-") as work:
        if strong:
            argv = [shutil.which("bwrap") or "bwrap", "--unshare-all", "--die-with-parent", "--new-session",
                    "--tmpfs", "/tmp", *_ro_args(_SYSTEM_RO), *_ro_args(_interpreter_paths(command)),
                    *_ro_args([os.path.abspath(p) for p in policy.ro_paths]),
                    "--proc", "/proc", "--dev", "/dev",
                    "--bind", work, "/work", "--chdir", "/work", "--clearenv"]
            for k, v in env.items():
                argv += ["--setenv", k, v]
            argv += ["--", *command]
            isolation = "bwrap"
        else:
            argv = list(command)
            env = dict(env, HOME=work, TMPDIR=work)
            isolation = "weak"
        started = time.perf_counter()
        proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                cwd=work, env=env if not strong else {"PATH": "/usr/bin:/bin"},
                                preexec_fn=_limits(policy), text=True)
        timed_out = False
        try:
            out, err = proc.communicate(stdin, timeout=policy.wall_timeout_seconds)
        except subprocess.TimeoutExpired:
            timed_out = True
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            out, err = proc.communicate()
        duration = round((time.perf_counter() - started) * 1000, 3)
    rc = proc.returncode
    signo = -rc if rc is not None and rc < 0 else None
    if strong and rc is not None and rc > 128:
        signo = rc - 128            # bwrap (PID 1 of the namespace) reports a signalled child as 128+N
    return SandboxResult(returncode=rc, stdout=(out or "")[: policy.max_output_bytes],
                         stderr=(err or "")[-4000:], duration_ms=duration, isolation=isolation,
                         timed_out=timed_out, killed_by_signal=signo)
