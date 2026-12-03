"""HTTP API (brief §9). Reads only from our database — never from an external source — and every data
response carries data_as_of."""

from __future__ import annotations

import json
import math
from collections import OrderedDict
from datetime import date, datetime, timezone
from typing import Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from ..config import load_config
from ..db import (
    FantasyTeam, GameLog, IdMapReview, IngestionRun, League, Matchup, NbaGame, NbaTeam, Player, PlayerAvailability,
    PlayerProjection, ProjectionRun, RosterEntry, TeamStrength, get_engine, session_scope,
)
from ..ingest.leagues import settings_of
from ..engine.valuation import ALL_CATS, NINE_CAT, PTS_STATS, ValuationSettings, Valued, value_players
from ..ingest.jobs import mapping_coverage
from ..ingest.recompute import value_inputs

from .security import install as install_security, public as _public

# The interactive API docs list every endpoint: local only.
app = FastAPI(title="FantasyHoops API", version="0.2.0",
              **({"docs_url": None, "redoc_url": None, "openapi_url": None} if _public() else {}))


@app.middleware("http")
async def admin_guard(request, call_next):  # noqa: ANN001
    """Everything under /api/admin needs an admin session (D64), except signing in and out."""
    from fastapi.responses import JSONResponse
    from .admin_auth import OPEN_PATHS, is_admin
    path = request.url.path
    if path.startswith("/api/admin") and path not in OPEN_PATHS and not is_admin(request):
        return JSONResponse({"detail": "admin only"}, status_code=401)
    return await call_next(request)


# Added last so it runs first: proxy secret, rate limits, visitor (D79).
install_security(app)

# Frontend injury tags
INJURY_TAG = {"out": "OUT", "doubtful": "GTD", "questionable": "GTD", "day_to_day": "GTD"}


def db() -> Session:
    with session_scope() as s:
        yield s


@app.on_event("startup")
def _startup() -> None:
    get_engine()  # creates tables on first run
    import os
    if os.environ.get("FH_SCHEDULER") == "1":  # set by `fh.cli serve` (engine.toml [schedule] run_with_api)
        from ..ingest.scheduler import start_background
        start_background()


@app.on_event("shutdown")
def _shutdown() -> None:
    from ..ingest.scheduler import stop_background
    stop_background()


# ---------------------------------------------------------------- settings parsing

def parse_settings(fmt: str, source: str, scoring: str, cats: str | None, weights: str | None, punt: str | None) -> ValuationSettings:
    cfg = load_config()
    if fmt not in ("dynasty", "redraft"):
        raise HTTPException(422, "format must be dynasty or redraft")
    if source not in cfg["valuation"]["sources"]:
        raise HTTPException(422, f"unknown value source {source!r}")
    if scoring not in ("cats", "points"):
        raise HTTPException(422, "scoring must be cats or points")
    cat_list = tuple(c for c in (cats.split(",") if cats else NINE_CAT) if c in ALL_CATS) or NINE_CAT
    w: dict[str, float] = {}
    if weights:
        try:
            raw = json.loads(weights[:2000])
            w = {k: float(raw[k]) for k in PTS_STATS if k in raw}
        except (ValueError, TypeError, AttributeError) as e:
            raise HTTPException(422, "weights must be a JSON object of numbers") from e
        if any(not math.isfinite(v) or abs(v) > 1000 for v in w.values()):
            raise HTTPException(422, "point values must be numbers between -1000 and 1000")
    if scoring == "points" and not any(w.values()):
        raise HTTPException(422, "points scoring needs non-zero weights")
    punted = tuple(c for c in (punt.split(",") if punt else ()) if c in ALL_CATS)
    return ValuationSettings(scoring=scoring, cats=cat_list, weights=w, format=fmt, source=source, punt=punted)  # type: ignore[arg-type]


def settings_key(st: ValuationSettings) -> str:
    return json.dumps([st.scoring, st.cats, sorted(st.weights.items()), st.format, st.source, st.punt, st.lock_in,
                       st.num_teams, st.roster_spots])


def resolve_settings(s: Session, league_id: int | None, fmt: str, source: str, scoring: str, cats: str | None,
                     weights: str | None, punt: str | None) -> tuple[ValuationSettings, "League | None", dict[int, list[str]], str]:
    """Scoring for a view: a league's own settings (its scoring, lock-in, teams, roster size and its platform's
    positions); no league follows the viewer's League-page settings (ESPN points by default)."""
    if league_id is None:
        return parse_settings(fmt, source, scoring, cats, weights, punt), None, {}, ""
    from .security import can_see
    lg = s.get(League, league_id)
    if lg is None or not can_see(lg):
        raise HTTPException(404, "league not found")
    parse_settings(fmt, source, "cats", None, None, None)  # validates format and source
    from ..ingest.leagues import league_positions
    pos = league_positions(lg)
    return settings_of(lg).valuation_settings(fmt, source), lg, pos, (f"|pos{league_id}" if pos else "")


# Valuation is cheap but not free; cache per (run, settings). Runs are immutable, so entries never go stale.
_cache: "OrderedDict[tuple[int, str], tuple[list[Valued], dict[str, Any]]]" = OrderedDict()


def valued_for(s: Session, run: ProjectionRun, st: ValuationSettings,
               positions: dict[int, list[str]] | None = None, pos_tag: str = "") -> tuple[list[Valued], dict[str, Any]]:
    """`positions`: a platform's own eligibility (synced leagues), for position ranks; `pos_tag` names it in the cache."""
    key = (run.run_id, settings_key(st) + pos_tag)
    if key in _cache:
        _cache.move_to_end(key)
        return _cache[key]
    inputs = value_inputs(s, run.run_id, run.as_of_date)
    if positions:
        for i in inputs:
            i.positions = positions.get(i.player_id) or i.positions
    result = value_players(inputs, st, load_config())
    _cache[key] = result
    if len(_cache) > 256:
        _cache.popitem(last=False)
    return result


def current_run(s: Session) -> ProjectionRun:
    run = s.scalar(select(ProjectionRun).where(ProjectionRun.kind == "current").order_by(desc(ProjectionRun.run_id)).limit(1))
    if run is None:
        raise HTTPException(503, "No projections yet. Run: python -m fh.cli refresh")
    return run


def checkpoint_runs(s: Session, before: date) -> list[ProjectionRun]:
    runs = s.scalars(select(ProjectionRun).where(ProjectionRun.kind == "checkpoint", ProjectionRun.as_of_date < before)
                     .order_by(ProjectionRun.as_of_date, desc(ProjectionRun.run_id)))
    latest: dict[date, ProjectionRun] = {}
    for r in runs:
        # Only exact weeks before the current run, so the trend's points are evenly spaced.
        if (before - r.as_of_date).days % 7 == 0:
            latest.setdefault(r.as_of_date, r)
    return [latest[d] for d in sorted(latest)][-8:]


def iso(t: datetime) -> str:
    return (t if t.tzinfo else t.replace(tzinfo=timezone.utc)).isoformat()


# ---------------------------------------------------------------- endpoints

@app.get("/api/meta")
def meta(s: Session = Depends(db)) -> dict[str, Any]:
    cfg = load_config()
    run = s.scalar(select(ProjectionRun).where(ProjectionRun.kind == "current").order_by(desc(ProjectionRun.run_id)).limit(1))
    return {
        "season": cfg["season"]["current"],
        "value_sources": [{"id": k, "label": v["label"]} for k, v in cfg["valuation"]["sources"].items()],
        "data_as_of": iso(run.data_as_of) if run else None,
        "run_id": run.run_id if run else None,
    }


@app.get("/api/rankings")
def rankings(
    format: str = "dynasty",
    source: str = "model",
    scoring: str = "cats",
    cats: str | None = None,
    weights: str | None = Query(None, description='JSON object, e.g. {"pts":1,"reb":1.2}'),
    punt: str | None = None,
    mode: Literal["per_game", "total"] = "per_game",
    league_id: int | None = Query(None, description="value players under this league's own settings (brief §5.6)"),
    s: Session = Depends(db),
) -> dict[str, Any]:
    owners: dict[int, int] = {}
    st, lg, pos, pos_tag = resolve_settings(s, league_id, format, source, scoring, cats, weights, punt)
    if lg is not None:
        owners = {e.player_id: e.fantasy_team_id for e in s.scalars(select(RosterEntry).where(RosterEntry.league_id == league_id))}
    run = current_run(s)
    valued, vmeta = valued_for(s, run, st, pos, pos_tag)
    total_mode = mode == "total"
    remaining = team_games_left(s, run)

    def shown(v: Valued) -> float:
        return v.value_total_display if total_mode else v.value

    # Value history from weekly "as of" runs, valued under these same settings.
    history: list[tuple[date, dict[int, float]]] = []
    for cr in checkpoint_runs(s, run.as_of_date):
        cv, _ = valued_for(s, cr, st, pos, pos_tag)
        history.append((cr.as_of_date, {v.player_id: shown(v) for v in cv}))

    players = {p.player_id: p for p in s.scalars(select(Player).where(Player.player_id.in_([v.player_id for v in valued])))}
    season_lines = season_averages(s, [v.player_id for v in valued], st)
    teams = {t.nba_team_id: t for t in s.scalars(select(NbaTeam))}
    projections = {pp.player_id: pp for pp in s.scalars(select(PlayerProjection).where(PlayerProjection.run_id == run.run_id))}

    out = []
    for v in sorted(valued, key=lambda v: v.rank_total if total_mode else v.rank_per_game):
        p, pp = players[v.player_id], projections[v.player_id]
        now = shown(v)
        trend = [h[v.player_id] for _, h in history if v.player_id in h] + [now]
        month_ago = [h[v.player_id] for d, h in history if (run.as_of_date - d).days >= 28 and v.player_id in h]
        base = month_ago[-1] if month_ago else (trend[0] if len(trend) > 1 else now)
        out.append({
            "player": player_payload(p, pp, teams, s, pos.get(p.player_id)),
            "value": now,
            "rank": v.rank_total if total_mode else v.rank_per_game,
            "posRank": v.pos_rank_total if total_mode else v.pos_rank,
            "tier": v.tier_total if total_mode else v.tier,
            "trend": [round(x, 1) for x in trend],
            "change": round(now - base, 1),
            "catZ": v.z,
            "fpts": v.fpts,
            "valuePerGame": v.value_per_game,
            "valueTotal": v.value_total,
            "vorpPerGame": v.vorp_per_game,
            "vorpTotal": v.vorp_total,
            "expectedGames": pp.expected_games,
            # Schedule, not a projection: team games left minus games already known to be missed (D63).
            "gamesLeft": max(0, remaining.get(p.nba_team_id or "", 0) - (pp.games_out or 0)),
            "season": season_lines.get(v.player_id),
            **({"ownerTeamId": owners.get(v.player_id)} if league_id is not None else {}),
        })
    return {
        "data_as_of": iso(run.data_as_of),
        "run_id": run.run_id,
        "as_of_date": run.as_of_date.isoformat(),
        "history_dates": [d.isoformat() for d, _ in history],
        "mode": mode,
        "meta": vmeta,
        "players": out,
    }


_games_left: dict[int, dict[str, int]] = {}


def team_games_left(s: Session, run: ProjectionRun) -> dict[str, int]:
    """Each team's remaining games as of the run (incl. estimated unscheduled ones), cached per run."""
    if run.run_id not in _games_left:
        from ..ingest.recompute import team_game_counts
        _, remaining, _ = team_game_counts(s, load_config()["season"]["current"], run.as_of_date)
        _games_left.clear()
        _games_left[run.run_id] = dict(remaining)
    return _games_left[run.run_id]


_espn_ids: dict[int, str] = {}


def espn_id(s: Session, player_id: int) -> str | None:
    """ESPN athlete id (for the official headshot). Loaded once; new players are picked up on the next miss."""
    if player_id not in _espn_ids:
        from ..db import PlayerIdMap
        _espn_ids.update({pid: sid for pid, sid in s.execute(select(PlayerIdMap.player_id, PlayerIdMap.source_player_id)
                                                              .where(PlayerIdMap.source == "espn"))})
        _espn_ids.setdefault(player_id, None)  # type: ignore[arg-type]
    return _espn_ids.get(player_id)


def player_payload(p: Player, pp: PlayerProjection, teams: dict[str, NbaTeam], s: Session | None = None,
                   pos: list[str] | None = None) -> dict[str, Any]:
    pg = pp.per_game
    team = teams.get(p.nba_team_id) if p.nba_team_id else None
    return {
        "id": str(p.player_id),
        "name": p.full_name,
        "team": p.nba_team_id or "FA",
        "teamColor": f"#{team.color}" if team and team.color else None,
        "espnId": espn_id(s, p.player_id) if s is not None else None,
        "pos": pos or p.eligible or ["SF"],  # a synced league's platform positions when given
        "age": age_years(p.birthdate),
        "gp": pp.games_played,
        # Projected per-game line (what the value is built from)
        "min": round(pg["min"], 1), "pts": round(pg["pts"], 1), "reb": round(pg["reb"], 1), "ast": round(pg["ast"], 1),
        "stl": round(pg["stl"], 1), "blk": round(pg["blk"], 1), "tpm": round(pg["fg3m"], 1), "tov": round(pg["tov"], 1),
        "fgp": round(pg["fg_pct"], 3), "fga": round(pg["fga"], 1), "ftp": round(pg["ft_pct"], 3), "fta": round(pg["fta"], 1),
        "injury": INJURY_TAG.get(pp.injury_status),
        "injuryStatus": pp.injury_status,
        "expectedReturn": pp.expected_return.isoformat() if pp.expected_return else None,
        "gamesOut": pp.games_out,
    }


def age_years(b: date | None) -> int | None:
    if b is None:
        return None
    t = date.today()
    return t.year - b.year - ((t.month, t.day) < (b.month, b.day))


@app.get("/api/players/{player_id}")
def player_detail(player_id: int, s: Session = Depends(db)) -> dict[str, Any]:
    run = current_run(s)
    p = s.get(Player, player_id)
    pp = s.get(PlayerProjection, (run.run_id, player_id))
    if p is None or pp is None:
        raise HTTPException(404, "player not found")
    teams = {t.nba_team_id: t for t in s.scalars(select(NbaTeam))}
    q = (select(GameLog, NbaGame).join(NbaGame, NbaGame.game_id == GameLog.game_id)
         .where(GameLog.player_id == player_id, GameLog.is_final.is_(True), NbaGame.season == load_config()["season"]["current"])
         .order_by(desc(NbaGame.game_date)))
    logs = [(gl, g) for gl, g in s.execute(q)]
    played = [gl for gl, _ in logs if gl.minutes > 0]
    n = len(played) or 1
    avg = lambda k: round(sum(getattr(gl, k) for gl in played) / n, 1)  # noqa: E731
    fga, fta = sum(gl.fga for gl in played), sum(gl.fta for gl in played)
    av = s.get(PlayerAvailability, player_id)
    return {
        "data_as_of": iso(run.data_as_of),
        "player": player_payload(p, pp, teams, s),
        "projection": {"per_game": pp.per_game, "rest_of_season": pp.rest_of_season, "expected_games": pp.expected_games,
                       "availability_rate": pp.availability_rate, "p_plays": pp.p_plays},
        "season": {"gp": len(played), "min": avg("minutes"), "pts": avg("pts"), "reb": avg("reb"), "ast": avg("ast"),
                   "stl": avg("stl"), "blk": avg("blk"), "tpm": avg("fg3m"), "tov": avg("tov"),
                   "fgp": round(sum(gl.fgm for gl in played) / fga, 3) if fga else None,
                   "ftp": round(sum(gl.ftm for gl in played) / fta, 3) if fta else None},
        "recent_games": [
            {"date": g.game_date.isoformat(), "opp": g.away_team_id if g.home_team_id == p.nba_team_id else g.home_team_id,
             "home": g.home_team_id == p.nba_team_id, "min": round(gl.minutes, 1), "pts": gl.pts, "reb": gl.reb, "ast": gl.ast,
             "stl": gl.stl, "blk": gl.blk, "tpm": gl.fg3m, "tov": gl.tov, "fgm": gl.fgm, "fga": gl.fga, "ftm": gl.ftm, "fta": gl.fta,
             "dnp": gl.did_not_play}
            for gl, g in logs[:10]
        ],
        "availability": {"status": av.current_status if av else "healthy", "manual_override": av.manual_override if av else None,
                         "expected_return": av.expected_return.isoformat() if av and av.expected_return else None,
                         "long_term": ("career" if av.manual_override == "retired" else "season" if av.manual_override == "season"
                                       else av.long_term) if av else None,
                         "note": clean_note(av.note) if av else None},
    }


# ---------------------------------------------------------------- admin (local only: no auth yet)

@app.get("/api/admin/ingestion-health")
def ingestion_health(s: Session = Depends(db)) -> dict[str, Any]:
    from sqlalchemy import func as sqlfunc
    # Every job's latest run (not just jobs in the last N runs: the live poller alone runs every 45 s).
    last_ids = select(sqlfunc.max(IngestionRun.id)).group_by(IngestionRun.job)
    latest = {r.job: r for r in s.scalars(select(IngestionRun).where(IngestionRun.id.in_(last_ids)))}
    last_ok = dict(s.execute(select(IngestionRun.job, sqlfunc.max(IngestionRun.id)).where(IngestionRun.status == "ok")
                             .group_by(IngestionRun.job)).all())
    from ..db import Event, ReconciliationDiff
    # A failure counts as open only until the same job succeeds again; older ones are shown as resolved.
    alerts = list(s.scalars(select(IngestionRun).where(IngestionRun.status.in_(("alert", "error"))).order_by(desc(IngestionRun.id)).limit(20)))
    run = s.scalar(select(ProjectionRun).where(ProjectionRun.kind == "current").order_by(desc(ProjectionRun.run_id)).limit(1))
    from ..ingest.scheduler import job_status
    return {
        "data_as_of": iso(run.data_as_of) if run else None,
        "schedule": job_status(),
        "jobs": {j: {"status": r.status, "rows": r.rows, "source": r.source, "started_at": iso(r.started_at),
                     "finished_at": iso(r.finished_at) if r.finished_at else None, "message": r.message} for j, r in latest.items()},
        "recent_alerts": [{"job": a.job, "status": a.status, "source": a.source, "at": iso(a.finished_at or a.started_at),
                           "message": a.message, "resolved": (last_ok.get(a.job) or 0) > a.id} for a in alerts],
        "events_pending": len(list(s.scalars(select(Event.id).where(Event.processed_at.is_(None))))),
        "reconciliation_diffs": len(list(s.scalars(select(ReconciliationDiff.id)))),
        "id_mapping": mapping_coverage(s),
    }


@app.get("/api/admin/id-map-review")
def id_map_review(include_resolved: bool = False, s: Session = Depends(db)) -> list[dict[str, Any]]:
    q = select(IdMapReview).order_by(IdMapReview.id)
    if not include_resolved:
        q = q.where(IdMapReview.resolved_at.is_(None))
    return [{"id": r.id, "source": r.source, "source_player_id": r.source_player_id, "payload": r.source_payload,
             "candidates": r.candidate_player_ids, "reason": r.reason} for r in s.scalars(q)]


class Override(BaseModel):
    status: Literal["healthy", "out", "doubtful", "questionable", "day_to_day", "probable", "season", "retired"] | None
    by: str = "admin"


@app.post("/api/admin/players/{player_id}/availability-override")
def availability_override(player_id: int, body: Override, s: Session = Depends(db)) -> dict[str, Any]:
    """Manual status for late scratches the free sources haven't caught (brief §2.2). null clears it.
    Takes effect on the next recompute."""
    if s.get(Player, player_id) is None:
        raise HTTPException(404, "player not found")
    from ..db import Event
    av = s.get(PlayerAvailability, player_id) or PlayerAvailability(player_id=player_id, current_status="healthy")
    before = av.manual_override or av.current_status
    av.manual_override, av.override_by = body.status, body.by if body.status else None
    s.merge(av)
    # Queue a recompute so values update within a minute, not at night.
    s.add(Event(type="INJURY_STATUS_CHANGED", payload={"player_id": player_id, "from": before, "to": body.status or av.current_status}))
    return {"player_id": player_id, "manual_override": body.status}


@app.get("/api/admin/status-flags")
def status_flags(status: Literal["pending", "confirmed", "dismissed", "all"] = "pending", s: Session = Depends(db)) -> list[dict[str, Any]]:
    """Possible player status changes from the news and expert takes (D62)."""
    from ..db import StatusFlag
    q = select(StatusFlag).order_by(desc(StatusFlag.published_at), desc(StatusFlag.id))
    if status != "all":
        q = q.where(StatusFlag.status == status)
    out = []
    for f in s.scalars(q.limit(100)):
        p = s.get(Player, f.player_id)
        av = s.get(PlayerAvailability, f.player_id)
        out.append({"id": f.id, "player_id": str(f.player_id), "name": p.full_name if p else str(f.player_id), "team": p.nba_team_id if p else None,
                    "source": f.source, "kind": f.kind, "headline": f.headline, "detail": f.detail, "url": f.url,
                    "published_at": iso(f.published_at) if f.published_at else None, "status": f.status,
                    "override": av.manual_override if av else None})
    return out


class FlagAction(BaseModel):
    by: str = "admin"


@app.post("/api/admin/status-flags/{flag_id}/{action}")
def status_flag_action(flag_id: int, action: Literal["confirm", "dismiss"], body: FlagAction | None = None,
                       s: Session = Depends(db)) -> dict[str, Any]:
    """Confirm applies the matching availability override (retired / out for the season / out while suspended) and
    queues a recompute; dismiss just closes the flag. Trades and waivers are informational."""
    from ..db import Event, StatusFlag
    from ..ingest.status_news import OVERRIDE
    f = s.get(StatusFlag, flag_id)
    if f is None:
        raise HTTPException(404, "flag not found")
    f.status = "confirmed" if action == "confirm" else "dismissed"
    f.resolved_at = datetime.now(timezone.utc)
    applied = None
    if action == "confirm" and f.kind in OVERRIDE:
        av = s.get(PlayerAvailability, f.player_id) or PlayerAvailability(player_id=f.player_id)
        before = av.manual_override or av.current_status
        av.manual_override, av.override_by = OVERRIDE[f.kind], (body.by if body else "admin")
        s.merge(av)
        applied = OVERRIDE[f.kind]
        s.add(Event(type="INJURY_STATUS_CHANGED", payload={"player_id": f.player_id, "from": before, "to": applied}))
    return {"id": f.id, "status": f.status, "override": applied}


@app.get("/api/admin/news-adjustments")
def news_adjustments(state: str = "open", s: Session = Depends(db)) -> dict[str, Any]:
    """What the news agent changed (D68): active and pending first, then the recent history."""
    from sqlalchemy import func as sqlfunc
    from ..db import NewsAdjustment, NewsItem
    q = select(NewsAdjustment).order_by(desc(NewsAdjustment.published_at), desc(NewsAdjustment.id))
    if state == "open":
        q = q.where(NewsAdjustment.state.in_(("active", "pending", "noted")))
    elif state != "all":
        q = q.where(NewsAdjustment.state == state)
    rows = []
    for a in s.scalars(q.limit(150)):
        p = s.get(Player, a.player_id)
        rows.append({"id": a.id, "player_id": str(a.player_id), "name": p.full_name if p else str(a.player_id),
                     "team": p.nba_team_id if p else None, "kind": a.kind, "status": a.status,
                     "expected_return": a.expected_return.isoformat() if a.expected_return else None,
                     "minutes_cap": a.minutes_cap, "new_team": a.new_team, "confidence": a.confidence,
                     "summary": a.summary, "headline": a.headline, "url": a.url, "source": a.source,
                     "published_at": iso(a.published_at) if a.published_at else None, "state": a.state,
                     "expires_at": iso(a.expires_at) if a.expires_at else None})
    last = s.scalar(select(IngestionRun).where(IngestionRun.job == "news_agent").order_by(desc(IngestionRun.id)).limit(1))
    return {"adjustments": rows, "items_read": s.scalar(select(sqlfunc.count(NewsItem.id))) or 0,
            "last_run": {"at": iso(last.started_at), "status": last.status, "items": last.rows, "message": last.message} if last else None}


@app.post("/api/admin/news-adjustments/{adj_id}/{action}")
def news_adjustment_action(adj_id: int, action: Literal["confirm", "revert"], s: Session = Depends(db)) -> dict[str, Any]:
    """Confirm a pending change (applies it) or revert one (projections go back to the feed's view)."""
    from ..db import Event, NewsAdjustment
    from ..ingest.news_agent import activate
    a = s.get(NewsAdjustment, adj_id)
    if a is None:
        raise HTTPException(404, "adjustment not found")
    now = datetime.now(timezone.utc)
    if action == "confirm":
        a.state = "active"
        activate(s, a)
    else:
        was_active = a.state == "active"
        a.state, a.resolved_at = "reverted", now
        p = s.get(Player, a.player_id)
        if was_active and p is not None and a.kind == "waived":
            p.status = "active"  # a trade is undone by the next roster sync
    s.add(Event(type="NEWS_ADJUSTMENT", payload={"id": a.id, "action": action}))
    return {"id": a.id, "state": a.state}


@app.post("/api/admin/news-agent/run")
def news_agent_run(s: Session = Depends(db)) -> dict[str, Any]:
    """Run the news agent now (it also runs on a schedule)."""
    from ..ingest.news_agent import news_agent_job
    return news_agent_job(s) or {"disabled": True}


def clean_note(note: str | None) -> str | None:
    """An injury note without its attribution ("…, per Shams Charania of ESPN", "according to …"): no sources on the site."""
    if not note:
        return note
    import re
    out = re.sub(r"[,;]?\s*(?:per|according to|via|reports?|reported by)\s+[A-Z][^.]*?(?=\.|$)", "", note)
    out = re.sub(r"\s*\((?:ESPN|The Athletic|Shams[^)]*|[A-Z][a-z]+ [A-Z][a-z]+ of [^)]*)\)", "", out)
    return re.sub(r"\s+([.,])", r"\1", out).strip()


from .admin_auth import router as admin_router  # noqa: E402

app.include_router(admin_router)

from .leagues import router as leagues_router  # noqa: E402

app.include_router(leagues_router)

from .trades import router as trades_router  # noqa: E402

app.include_router(trades_router)

from .live import router as live_router  # noqa: E402

app.include_router(live_router)

from .me import router as me_router  # noqa: E402

app.include_router(me_router)


# ---------------------------------------------------------------- season averages & value breakdown

def _season_logs(s: Session, player_ids: list[int], before: date | None = None):
    from ..db import STAT_COLUMNS
    q = (select(GameLog, NbaGame.game_date).join(NbaGame, NbaGame.game_id == GameLog.game_id)
         .where(GameLog.player_id.in_(player_ids), NbaGame.season == load_config()["season"]["current"],
                GameLog.is_final.is_(True), GameLog.minutes > 0))
    if before is not None:
        q = q.where(NbaGame.game_date < before)
    out: dict[int, list[tuple[date, float, dict[str, float]]]] = {}
    for gl, d in s.execute(q):
        out.setdefault(gl.player_id, []).append((d, gl.minutes, {k: float(getattr(gl, k)) for k in STAT_COLUMNS}))
    return out


def _line(games: list[tuple[date, float, dict[str, float]]], weights: dict[str, float]) -> dict[str, Any] | None:
    """Per-game averages for a list of games, in the frontend's stat names, plus fantasy points under `weights`."""
    if not games:
        return None
    n = len(games)
    tot = {k: sum(g[2].get(k, 0.0) for g in games) for k in ("pts", "reb", "ast", "stl", "blk", "fg3m", "tov", "fgm", "fga", "ftm", "fta")}
    pg = {k: v / n for k, v in tot.items()}
    key = {"tpm": "fg3m"}
    fpts = sum(pg[key.get(k, k)] * w for k, w in weights.items() if key.get(k, k) in pg)
    return {
        "gp": n, "min": round(sum(g[1] for g in games) / n, 1),
        "pts": round(pg["pts"], 1), "reb": round(pg["reb"], 1), "ast": round(pg["ast"], 1), "stl": round(pg["stl"], 1),
        "blk": round(pg["blk"], 1), "tpm": round(pg["fg3m"], 1), "tov": round(pg["tov"], 1),
        "fgm": round(pg["fgm"], 1), "fga": round(pg["fga"], 1), "ftm": round(pg["ftm"], 1), "fta": round(pg["fta"], 1),
        "fgp": round(tot["fgm"] / tot["fga"], 3) if tot["fga"] else None,
        "ftp": round(tot["ftm"] / tot["fta"], 3) if tot["fta"] else None,
        "fpts": round(fpts, 2),
    }


def season_averages(s: Session, player_ids: list[int], st: ValuationSettings) -> dict[int, dict[str, Any]]:
    """This season's real per-game averages (and z-scores, same method as the projected ones) for ranked players."""
    from ..engine.valuation import PlayerInput, category_values
    weights = st.weights or {}
    logs = _season_logs(s, player_ids)
    lines = {pid: _line(g, weights) for pid, g in logs.items()}
    # Season z-scores: the same iterated top-N pool method as the projections, run on the real averages.
    inputs = []
    for pid, ln in lines.items():
        if not ln:
            continue
        pg = {"pts": ln["pts"], "reb": ln["reb"], "ast": ln["ast"], "stl": ln["stl"], "blk": ln["blk"], "fg3m": ln["tpm"],
              "tov": ln["tov"], "fgm": ln["fgm"], "fga": ln["fga"], "ftm": ln["ftm"], "fta": ln["fta"],
              "fg_pct": ln["fgp"] or 0.0, "ft_pct": ln["ftp"] or 0.0, "min": ln["min"]}
        inputs.append(PlayerInput(pid, None, [], pg, 0, 1.0, "healthy"))
    if inputs:
        cfg = load_config()["valuation"]
        n = (st.num_teams or cfg["num_teams"]) * (st.roster_spots or cfg["roster_spots"])
        z, _, _ = category_values(inputs, tuple(st.cats) or NINE_CAT, n, cfg["pool_iterations"])
        for i, p in enumerate(inputs):
            lines[p.player_id]["z"] = {c: round(float(z[c][i]), 2) for c in ALL_CATS}
    return lines


@app.get("/api/players/{player_id}/value-breakdown")
def value_breakdown(
    player_id: int,
    format: str = "redraft", source: str = "model", scoring: str = "cats", cats: str | None = None,
    weights: str | None = None, mode: Literal["per_game", "total"] = "total", league_id: int | None = None,
    s: Session = Depends(db),
) -> dict[str, Any]:
    """Every step from box scores to the 12–100 value, under the caller's settings (or a real league's own)."""
    st, _, pos, pos_tag = resolve_settings(s, league_id, format, source, scoring, cats, weights, None)
    run = current_run(s)
    cfg = load_config()
    valued, vmeta = valued_for(s, run, st, pos, pos_tag)
    v = next((x for x in valued if x.player_id == player_id), None)
    pp = s.get(PlayerProjection, (run.run_id, player_id))
    if v is None or pp is None:
        raise HTTPException(404, "player isn't ranked under these settings")
    from ..db import HistoricalSeasonLine
    pc = cfg["projection"]
    games = sorted(_season_logs(s, [player_id], before=run.as_of_date).get(player_id, []))
    recent = games[-pc["recent_games"]:]
    w = st.weights or {}
    prior_row = s.scalar(select(HistoricalSeasonLine).where(HistoricalSeasonLine.player_id == player_id,
                                                            HistoricalSeasonLine.season == cfg["season"]["prior"]))
    prior = None
    if prior_row and prior_row.games:
        t = prior_row.totals
        g = prior_row.games
        key = {"tpm": "fg3m"}
        prior = {"gp": g, "min": round(prior_row.minutes / g, 1), "pts": round(t.get("pts", 0) / g, 1), "reb": round(t.get("reb", 0) / g, 1),
                 "ast": round(t.get("ast", 0) / g, 1), "stl": round(t.get("stl", 0) / g, 1), "blk": round(t.get("blk", 0) / g, 1),
                 "tpm": round(t.get("fg3m", 0) / g, 1), "tov": round(t.get("tov", 0) / g, 1),
                 "fgp": round(t["fgm"] / t["fga"], 3) if t.get("fga") else None, "ftp": round(t["ftm"] / t["fta"], 3) if t.get("fta") else None,
                 "fpts": round(sum(t.get(key.get(k, k), 0) / g * wt for k, wt in w.items()), 2)}
    m_season = sum(x[1] for x in games)
    blend = {
        # How much this season counts vs last season, per stat family (minutes of data ÷ (minutes + K)).
        "season_minutes": round(m_season, 0),
        "weight_season": {k: round(m_season / (m_season + pc["k"][k]), 3) if m_season else 0.0 for k in ("min", "pts", "reb", "ast", "stl", "blk", "fg3m", "tov")},
        "recent_weight": pc["alpha"], "recent_weight_minutes": pc.get("alpha_minutes", pc["alpha"]), "recent_games": pc["recent_games"],
        "has_prior": prior is not None,
    }
    pg = pp.per_game
    key = {"tpm": "fg3m"}
    projected = {"min": round(pg["min"], 1), "pts": round(pg["pts"], 1), "reb": round(pg["reb"], 1), "ast": round(pg["ast"], 1),
                 "stl": round(pg["stl"], 1), "blk": round(pg["blk"], 1), "tpm": round(pg["fg3m"], 1), "tov": round(pg["tov"], 1),
                 "fgp": round(pg["fg_pct"], 3), "ftp": round(pg["ft_pct"], 3),
                 "fpts": round(sum(pg[key.get(k, k)] * wt for k, wt in w.items() if key.get(k, k) in pg), 2)}
    if st.scoring == "points":
        score_parts = [{"stat": k, "per_game": round(pg[key.get(k, k)], 2), "points_each": wt,
                        "points": round(pg[key.get(k, k)] * wt, 2)} for k, wt in w.items() if wt]
    else:
        score_parts = [{"cat": c, "z": v.z[c]} for c in st.cats]
    src = cfg["valuation"]["sources"][st.source]
    ex = v.explain
    return {
        "data_as_of": iso(run.data_as_of),
        "settings": {"format": st.format, "source": st.source, "source_label": src["label"], "scoring": st.scoring,
                     "cats": list(st.cats), "mode": mode},
        "inputs": {"season": _line(games, w), "recent": _line(recent, w), "prior": prior, "projected": projected, "blend": blend},
        "score": {"parts": score_parts, "per_game_score": round(ex["per_game_score"], 3),
                  "replacement_per_game": round(ex["replacement_per_game"], 3), "pool_size": vmeta["pool_size"]},
        "availability": {
            "rate": pp.availability_rate, "injury_status": pp.injury_status,
            "expected_return": pp.expected_return.isoformat() if pp.expected_return else None,
            "games_out": pp.games_out, "missed_share": pp.missed_share,
            "multiplier": round(ex["availability_multiplier"], 4), "adjusted_score": round(ex["adjusted_score"], 3),
            "source": {k: src[k] for k in ("base", "slope", "out_redraft", "out_dynasty") if k in src} | {"full_credit_rate": cfg["valuation"]["availability"]["full_credit_rate"]},
        },
        "per_game_scale": {k: round(x, 4) for k, x in ex["per_game_scale"].items()},
        "sentiment": {"score": round(ex["sentiment"]["score"], 3), "points": ex["sentiment"]["points"],
                      "max_points": ex["sentiment"]["max_points"], "summary": ex["sentiment"].get("summary")},
        "role": pp.detail or {},
        "total": {"expected_games": round(ex["expected_games"], 1), "projected_games": round(ex.get("projected_games", ex["expected_games"]), 1),
                  "games_weight": ex.get("games_weight", 1.0), "total_score": round(ex["total_score"], 2),
                  "replacement_total": round(ex["replacement_total"], 2), "vorp_total": v.vorp_total,
                  "floor": round(ex["total_floor"], 2), "scale": {k: round(x, 4) for k, x in ex["total_scale"].items()}},
        "result": {"value": v.value_total_display if mode == "total" else v.value,
                   "rank": v.rank_total if mode == "total" else v.rank_per_game,
                   "tier": v.tier_total if mode == "total" else v.tier},
    }

from .movers import router as movers_router  # noqa: E402

app.include_router(movers_router)
