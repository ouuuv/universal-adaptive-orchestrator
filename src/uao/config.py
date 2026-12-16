"""Runtime configuration for UAO.

All settings are read from environment variables with safe local defaults so the
project runs out of the box. See ``.env.example`` for the full list.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


# JSON Schemas shipped inside the package (CR-0006 D-8): an installed wheel validates manifests without a
# repository checkout. tests/test_packaged_schemas.py keeps them byte-identical to schemas/.
PACKAGED_SCHEMA_DIR = Path(__file__).resolve().parent / "schemas"


def _env(name: str, default: str) -> str:
    value = os.environ.get(name)
    return value if value not in (None, "") else default


def _env_int(name: str, default: int) -> int:
    try:
        return int(_env(name, str(default)))
    except ValueError:
        return default


def _env_list(name: str, default: str) -> list[str]:
    raw = _env(name, default)
    return [item.strip() for item in raw.split(",") if item.strip()]


@dataclass
class Settings:
    """Resolved application settings."""

    host: str = "127.0.0.1"
    port: int = 8000
    log_level: str = "info"
    db_path: Path = field(default_factory=lambda: Path("./data/uao.db"))
    store_root: Path = field(default_factory=lambda: Path("./data/store"))
    roadmap_path: Path = field(default_factory=lambda: Path("./roadmap/ROADMAP.csv"))
    schema_dir: Path = field(default_factory=lambda: PACKAGED_SCHEMA_DIR)
    max_parallel: int = 4
    max_attempts: int = 3
    task_timeout_seconds: int = 30
    max_plan_depth: int = 12
    approval_risk_classes: list[str] = field(default_factory=lambda: ["high", "critical"])
    default_tenant: str = "default"

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            host=_env("UAO_HOST", "127.0.0.1"),
            port=_env_int("UAO_PORT", 8000),
            log_level=_env("UAO_LOG_LEVEL", "info"),
            db_path=Path(_env("UAO_DB_PATH", "./data/uao.db")),
            store_root=Path(_env("UAO_STORE_ROOT", "./data/store")),
            roadmap_path=Path(_env("UAO_ROADMAP_PATH", "./roadmap/ROADMAP.csv")),
            schema_dir=Path(_env("UAO_SCHEMA_DIR", str(PACKAGED_SCHEMA_DIR))),
            max_parallel=_env_int("UAO_MAX_PARALLEL", 4),
            max_attempts=_env_int("UAO_MAX_ATTEMPTS", 3),
            task_timeout_seconds=_env_int("UAO_TASK_TIMEOUT_SECONDS", 30),
            max_plan_depth=_env_int("UAO_MAX_PLAN_DEPTH", 12),
            approval_risk_classes=_env_list("UAO_APPROVAL_RISK_CLASSES", "high,critical"),
            default_tenant=_env("UAO_DEFAULT_TENANT", "default"),
        )

    def ensure_dirs(self) -> None:
        """Create the directories the runtime needs."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.store_root.mkdir(parents=True, exist_ok=True)
        for sub in ("incoming", "quarantine", "approved", "artifacts"):
            (self.store_root / sub).mkdir(parents=True, exist_ok=True)
