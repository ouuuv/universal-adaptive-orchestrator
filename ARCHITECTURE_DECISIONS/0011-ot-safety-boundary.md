# ADR-0011: OT gateway safety boundary

- **Status:** accepted (2026-12-13). **Work IDs:** UAO-P04-101, UAO-P04-102.
- **Owner approval:** approved by the owner on 2026-12-16 (CR-0006 / D-1, decision A-2), with this explicit scope: The industrial safety boundary and the independent gateway. Record: `roadmap/decisions/2026-12-16_CR-0006-D1_OWNER_DECISIONS.md`. Approval of the ADR does not close any work item.

## Decision
- UAO is **not** a PLC, Safety PLC, SIS or deterministic real-time controller.
  It never performs closed-loop control, interlock bypass, emergency commands
  or autonomous machine start/stop decided by an AI model.
- OT access goes only through `uao.ot.gateway`, a separate process with its own
  credentials, deployed in the OT DMZ. General workers have no route to OT
  networks; only nodes in pool `ot-gateway` with `trust=ot` can claim OT tasks.
- Default and enforced mode: `READ_ONLY`. A write request is rejected unless
  ALL hold: gateway mode is `SUPERVISED_WRITE` (site config, not an API input);
  command is in the reviewed allowlist; parameters within declared range and
  rate; state preconditions hold; it passed a simulation/digital-twin run with
  the same parameters; two distinct approvals (`site_owner` +
  `safety_officer`) bound to the exact command hash and still valid; local
  independent interlocks are enforced by the plant/twin itself, not by UAO.
- Hard-deny list (cannot be allowlisted): emergency stop/override, interlock
  bypass, safety parameter changes, firmware/logic download.
- Tag values, prompts, files and agent outputs are data; they can never change
  gateway mode, allowlist or approvals.
- OT credentials live only in the gateway's secret provider.
- Protocol drivers: simulated plant (digital twin) shipped and tested; OPC UA
  and MQTT drivers are SDK adapters (`uao.ot.drivers`) — real-plant testing is
  an **untested gate**.
