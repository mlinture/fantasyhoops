"""Live endpoints (brief §9, Phase 5): today's games and live league matchups."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import GameLog, LiveGame, LiveStatLine, NbaGame
from ..engine.lineup import optimize_day
from ..engine.model import lineup_players, project_week, scores_from_totals
from ..engine.team_strength import COUNTING, compare
from ..ingest.leagues import LOG_TO_STAT, load_model
from ..ingest.live import live_as_of
from ..sources.espn import EASTERN
from .leagues import get_league
from .main import db, iso

router = APIRouter(prefix="/api", tags=["live"])


@router.get("/live/games")
def live_games(s: Session = Depends(db)) -> dict[str, Any]:
    today = datetime.now(EASTERN).date()
    games = []
    for g in s.scalars(select(NbaGame).where(NbaGame.game_date == today).order_by(NbaGame.start_time_utc)):
        lg = s.get(LiveGame, g.game_id)
        games.append({"game_id": g.game_id, "home": g.home_team_id, "away": g.away_team_id,
                      "start": iso(g.start_time_utc) if g.start_time_utc else None, "status": lg.status if lg else g.status,
                      "home_score": lg.home_score if lg else None, "away_score": lg.away_score if lg else None,
                      "detail": lg.detail if lg else None})
    t = live_as_of(s)
    return {"data_as_of": iso(t) if t else None, "date": today.isoformat(), "games": games}


@router.get("/leagues/{league_id}/live-matchups")
def live_matchups(league_id: int, scoring: str | None = None, cats: str | None = None, weights: str | None = None,
                  s: Session = Depends(db)) -> dict[str, Any]:
    from .leagues import effective_settings
    lg = get_league(s, league_id)
    today = datetime.now(EASTERN).date()
    m = load_model(s, lg, today, finalize=False, settings=effective_settings(lg, scoring, cats, weights))
    week = m.remaining_weeks[0] if m.remaining_weeks else None
    if week is None:
        return {"data_as_of": None, "week": None, "matchups": []}

    # Today's stats: final box scores where the game is over, live lines otherwise.
    today_games = {g.game_id: g for g in s.scalars(select(NbaGame).where(NbaGame.game_date == today))}
    today_lines: dict[int, dict[str, float]] = {}
    for gl in s.scalars(select(GameLog).where(GameLog.game_id.in_(list(today_games)), GameLog.is_final.is_(True))):
        today_lines[gl.player_id] = {LOG_TO_STAT[k]: float(getattr(gl, k)) for k in LOG_TO_STAT} | {"min": gl.minutes}
    for ln in s.scalars(select(LiveStatLine).where(LiveStatLine.game_id.in_(list(today_games)))):
        today_lines.setdefault(ln.player_id, {LOG_TO_STAT[k]: float(ln.stats.get(k, 0)) for k in LOG_TO_STAT} | {"min": ln.minutes})

    totals: dict[int, dict[str, float]] = {}
    for t in m.team_ids:
        tot = {k: m.partial.get(t, {}).get(k, 0.0) for k in COUNTING} if week is m.current_week else {k: 0.0 for k in COUNTING}
        games = m.partial.get(t, {}).get("_games", 0) if week is m.current_week else 0
        if week.start <= today <= week.end:
            cands = [p for p in lineup_players(m, m.rosters[t], today, availability=False) if p.nba_team in m.playing.get(today, set())]
            for pid in optimize_day(cands, today, m.settings.starting_slots, m.eligibility):
                line = today_lines.get(pid)
                if line and line.get("min", 0) > 0:
                    games += 1
                    for k in COUNTING:
                        tot[k] += line.get(k, 0.0)
        tot["_games"] = games
        totals[t] = tot

    platform = espn_live(s, lg, week.number, m) or sleeper_live(s, lg, week.number)
    out = []
    for a, b in m.schedule.get(week.number, []):
        now_a, now_b = scores_from_totals(m, totals[a]), scores_from_totals(m, totals[b])
        if platform and (a, b) in platform:  # the platform's own score: real lineups, not our best-lineup estimate
            pa, pb = platform[(a, b)]
            now_a, now_b = {**pa, "games": now_a.get("games", 0)}, {**pb, "games": now_b.get("games", 0)}
        res = compare(now_a, now_b, m.settings.scoring_type, m.cats, m.each_category)
        proj_a = project_week(m, m.rosters[a], week, m.partial.get(a) if week is m.current_week else None)
        proj_b = project_week(m, m.rosters[b], week, m.partial.get(b) if week is m.current_week else None)
        out.append({
            "a": {"team_id": a, "name": m.team_names[a], "now": now_a, "projected": proj_a.mean},
            "b": {"team_id": b, "name": m.team_names[b], "now": now_b, "projected": proj_b.mean},
            "leading": {"a": res["a"], "b": res["b"], "ties": res["t"]},
        })
    t = live_as_of(s)
    return {"data_as_of": iso(t) if t else iso(datetime.now(timezone.utc)), "week": week.number, "keys": m.keys, "matchups": out,
            "source": (lg.external or {}).get("platform", "espn") if platform else "box_scores"}


def sleeper_live(s: Session, lg, week_number: int) -> dict[tuple[int, int], tuple[dict[str, float], dict[str, float]]] | None:
    """This week's scores from Sleeper (cached a minute): in lock-in leagues only the platform knows which games are
    locked, so its total is the score (D75)."""
    import time
    from ..db import FantasyTeam
    from ..sources.sleeper import fetch_matchups
    ext = lg.external or {}
    if ext.get("platform") != "sleeper":
        return None
    key = (lg.league_id, week_number, "sleeper")
    hit = _espn_live_cache.get(key)
    if hit and time.time() - hit[0] < 60:
        return hit[1]
    try:
        rows = fetch_matchups(ext["league_id"], week_number)
    except Exception:  # noqa: BLE001 - fall back to the last sync's board
        pts = {int(k): float(v) for k, v in ((ext.get("board") or {}).get("team_points") or {}).items()}
        rows = None
    by_roster = {(t.external or {}).get("sleeper_roster_id"): t.fantasy_team_id
                 for t in s.scalars(select(FantasyTeam).where(FantasyTeam.league_id == lg.league_id))}
    if rows is not None:
        pts = {by_roster[int(r["roster_id"])]: float(r.get("points") or 0) for r in rows if int(r["roster_id"]) in by_roster}
    if not pts:
        return None
    out = {}
    for a in pts:
        for b in pts:
            if a != b:
                out[(a, b)] = ({"fpts": pts[a], "games": 0}, {"fpts": pts[b], "games": 0})
    _espn_live_cache[key] = (time.time(), out)
    return out


_espn_live_cache: dict[tuple, tuple[float, dict]] = {}


def espn_live(s: Session, lg, week_number: int, m) -> dict[tuple[int, int], tuple[dict[str, float], dict[str, float]]] | None:
    """This week's scores from ESPN for a synced league (cached a minute). Keys are (team_a, team_b) as in our schedule."""
    import time
    from ..db import FantasyTeam
    from ..sources.espn_fantasy import fetch_live_scores
    ext = lg.external or {}
    if ext.get("platform") != "espn":
        return None
    key = (lg.league_id, week_number)
    hit = _espn_live_cache.get(key)
    if hit and time.time() - hit[0] < 60:
        return hit[1]
    auth = ext.get("auth") or {}
    try:
        rows = fetch_live_scores(ext["league_id"], ext["year"], week_number, auth.get("espn_s2"), auth.get("swid"))
    except Exception:  # noqa: BLE001 - fall back to our own box-score totals
        return None
    by_espn = {(t.external or {}).get("espn_id"): t.fantasy_team_id for t in s.scalars(select(FantasyTeam).where(FantasyTeam.league_id == lg.league_id))}
    out = {}
    for r in rows:
        a, b = by_espn.get(r["home"]["espn_team"]), by_espn.get(r["away"]["espn_team"])
        if a is None or b is None:
            continue
        def score(x):
            if m.settings.scoring_type == "points":
                return {"fpts": x["fpts"], "games": 0}
            return {**{k: x["stats"].get(k, 0.0) for k in m.cats}, "games": 0}
        out[(a, b)] = (score(r["home"]), score(r["away"]))
        out[(b, a)] = (score(r["away"]), score(r["home"]))
    _espn_live_cache[key] = (time.time(), out)
    return out
