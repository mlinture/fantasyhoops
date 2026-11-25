"""League endpoints (brief §9, Phase 3): leagues, rosters, power rankings and team strength.
Reads our database only; roster changes re-run that league's team strength immediately (it takes well under a second)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import load_config
from ..db import FantasyTeam, League, Matchup, RosterEntry, TeamStrength
from ..engine.league import LeagueSettings, week_of
from ..engine.model import project_week
from ..engine.team_strength import matchup_odds
from ..engine.valuation import LOWER_IS_BETTER
from ..ingest.leagues import (
    add_player, compute_team_strength, league_calendar, create_league, default_settings, drop_player, load_model, settings_of,
)
from ..ingest.recompute import eastern_today
from .main import current_run, db, iso

router = APIRouter(prefix="/api/leagues", tags=["leagues"])


def effective_settings(lg: League, scoring: str | None, cats: str | None, weights: str | None) -> LeagueSettings:
    """The sample league follows the viewer's scoring (from the League page); real leagues keep their own."""
    st = settings_of(lg)
    if not lg.is_sample or scoring not in ("cats", "points"):
        return st
    import json as _json
    from ..engine.valuation import ALL_CATS, PTS_STATS
    d = st.to_json()
    if scoring == "points":
        try:
            raw = _json.loads(weights or "{}")
            w = {k: float(raw[k]) for k in PTS_STATS if k in raw}
        except (ValueError, TypeError) as e:
            raise HTTPException(422, f"weights must be a JSON object of numbers: {e}") from e
        if not any(w.values()):
            raise HTTPException(422, "points scoring needs non-zero weights")
        d.update(scoring_type="points", points_weights=w)
    else:
        cl = [c for c in (cats.split(",") if cats else []) if c in ALL_CATS]
        if cl:
            d.update(scoring_type="categories_h2h", categories=cl)
    return LeagueSettings.from_json(d)


def scoring_key(st: LeagueSettings) -> str:
    import json as _json
    return _json.dumps([st.scoring_type, st.matchup_format, st.categories, sorted(st.points_weights.items())])


def same_scoring(a: LeagueSettings, b: LeagueSettings) -> bool:
    return scoring_key(a) == scoring_key(b)


def public_source(lg: League) -> dict[str, Any] | None:
    """Where a synced league comes from. Never includes the stored cookies."""
    ext = lg.external or {}
    if not ext.get("platform"):
        return None
    return {k: ext.get(k) for k in ("platform", "league_id", "year", "synced_at", "private", "unsupported", "notes",
                                    "unmapped_players", "my_team_id", "acquisition", "trade", "rules", "current_period")}


def get_league(s: Session, league_id: int) -> League:
    lg = s.get(League, league_id)
    if lg is None:
        raise HTTPException(404, "league not found")
    return lg


def get_team(s: Session, league: League, team_id: int) -> FantasyTeam:
    t = s.get(FantasyTeam, team_id)
    if t is None or t.league_id != league.league_id:
        raise HTTPException(404, "team not found in this league")
    return t


def strength_rows(s: Session, league: League) -> list[TeamStrength]:
    """Team strength from the latest projection run that has it for this league."""
    run = current_run(s)
    rows = list(s.scalars(select(TeamStrength).where(TeamStrength.league_id == league.league_id, TeamStrength.run_id == run.run_id)))
    if not rows:
        compute_team_strength(s, league, eastern_today())
        rows = list(s.scalars(select(TeamStrength).where(TeamStrength.league_id == league.league_id, TeamStrength.run_id == run.run_id)))
    return rows


# ---------------------------------------------------------------- leagues

@router.get("")
def list_leagues(s: Session = Depends(db)) -> list[dict[str, Any]]:
    out = []
    for lg in s.scalars(select(League).order_by(League.league_id)):
        st = settings_of(lg)
        out.append({"league_id": lg.league_id, "name": lg.name, "is_sample": lg.is_sample, "season": lg.season, "source": public_source(lg),
                    "num_teams": st.num_teams, "scoring_type": st.scoring_type, "matchup_format": st.matchup_format})
    return out


class CreateLeague(BaseModel):
    name: str = Field(min_length=1, max_length=96)
    team_names: list[str]
    settings: dict[str, Any] = Field(default_factory=dict, description="LeagueSettings fields; missing ones use defaults")
    rosters: list[list[int]] | None = None


@router.post("", status_code=201)
def new_league(body: CreateLeague, s: Session = Depends(db)) -> dict[str, Any]:
    settings = LeagueSettings.from_json({**default_settings().to_json(), **body.settings, "num_teams": len(body.team_names)})
    try:
        lg = create_league(s, body.name, settings, body.team_names, body.rosters)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    return {"league_id": lg.league_id}


@router.get("/{league_id}")
def league_detail(league_id: int, scoring: str | None = None, cats: str | None = None, weights: str | None = None,
                  s: Session = Depends(db)) -> dict[str, Any]:
    lg = get_league(s, league_id)
    refresh_rosters(s, lg)  # free-agent lists everywhere come from these rosters
    st = effective_settings(lg, scoring, cats, weights)
    teams = list(s.scalars(select(FantasyTeam).where(FantasyTeam.league_id == league_id).order_by(FantasyTeam.fantasy_team_id)))
    roster: dict[int, list[dict[str, Any]]] = {t.fantasy_team_id: [] for t in teams}
    for e in s.scalars(select(RosterEntry).where(RosterEntry.league_id == league_id)):
        roster[e.fantasy_team_id].append({"player_id": str(e.player_id), "slot": e.slot})
    ctx_weeks, _ = league_calendar(s, lg)
    today = eastern_today()
    cur = week_of(today, ctx_weeks)
    return {
        "league_id": lg.league_id, "name": lg.name, "is_sample": lg.is_sample, "season": lg.season,
        "num_teams": st.num_teams, "scoring_type": st.scoring_type, "matchup_format": st.matchup_format,
        "follows_your_scoring": lg.is_sample,
        "source": public_source(lg),
        "settings": st.to_json(),
        "teams": [{"team_id": t.fantasy_team_id, "name": t.name, "punted_categories": t.punted_categories,
                   "roster": [{**e, "platform_slot": (t.external or {}).get("lineup", {}).get(e["player_id"])} for e in roster[t.fantasy_team_id]],
                   "logo": (t.external or {}).get("logo"), "abbrev": (t.external or {}).get("abbrev"),
                   "owners": (t.external or {}).get("owners") or [], "counts": (t.external or {}).get("counts")} for t in teams],
        "current_week": cur.number if cur else None,
        "weeks": [{"number": w.number, "start": w.start.isoformat(), "end": w.end.isoformat()} for w in ctx_weeks
                  if w.number <= st.regular_season_weeks],
    }


# ---------------------------------------------------------------- league activity (synced leagues)

_verdict_cache: dict[tuple, dict[str, Any]] = {}


@router.get("/{league_id}/activity")
def activity(league_id: int, kind: str = "all", team_id: int | None = None, limit: int = 200, s: Session = Depends(db)) -> dict[str, Any]:
    """Completed trades and adds/drops from the platform, newest first. kind: all | trades | moves."""
    from ..db import LeagueTransaction, Player
    lg = get_league(s, league_id)
    q = select(LeagueTransaction).where(LeagueTransaction.league_id == league_id)
    if kind == "trades":
        q = q.where(LeagueTransaction.kind == "trade")
    elif kind == "moves":
        q = q.where(LeagueTransaction.kind != "trade")
    rows = [x for x in s.scalars(q) if team_id is None or team_id in (x.team_ids or [])]
    rows.sort(key=lambda x: (x.happened_at.isoformat() if x.happened_at else "", x.scoring_day), reverse=True)
    rows = rows[:limit]
    ids = {i.get("player_id") for x in rows for i in x.items if i.get("player_id")}
    names = {p.player_id: p.full_name for p in s.scalars(select(Player).where(Player.player_id.in_(ids)))} if ids else {}
    teams = {t.fantasy_team_id: t.name for t in s.scalars(select(FantasyTeam).where(FantasyTeam.league_id == league_id))}
    # Who is winning each trade today (engine verdict), cached per projection run and rosters.
    trades = [x for x in rows if x.kind == "trade"]
    verdicts: dict[str, Any] = {}
    if trades:
        from ..ingest.trades import past_trade_verdicts
        run = current_run(s)
        sig = hash(tuple(sorted((e.fantasy_team_id, e.player_id) for e in s.scalars(select(RosterEntry).where(RosterEntry.league_id == league_id)))))
        key = (run.run_id, league_id, sig, tuple(x.external_id for x in trades))
        if key not in _verdict_cache:
            _verdict_cache[key] = past_trade_verdicts(s, lg, trades)
            if len(_verdict_cache) > 16:
                _verdict_cache.pop(next(iter(_verdict_cache)))
        verdicts = _verdict_cache[key]
    return {
        "source": public_source(lg),
        "items": [{
            "id": x.external_id, "kind": x.kind, "status": x.status, "at": iso(x.happened_at) if x.happened_at else None,
            "day": x.scoring_day, "teams": [{"team_id": t, "name": teams.get(t)} for t in x.team_ids or []],
            "players": [{"player_id": str(i["player_id"]) if i.get("player_id") else None, "name": names.get(i.get("player_id")),
                         "type": i.get("type"), "from_team": i.get("from_team"), "to_team": i.get("to_team")} for i in x.items],
            "verdict": verdicts.get(x.external_id),
        } for x in rows],
    }


# ---------------------------------------------------------------- platform sync

class EspnImport(BaseModel):
    league: str = Field(min_length=1, max_length=200, description="ESPN league link or ID")
    espn_s2: str | None = Field(None, max_length=2000)
    swid: str | None = Field(None, max_length=100)


def espn_league_id(text: str) -> str:
    import re
    t = text.strip()
    if re.fullmatch(r"\d{3,12}", t):
        return t
    m = re.search(r"[?&]leagueId=(\d{3,12})", t, re.I)
    if not m:
        raise HTTPException(422, "No ESPN league ID in that link. It looks like ...?leagueId=12345678")
    return m.group(1)


def _sync(s: Session, league_id: str, espn_s2: str | None, swid: str | None) -> dict[str, Any]:
    from ..ingest.espn_league import sync_espn
    from ..sources.espn_fantasy import EspnLeagueError
    if bool(espn_s2) != bool(swid):
        raise HTTPException(422, "Private leagues need both espn_s2 and SWID")
    try:
        out = sync_espn(s, league_id, espn_s2 or None, swid or None)
    except EspnLeagueError as e:
        raise HTTPException(403 if e.kind == "private" else 404 if e.kind == "not_found" else 502,
                            {"kind": e.kind, "message": str(e)}) from e
    except ValueError as e:
        raise HTTPException(422, {"kind": "unsupported", "message": str(e)}) from e
    _power_cache.clear()
    out.pop("strength", None)
    return out


@router.post("/import/espn", status_code=201)
def import_espn(body: EspnImport, s: Session = Depends(db)) -> dict[str, Any]:
    return _sync(s, espn_league_id(body.league), body.espn_s2, body.swid)


@router.post("/{league_id}/sync")
def resync(league_id: int, s: Session = Depends(db)) -> dict[str, Any]:
    lg = get_league(s, league_id)
    ext = lg.external or {}
    if ext.get("platform") != "espn":
        raise HTTPException(409, "only synced leagues can be re-synced")
    return _sync(s, ext["league_id"], None, None)


# ---------------------------------------------------------------- rosters

class RosterAdd(BaseModel):
    player_id: int
    slot: str = "BENCH"


@router.post("/{league_id}/teams/{team_id}/roster", status_code=201)
def roster_add(league_id: int, team_id: int, body: RosterAdd, s: Session = Depends(db)) -> dict[str, Any]:
    lg = get_league(s, league_id)
    team = get_team(s, lg, team_id)
    if body.slot not in ("BENCH", "IR"):
        raise HTTPException(422, "slot must be BENCH or IR (daily starters are set by the optimizer)")
    try:
        add_player(s, lg, team, body.player_id, body.slot)
    except ValueError as e:
        raise HTTPException(409, str(e)) from e
    compute_team_strength(s, lg, eastern_today())
    return {"ok": True}


@router.delete("/{league_id}/teams/{team_id}/roster/{player_id}")
def roster_drop(league_id: int, team_id: int, player_id: int, s: Session = Depends(db)) -> dict[str, Any]:
    lg = get_league(s, league_id)
    team = get_team(s, lg, team_id)
    try:
        drop_player(s, team, player_id)
    except ValueError as e:
        raise HTTPException(404, str(e)) from e
    compute_team_strength(s, lg, eastern_today())
    return {"ok": True}


# ---------------------------------------------------------------- power rankings & team strength

_power_cache: dict[tuple, dict[str, Any]] = {}


@router.get("/{league_id}/power-rankings")
def power_rankings(league_id: int, scoring: str | None = None, cats: str | None = None, weights: str | None = None,
                   s: Session = Depends(db)) -> dict[str, Any]:
    lg = get_league(s, league_id)
    st = effective_settings(lg, scoring, cats, weights)
    run = current_run(s)
    team_rows = list(s.scalars(select(FantasyTeam).where(FantasyTeam.league_id == league_id)))
    names = {t.fantasy_team_id: t.name for t in team_rows}
    platform = {t.fantasy_team_id: {"record": (t.external or {}).get("record"), "seed": (t.external or {}).get("seed"),
                                    "logo": (t.external or {}).get("logo"), "owners": (t.external or {}).get("owners") or []}
                for t in team_rows if t.external}
    cfg = load_config()
    head = {"data_as_of": iso(run.data_as_of), "scoring_type": st.scoring_type, "matchup_format": st.matchup_format,
            "playoff_teams": st.playoff_teams, "regular_season_weeks": st.regular_season_weeks,
            "configured_weights": {k: cfg["power_rankings"][k] for k in ("record", "all_play", "projected")},
            "strength_sd_share": cfg["simulation"]["strength_sd_share"],
            "source": public_source(lg)}
    parts = lambda p: {"record_pct": round(p.get("record_pct", 0.0), 4), "all_play_pct": round(p.get("all_play_pct", 0.0), 4),  # noqa: E731
                       "projected": round(p.get("projected", 0.0), 4)}
    if same_scoring(st, settings_of(lg)):  # the league's own scoring: the nightly stored results
        rows = sorted(strength_rows(s, lg), key=lambda r: r.power_rank)
        w = rows[0].detail["power"] if rows else {}
        return {**head, "sims": load_config()["simulation"]["sims"],
                "weights": {k: round(w.get(f"w_{k}", 0.0), 3) for k in ("record", "all_play", "projected")},
                "teams": [{
                    "team_id": r.fantasy_team_id, "name": names[r.fantasy_team_id], "power_rank": r.power_rank,
                    "power_score": r.power_score, "record": r.record, "all_play": r.all_play_record,
                    "projected_strength": r.detail["power"]["projected"], "exp_cat_wins": r.exp_cat_wins_vs_league,
                    "playoff_pct": r.playoff_pct, "exp_seed": r.exp_seed, "exp_final_wins": r.exp_final_wins,
                    "seed_dist": r.detail.get("seed_dist"), "points_for": r.detail.get("points_for"),
                    "parts": parts(r.detail["power"]), "platform": platform.get(r.fantasy_team_id),
                } for r in rows]}
    # The viewer's scoring for the sample league: computed on demand (fewer sims), cached per run + scoring + rosters.
    from ..engine.model import league_strength
    roster_sig = hash(tuple(sorted((e.fantasy_team_id, e.player_id) for e in s.scalars(select(RosterEntry).where(RosterEntry.league_id == league_id)))))
    key = (run.run_id, league_id, scoring_key(st), roster_sig)
    if key not in _power_cache:
        m = load_model(s, lg, eastern_today(), settings=st)
        ls = league_strength(m, cfg["simulation"]["trade_sims"], cfg["simulation"]["seed"])
        teams = []
        for rank, t in enumerate(ls.order, start=1):
            p = ls.power[t]
            teams.append({
                "team_id": t, "name": names[t], "power_rank": rank, "power_score": round(p["score"], 4),
                "record": m.records[t], "all_play": m.all_play[t], "projected_strength": p["projected"],
                "exp_cat_wins": round(ls.projected[t] * (len(m.cats) if m.each_category else 1), 4),
                "playoff_pct": ls.sim.playoff_pct[t] if ls.sim else None, "exp_seed": ls.sim.exp_seed[t] if ls.sim else None,
                "exp_final_wins": ls.sim.exp_final_wins[t] if ls.sim else None,
                "seed_dist": ls.sim.seed_dist[t] if ls.sim else None, "points_for": m.points_for.get(t),
                "parts": parts(p), "platform": platform.get(t),
            })
        w = ls.power[ls.order[0]] if ls.order else {}
        _power_cache[key] = {"sims": cfg["simulation"]["trade_sims"],
                             "weights": {k: round(w.get(f"w_{k}", 0.0), 3) for k in ("record", "all_play", "projected")},
                             "teams": teams}
        if len(_power_cache) > 32:
            _power_cache.pop(next(iter(_power_cache)))
    return {**head, **_power_cache[key]}


_waiver_cache: dict[tuple, dict[str, Any]] = {}


def refresh_rosters(s: Session, lg: League, max_age_minutes: float = 5.0) -> None:
    """Re-read a synced league if its rosters are more than a few minutes old (D65), so advice never recommends a
    player someone already picked up. A failed refresh keeps the last sync (the advice still works)."""
    ext = lg.external or {}
    if ext.get("platform") != "espn" or not ext.get("synced_at"):
        return
    from datetime import datetime, timezone
    age = (datetime.now(timezone.utc) - datetime.fromisoformat(ext["synced_at"])).total_seconds() / 60
    if age <= max_age_minutes:
        return
    try:
        from ..ingest.espn_league import sync_espn
        sync_espn(s, ext["league_id"])
        s.commit()
        s.refresh(lg)
    except Exception:  # noqa: BLE001
        s.rollback()


@router.get("/{league_id}/teams/{team_id}/waivers")
def waivers(league_id: int, team_id: int, scoring: str | None = None, cats: str | None = None, weights: str | None = None,
            s: Session = Depends(db)) -> dict[str, Any]:
    """Pickups, this week's streamers and drop candidates for one team (see ingest/waivers.py)."""
    from ..ingest.waivers import waiver_report
    lg = get_league(s, league_id)
    get_team(s, lg, team_id)
    refresh_rosters(s, lg)
    st = effective_settings(lg, scoring, cats, weights)
    run = current_run(s)
    roster_sig = hash(tuple(sorted((e.fantasy_team_id, e.player_id) for e in s.scalars(select(RosterEntry).where(RosterEntry.league_id == league_id)))))
    key = (run.run_id, league_id, team_id, scoring_key(st), roster_sig, eastern_today())
    if key not in _waiver_cache:
        _waiver_cache[key] = {"data_as_of": iso(run.data_as_of), **waiver_report(s, lg, team_id, settings=st)}
        if len(_waiver_cache) > 32:
            _waiver_cache.pop(next(iter(_waiver_cache)))
    return _waiver_cache[key]


@router.get("/{league_id}/teams/{team_id}/strength")
def team_strength(league_id: int, team_id: int, scoring: str | None = None, cats: str | None = None, weights: str | None = None,
                  s: Session = Depends(db)) -> dict[str, Any]:
    lg = get_league(s, league_id)
    get_team(s, lg, team_id)
    st = effective_settings(lg, scoring, cats, weights)
    run = current_run(s)
    m = load_model(s, lg, eastern_today(), finalize=False, settings=st)
    week = m.remaining_weeks[0] if m.remaining_weeks else None
    if week is None:
        raise HTTPException(409, "the regular season is over")
    # This week for every team: real stats from days already played + projection for the rest.
    proj = {t: project_week(m, m.rosters[t], week, m.partial.get(t) if week is m.current_week else None) for t in m.team_ids}
    mine = proj[team_id]
    keys = m.keys
    ranks = {}
    for k in keys:
        vals = [p.mean[k] for p in proj.values()]
        ranks[k] = sum(1 for v in vals if (v < mine.mean[k] if k in LOWER_IS_BETTER else v > mine.mean[k])) + 1

    opp_id = next((b if a == team_id else a for a, b in m.schedule.get(week.number, []) if team_id in (a, b)), None)
    vs_all = []
    for t in m.team_ids:
        if t == team_id:
            continue
        o = matchup_odds(mine, proj[t], st.scoring_type, m.cats)
        vs_all.append({"team_id": t, "name": m.team_names[t], "exp_cat_wins": round(o.exp_cat_wins, 3),
                       "p_win": round(o.p_win, 4), "cat_probs": {k: round(v, 4) for k, v in o.cat_probs.items()}})
    daily = mine.detail.get("daily", {})
    next_day = next((d for d in sorted(daily) if daily[d]), None)
    start = max(week.start, m.as_of)
    sr = next((r for r in strength_rows(s, lg) if r.fantasy_team_id == team_id), None) if same_scoring(st, settings_of(lg)) else None
    return {
        "data_as_of": iso(run.data_as_of),
        "scoring_type": st.scoring_type, "matchup_format": st.matchup_format,
        "team": {"team_id": team_id, "name": m.team_names[team_id]},
        "week": {"number": week.number, "start": week.start.isoformat(), "end": week.end.isoformat(),
                 "projected_from": start.isoformat(), "days_played": len([d for d in week.days() if d < start])},
        "projection": {"mean": {k: round(v, 4) for k, v in mine.mean.items()},
                       "sd": {k: round(v ** 0.5, 4) for k, v in mine.var.items()},
                       "games": round(mine.detail["games"], 2), "ranks": ranks},
        "league_week": {str(t): {k: round(p.mean[k], 4) for k in keys} for t, p in proj.items()},
        "opponent": next((v for v in vs_all if v["team_id"] == opp_id), None),
        "vs_all": vs_all,
        "lineup": {"day": next_day.isoformat() if next_day else None,
                   "slots": {str(pid): slot for pid, slot in (daily.get(next_day, {}) if next_day else {}).items()},
                   "expected_starts": {str(k): round(v, 2) for k, v in mine.detail.get("starts", {}).items()}},
        "season": {"record": sr.record if sr else None, "all_play": sr.all_play_record if sr else None,
                   "playoff_pct": sr.playoff_pct if sr else None, "exp_seed": sr.exp_seed if sr else None,
                   "power_rank": sr.power_rank if sr else None},
    }
