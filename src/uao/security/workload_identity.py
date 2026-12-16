"""Workload identity for nodes: mTLS client certificates bound to node credentials (ADR-0030, UAO-P08-101).

A bearer token alone proves possession of a string that can be copied. With this module, a node that
enrolls over mutual TLS has its credential **bound to the SHA-256 fingerprint of its client certificate**.
From then on the token is only accepted on connections that present the same certificate.

- Where the fingerprint comes from: only the TLS layer of the socket.
  - `PeerCertH11Protocol` reads the peer certificate from the transport's `ssl_object`.
  - It stores the fingerprint under `scope["extensions"]["uao.tls"]`.
  - HTTP headers are never consulted, because a client can set any header (same rule as ADR-0028 for
    client IPs).
- Chain validation is done by the TLS server (`ssl_ca_certs` = the node CA). This module only fingerprints
  a certificate that has already been validated.
- Binding is pure data: the principal attribute `cert_sha256`. `check_binding` is a deterministic function
  used by `ControlPlane.authenticate`.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Any

SCOPE_KEY = "uao.tls"
_FP = re.compile(r"^sha256:[0-9a-f]{64}$")


def cert_fingerprint(der: bytes) -> str:
    return "sha256:" + hashlib.sha256(der).hexdigest()


def is_fingerprint(value: Any) -> bool:
    return isinstance(value, str) and bool(_FP.match(value))


def peer_cert_names(scope: dict) -> tuple[str, ...]:
    """Subject CN and SAN DNS/URI values of the verified client certificate of this connection."""
    ext = (scope.get("extensions") or {}).get(SCOPE_KEY) or {}
    names = ext.get("client_cert_names") or ()
    return tuple(n for n in names if isinstance(n, str))


def cert_names(peercert: dict | None) -> tuple[str, ...]:
    """Names from ``SSLObject.getpeercert()`` (the parsed form, only filled for a verified certificate)."""
    if not peercert:
        return ()
    names: list[str] = []
    for rdn in peercert.get("subject") or ():
        for key, value in rdn:
            if key == "commonName":
                names.append(str(value))
    for kind, value in peercert.get("subjectAltName") or ():
        if kind in ("DNS", "URI"):
            names.append(str(value))
    return tuple(names)


def names_node(names: tuple[str, ...], node_id: str) -> bool:
    """True when a certificate name is exactly ``node_id`` (CN, SAN DNS or SAN URI)."""
    return bool(node_id) and node_id in names


def peer_fingerprint(scope: dict) -> str | None:
    """Fingerprint of the verified client certificate of this connection, or None."""
    ext = (scope.get("extensions") or {}).get(SCOPE_KEY) or {}
    fp = ext.get("client_cert_sha256")
    return fp if is_fingerprint(fp) else None


@dataclass(frozen=True)
class BindingDecision:
    allow: bool
    reason: str


def check_binding(attrs: dict | None, kind: str, presented: str | None, *, require_for_nodes: bool) -> BindingDecision:
    """Decide whether a credential may be used on a connection presenting ``presented`` (or no cert).

    - A bound credential (``cert_sha256`` set) needs exactly that certificate.
    - A malformed stored binding fails closed.
    - With ``require_for_nodes``, an unbound **node** credential is refused.
    - Human and service principals are unaffected unless they are bound.
    """
    bound = (attrs or {}).get("cert_sha256")
    if bound is not None:
        if not is_fingerprint(bound):
            return BindingDecision(False, "invalid_certificate_binding")
        if presented is None:
            return BindingDecision(False, "client_certificate_required")
        if presented != bound:
            return BindingDecision(False, "client_certificate_mismatch")
        return BindingDecision(True, "ok")
    if require_for_nodes and kind == "node":
        return BindingDecision(False, "client_certificate_required")
    return BindingDecision(True, "ok")


def _wrap_app(app: Any, fingerprint: str | None, names: tuple[str, ...] = ()) -> Any:
    async def wrapped(scope: dict, receive: Any, send: Any) -> None:
        if scope.get("type") in ("http", "websocket"):
            ext = dict(scope.get("extensions") or {})
            # always overwritten: never client-supplied
            ext[SCOPE_KEY] = {"client_cert_sha256": fingerprint, "client_cert_names": names if fingerprint else ()}
            scope = {**scope, "extensions": ext}
        await app(scope, receive, send)

    return wrapped


def _peer_parsed(transport: Any) -> dict | None:
    ssl_object = transport.get_extra_info("ssl_object") if transport is not None else None
    if ssl_object is None:
        return None
    try:
        return ssl_object.getpeercert() or None
    except ValueError:  # handshake not complete
        return None


def _peer_der(transport: Any) -> bytes | None:
    ssl_object = transport.get_extra_info("ssl_object") if transport is not None else None
    if ssl_object is None:
        return None
    try:
        der = ssl_object.getpeercert(binary_form=True)
    except ValueError:  # handshake not complete
        return None
    return der or None


def protocol_class() -> type:
    """A uvicorn HTTP/1.1 protocol that exposes the verified peer certificate fingerprint to the app."""
    from uvicorn.protocols.http.h11_impl import H11Protocol

    class PeerCertH11Protocol(H11Protocol):
        def connection_made(self, transport: Any) -> None:  # type: ignore[override]
            super().connection_made(transport)
            der = _peer_der(transport)
            self.app = _wrap_app(self.app, cert_fingerprint(der) if der else None,
                                 cert_names(_peer_parsed(transport)) if der else ())

    return PeerCertH11Protocol
