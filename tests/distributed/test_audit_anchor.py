"""External anchoring of the audit chain (ADR-0022).

The in-DB hash chain alone cannot detect deleting/rewriting the tail by
someone with database write access. These tests do exactly that and check
that the signed anchors written outside the database catch it.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

from inproc import Env
from uao.distributed.audit import (Anchorer, anchor_now, audit, read_anchors, verify_chain,
                                   verify_with_anchors)

KEY = b"k" * 48
STEP = [{"id": "a", "capability": "uao.builtin.text-normalizer", "operation": "normalize",
         "input": {"text": "x"}}]


@pytest.fixture
def env(store_url):
    e = Env(store_url)
    yield e
    e.close()


def submit(env: Env) -> str:
    return env.cp.submit_workflow(env.admin, {"goal": "g", "tenant_id": "acme", "steps": STEP})["workflow_id"]


def _add(env: Env, n: int) -> None:
    for i in range(n):
        env.store.run_tx(lambda tx, i=i: audit(tx, actor="t", action="test.event", resource_type="x",
                                                resource_id=str(i), tenant_id="acme"))


def test_anchor_only_when_head_moves_and_anchors_chain(env, tmp_path):
    path = str(tmp_path / "anchors.jsonl")
    submit(env)
    a1 = anchor_now(env.store, path=path, key=KEY, source="r0")
    assert a1 is not None
    assert anchor_now(env.store, path=path, key=KEY, source="r0") is None      # head unchanged
    _add(env, 2)
    a2 = anchor_now(env.store, path=path, key=KEY, source="r0")
    assert a2["seq"] > a1["seq"]
    res = verify_with_anchors(env.store, read_anchors(path), KEY)
    assert res["ok"] and res["anchors"] == 2 and res["anchor_problems"] == []


def test_tail_truncation_is_detected_only_with_anchors(env, tmp_path):
    path = str(tmp_path / "anchors.jsonl")
    submit(env)
    _add(env, 3)
    anchor_now(env.store, path=path, key=KEY, source="r0")
    last = env.store.query_one("SELECT MAX(seq) AS s FROM uao_audit_chain")["s"]
    env.store.execute("DELETE FROM uao_audit_chain WHERE seq > ?", (last - 2,))   # attacker drops the tail
    assert verify_chain(env.store)["ok"] is True                                 # chain alone: looks fine
    res = verify_with_anchors(env.store, read_anchors(path), KEY)
    assert res["ok"] is False
    assert res["anchor_problems"][0]["problem"] == "anchored_record_missing"


def test_tail_rewrite_with_recomputed_hashes_is_detected(env, tmp_path):
    path = str(tmp_path / "anchors.jsonl")
    submit(env)
    _add(env, 2)
    anchor_now(env.store, path=path, key=KEY, source="r0")
    last = env.store.query_one("SELECT MAX(seq) AS s FROM uao_audit_chain")["s"]
    env.store.execute("DELETE FROM uao_audit_chain WHERE seq = ?", (last,))
    # attacker appends a forged record through the normal code path (valid hash chain)
    env.store.run_tx(lambda tx: audit(tx, actor="mallory", action="test.forged", resource_type="x",
                                      resource_id="f", tenant_id="acme"))
    assert verify_chain(env.store)["ok"] is True
    res = verify_with_anchors(env.store, read_anchors(path), KEY)
    assert not res["ok"]
    assert {p["problem"] for p in res["anchor_problems"]} & {"anchored_record_missing", "anchored_hash_mismatch"}


def test_edits_to_the_anchor_file_are_detected(env, tmp_path):
    path = tmp_path / "anchors.jsonl"
    submit(env)
    anchor_now(env.store, path=str(path), key=KEY, source="r0")
    _add(env, 1)
    anchor_now(env.store, path=str(path), key=KEY, source="r0")
    lines = path.read_text().splitlines()
    forged = json.loads(lines[1])
    forged["seq"] -= 1                                    # move anchor back without the key
    path.write_text(lines[0] + "\n" + json.dumps(forged) + "\n")
    res = verify_with_anchors(env.store, read_anchors(str(path)), KEY)
    assert not res["ok"] and res["anchor_problems"][0]["problem"] == "bad_mac"
    # dropping the first anchor breaks the anchor chain
    path.write_text(lines[1] + "\n")
    res = verify_with_anchors(env.store, read_anchors(str(path)), KEY)
    assert not res["ok"] and res["anchor_problems"][0]["problem"] == "anchor_chain_broken"
    # a different key cannot validate
    path.write_text("\n".join(lines) + "\n")
    assert verify_with_anchors(env.store, read_anchors(str(path)), b"z" * 48)["ok"] is False


def test_replica_anchorer_and_offline_cli(env, tmp_path, store_url, monkeypatch):
    key_file = tmp_path / "anchor.key"
    key_file.write_bytes(KEY)
    path = tmp_path / "anchors.jsonl"
    monkeypatch.setenv("UAO_AUDIT_ANCHOR_FILE", str(path))
    monkeypatch.setenv("UAO_AUDIT_ANCHOR_KEY_FILE", str(key_file))
    anch = Anchorer.from_env(env.store, "r-test")
    submit(env)
    assert anch.tick() is not None and anch.anchored == 1
    _add(env, 1)
    anch.stop()                                   # final anchor on shutdown
    assert len(read_anchors(str(path))) == 2
    cmd = [sys.executable, "-m", "uao.cli", "audit-verify", "--store", store_url, "--anchors", str(path),
           "--key-file", str(key_file)]
    penv = dict(os.environ, PYTHONPATH=os.path.join(os.path.dirname(__file__), "..", "..", "src"))
    ok = subprocess.run(cmd, capture_output=True, text=True, timeout=120, env=penv)
    assert ok.returncode == 0, ok.stderr
    env.store.execute("DELETE FROM uao_audit_chain WHERE seq = (SELECT MAX(seq) FROM uao_audit_chain)")
    bad = subprocess.run(cmd, capture_output=True, text=True, timeout=120, env=penv)
    assert bad.returncode == 2 and json.loads(bad.stdout)["ok"] is False


def test_short_anchor_key_is_rejected(tmp_path, monkeypatch, env):
    key_file = tmp_path / "k"
    key_file.write_bytes(b"short")
    monkeypatch.setenv("UAO_AUDIT_ANCHOR_FILE", str(tmp_path / "a.jsonl"))
    monkeypatch.setenv("UAO_AUDIT_ANCHOR_KEY_FILE", str(key_file))
    with pytest.raises(ValueError):
        Anchorer.from_env(env.store, "r")
