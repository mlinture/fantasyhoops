"""Games the NBA hasn't scheduled yet (DECISIONS D49).

Each team plays 82 games, but the NBA publishes only 80 per team before the NBA Cup group stage ends; the last two
(knockout games, or extra games for teams that didn't advance) are added in December, in a window that is otherwise
empty. Until then the schedule shows days with no games at all, and the weeks around them look nearly empty. That
skews everything that depends on the week: projected games, lineups, and especially win probabilities (a near-empty
week has almost no variance, so a small swing in points looks like a huge swing in win chances).

So each team's missing games are filled in as estimates on the empty days in that window, spread evenly. They're
dropped automatically once the real games appear (the nightly schedule sync).
"""

from __future__ import annotations

from collections import Counter
from datetime import date, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import load_config
from ..db import NbaGame

_cache: dict[tuple[str, int], list[tuple[date, str]]] = {}


def tbd_games(s: Session, season: str, cfg: dict[str, Any] | None = None) -> list[tuple[date, str]]:
    """(date, team) for each estimated unscheduled game. Empty once every team has its full schedule."""
    cfg = cfg or load_config()
    sc = cfg["season"]
    per_team = int(sc.get("regular_season_games", 82))
    month = int(sc.get("tbd_month", 12))
    games = s.scalars(select(NbaGame).where(NbaGame.season == season, NbaGame.status != "postponed")).all()
    if not games:
        return []
    key = (season, len(games))
    if key in _cache:
        return _cache[key]
    count: Counter[str] = Counter()
    by_day: Counter[date] = Counter()
    for g in games:
        count[g.home_team_id] += 1
        count[g.away_team_id] += 1
        by_day[g.game_date] += 1
    cap = int(sc.get("tbd_max_per_team", 4))  # only a few games can be "unscheduled"; more means a partial schedule
    missing = {t: per_team - n for t, n in count.items() if 0 < per_team - n <= cap}
    out: list[tuple[date, str]] = []
    if missing:
        first, last = min(by_day), max(by_day)
        days = [first + timedelta(days=i) for i in range((last - first).days + 1)]
        # The longest run of empty days in that month (not a lone day off such as Christmas Eve).
        runs: list[list[date]] = []
        for d in days:
            if d.month == month and by_day[d] == 0:
                if runs and runs[-1][-1] == d - timedelta(days=1):
                    runs[-1].append(d)
                else:
                    runs.append([d])
        window = max(runs, key=len) if runs and max(len(r) for r in runs) >= 3 else []
        if not window:  # no empty December days: use that month's lightest days
            window = sorted((d for d in days if d.month == month), key=lambda d: by_day[d])[:8]
        if window:
            n = len(window)
            for i, t in enumerate(sorted(missing)):
                k = missing[t]
                for j in range(k):
                    out.append((window[(i + j * max(1, n // k)) % n], t))
    _cache.clear()
    _cache[key] = out
    return out
