"""Capability importer and source inspection.

Importing is deliberately not the same as trusting. A source is copied into a
quarantine area, fingerprinted, statically inspected and only then registered
in the QUARANTINED lifecycle state. Nothing is executed here (UAO-DOC-04
sections 4 and 4.2). The only execution path for imported code is
``test_in_isolation``, which runs the quarantined copy inside the bubblewrap
sandbox (no network, private filesystem view, resource limits; ADR-0021).
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from pathlib import Path
from typing import Any

import yaml

from .audit import AuditLog
from .config import Settings
from .errors import ValidationError
from .events import EventStore
from .models import LifecycleState, new_id
from .registry import CapabilityRegistry

MARKER_FILES = {
    "pyproject.toml": "python-project",
    "setup.py": "python-project",
    "requirements.txt": "python-deps",
    "package.json": "node-project",
    "go.mod": "go-project",
    "Cargo.toml": "rust-project",
    "Dockerfile": "container",
    "docker-compose.yml": "container",
    "openapi.json": "openapi",
    "openapi.yaml": "openapi",
    "openapi.yml": "openapi",
    "agent-card.json": "a2a-agent-card",
    "agent.json": "a2a-agent-card",
}

MANIFEST_NAMES = {
    "capability-manifest.yaml",
    "capability-manifest.yml",
    "capability-manifest.json",
    "manifest.yaml",
    "manifest.json",
}

SECRET_PATTERNS = {
    "private-key": re.compile(r"-----BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    "aws-key": re.compile(r"AKIA[0-9A-Z]{16}"),
    "github-token": re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"),
    "generic-api-key": re.compile(r"(?i)(api[_-]?key|secret|token)\s*[:=]\s*['\"]?[A-Za-z0-9_\-]{16,}"),
}

MAX_FILES = 5000
MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_SCAN_BYTES = 512 * 1024


class Importer:
    def __init__(
        self,
        registry: CapabilityRegistry,
        settings: Settings,
        events: EventStore,
        audit: AuditLog,
    ) -> None:
        self.registry = registry
        self.settings = settings
        self.events = events
        self.audit = audit

    # ------------------------------------------------------------------ manifest
    def import_manifest(
        self,
        data: dict[str, Any],
        *,
        actor: str = "system",
        source_type: str = "file",
    ) -> dict[str, Any]:
        manifest = self.registry.load_manifest(data)
        record = self.registry.register(
            manifest, actor=actor, state=LifecycleState.QUARANTINED
        )
        self.audit.record(
            actor=actor,
            action="capability.import_manifest",
            resource_type="capability",
            resource_id=manifest.capability_id,
            detail={"source_type": source_type},
        )
        return {
            "capability_id": manifest.capability_id,
            "state": record.lifecycle_state.value,
            "digest": record.digest,
        }

    # ------------------------------------------------------------------ path import
    def import_path(self, path: str | Path, *, actor: str = "system") -> dict[str, Any]:
        path = Path(path).resolve()
        if not path.exists():
            raise ValidationError(f"import path does not exist: {path}")

        import_id = new_id("imp")
        quarantine_dir = self.settings.store_root / "quarantine" / import_id
        quarantine_dir.mkdir(parents=True, exist_ok=True)

        files, digest = self._copy_and_fingerprint(path, quarantine_dir)
        markers, findings, risk_flags = self._inspect(quarantine_dir, files)

        capability_id = None
        manifest_path = self._find_manifest(quarantine_dir)
        if manifest_path is not None:
            try:
                manifest = self.registry.load_manifest_file(manifest_path)
                self.registry.register(
                    manifest, actor=actor, state=LifecycleState.QUARANTINED
                )
                capability_id = manifest.capability_id
            except Exception as exc:  # invalid manifest is a finding, not a crash
                findings.append({"severity": "high", "message": f"manifest rejected: {exc}"})
                risk_flags.append("invalid-manifest")

        report = {
            "import_id": import_id,
            "source": str(path),
            "digest": digest,
            "quarantine_path": str(quarantine_dir),
            "file_count": len(files),
            "files": files[:200],
            "markers": markers,
            "findings": findings,
            "risk_flags": risk_flags,
            "capability_id": capability_id,
            "state": LifecycleState.QUARANTINED.value,
        }
        self.audit.record(
            actor=actor,
            action="capability.import_path",
            resource_type="import",
            resource_id=import_id,
            detail={
                "source": str(path),
                "digest": digest,
                "capability_id": capability_id,
                "risk_flags": risk_flags,
            },
        )
        self.events.emit(
            "capability.imported",
            subject=import_id,
            capability_id=capability_id,
            data={"digest": digest, "risk_flags": risk_flags},
        )
        return report

    # ------------------------------------------------------------------ test in isolation
    def test_in_isolation(self, import_id: str, operation: str, payload: dict[str, Any] | None = None, *,
                          actor: str = "system", timeout_seconds: float = 30.0) -> dict[str, Any]:
        """Run one operation of a quarantined process capability inside the sandbox.

        The capability must be INSPECTED (a human has reviewed the static
        findings). Success moves it to TESTED; failure keeps the state and is
        recorded as a finding. Network access is never available.
        """
        from .connectors.base import InvocationContext
        from .connectors.process import ProcessConnector
        from .errors import UAOError

        if not re.fullmatch(r"imp_[A-Za-z0-9]+", import_id or ""):
            raise ValidationError("invalid import id")
        qdir = (self.settings.store_root / "quarantine" / import_id).resolve()
        if not qdir.is_dir():
            raise ValidationError(f"unknown import: {import_id}")
        manifest_path = self._find_manifest(qdir)
        if manifest_path is None:
            raise ValidationError("quarantined import has no manifest")
        manifest = self.registry.load_manifest_file(manifest_path)
        record = self.registry.get(manifest.capability_id)
        if record.lifecycle_state is not LifecycleState.INSPECTED:
            raise ValidationError(
                f"capability must be INSPECTED before testing (is {record.lifecycle_state.value})")
        if manifest.protocol != "process-json-stdio":
            raise ValidationError("test in isolation supports process-json-stdio capabilities only")
        command = []
        for arg in (manifest.entrypoint or {}).get("command") or []:
            cand = (manifest_path.parent / arg).resolve() if isinstance(arg, str) and not arg.startswith("-") else None
            if cand is not None and cand.is_file() and str(cand).startswith(str(qdir)):
                command.append(str(cand))
            else:
                command.append(arg)
        perms = dict(manifest.permissions or {})
        perms["sandbox"] = True
        perms["filesystem"] = [str(qdir)]
        isolated = manifest.model_copy(update={"entrypoint": {**(manifest.entrypoint or {}), "command": command},
                                               "permissions": perms})
        connector = ProcessConnector(isolated, self.settings)
        ctx = InvocationContext(task_id=new_id("tst"), workflow_id="isolation-test", trace_id=new_id("trc"),
                                idempotency_key=new_id("idk"), timeout_seconds=int(timeout_seconds))
        outcome: dict[str, Any]
        from .validation import check_operation_input, check_operation_output

        try:
            # UAO-P06-111: the declared input_schema is enforced before the quarantined process is started
            check_operation_input(manifest, operation, payload or {})
            env = connector.invoke(operation, payload or {}, ctx)
            outcome = {"status": "passed", "output": env.output,
                       "isolation": (env.provenance or {}).get("isolation")}
            out_errors = check_operation_output(manifest, operation, env.output) if env.status == "succeeded" else []
            if out_errors:
                outcome = {"status": "failed", "error": "output does not match declared schema",
                           "category": "OUTPUT_INVALID", "errors": out_errors[:50], "output": env.output,
                           "isolation": (env.provenance or {}).get("isolation")}
        except UAOError as exc:
            outcome = {"status": "failed", "error": str(exc),
                       "category": getattr(getattr(exc, "category", None), "value", None)}
        if outcome["status"] == "passed":
            self.registry.transition(manifest.capability_id, LifecycleState.TESTED, actor=actor,
                                     reason=f"isolation test passed ({operation})")
        self.audit.record(actor=actor, action="capability.test_in_isolation", resource_type="import",
                          resource_id=import_id,
                          detail={"capability_id": manifest.capability_id, "operation": operation,
                                  "status": outcome["status"], "isolation": outcome.get("isolation"),
                                  "error": outcome.get("error")})
        state = self.registry.get(manifest.capability_id).lifecycle_state.value
        return {"import_id": import_id, "capability_id": manifest.capability_id, "operation": operation,
                "state": state, **outcome}

    # ------------------------------------------------------------------ internals
    def _copy_and_fingerprint(self, source: Path, dest: Path) -> tuple[list[str], str]:
        hasher = hashlib.sha256()
        files: list[str] = []
        if source.is_file():
            target = dest / source.name
            shutil.copy2(source, target)
            files.append(source.name)
            hasher.update(source.name.encode())
            hasher.update(source.read_bytes())
            return files, "sha256:" + hasher.hexdigest()

        count = 0
        for item in sorted(source.rglob("*")):
            if item.is_symlink():
                resolved = item.resolve()
                if not str(resolved).startswith(str(source)):
                    continue  # never follow links outside the import area
            if not item.is_file():
                continue
            count += 1
            if count > MAX_FILES:
                raise ValidationError(f"import exceeds {MAX_FILES} files")
            rel = item.relative_to(source)
            target = dest / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, target)
            rel_str = str(rel)
            files.append(rel_str)
            hasher.update(rel_str.encode())
            if item.stat().st_size <= MAX_FILE_BYTES:
                hasher.update(item.read_bytes())
        return files, "sha256:" + hasher.hexdigest()

    def _inspect(
        self, root: Path, files: list[str]
    ) -> tuple[list[dict], list[dict], list[str]]:
        markers: list[dict] = []
        findings: list[dict] = []
        risk_flags: list[str] = []

        for rel in files:
            name = Path(rel).name
            if name in MARKER_FILES:
                markers.append({"file": rel, "kind": MARKER_FILES[name]})
            full = root / rel
            try:
                mode = full.stat().st_mode
            except OSError:
                continue
            if mode & 0o111:
                findings.append({"severity": "medium", "message": f"executable file: {rel}"})
                risk_flags.append("executable")
            if full.stat().st_size > MAX_SCAN_BYTES:
                continue
            try:
                text = full.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            for label, pattern in SECRET_PATTERNS.items():
                if pattern.search(text):
                    findings.append(
                        {
                            "severity": "high",
                            "message": f"possible secret ({label}) in {rel}",
                        }
                    )
                    risk_flags.append("possible-secret")

        if not markers:
            findings.append(
                {"severity": "info", "message": "no known runtime markers detected"}
            )
        return markers, findings, sorted(set(risk_flags))

    @staticmethod
    def _find_manifest(root: Path) -> Path | None:
        for candidate in root.rglob("*"):
            if candidate.is_file() and candidate.name in MANIFEST_NAMES:
                return candidate
        return None


def load_manifest_dict(path: str | Path) -> dict[str, Any]:
    path = Path(path)
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() in (".yaml", ".yml"):
        data = yaml.safe_load(text)
    else:
        data = json.loads(text)
    if not isinstance(data, dict):
        raise ValidationError("manifest must be a mapping")
    return data
