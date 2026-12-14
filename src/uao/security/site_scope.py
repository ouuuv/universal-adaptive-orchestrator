"""Site scope of workflow-derived and site-bound objects (ADR-0025, extended by ADR-0026).

Single implementation used by the control plane and the human-task service so every read and
write path applies the same rule:

* :func:`labels` -- the site labels a site-restricted principal may see (``None`` = unrestricted).
  ``attrs.sites`` holds Site entity ids or routing labels; a routing label matches the Site entity
  with that key. ``"*"`` (site-less) is never a label (ADR-0023 rule 1).
* a **workflow** (and everything derived from it: tasks, events, traces, commands, approvals, human
  tasks, dead letters, audit rows) is visible iff it has at least one recorded site
  (``uao_workflow_sites``) and every recorded site is a label;
* a **node** is visible iff its site is a label.

Everything fails closed: unknown, legacy (no rows) and site-less objects are hidden from
site-restricted principals; admins and principals without ``attrs.sites`` are unaffected.
"""

from __future__ import annotations

from typing import Any

from . import abac

# ``{wf}`` is the SQL expression of the workflow id column, ``{ph}`` the label placeholders.
WORKFLOW_SCOPE_SQL = ("EXISTS (SELECT 1 FROM uao_workflow_sites ws WHERE ws.workflow_id={wf})"
                      " AND NOT EXISTS (SELECT 1 FROM uao_workflow_sites ws WHERE ws.workflow_id={wf}"
                      " AND ws.site NOT IN ({ph}))")


def labels(db: Any, actor: Any) -> set[str] | None:
    sites = abac.sites_of(actor)
    if sites is None:
        return None
    out = {s for s in sites if s != "*"}
    if sites:
        ph = ",".join("?" * len(sites))
        out.update(r["key"] for r in db.query(
            f"SELECT key FROM uao_entities WHERE type='Site' AND entity_id IN ({ph})", list(sites)))
    return out


def workflow_clause(lbls: set[str], wf_column: str) -> tuple[str, list[str]]:
    """SQL clause + params restricting rows to visible workflows. ``lbls`` must be non-empty."""
    ordered = sorted(lbls)
    return WORKFLOW_SCOPE_SQL.format(wf=wf_column, ph=",".join("?" * len(ordered))), ordered


def workflow_visible(db: Any, actor: Any, workflow_id: str | None) -> bool:
    lbls = labels(db, actor)
    if lbls is None:
        return True
    if not workflow_id:
        return False
    rows = db.query("SELECT site FROM uao_workflow_sites WHERE workflow_id=?", (workflow_id,))
    sites = {r["site"] for r in rows}
    return bool(sites) and sites <= lbls


def site_visible(db: Any, actor: Any, site: str | None) -> bool:
    lbls = labels(db, actor)
    return lbls is None or (bool(site) and site in lbls)
