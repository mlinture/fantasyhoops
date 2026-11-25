"""Career priors (DECISIONS D46): each player's projection prior from up to `max_seasons` past seasons, not just last
season, with each season aged forward to this one.

- Seasons are weighted by recency (`season_weights`, most recent first) and by minutes (a season's totals and minutes
  both count, so a 20-game season counts less than a full one). A season with no line (he didn't play) is skipped,
  not counted as zero, so one lost season doesn't erase a career.
- Aging: per-minute production and minutes per game are moved forward by the age curve for every year between that
  season and this one (`[projection.aging]`, fitted on 2021-22 → 2024-25 Basketball Reference data). Tested by
  playstyle: shooters/passers and rebound/block players aged the same within noise, so one curve applies to everyone.
- Gap: when last season is missing or short (an injury year, e.g. a torn ACL), his old seasons are a less certain guide,
  so this season's games take over sooner (the prior's strength is scaled by `gap_k_factor`).
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import HistoricalSeasonLine
from ..engine.projections import PriorSeason


def season_before(season: str, n: int) -> str:
    y = int(season[:4]) - n
    return f"{y}-{str(y + 1)[2:]}"


def age_step(age: int | None, ac: dict[str, Any]) -> tuple[float, float]:
    """One year of aging from `age`: (per-minute production multiplier, minutes-per-game multiplier)."""
    if age is None or not ac.get("enabled"):
        return 1.0, 1.0
    ages = ac["ages"]
    i = min(max(age, ages[0]), ages[-1]) - ages[0]
    return 1.0 + float(ac["rate"][i]), 1.0 + float(ac["minutes"][i])


def career_priors(s: Session, season: str, cfg: dict[str, Any]) -> dict[int, PriorSeason]:
    pc = cfg["projection"]
    cc = pc.get("career") or {}
    ac = pc.get("aging") or {}
    weights = [float(w) for w in cc.get("season_weights", [1.0])] if cc.get("enabled") else [1.0]
    seasons = [season_before(season, i + 1) for i in range(len(weights))]
    lines: dict[int, dict[str, HistoricalSeasonLine]] = defaultdict(dict)
    for h in s.scalars(select(HistoricalSeasonLine).where(HistoricalSeasonLine.season.in_(seasons))):
        if h.minutes and h.games:
            lines[h.player_id][h.season] = h
    gap_games = int(cc.get("gap_games", 15))
    out: dict[int, PriorSeason] = {}
    for pid, by in lines.items():
        totals: dict[str, float] = defaultdict(float)
        minutes = games = team_games = mpg_num = 0.0
        used = []
        for i, (sn, w) in enumerate(zip(seasons, weights)):
            h = by.get(sn)
            if h is None:
                continue
            rate_m = min_m = 1.0
            for yr in range(i + 1):  # age him forward from that season to this one
                r, m = age_step(h.age + yr if h.age is not None else None, ac)
                rate_m, min_m = rate_m * r, min_m * m
            for k, v in (h.totals or {}).items():
                totals[k] += w * float(v) * rate_m
            minutes += w * h.minutes
            games += w * h.games
            team_games += w * 82
            mpg_num += w * h.minutes * min_m
            used.append({"season": sn, "weight": w, "games": h.games, "age": h.age, "rate_adj": round(rate_m, 3), "minutes_adj": round(min_m, 3)})
        if not used or games <= 0:
            continue
        last = by.get(seasons[0])
        gap = bool(cc.get("enabled")) and (last is None or last.games < gap_games)
        out[pid] = PriorSeason(games=games, minutes=minutes, totals=dict(totals), team_games=team_games,
                               mpg=mpg_num / games, gap=gap, info={"seasons": used, "gap": gap})
    return out
