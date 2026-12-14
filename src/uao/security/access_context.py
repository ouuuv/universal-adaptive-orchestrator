"""Context and time rules for principals (ADR-0028), evaluated at authentication.

Optional principal attributes, all *restrictive* (they can only remove access granted by RBAC/ABAC):

* ``not_before`` / ``not_after``: ISO-8601 instants with an explicit offset (``Z`` or ``+03:00``).
  The credential is unusable outside ``[not_before, not_after)``. Applies to every principal,
  including admins, because it describes the credential itself.
* ``access_windows``: list of ``{"days": ["mon", ...], "start": "HH:MM", "end": "HH:MM", "tz": "Area/City"}``.
  The request time must fall in at least one window. ``start > end`` means the window crosses midnight
  and belongs to the day on which it *starts*. ``end`` is exclusive. ``"24:00"`` is allowed as ``end``.
* ``source_networks``: list of CIDRs (IPv4/IPv6). The *socket peer* address must be inside one of them.
  Forwarding headers are never trusted. An unknown or unparsable client address is denied.

Everything fails closed: a malformed stored rule, an unknown time zone or a missing client address denies.
``validate`` is used when the attributes are written so that malformed rules are rejected up front.
"""

from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
KEYS = ("not_before", "not_after", "access_windows", "source_networks")
_HHMM = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
MAX_WINDOWS = 32
MAX_NETWORKS = 64


@dataclass(frozen=True)
class ContextDecision:
    allow: bool
    reason: str


def _instant(value: Any) -> datetime:
    if not isinstance(value, str):
        raise ValueError("must be an ISO-8601 string")
    dt = datetime.fromisoformat(value.replace("Z", "+00:00") if value.endswith("Z") else value)
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("must include a UTC offset (e.g. Z or +03:00)")
    return dt


def _minutes(value: Any, *, allow_24: bool) -> int:
    if allow_24 and value == "24:00":
        return 24 * 60
    m = _HHMM.match(value) if isinstance(value, str) else None
    if not m:
        raise ValueError("must be HH:MM (00:00-23:59" + (", or 24:00)" if allow_24 else ")"))
    return int(m.group(1)) * 60 + int(m.group(2))


def _window(w: Any) -> tuple[set[int], int, int, ZoneInfo]:
    if not isinstance(w, dict) or set(w) - {"days", "start", "end", "tz"}:
        raise ValueError("each window is an object with days, start, end, tz")
    days = w.get("days", list(DAYS))
    if not isinstance(days, list) or not days or not all(d in DAYS for d in days):
        raise ValueError(f"days must be a non-empty list of {list(DAYS)}")
    start = _minutes(w.get("start"), allow_24=False)
    end = _minutes(w.get("end"), allow_24=True)
    if start == end:
        raise ValueError("start and end must differ")
    tz_name = w.get("tz")
    if not isinstance(tz_name, str) or not tz_name:
        raise ValueError("tz (IANA name such as Asia/Riyadh or UTC) is required")
    try:
        tz = ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError(f"unknown time zone {tz_name!r}") from exc
    return {DAYS.index(d) for d in days}, start, end, tz


def _networks(value: Any) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    if not isinstance(value, list) or not value or len(value) > MAX_NETWORKS:
        raise ValueError(f"source_networks must be a non-empty list of at most {MAX_NETWORKS} CIDRs")
    if not all(isinstance(n, str) and "/" in n for n in value):
        raise ValueError("source_networks entries must be CIDR strings such as 10.0.0.0/24")
    return [ipaddress.ip_network(n, strict=True) for n in value]   # raises ValueError on bad CIDRs


def validate(attrs: dict) -> str | None:
    """Return an error message when any context/time attribute is malformed, else ``None``."""
    try:
        nb = _instant(attrs["not_before"]) if "not_before" in attrs else None
        na = _instant(attrs["not_after"]) if "not_after" in attrs else None
        if nb is not None and na is not None and not nb < na:
            return "not_before must be earlier than not_after"
        if "access_windows" in attrs:
            ws = attrs["access_windows"]
            if not isinstance(ws, list) or not ws or len(ws) > MAX_WINDOWS:
                return f"access_windows must be a non-empty list of at most {MAX_WINDOWS} windows"
            for w in ws:
                _window(w)
        if "source_networks" in attrs:
            _networks(attrs["source_networks"])
    except (ValueError, TypeError) as exc:
        return f"invalid access context: {exc}"
    return None


def _in_window(at: datetime, w: dict) -> bool:
    days, start, end, tz = _window(w)
    local = at.astimezone(tz)
    minute = local.hour * 60 + local.minute
    if start < end:
        return local.weekday() in days and start <= minute < end
    # crosses midnight: [start, 24:00) on a listed day, or [00:00, end) on the day after a listed day
    if local.weekday() in days and minute >= start:
        return True
    yesterday = (local - timedelta(days=1)).weekday()
    return yesterday in days and minute < end


def evaluate(attrs: dict | None, *, at: datetime, client_ip: str | None) -> ContextDecision:
    """Decide whether a principal with ``attrs`` may act at ``at`` (aware datetime) from ``client_ip``."""
    attrs = attrs or {}
    if not any(k in attrs for k in KEYS):
        return ContextDecision(True, "ok")
    if at.tzinfo is None:
        raise ValueError("at must be timezone-aware")
    try:
        if "not_before" in attrs and at < _instant(attrs["not_before"]):
            return ContextDecision(False, "not_yet_valid")
        if "not_after" in attrs and at >= _instant(attrs["not_after"]):
            return ContextDecision(False, "expired")
        if "access_windows" in attrs:
            ws = attrs["access_windows"]
            if not isinstance(ws, list) or not ws or not any(_in_window(at, w) for w in ws):
                return ContextDecision(False, "outside_access_window")
        if "source_networks" in attrs:
            nets = _networks(attrs["source_networks"])
            try:
                ip = ipaddress.ip_address(client_ip or "")
            except ValueError:
                return ContextDecision(False, "source_network_unknown")
            if getattr(ip, "ipv4_mapped", None):
                ip = ip.ipv4_mapped
            if not any(ip.version == n.version and ip in n for n in nets):
                return ContextDecision(False, "source_network_not_allowed")
    except (ValueError, TypeError, KeyError):
        return ContextDecision(False, "invalid_access_context")     # fail closed on malformed stored rules
    return ContextDecision(True, "ok")


def utcnow_from(ts: float) -> datetime:
    return datetime.fromtimestamp(ts, tz=timezone.utc)
