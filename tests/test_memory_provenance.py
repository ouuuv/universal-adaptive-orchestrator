"""Legacy single-node memory store (``uao serve``, src/uao/memory.py) provenance fields.

CR-0006 E9 / D-7: ``uao serve`` stays in product scope, so its memory store is held to the UAO-P07-102 criterion
too. Each fact carries source, version, owner, date (created_at), scope and trust, and supersession keeps the
older version. This store has no ``source_version`` (version of the *source*): its ``version`` is the fact's own
revision number. That difference is recorded as a gap in TEST_EVIDENCE/cr-0006/README.md, not hidden here.
"""

from __future__ import annotations

from datetime import datetime

from uao.db import Database
from uao.events import EventStore
from uao.memory import MemoryResolver
from uao.models import TrustLabel


def test_legacy_memory_fact_carries_source_version_owner_date_scope_trust(tmp_path):
    db = Database(str(tmp_path / "uao.db"))
    db.init_schema()
    mem = MemoryResolver(db, EventStore(db))
    f1 = mem.add_fact(key="plant.capacity", value=100, source="erp", owner="ops", scope="plant1")
    for name in ("source", "version", "owner", "created_at", "scope", "trust"):
        assert getattr(f1, name) not in (None, ""), name
    assert (f1.source, f1.owner, f1.scope, f1.trust, f1.version) == ("erp", "ops", "plant1",
                                                                     TrustLabel.UNVERIFIED, 1)
    assert isinstance(f1.created_at, datetime)
    f2 = mem.add_fact(key="plant.capacity", value=120, source="mes", owner="ops", scope="plant1",
                      trust=TrustLabel.VALIDATED)
    assert f2.version == 2 and f2.source == "mes" and f2.trust == TrustLabel.VALIDATED
    assert not hasattr(f2, "source_version")  # documented gap: no version-of-source field in the legacy store
