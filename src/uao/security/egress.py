"""Outbound request guard (SSRF protection, ADR-0011).

Rules, in order:

1. Only ``http``/``https`` URLs without embedded credentials are allowed.
2. If the ``host`` or ``host:port`` is listed in ``UAO_EGRESS_ALLOWLIST``
   (comma separated), the request is allowed (used for approved internal
   endpoints such as a site gateway or a test sink on loopback).
3. Otherwise every address the host resolves to must be a public unicast
   address: loopback, private (RFC 1918 / ULA), link-local (incl. cloud
   metadata 169.254.169.254), multicast, reserved and unspecified ranges are
   rejected.

DNS rebinding between check and connect is a residual risk documented in
ADR-0011; callers that need a hard guarantee must pin the resolved address.
"""

from __future__ import annotations

import ipaddress
import os
import socket
from urllib.parse import urlsplit

from ..errors import ConnectorError, ErrorCategory


class EgressDenied(ConnectorError):
    def __init__(self, message: str) -> None:
        super().__init__(message, category=ErrorCategory.SECURITY_BLOCK, retryable=False)


def _allowlist() -> set[str]:
    raw = os.environ.get("UAO_EGRESS_ALLOWLIST", "")
    return {item.strip().lower() for item in raw.split(",") if item.strip()}


def _is_public(addr: str) -> bool:
    ip = ipaddress.ip_address(addr.split("%", 1)[0])
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return not (
        ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast
        or ip.is_reserved or ip.is_unspecified or not ip.is_global
    )


def check_egress(url: str, *, allowlist: set[str] | None = None, resolver=socket.getaddrinfo) -> str:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise EgressDenied(f"egress scheme not allowed: {parts.scheme!r}")
    if parts.username or parts.password:
        raise EgressDenied("credentials in URL are not allowed")
    host = (parts.hostname or "").lower()
    if not host:
        raise EgressDenied("egress URL has no host")
    port = parts.port or (443 if parts.scheme == "https" else 80)
    allowed = _allowlist() if allowlist is None else {a.lower() for a in allowlist}
    if host in allowed or f"{host}:{port}" in allowed:
        return url
    try:
        infos = resolver(host, port, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise EgressDenied(f"cannot resolve egress host {host!r}") from exc
    addresses = {info[4][0] for info in infos}
    if not addresses:
        raise EgressDenied(f"egress host {host!r} has no addresses")
    for addr in addresses:
        if not _is_public(addr):
            raise EgressDenied(f"egress to non-public address blocked: {host} -> {addr}")
    return url
