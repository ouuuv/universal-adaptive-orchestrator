"""Small shared helpers for the distributed runtime."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time
import uuid
import zlib
from dataclasses import dataclass, field
from typing import Any

ROLES = {"admin", "operator", "submitter", "approver", "viewer", "node", "auditor", "steward", "worker",
         "site_owner", "safety_officer", "monitor"}
# "monitor": read-only observability (/v1/metrics, /v1/cluster) and nothing else; installation-wide only on a
# platform principal (tenant "*") without site restriction (UAO-P08-004, ADR-0032)

# Terminal and active task states of the distributed runtime.
TERMINAL_TASK = {"SUCCEEDED", "FAILED", "CANCELED", "SKIPPED", "COMPENSATED"}
ACTIVE_WORKFLOW = {"RUNNING", "COMPENSATING"}
TERMINAL_WORKFLOW = {"SUCCEEDED", "FAILED", "CANCELED", "COMPENSATED"}


def now() -> float:
    return time.time()


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex}"


def new_token(prefix: str = "uaot") -> str:
    return f"{prefix}_{secrets.token_urlsafe(32)}"


def token_lookup_hash(token: str) -> str:
    """Deterministic lookup hash (tokens carry 256 random bits)."""
    return hashlib.sha256(("uao-token-v1:" + token).encode()).hexdigest()


def token_verify_hash(token: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", token.encode(), salt.encode(), 20000).hex()


def constant_eq(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())


def partition_for(key: str, partitions: int) -> int:
    return zlib.crc32(key.encode()) % partitions


def new_trace_id() -> str:
    return secrets.token_hex(16)


def new_span_id() -> str:
    return secrets.token_hex(8)


def traceparent(trace_id: str, span_id: str) -> str:
    return f"00-{trace_id}-{span_id}-01"


def parse_traceparent(value: str | None) -> tuple[str, str] | None:
    if not value:
        return None
    parts = value.strip().split("-")
    if len(parts) != 4 or len(parts[1]) != 32 or len(parts[2]) != 16:
        return None
    try:
        int(parts[1], 16), int(parts[2], 16)
    except ValueError:
        return None
    if set(parts[1]) == {"0"} or set(parts[2]) == {"0"}:
        return None
    return parts[1], parts[2]


@dataclass
class Principal:
    principal_id: str
    tenant_id: str
    kind: str
    name: str
    roles: set[str] = field(default_factory=set)
    attrs: dict[str, Any] = field(default_factory=dict)

    @property
    def is_admin(self) -> bool:
        return "admin" in self.roles

    def has(self, *roles: str) -> bool:
        return self.is_admin or bool(self.roles & set(roles))

    def can_access_tenant(self, tenant_id: str) -> bool:
        if self.tenant_id == tenant_id:
            return True
        # only platform admins (tenant "*") cross tenant boundaries
        return self.is_admin and self.tenant_id == "*"


class DistError(Exception):
    status = 400
    code = "BAD_REQUEST"

    def __init__(self, message: str, *, detail: dict | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.detail = detail or {}


class NotFound(DistError):
    status = 404
    code = "NOT_FOUND"


class Forbidden(DistError):
    status = 403
    code = "FORBIDDEN"


class Unauthorized(DistError):
    status = 401
    code = "UNAUTHORIZED"


class Conflict(DistError):
    status = 409
    code = "CONFLICT"


class Overloaded(DistError):
    status = 429
    code = "OVERLOADED"


class Fenced(Exception):
    """The caller no longer owns the partition (lease lost or epoch moved)."""
