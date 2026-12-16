"""In-process helpers: drive ControlPlane + Coordinator directly (no HTTP)."""

from __future__ import annotations

from uao.distributed.common import Principal
from uao.distributed.control import ControlPlane, RuntimeConfig
from uao.distributed.coordinator import Coordinator
from uao.store import SqlStore

FAST = RuntimeConfig(partitions=4, partition_ttl=1.0, lease_ttl=1.0, node_ttl=3.0, tick_interval=0.05,
                     retry_base=0.01, retry_cap=0.05)


class Env:
    def __init__(self, url: str, config: RuntimeConfig = FAST) -> None:
        self.store = SqlStore(url)
        self.config = config
        self.cp = ControlPlane(self.store, config)
        self.cp.bootstrap()
        pid, token = self.cp.bootstrap_admin()
        self.admin = self.cp.authenticate(token)
        self.cp.create_tenant(self.admin, "acme", "Acme")
        self.coords: list[Coordinator] = []

    def coordinator(self, name: str) -> Coordinator:
        c = Coordinator(self.store, self.config, name)
        self.coords.append(c)
        return c

    def node(self, *, pool: str = "default", site: str = "*", tenant: str | None = None, trust: str = "standard",
             slots: int = 4, labels: dict | None = None, resources: dict | None = None) -> tuple[str, Principal]:
        enr = self.cp.create_enrollment_token(self.admin, pool=pool, site=site, trust=trust, tenant_id=tenant or "*",
                                              labels=labels)
        res = self.cp.register_node(enrollment_token=enr["enrollment_token"], credential=None,
                                    info={"name": "n", "slots": slots, "resources": resources or {}})
        return res["node_id"], self.cp.authenticate(res["token"])

    def user(self, tenant: str, roles: list[str]) -> Principal:
        res = self.cp.create_principal(self.admin, tenant_id=tenant, name="u", roles=roles)
        return self.cp.authenticate(res["token"])

    def tick(self, n: int = 1) -> None:
        for _ in range(n):
            for c in self.coords:
                c.tick()

    def close(self) -> None:
        self.store.close()
