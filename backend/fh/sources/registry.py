"""Source registry (brief Phase 7): which adapter serves which job is configuration, not code.

    [sources]
    primary_stats = "espn"          # rosters, schedule, final box scores
    live_primary  = "espn"          # live scoreboard + box scores
    live_fallback = "espn_cdn"
    injuries      = ["espn"]        # injury feeds, in priority order

Adding a paid vendor (SportsDataIO, Sportradar, RotoWire, BALLDONTLIE) = one adapter class implementing the
protocols in base.py + one entry in ADAPTERS + its API key in the environment. Signing up for any of them needs the
owner's approval first (brief §2.2); none is configured.
"""

from __future__ import annotations

import os
from typing import Any, Callable

from .espn import EspnCdnSource, EspnInjurySource, EspnSource

Fetch = Callable[[str, dict[str, Any]], str]

# name -> (constructor taking a fetch function, env var holding its API key or None)
ADAPTERS: dict[str, tuple[Callable[[Fetch], Any], str | None]] = {
    "espn": (EspnSource, None),
    "espn_cdn": (EspnCdnSource, None),
    "espn_injuries": (EspnInjurySource, None),
    # "balldontlie": (BallDontLieSource, "BALLDONTLIE_API_KEY"),   # Phase 7: needs owner approval + a key
    # "sportsdataio": (SportsDataIoSource, "SPORTSDATAIO_API_KEY"),
}


class SourceNotConfigured(RuntimeError):
    pass


def build(name: str, fetch: Fetch) -> Any:
    if name not in ADAPTERS:
        raise SourceNotConfigured(f"unknown source {name!r}; known: {sorted(ADAPTERS)}")
    ctor, key_env = ADAPTERS[name]
    if key_env and not os.environ.get(key_env):
        raise SourceNotConfigured(f"source {name!r} needs the {key_env} environment variable")
    return ctor(fetch)


def injury_name(name: str) -> str:
    """Config lists feeds by vendor ("espn"); the ESPN injury feed is its own adapter."""
    return "espn_injuries" if name == "espn" else name
