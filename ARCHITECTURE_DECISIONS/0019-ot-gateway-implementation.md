# ADR-0019: OT gateway implementation (amends ADR-0011)

- **Status:** accepted (2026-12-13). **Work IDs:** UAO-P04-101, UAO-P04-102. **Amends:** ADR-0011.

## Decision (as implemented)
- `uao ot-gateway --config gw.yaml` is a separate process (own config, own client tokens stored as SHA-256 only,
  own hash-chained JSONL audit). Workers reach it only through the `uao.builtin.ot-gateway` connector; the control
  plane never talks to OT.
- Modes: `read-only` (default) and `advisory-write`. `advisory-write` is ADR-0011's `SUPERVISED_WRITE`, restricted
  further to **setpoint** tags. The config loader refuses: safety tags in the write allowlist, wildcard or
  non-setpoint write tags, writes in read-only mode, missing bounds, plaintext credential keys, any
  `bypass`/`override_interlock`/`disable_interlock`/`estop_write`/`allow_safety` key, write interval < 1 s,
  twin horizon < 30 s and a missing read allowlist.
- A write is accepted only if **all** hold: scope `write`; not a safety tag; mode `advisory-write`; exact tag in
  the write allowlist; numeric value within `[min,max]`; `|Δ| ≤ max_step`; an approval reference is present;
  per-tag write interval elapsed; a **digital-twin dry run** (copy of the machine model, same setpoint,
  `twin_horizon_seconds`) predicts no trip; and the plant itself accepts (its interlocks — E-stop, guard open,
  latched over-temperature — refuse setpoints independently of UAO and the gateway). Writes are idempotent by
  `request_id` (= UAO idempotency key), so the effect ledger can reconcile with `GET /ot/v1/writes/{id}`.
- `/ot/v1/command/*` (E-stop, start/stop, reset, bypass, real-time) always returns `403 NOT_SUPPORTED_BY_DESIGN`.
- In the control plane, capabilities tagged `ot` run only in pool `ot-gateway` with trust `high` (a step that asks
  for another pool is rejected), and their non-idempotent operations require **two distinct approvers that
  together hold `site_owner` and `safety_officer`** (`require_each_role`). The approval id is passed to the
  gateway as `approval_ref` and recorded in its audit.

## Differences from ADR-0011 (recorded, not hidden)
| ADR-0011 | Implemented | Status |
|---|---|---|
| Mode name `SUPERVISED_WRITE` | `advisory-write` (setpoints only) | equivalent, narrower |
| Command allowlist | Setpoint-tag allowlist; no commands at all | narrower |
| "State preconditions" | Plant interlocks + twin prediction | implemented for the simulator |
| Gateway verifies approvals | Gateway requires an approval reference but cannot verify it against UAO (by design it has no UAO DB access); verification is done by the control plane before dispatch | residual risk: a stolen gateway write token plus a fabricated reference would pass the gateway's own check — mitigated by bounds, max_step, rate, twin and plant interlocks |
| OPC UA / MQTT drivers in `uao.ot.drivers` | **Not implemented**; only `backend: simulator` | untested gate |

## Consequences
- Everything is verified against the simulator only. Behaviour against a real PLC, network segmentation of an
  OT DMZ and certification (IEC 62443/61511) are **untested** and outside what this repository can claim.
