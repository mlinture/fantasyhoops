from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from fh.db import session_scope

FIX = Path(__file__).parent / "fixtures"


def espn_fixture_fetch(extra: dict[str, str] | None = None):
    """Fetch function that serves recorded ESPN responses and fails loudly on anything else."""
    routes = {
        "/teams": "teams.json",
        "/teams/7/roster": "roster_den.json",
        "/teams/7/schedule": "schedule_den_2027.json",
        "/injuries": "injuries.json",
        "/scoreboard": "scoreboard_20261120.json",
        **(extra or {}),
    }

    def fetch(url: str, params: dict[str, Any]) -> str:
        if url.endswith("/summary"):
            return (FIX / "espn" / f"summary_{params['event']}.json").read_text()
        for suffix, name in routes.items():
            if url.endswith(suffix):
                return (FIX / "espn" / name).read_text()
        raise AssertionError(f"unexpected fetch in test: {url} {params}")

    return fetch


def no_network(url: str, params: dict[str, Any]) -> str:
    raise AssertionError(f"test tried to fetch {url}")


def load_json(rel: str) -> Any:
    return json.loads((FIX / rel).read_text())


@pytest.fixture
def db_url(tmp_path: Path) -> str:
    return f"sqlite:///{tmp_path / 'test.db'}"


@pytest.fixture
def session(db_url: str):
    with session_scope(db_url) as s:
        yield s
