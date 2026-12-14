"""Context and time rules on principals (ADR-0028): validity, weekly windows, source networks.

Pure-function tests plus control-plane and HTTP tests on SQLite and PostgreSQL (store_url fixture).
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from inproc import Env
from uao.distributed.common import DistError, Forbidden
from uao.distributed.server import Replica, create_app
from uao.security import access_context as ac

UTC = timezone.utc


def t(s: str) -> datetime:
    return datetime.fromisoformat(s)


def ev(attrs, at, ip=None):
    return ac.evaluate(attrs, at=t(at) if isinstance(at, str) else at, client_ip=ip).reason


# ------------------------------------------------------------------------------------------ validation
@pytest.mark.parametrize("attrs", [
    {"not_before": "2026-12-01T00:00:00"},                                  # no offset
    {"not_after": 1700000000},
    {"not_before": "2026-12-02T00:00:00Z", "not_after": "2026-12-01T00:00:00Z"},
    {"not_before": "2026-12-01T00:00:00Z", "not_after": "2026-12-01T00:00:00Z"},
    {"access_windows": []},
    {"access_windows": {"start": "08:00"}},
    {"access_windows": [{"start": "8:00", "end": "17:00", "tz": "UTC"}]},
    {"access_windows": [{"start": "08:00", "end": "24:01", "tz": "UTC"}]},
    {"access_windows": [{"start": "24:00", "end": "08:00", "tz": "UTC"}]},
    {"access_windows": [{"start": "08:00", "end": "08:00", "tz": "UTC"}]},
    {"access_windows": [{"start": "08:00", "end": "17:00"}]},                # tz required
    {"access_windows": [{"start": "08:00", "end": "17:00", "tz": "Mars/Olympus"}]},
    {"access_windows": [{"days": [], "start": "08:00", "end": "17:00", "tz": "UTC"}]},
    {"access_windows": [{"days": ["monday"], "start": "08:00", "end": "17:00", "tz": "UTC"}]},
    {"access_windows": [{"start": "08:00", "end": "17:00", "tz": "UTC", "extra": 1}]},
    {"access_windows": [{"start": "08:00", "end": "17:00", "tz": "UTC"}] * 33},
    {"source_networks": []},
    {"source_networks": "10.0.0.0/8"},
    {"source_networks": ["10.0.0.1/8"]},                                     # host bits set
    {"source_networks": ["not-a-network"]},
    {"source_networks": [7]},
])
def test_malformed_rules_are_rejected(attrs):
    assert ac.validate(attrs)


def test_well_formed_rules_validate():
    assert ac.validate({}) is None
    assert ac.validate({"not_before": "2026-12-01T00:00:00Z", "not_after": "2027-01-01T00:00:00+03:00",
                        "access_windows": [{"days": ["sun", "mon"], "start": "22:00", "end": "06:00",
                                            "tz": "Asia/Riyadh"},
                                           {"start": "00:00", "end": "24:00", "tz": "UTC"}],
                        "source_networks": ["10.0.0.0/24", "2001:db8::/32"]}) is None


# ------------------------------------------------------------------------------------------ evaluation
def test_principals_without_rules_are_unaffected():
    assert ev({}, "2026-12-14T03:00:00Z") == "ok"
    assert ev({"sites": ["s1"], "clearance": "internal"}, "2026-12-14T03:00:00Z") == "ok"


def test_validity_bounds_are_half_open():
    a = {"not_before": "2026-12-01T09:00:00+03:00", "not_after": "2026-12-02T09:00:00+03:00"}
    assert ev(a, "2026-12-01T05:59:59Z") == "not_yet_valid"
    assert ev(a, "2026-12-01T06:00:00Z") == "ok"
    assert ev(a, "2026-12-02T05:59:59Z") == "ok"
    assert ev(a, "2026-12-02T06:00:00Z") == "expired"


def test_window_uses_the_local_time_zone_and_exclusive_end():
    a = {"access_windows": [{"days": ["sun", "mon", "tue", "wed", "thu"], "start": "08:00", "end": "17:00",
                             "tz": "Asia/Riyadh"}]}
    assert ev(a, "2026-12-14T05:00:00Z") == "ok"                      # Mon 08:00 Riyadh
    assert ev(a, "2026-12-14T04:59:00Z") == "outside_access_window"    # Mon 07:59
    assert ev(a, "2026-12-14T14:00:00Z") == "outside_access_window"    # Mon 17:00 (end exclusive)
    assert ev(a, "2026-12-18T06:00:00Z") == "outside_access_window"    # Fri 09:00, not a listed day


def test_overnight_window_belongs_to_the_day_it_starts():
    a = {"access_windows": [{"days": ["fri"], "start": "22:00", "end": "06:00", "tz": "UTC"}]}
    assert ev(a, "2026-12-18T22:00:00Z") == "ok"                      # Fri 22:00
    assert ev(a, "2026-12-19T05:59:00Z") == "ok"                      # Sat 05:59 (Fri shift)
    assert ev(a, "2026-12-19T06:00:00Z") == "outside_access_window"    # Sat 06:00
    assert ev(a, "2026-12-19T22:30:00Z") == "outside_access_window"    # Sat night is not a Fri shift
    assert ev(a, "2026-12-18T05:00:00Z") == "outside_access_window"    # Fri early morning = Thu shift


def test_window_follows_daylight_saving_changes():
    a = {"access_windows": [{"start": "09:00", "end": "10:00", "tz": "Europe/Berlin"}]}
    assert ev(a, "2026-01-15T08:30:00Z") == "ok"                      # CET  (+01:00) -> 09:30
    assert ev(a, "2026-07-15T08:30:00Z") == "outside_access_window"    # CEST (+02:00) -> 10:30
    assert ev(a, "2026-07-15T07:30:00Z") == "ok"


def test_any_matching_window_is_enough_and_24_00_covers_the_whole_day():
    a = {"access_windows": [{"days": ["sat"], "start": "00:00", "end": "24:00", "tz": "UTC"},
                            {"days": ["mon"], "start": "09:00", "end": "10:00", "tz": "UTC"}]}
    assert ev(a, "2026-12-19T23:59:00Z") == "ok"
    assert ev(a, "2026-12-14T09:15:00Z") == "ok"
    assert ev(a, "2026-12-15T09:15:00Z") == "outside_access_window"


def test_source_networks_use_the_peer_address_and_fail_closed():
    a = {"source_networks": ["10.0.0.0/24", "2001:db8::/32"]}
    at = "2026-12-14T09:00:00Z"
    assert ev(a, at, "10.0.0.7") == "ok"
    assert ev(a, at, "::ffff:10.0.0.7") == "ok"                       # IPv4-mapped IPv6
    assert ev(a, at, "2001:db8::1") == "ok"
    assert ev(a, at, "10.0.1.7") == "source_network_not_allowed"
    assert ev(a, at, None) == "source_network_unknown"
    assert ev(a, at, "testclient") == "source_network_unknown"


def test_malformed_stored_rules_deny_instead_of_allowing():
    at = "2026-12-14T09:00:00Z"
    assert ev({"access_windows": [{"start": "08:00", "end": "17:00", "tz": "Nowhere/Zone"}]}, at) == \
        "invalid_access_context"
    assert ev({"not_after": "yesterday"}, at) == "invalid_access_context"
    assert ev({"source_networks": ["garbage"]}, at, "10.0.0.1") == "invalid_access_context"
    assert ev({"access_windows": []}, at) == "outside_access_window"


# ------------------------------------------------------------------------------------------ control plane
@pytest.fixture
def env(store_url):
    e = Env(store_url)
    yield e
    e.close()


def make(env, roles=("operator",), **attrs):
    return env.cp.create_principal(env.admin, tenant_id="acme", name="p", roles=list(roles), attrs=attrs)["token"]


def ts(s: str) -> float:
    return t(s).timestamp()


def denials(env, pid=None):
    rows = env.store.query("SELECT resource_id, outcome, detail_json FROM uao_audit_chain "
                           "WHERE action='auth.context_denied'")
    return [r for r in rows if pid is None or r["resource_id"] == pid]


def test_control_plane_rejects_malformed_rules_at_creation(env):
    with pytest.raises(DistError, match="invalid access context"):
        make(env, access_windows=[{"start": "08:00", "end": "17:00", "tz": "Mars/Olympus"}])
    with pytest.raises(DistError, match="not_before must be earlier"):
        make(env, not_before="2026-12-02T00:00:00Z", not_after="2026-12-01T00:00:00Z")


def test_authenticate_enforces_time_rules_and_audits_denials_without_flooding(env):
    token = make(env, not_after="2026-12-31T00:00:00Z",
                 access_windows=[{"days": ["mon"], "start": "08:00", "end": "17:00", "tz": "UTC"}])
    p = env.cp.authenticate(token, at=ts("2026-12-14T09:00:00Z"))
    assert p.has("operator")
    for _ in range(5):
        with pytest.raises(Forbidden) as exc:
            env.cp.authenticate(token, at=ts("2026-12-14T18:00:00Z"))
        assert exc.value.detail == {"reason": "outside_access_window"}
    with pytest.raises(Forbidden) as exc:
        env.cp.authenticate(token, at=ts("2027-01-04T09:00:00Z"))                 # a Monday, but expired
    assert exc.value.detail == {"reason": "expired"}
    rows = denials(env, p.principal_id)
    assert sorted(r["detail_json"].count("outside_access_window") for r in rows) == [0, 1]   # one per reason
    assert all(r["outcome"] == "denied" for r in rows)


def test_expiry_also_binds_admins_and_legacy_principals_are_unaffected(env):
    admin_token = make(env, roles=("admin",), not_after="2026-01-01T00:00:00Z")
    with pytest.raises(Forbidden):
        env.cp.authenticate(admin_token, at=ts("2026-12-14T09:00:00Z"))
    legacy = make(env, roles=("submitter",), sites=["s1"])
    assert env.cp.authenticate(legacy, at=ts("2030-01-01T03:00:00Z")).has("submitter")
    assert env.cp.authenticate(legacy).has("submitter")                            # no client_ip needed


def test_network_restricted_principal_is_denied_when_the_peer_is_unknown(env):
    token = make(env, source_networks=["10.0.0.0/24"])
    assert env.cp.authenticate(token, client_ip="10.0.0.9").has("operator")
    for ip in (None, "10.9.9.9"):
        with pytest.raises(Forbidden):
            env.cp.authenticate(token, client_ip=ip)


# ------------------------------------------------------------------------------------------ HTTP
@pytest.fixture
def http(store_url, tmp_path):
    token_file = tmp_path / "admin.tok"
    replica = Replica(store_url, run_coordinator=False, replica_id="ctx-test", bootstrap_token_file=str(token_file))
    app = create_app(replica)
    clients = []

    def client(ip):
        c = TestClient(app, client=(ip, 50000))
        c.__enter__()
        clients.append(c)
        return c

    inside = client("10.0.0.5")
    admin = {"Authorization": "Bearer " + token_file.read_text().strip()}
    assert inside.post("/v1/admin/tenants", json={"tenant_id": "acme", "name": "Acme"}, headers=admin).status_code == 200
    yield client, inside, admin
    for c in clients:
        c.__exit__(None, None, None)


def test_http_routes_use_the_socket_peer_not_forwarding_headers(http):
    client, inside, admin = http
    r = inside.post("/v1/admin/principals", headers=admin,
                    json={"tenant_id": "acme", "name": "op", "roles": ["operator"],
                          "attrs": {"source_networks": ["10.0.0.0/24"]}})
    assert r.status_code == 200, r.text
    op = {"Authorization": "Bearer " + r.json()["token"]}
    assert inside.get("/v1/workflows", headers=op).status_code == 200
    outside = client("192.0.2.10")
    for path in ("/v1/workflows", "/v1/approvals", "/v1/audit", "/v1/nodes"):
        r = outside.get(path, headers={**op, "X-Forwarded-For": "10.0.0.5", "X-Real-IP": "10.0.0.5"})
        assert r.status_code == 403, (path, r.text)
        assert r.json()["error"]["detail"] == {"reason": "source_network_not_allowed"}
    assert outside.get("/v1/workflows", headers=admin).status_code == 200        # unrestricted admin unaffected


def test_http_rejects_malformed_rules(http):
    _, inside, admin = http
    r = inside.post("/v1/admin/principals", headers=admin,
                    json={"tenant_id": "acme", "name": "op", "roles": ["operator"],
                          "attrs": {"access_windows": [{"start": "25:00", "end": "17:00", "tz": "UTC"}]}})
    assert r.status_code == 400 and "invalid access context" in r.text
