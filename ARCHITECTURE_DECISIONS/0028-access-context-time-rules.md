# ADR-0028: Context and time rules on principals (validity, access windows, source networks)

- Status: Accepted (2026-12-14)
- Extends: ADR-0010 (RBAC/policy), ADR-0023 (ABAC). Related: ADR-0025/0026 (site scope).

## Context
ABAC covered *what* a principal may touch: tenant, sites and classification. It did not cover *when* or
*from where* a credential may be used. Three common controls were missing:
- contractors or vendor access that is only valid for a fixed period;
- shift-bound operators;
- service tokens that should only be accepted from a known network.

These were the "authorization context/time rules" gap recorded against FR-10 / A-12.8.

## Decision
- New optional principal attributes, evaluated by `uao.security.access_context` (pure, deterministic):
  - `not_before` / `not_after`: ISO-8601 instants **with an offset**. The interval is half-open
    `[not_before, not_after)`.
  - `access_windows`: a list of `{days, start, end, tz}`.
    - `tz` is a required IANA zone, so DST is handled. `end` is exclusive and `24:00` is allowed.
    - `start > end` crosses midnight and belongs to the day it starts on.
    - At least one window must match.
  - `source_networks`: CIDR strings (IPv4/IPv6; IPv4-mapped IPv6 peers are normalised). Host bits must
    be zero.
- **Single enforcement point:** `ControlPlane.authenticate(token, client_ip=, at=)`.
  - Every HTTP route resolves its principal through it, and so does node registration with a credential.
    The rules therefore apply uniformly to workflows, tasks, events, traces, approvals, audit, submit,
    domain and node APIs.
  - The HTTP layer passes the **socket peer address only**. `X-Forwarded-For` and similar headers are
    never trusted.
- The rules are **restrictive only**: they can remove access that RBAC/ABAC grants, never add it.
  - Validity binds every principal, including admins, because it describes the credential itself.
  - Windows and networks bind whoever carries them.
- **Fail closed:** malformed stored rules, an unknown zone, or an unknown/unparsable peer address with
  `source_networks` all deny (`invalid_access_context`, `source_network_unknown`). Malformed rules are also
  rejected at creation with 400.
- A denial is `403 FORBIDDEN` with `detail.reason`. The reason is one of:
  `not_yet_valid`, `expired`, `outside_access_window`, `source_network_not_allowed`,
  `source_network_unknown`, `invalid_access_context`.
- Denials are written to the hash-chained audit log as `auth.context_denied`. This is rate-limited to
  once per principal+reason per 60 s and per replica, so a valid-but-denied token cannot flood the
  audit chain. A failed audit write never turns a denial into an allow.
- Principals without these attributes (all existing/legacy principals) behave exactly as before.
  There is no schema migration, because the attributes live in the existing `attrs_json`.

## Consequences
- Limitation: decisions are made at authentication time per request. A long-running workflow that was
  submitted inside a window keeps running after the window closes. Only new API calls are refused.
- Limitation: behind a reverse proxy, the peer is the proxy. In that case, restrict at the proxy, or leave
  `source_networks` unset. There is no trusted-proxy list yet.
- Limitation: there is no API to change attributes after creation. Revoke and re-create instead.
  The time source is the control-plane host clock (NTP assumed, not verified here).
- External IdP claims (groups, device posture) are not consumed. IdP integration remains an external
  blocker (EXECUTION_STATUS.md, blocker log).
