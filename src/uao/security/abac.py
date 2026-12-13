"""Attribute-based access control (ADR-0010, extended by ADR-0023).

A deterministic, side-effect-free policy evaluated *in addition to* RBAC and
tenant scoping. Attributes:

* principal ``attrs.sites``: list of site entity ids the principal may touch
  (absent = all sites of its tenant; ``"*"`` in the list = all);
* principal ``attrs.clearance``: one of :data:`LEVELS` (default ``internal``);
* resource ``site_id`` (derived from the entity's ancestry) and
  ``classification`` (``attrs.classification`` of an entity, default
  ``internal``).

Rules (all must pass; admins of the tenant bypass site and clearance checks):

1. site: the resource has no site, or it is in the principal's sites. A
   site-restricted principal cannot act on site-less (tenant-wide) objects.
2. clearance: ``rank(classification) <= rank(clearance)``.

Reads that fail return *not found* (no existence oracle, same as cross-tenant
reads); writes that fail return *forbidden*. ``explain`` returns the reason so
denials can be audited.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

LEVELS = ("public", "internal", "confidential", "restricted")
RANK = {lvl: i for i, lvl in enumerate(LEVELS)}
DEFAULT_CLASSIFICATION = "internal"
DEFAULT_CLEARANCE = "internal"


@dataclass(frozen=True)
class Decision:
    allow: bool
    reason: str


def clearance_of(principal: Any) -> str:
    if principal is None or getattr(principal, "is_admin", False):
        return LEVELS[-1]
    value = (getattr(principal, "attrs", None) or {}).get("clearance", DEFAULT_CLEARANCE)
    return value if value in RANK else DEFAULT_CLEARANCE


def classification_of(attrs: dict | None) -> str:
    value = (attrs or {}).get("classification", DEFAULT_CLASSIFICATION)
    return value if value in RANK else LEVELS[-1]      # unknown labels are treated as most sensitive


def sites_of(principal: Any) -> list[str] | None:
    if principal is None or getattr(principal, "is_admin", False):
        return None
    sites = (getattr(principal, "attrs", None) or {}).get("sites")
    if sites is None or "*" in sites:
        return None
    return list(sites)


def explain(principal: Any, *, site_id: str | None, classification: str | None) -> Decision:
    sites = sites_of(principal)
    if sites is not None and (site_id is None or site_id not in sites):
        return Decision(False, "site_not_authorised")
    cls = classification or DEFAULT_CLASSIFICATION
    if RANK.get(cls, len(LEVELS)) > RANK[clearance_of(principal)]:
        return Decision(False, "clearance_insufficient")
    return Decision(True, "ok")


def allowed(principal: Any, *, site_id: str | None, classification: str | None) -> bool:
    return explain(principal, site_id=site_id, classification=classification).allow


def validate_label(value: Any) -> str | None:
    """Return an error message when ``value`` is not a known classification label."""
    if value is None:
        return None
    if value not in RANK:
        return f"classification must be one of {list(LEVELS)}"
    return None
