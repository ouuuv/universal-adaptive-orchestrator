"""Application container.

Wires the control-plane components together. Both the HTTP API and the CLI
build on this single object so behaviour is identical across entry points.
"""

from __future__ import annotations

from pathlib import Path

from .audit import AuditLog
from .config import Settings
from .connectors import ConnectorRegistry
from .context import ContextEngine
from .db import Database
from .delegation import DelegationEngine
from .events import EventStore
from .importer import Importer
from .memory import MemoryResolver
from .observability import Metrics
from .policy import PolicyEngine
from .registry import CapabilityRegistry
from .roadmap import RoadmapRegistry
from .validation import ValidationEngine
from .workflow import WorkflowEngine


class UAO:
    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or Settings.from_env()
        self.settings.ensure_dirs()
        self.db = Database(self.settings.db_path)
        self.db.init_schema()
        self.events = EventStore(self.db)
        self.audit = AuditLog(self.db)
        self.metrics = Metrics()
        self.registry = CapabilityRegistry(
            self.db, self.events, self.audit, self.settings.schema_dir
        )
        self.importer = Importer(self.registry, self.settings, self.events, self.audit)
        self.context = ContextEngine(self.db)
        self.memory = MemoryResolver(self.db, self.events)
        self.policy = PolicyEngine(self.db, self.settings, self.events, self.audit)
        self.validation = ValidationEngine()
        self.connectors = ConnectorRegistry(self.settings)
        self.delegation = DelegationEngine(
            db=self.db,
            registry=self.registry,
            connectors=self.connectors,
            policy=self.policy,
            validation=self.validation,
            context=self.context,
            events=self.events,
            audit=self.audit,
            settings=self.settings,
        )
        self.workflow = WorkflowEngine(
            db=self.db,
            registry=self.registry,
            delegation=self.delegation,
            policy=self.policy,
            events=self.events,
            audit=self.audit,
            settings=self.settings,
            metrics=self.metrics,
        )
        self.roadmap = RoadmapRegistry(self.db, self.settings.roadmap_path)

    def bootstrap(self, *, seed: bool = True) -> None:
        """Load the roadmap and (optionally) the built-in capabilities."""
        if Path(self.settings.roadmap_path).exists():
            self.roadmap.load_csv()
        if seed:
            from .seed import seed_builtins

            seed_builtins(self)
