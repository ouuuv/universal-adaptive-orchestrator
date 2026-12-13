"""``uao dist`` — administration CLI for the distributed control plane.

Talks to the ``/v1`` API (any replica; repeat ``--server`` for fail-over) with a
bearer token read from ``--token-file`` or ``UAO_TOKEN_FILE``. Database-level
operations (``migrate``, ``schema``, ``backup``, ``restore``) talk to the store
directly and require ``--store``.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any
from urllib.parse import quote

from .worker import Client


def _out(value: Any) -> None:
    print(json.dumps(value, indent=2, ensure_ascii=False, default=str))


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="uao dist")
    p.add_argument("--server", action="append", default=[])
    p.add_argument("--token-file", default=os.environ.get("UAO_TOKEN_FILE"))
    p.add_argument("--store", default=os.environ.get("UAO_STORE_URL"))
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("whoami")
    sub.add_parser("cluster")
    sub.add_parser("nodes")
    n = sub.add_parser("node")
    n.add_argument("action", choices=["drain", "undrain", "deregister", "history"])
    n.add_argument("node_id")
    n.add_argument("--reason", default="")
    e = sub.add_parser("enroll", help="create a single-use node enrollment token")
    e.add_argument("--pool", default="default")
    e.add_argument("--site", default="*")
    e.add_argument("--trust", default="standard")
    e.add_argument("--tenant", default=None)
    e.add_argument("--label", action="append", default=[])
    e.add_argument("--out", required=True, help="file to write the token to (mode 0600)")
    t = sub.add_parser("tenant")
    t.add_argument("tenant_id")
    t.add_argument("--name", default="")
    t.add_argument("--quotas", default="{}")
    pr = sub.add_parser("principal")
    pr.add_argument("--tenant", required=True)
    pr.add_argument("--name", required=True)
    pr.add_argument("--role", action="append", required=True)
    pr.add_argument("--out", required=True, help="file to write the token to (mode 0600)")
    s = sub.add_parser("submit")
    s.add_argument("file", help="JSON workflow request")
    w = sub.add_parser("workflow")
    w.add_argument("action", choices=["show", "list", "cancel", "pause", "resume", "events", "trace"])
    w.add_argument("workflow_id", nargs="?")
    a = sub.add_parser("approvals")
    a.add_argument("action", choices=["list", "approve", "reject"])
    a.add_argument("approval_id", nargs="?")
    a.add_argument("--resolution", default=None)
    a.add_argument("--note", default="")
    au = sub.add_parser("audit")
    au.add_argument("action", choices=["verify", "head"])
    d = sub.add_parser("dlq")
    d.add_argument("action", choices=["list", "replay"])
    d.add_argument("id", nargs="?", type=int)
    c = sub.add_parser("capability")
    c.add_argument("action", choices=["list", "register", "transition"])
    c.add_argument("arg", nargs="?")
    c.add_argument("--target", default=None)
    en = sub.add_parser("entity", help="domain entities (Type:key or ent_... references)")
    en.add_argument("action", choices=["list", "get", "upsert", "history", "impact", "facts", "transition", "archive"])
    en.add_argument("arg", nargs="?", help="reference, or JSON file for upsert")
    en.add_argument("--type", default=None)
    en.add_argument("--parent", default=None)
    en.add_argument("--state", default=None)
    en.add_argument("--reason", default="")
    en.add_argument("--predicate", default=None)
    en.add_argument("--tenant", default=None, help="tenant (needed for global admins)")
    lk = sub.add_parser("link", help="create (or --unlink) a typed relation")
    lk.add_argument("type")
    lk.add_argument("src")
    lk.add_argument("dst")
    lk.add_argument("--unlink", action="store_true")
    lk.add_argument("--tenant", default=None)
    fa = sub.add_parser("fact", help="record a knowledge fact with provenance")
    fa.add_argument("subject")
    fa.add_argument("predicate")
    fa.add_argument("value", help="JSON value")
    fa.add_argument("--source", default=None)
    fa.add_argument("--source-version", default=None)
    fa.add_argument("--trust", default=None)
    fa.add_argument("--scope", default=None)
    fa.add_argument("--tenant", default=None)
    dx = sub.add_parser("domain-export")
    dx.add_argument("out")
    dx.add_argument("--tenant", default=None)
    di = sub.add_parser("domain-import")
    di.add_argument("file")
    di.add_argument("--tenant", default=None)
    ht = sub.add_parser("htask", help="human work items")
    ht.add_argument("action", choices=["list", "mine", "show", "accept", "refuse", "complete", "reassign"])
    ht.add_argument("htask_id", nargs="?")
    ht.add_argument("--reason", default="")
    ht.add_argument("--output", default="{}", help="JSON output for complete")
    ht.add_argument("--person", default="")
    sub.add_parser("migrate")
    sub.add_parser("schema")
    b = sub.add_parser("backup")
    b.add_argument("out")
    r = sub.add_parser("restore")
    r.add_argument("file")
    return p


def _write_secret(path: str, value: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(value)


def main_ctl(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.cmd in ("migrate", "schema", "backup", "restore"):
        from ..store import SqlStore, migrate, schema_version

        if not args.store:
            print("--store is required", file=sys.stderr)
            return 2
        store = SqlStore(args.store)
        if args.cmd == "migrate":
            _out({"applied": migrate(store), "schema_version": schema_version(store)})
        elif args.cmd == "schema":
            _out({"schema_version": schema_version(store)})
        elif args.cmd == "backup":
            from .backup import backup

            _out(backup(store, args.out))
        else:
            from .backup import restore

            _out(restore(store, args.file))
        return 0
    servers = args.server or [s for s in os.environ.get("UAO_SERVERS", "").split(",") if s]
    token = Path(args.token_file).read_text().strip() if args.token_file else None
    client = Client(servers, token=token)
    call = client.call
    if args.cmd == "whoami":
        _out(call("GET", "/v1/whoami"))
    elif args.cmd == "cluster":
        _out(call("GET", "/v1/cluster"))
    elif args.cmd == "nodes":
        _out(call("GET", "/v1/nodes"))
    elif args.cmd == "node":
        if args.action == "history":
            _out(call("GET", f"/v1/nodes/{args.node_id}/history"))
        else:
            _out(call("POST", f"/v1/nodes/{args.node_id}/{args.action}", {"reason": args.reason}))
    elif args.cmd == "enroll":
        labels = dict(x.split("=", 1) for x in args.label if "=" in x)
        res = call("POST", "/v1/admin/enrollment-tokens", {"pool": args.pool, "site": args.site, "trust": args.trust,
                                                            "tenant_id": args.tenant, "labels": labels})
        _write_secret(args.out, res.pop("enrollment_token"))
        _out({**res, "written_to": args.out})
    elif args.cmd == "tenant":
        _out(call("POST", "/v1/admin/tenants", {"tenant_id": args.tenant_id, "name": args.name or args.tenant_id,
                                                 "quotas": json.loads(args.quotas)}))
    elif args.cmd == "principal":
        res = call("POST", "/v1/admin/principals", {"tenant_id": args.tenant, "name": args.name, "roles": args.role})
        _write_secret(args.out, res.pop("token"))
        _out({**res, "written_to": args.out})
    elif args.cmd == "submit":
        _out(call("POST", "/v1/workflows", json.loads(Path(args.file).read_text())))
    elif args.cmd == "workflow":
        if args.action == "list":
            _out(call("GET", "/v1/workflows"))
        elif args.action in ("show",):
            _out(call("GET", f"/v1/workflows/{args.workflow_id}"))
        elif args.action in ("events", "trace"):
            _out(call("GET", f"/v1/workflows/{args.workflow_id}/{args.action}"))
        else:
            _out(call("POST", f"/v1/workflows/{args.workflow_id}/commands", {"kind": args.action}))
    elif args.cmd == "approvals":
        if args.action == "list":
            _out(call("GET", "/v1/approvals"))
        else:
            pending = {a["approval_id"]: a for a in call("GET", "/v1/approvals")}
            item = pending.get(args.approval_id)
            if not item:
                print("approval not pending", file=sys.stderr)
                return 1
            _out(call("POST", f"/v1/approvals/{args.approval_id}/decide",
                      {"decision": "approve" if args.action == "approve" else "reject",
                       "scope_hash": item["scope_hash"], "resolution": args.resolution, "note": args.note}))
    elif args.cmd == "audit":
        res = call("GET", "/v1/audit/verify")
        chain = res.get("chain", res)
        _out(res if args.action == "verify" else {"head": chain.get("head"), "records": chain.get("records")})
    elif args.cmd == "dlq":
        _out(call("GET", "/v1/dlq") if args.action == "list" else call("POST", f"/v1/dlq/{args.id}/replay", {}))
    elif args.cmd == "entity":
        ref = quote(args.arg or "", safe=":")
        tq = f"tenant_id={quote(args.tenant)}" if args.tenant else ""
        if args.action == "list":
            q = "&".join([f"{k}={quote(v)}" for k, v in (("type", args.type), ("parent", args.parent)) if v]
                         + ([tq] if tq else []))
            _out(call("GET", "/v1/domain/entities" + (f"?{q}" if q else "")))
        elif args.action == "upsert":
            spec = json.loads(Path(args.arg).read_text())
            if args.tenant:
                spec.setdefault("tenant_id", args.tenant)
            _out(call("POST", "/v1/domain/entities", spec))
        elif args.action == "get":
            _out(call("GET", f"/v1/domain/entities/{ref}" + (f"?{tq}" if tq else "")))
        elif args.action in ("history", "impact"):
            _out(call("GET", f"/v1/domain/entities/{ref}/{args.action}" + (f"?{tq}" if tq else "")))
        elif args.action == "facts":
            q = "&".join(([f"predicate={quote(args.predicate)}"] if args.predicate else []) + ([tq] if tq else []))
            _out(call("GET", f"/v1/domain/entities/{ref}/facts" + (f"?{q}" if q else "")))
        elif args.action == "transition":
            _out(call("POST", f"/v1/domain/entities/{ref}/transition", {"state": args.state, "reason": args.reason,
                                                                          "tenant_id": args.tenant}))
        else:
            _out(call("POST", f"/v1/domain/entities/{ref}/archive", {"reason": args.reason,
                                                                       "tenant_id": args.tenant}))
    elif args.cmd == "link":
        _out(call("POST", "/v1/domain/relations", {"type": args.type, "src": args.src, "dst": args.dst,
                                                    "unlink": args.unlink, "tenant_id": args.tenant}))
    elif args.cmd == "fact":
        prov = {k: v for k, v in (("source", args.source), ("source_version", args.source_version),
                                  ("trust", args.trust), ("scope", args.scope)) if v}
        _out(call("POST", "/v1/domain/facts", {"subject": args.subject, "predicate": args.predicate,
                                                "value": json.loads(args.value), "provenance": prov,
                                                "tenant_id": args.tenant}))
    elif args.cmd == "domain-export":
        bundle = call("GET", "/v1/domain/export" + (f"?tenant_id={quote(args.tenant)}" if args.tenant else ""))
        Path(args.out).write_text(json.dumps(bundle, indent=2, ensure_ascii=False))
        _out({"written_to": args.out, "entities": len(bundle["entities"]), "relations": len(bundle["relations"]),
              "facts": len(bundle["facts"])})
    elif args.cmd == "domain-import":
        _out(call("POST", "/v1/domain/import" + (f"?tenant_id={quote(args.tenant)}" if args.tenant else ""),
                  json.loads(Path(args.file).read_text())))
    elif args.cmd == "htask":
        if args.action == "list":
            _out(call("GET", "/v1/human-tasks"))
        elif args.action == "mine":
            _out(call("GET", "/v1/human-tasks/mine"))
        elif args.action == "show":
            _out(call("GET", f"/v1/human-tasks/{args.htask_id}"))
        else:
            body = {"reason": args.reason, "output": json.loads(args.output), "person": args.person}
            _out(call("POST", f"/v1/human-tasks/{args.htask_id}/{args.action}", body))
    elif args.cmd == "capability":
        if args.action == "list":
            _out(call("GET", "/v1/capabilities"))
        elif args.action == "register":
            _out(call("POST", "/v1/capabilities", {"manifest": json.loads(Path(args.arg).read_text())}))
        else:
            _out(call("POST", f"/v1/capabilities/{args.arg}/transition", {"target": args.target}))
    return 0
