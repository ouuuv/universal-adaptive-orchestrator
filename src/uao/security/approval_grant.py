"""Signed approval grants (ADR-0027): an effect executor verifies an approval *independently* of the caller.

Before ADR-0027 the OT gateway accepted any non-empty ``approval_ref`` string; a compromised worker (or any
holder of the gateway write token) could invent one. Now the control plane signs a short-lived grant
for every approved dispatch, and the gateway verifies it offline with a **public** key only:

* algorithm: Ed25519 (``cryptography``); the gateway holds no signing secret;
* token: ``uaoag1.<b64url(canonical JSON claims)>.<b64url(signature)>``;
* claims bind the approval to exactly one request: ``approval_id``, ``tenant_id``, ``workflow_id``,
  ``task_id``, ``capability_id``, ``operation``, ``site``, ``request_id`` (the task's idempotency key),
  ``input`` (the resolved input that will be sent), ``iat``, ``exp``, ``kid``;
* the verifier checks signature, key id, validity window (with bounded clock skew and a maximum TTL) and
  then the caller compares the bound fields with the actual request (:func:`check_binding`).
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import stat
import time
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

PREFIX = "uaoag1"
MAX_TOKEN = 16 * 1024


class GrantError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


def _b64e(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _b64d(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def canonical(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def public_key_b64(public: Ed25519PublicKey) -> str:
    raw = public.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return base64.b64encode(raw).decode()


def key_id(public: Ed25519PublicKey) -> str:
    raw = public.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return hashlib.sha256(raw).hexdigest()[:16]


def parse_public_key(b64: str) -> Ed25519PublicKey:
    try:
        raw = base64.b64decode(b64, validate=True)
        if len(raw) != 32:
            raise ValueError("Ed25519 public keys are 32 bytes")
        return Ed25519PublicKey.from_public_bytes(raw)
    except Exception as exc:  # noqa: BLE001 - any decoding problem is a config error
        raise ValueError(f"invalid Ed25519 public key: {exc}") from exc


def generate_key_file(path: str | Path) -> dict:
    """Create a new private key file (mode 0600, refuses to overwrite) and return its public part."""
    path = Path(path)
    key = Ed25519PrivateKey.generate()
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption())
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(pem)
    pub = key.public_key()
    return {"kid": key_id(pub), "public_key": public_key_b64(pub), "key_file": str(path)}


class GrantSigner:
    def __init__(self, private_key: Ed25519PrivateKey) -> None:
        self._key = private_key
        self.kid = key_id(private_key.public_key())
        self.public_key = public_key_b64(private_key.public_key())

    @classmethod
    def from_file(cls, path: str | Path) -> "GrantSigner":
        path = Path(path)
        mode = path.stat().st_mode
        if mode & (stat.S_IRWXG | stat.S_IRWXO):
            raise ValueError(f"approval signing key {path} must not be accessible by group/others (chmod 600)")
        key = serialization.load_pem_private_key(path.read_bytes(), password=None)
        if not isinstance(key, Ed25519PrivateKey):
            raise ValueError("approval signing key must be Ed25519")
        return cls(key)

    def issue(self, claims: dict, *, ttl: float, now: float | None = None) -> str:
        t = time.time() if now is None else now
        body = {**claims, "v": 1, "kid": self.kid, "iat": round(t, 3), "exp": round(t + float(ttl), 3)}
        payload = canonical(body)
        return f"{PREFIX}.{_b64e(payload)}.{_b64e(self._key.sign(PREFIX.encode() + b'.' + payload))}"


class GrantVerifier:
    def __init__(self, public_keys: dict[str, str], *, max_ttl: float = 3600.0, clock_skew: float = 30.0) -> None:
        if not public_keys:
            raise ValueError("at least one approval public key is required")
        self._keys = {}
        for kid, b64 in public_keys.items():
            pub = parse_public_key(str(b64))
            if key_id(pub) != str(kid):
                raise ValueError(f"approval key id {kid!r} does not match its public key ({key_id(pub)})")
            self._keys[str(kid)] = pub
        self.max_ttl, self.clock_skew = float(max_ttl), float(clock_skew)

    def verify(self, token: Any, *, now: float | None = None) -> dict:
        if not isinstance(token, str) or not token:
            raise GrantError("APPROVAL_REQUIRED", "a signed approval grant is required")
        if len(token) > MAX_TOKEN:
            raise GrantError("APPROVAL_INVALID", "approval grant too large")
        parts = token.split(".")
        if len(parts) != 3 or parts[0] != PREFIX:
            raise GrantError("APPROVAL_INVALID", "malformed approval grant")
        try:
            payload, sig = _b64d(parts[1]), _b64d(parts[2])
            claims = json.loads(payload)
        except ValueError as exc:
            raise GrantError("APPROVAL_INVALID", "malformed approval grant") from exc
        if not isinstance(claims, dict) or claims.get("v") != 1:
            raise GrantError("APPROVAL_INVALID", "unsupported approval grant")
        pub = self._keys.get(str(claims.get("kid")))
        if pub is None:
            raise GrantError("APPROVAL_INVALID", "approval grant signed by an unknown key")
        try:
            pub.verify(sig, PREFIX.encode() + b"." + payload)
        except InvalidSignature as exc:
            raise GrantError("APPROVAL_INVALID", "approval grant signature invalid") from exc
        if canonical(claims) != payload:
            raise GrantError("APPROVAL_INVALID", "approval grant is not canonical")
        t = time.time() if now is None else now
        try:
            iat, exp = float(claims["iat"]), float(claims["exp"])
        except (KeyError, TypeError, ValueError) as exc:
            raise GrantError("APPROVAL_INVALID", "approval grant without validity window") from exc
        if exp - iat > self.max_ttl or exp <= iat:
            raise GrantError("APPROVAL_INVALID", "approval grant validity window too long")
        if iat > t + self.clock_skew:
            raise GrantError("APPROVAL_INVALID", "approval grant issued in the future")
        if t > exp + self.clock_skew:
            raise GrantError("APPROVAL_EXPIRED", "approval grant expired")
        for k in ("approval_id", "request_id", "operation"):
            if not isinstance(claims.get(k), str) or not claims[k]:
                raise GrantError("APPROVAL_INVALID", f"approval grant without {k}")
        return claims


def check_binding(claims: dict, expected: dict) -> None:
    """Every expected field must equal the signed claim exactly (``input`` keys compared individually)."""
    for key, want in expected.items():
        if key == "input":
            got = claims.get("input") or {}
            for k, v in want.items():
                if k not in got or got[k] != v or isinstance(got[k], bool) != isinstance(v, bool):
                    raise GrantError("APPROVAL_MISMATCH", f"request {k!r} differs from the approved value")
        elif claims.get(key) != want:
            raise GrantError("APPROVAL_MISMATCH", f"request {key!r} differs from the approved grant")
