"""Engine and ingestion configuration, loaded from config/engine.toml."""

from __future__ import annotations

import hashlib
import json
import os
import tomllib
from functools import lru_cache
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = Path(os.environ.get("FH_CONFIG", ROOT / "config" / "engine.toml"))


@lru_cache(maxsize=1)
def load_config(path: str | None = None) -> dict[str, Any]:
    with open(path or CONFIG_PATH, "rb") as f:
        return tomllib.load(f)


def config_hash(cfg: dict[str, Any]) -> str:
    """Stable hash of the config, stored on every projection run so results can be reproduced."""
    return hashlib.sha256(json.dumps(cfg, sort_keys=True).encode()).hexdigest()[:16]


def database_url() -> str:
    # SQLite for local development only (brief §1); set DATABASE_URL to a Postgres URL elsewhere.
    return os.environ.get("DATABASE_URL", f"sqlite:///{ROOT / 'fantasyhoops.db'}")
