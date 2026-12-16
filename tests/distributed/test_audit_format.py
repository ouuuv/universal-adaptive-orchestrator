"""Audit chain record format v1 is pinned (CR-0006 D-4 groundwork).

D-4 demotes UAO-P08-104 -> UAO-P08-008 to a soft dependency on condition that the chain format gets a version
number and a compatibility test between formats before P08-008 adds fields (why / authority / version). There
is only one format today, implicitly "v1": these golden vectors freeze it, so any change to the canonical form
or hashing breaks this test instead of silently invalidating every stored chain. The versioned format and the
v1<->v2 compatibility test are still open (recorded in roadmap/active_changes.yaml, CR-0006-D4).
"""

from __future__ import annotations

import hashlib
import json

from uao.distributed.audit import _KEYS, GENESIS, _canonical, _hash

RECORD = {"at": 1700000000.123456, "actor": "principal:alice", "action": "workflow.submit",
          "resource_type": "workflow", "resource_id": "wf_1", "tenant_id": "acme", "outcome": "ok",
          "detail_json": '{"steps":2}', "trace_id": "0af7651916cd43dd8448eb211c80319c"}
V1_HASH_1 = "030795afdb7fa2ac9e9e8ecd1c239989295e631ef9e7ef8bc4c1e8cd60a2311f"
V1_HASH_2 = "50cb29c38649d72fc238ab104feef3801857e91485640d452af120b9a5169db5"


def test_v1_field_set_and_canonical_form_are_frozen():
    assert _KEYS == ("at", "actor", "action", "resource_type", "resource_id", "tenant_id", "outcome",
                     "detail_json", "trace_id")
    assert _canonical(RECORD) == (
        '{"action": "workflow.submit", "actor": "principal:alice", "at": "1700000000.123456", '
        '"detail_json": "{\\"steps\\":2}", "outcome": "ok", "resource_id": "wf_1", "resource_type": "workflow", '
        '"tenant_id": "acme", "trace_id": "0af7651916cd43dd8448eb211c80319c"}')


def test_v1_golden_hash_vectors_and_independent_recomputation():
    h1 = _hash(GENESIS, RECORD)
    second = {**RECORD, "action": "workflow.cancel", "at": 1700000001.0}
    h2 = _hash(h1, second)
    assert (h1, h2) == (V1_HASH_1, V1_HASH_2)
    # independent re-implementation of the documented rule: sha256(prev | canonical JSON), at with 6 decimals
    def ref(prev: str, rec: dict) -> str:
        data = {k: rec[k] for k in _KEYS}
        data["at"] = f"{float(data['at']):.6f}"
        body = json.dumps(data, sort_keys=True, ensure_ascii=False, default=str)
        return hashlib.sha256(f"{prev}|{body}".encode()).hexdigest()
    assert ref(GENESIS, RECORD) == V1_HASH_1 and ref(V1_HASH_1, second) == V1_HASH_2
    # extra keys are not part of v1: a future field must come with a new format version, not a silent change
    assert _hash(GENESIS, {**RECORD, "reason": "x", "authority": "y"}) == V1_HASH_1
