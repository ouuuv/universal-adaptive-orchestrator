# ADR-0022: external anchoring of the audit hash chain

- **Status:** accepted (2026-12-13). Extends ADR-0014. **Work IDs:** UAO-P08-104, UAO-P08-008.

## Context
The audit table is a hash chain (ADR-0014). An attacker with database write access can rewrite the chain from
any point and recompute all hashes, so in-database verification alone cannot detect a full rewrite or truncation.

## Decision
- An **anchorer** thread in each control-plane replica (enabled by `UAO_AUDIT_ANCHOR_FILE` +
  `UAO_AUDIT_ANCHOR_KEY_FILE`, interval `UAO_AUDIT_ANCHOR_INTERVAL`, default 60 s) appends, whenever the chain head
  moves, an anchor line `{seq, record_hash, count, at, prev_anchor, mac}` to an append-only file outside the
  database. `mac` is HMAC-SHA-256 with a key of at least 32 bytes kept outside the database; anchors are chained via
  `prev_anchor`. Appends are serialised with `flock`. A final anchor is written on shutdown.
- Optionally each anchor is POSTed to a witness (`UAO_AUDIT_WITNESS_URL`, bearer from
  `UAO_AUDIT_WITNESS_TOKEN_FILE`) through the egress guard.
- `verify_with_anchors` / `uao audit-verify --store URL --anchors FILE --key-file K` (exit 0 ok, 2 failed) and
  `/v1/audit/verify` report `bad_mac`, `anchor_chain_broken`, `anchored_record_missing`, `anchored_hash_mismatch`,
  `record_count_changed` in addition to in-chain breaks.

## Consequences
- Detects rewrites and truncations of anything at or before the last anchor. Changes after the last anchor are
  detected only by the in-chain check; the exposure window is the anchor interval.
- An attacker holding both database and anchor-key access can forge anchors; the key and anchor file must live on
  separate, access-controlled storage (WORM/object lock recommended, **untested**). The witness POST path is **untested**
  (no test exercises it).
