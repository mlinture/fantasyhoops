"""Database ↔ engine glue: build engine inputs, run projections, store versioned outputs (brief §3, §8)."""

from __future__ import annotations

import statistics
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import config_hash, load_config
from ..db import (
    STAT_COLUMNS, GameLog, HistoricalSeasonLine, IngestionRun, NbaGame, Player, PlayerAvailability, PlayerProjection,
    PlayerValue, PlayerVariance, ProjectionRun,
)
from ..engine.projections import Baseline, GameLine, PriorSeason, ProjectionInput, build_baseline, game_sd, pool_cv, project
from ..engine.valuation import NINE_CAT, PlayerInput, ValuationSettings, age_at, value_players
from ..sources.espn import EASTERN
from .jobs import job_run

DEFAULT_LEAGUE_ID = "default"  # standard 12-team 9-cat redraft (brief §5.6)


def data_as_of(s: Session) -> datetime:
    """When our underlying data was last refreshed: the latest successful box-score or injury ingestion."""
    t = s.scalar(select(func.max(IngestionRun.finished_at)).where(
        IngestionRun.job.in_(("finalize_game", "poll_live_games", "sync_injuries", "sync_players_rosters")), IngestionRun.status == "ok"))
    if t is None:
        return datetime.now(timezone.utc)
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def team_played_dates(s: Session, season: str, as_of: date) -> dict[str, list[date]]:
    """Each team's completed game dates before as_of (absences are team games a player has no line for)."""
    out: dict[str, list[date]] = defaultdict(list)
    for g in s.scalars(select(NbaGame).where(NbaGame.season == season, NbaGame.status == "final", NbaGame.game_date < as_of)):
        out[g.home_team_id].append(g.game_date)
        out[g.away_team_id].append(g.game_date)
    return {t: sorted(ds) for t, ds in out.items()}


def season_lines(s: Session, season: str, before: date | None = None) -> dict[int, list[GameLine]]:
    """Every player's game lines (minutes > 0), with starter flag and his team's totals that game (usage rate)."""
    q = (select(GameLog, NbaGame.game_date).join(NbaGame, NbaGame.game_id == GameLog.game_id)
         .where(NbaGame.season == season, GameLog.is_final.is_(True), GameLog.minutes > 0))
    if before is not None:
        q = q.where(NbaGame.game_date < before)
    rows = list(s.execute(q))
    team_tot: dict[tuple[int, str], list[float]] = defaultdict(lambda: [0.0, 0.0])
    for gl, _ in rows:
        if gl.team_id:
            t = team_tot[(gl.game_id, gl.team_id)]
            t[0] += gl.fga + 0.44 * gl.fta + gl.tov
            t[1] += gl.minutes
    logs: dict[int, list[GameLine]] = defaultdict(list)
    for gl, gdate in rows:
        tt = team_tot.get((gl.game_id, gl.team_id)) if gl.team_id else None
        logs[gl.player_id].append(GameLine(gdate, gl.minutes, {k: float(getattr(gl, k)) for k in STAT_COLUMNS}, gl.starter,
                                           tt[0] if tt else None, tt[1] if tt else None, gl.team_id))
    for ls in logs.values():
        ls.sort(key=lambda g: g.game_date)
    return logs


def team_game_counts(s: Session, season: str, as_of: date) -> tuple[dict[str, int], dict[str, int], dict[str, list[date]]]:
    played: dict[str, int] = defaultdict(int)
    remaining: dict[str, int] = defaultdict(int)
    remaining_dates: dict[str, list[date]] = defaultdict(list)
    for g in s.scalars(select(NbaGame).where(NbaGame.season == season, NbaGame.status != "postponed")):
        bucket = played if (g.game_date < as_of and g.status == "final") else remaining if g.game_date >= as_of else None
        if bucket is not None:
            bucket[g.home_team_id] += 1
            bucket[g.away_team_id] += 1
        if g.game_date >= as_of:
            remaining_dates[g.home_team_id].append(g.game_date)
            remaining_dates[g.away_team_id].append(g.game_date)
    from .schedule_fill import tbd_games  # games the NBA hasn't scheduled yet, as estimates (D49)
    for d, t in tbd_games(s, season):
        if d >= as_of:
            remaining[t] += 1
            remaining_dates[t].append(d)
    return played, remaining, remaining_dates


def build_inputs(s: Session, as_of: date, current: bool, cfg: dict[str, Any]) -> tuple[list[ProjectionInput], Baseline]:
    season, prior_season = cfg["season"]["current"], cfg["season"]["prior"]
    played, remaining, remaining_dates = team_game_counts(s, season, as_of)
    typical_played = int(statistics.median(played.values())) if played else 0
    typical_remaining = int(statistics.median(remaining.values())) if remaining else 0

    logs = season_lines(s, season, before=as_of)
    team_dates = team_played_dates(s, season, as_of)

    from .priors import career_priors
    priors: dict[int, PriorSeason] = career_priors(s, season, cfg)

    pc = cfg["projection"]["no_prior"]
    baseline = build_baseline(list(priors.values()), pc["baseline_min_minutes"], pc["minutes_per_game"])

    status: dict[int, str] = {}
    returns: dict[int, date | None] = {}
    if current:  # injury snapshots only exist from when we started collecting; history runs assume healthy
        for av in s.scalars(select(PlayerAvailability)):
            # Manual overrides win. "season" / "retired" = out until next season (D61); any other override has no return
            # date and falls back to the default Out stretch.
            mo = av.manual_override
            if mo in ("season", "retired"):
                from .injury_notes import season_over_date
                status[av.player_id], returns[av.player_id] = "out", season_over_date(season)
            else:
                status[av.player_id] = mo or av.current_status
                returns[av.player_id] = None if mo else av.expected_return

    inputs = []
    for p in s.scalars(select(Player)):
        if p.player_id not in logs and p.player_id not in priors:
            continue
        if current and p.status != "active" and p.player_id not in logs:
            continue  # not on a roster and hasn't played this season
        team = p.nba_team_id
        inputs.append(ProjectionInput(
            player_id=p.player_id,
            logs=logs.get(p.player_id, []),
            prior=priors.get(p.player_id),
            injury_status=status.get(p.player_id, "healthy"),
            team_games_played=played.get(team, typical_played) if team else typical_played,
            team_games_remaining=remaining.get(team, typical_remaining) if team else typical_remaining,
            expected_return=returns.get(p.player_id),
            remaining_game_dates=sorted(remaining_dates.get(team, [])) if team else None,
            team_dates=team_dates.get(team) if team else None,
        ))
    return inputs, baseline


def run_projections(s: Session, as_of: date, kind: str, trigger: str, cfg: dict[str, Any] | None = None) -> int:
    cfg = cfg or load_config()
    inputs, baseline = build_inputs(s, as_of, kind == "current", cfg)
    run = ProjectionRun(data_as_of=data_as_of(s) if kind == "current" else datetime.combine(as_of, datetime.min.time(), tzinfo=timezone.utc),
                        as_of_date=as_of, kind=kind, config_hash=config_hash(cfg), trigger=trigger)
    s.add(run)
    s.flush()
    vc = cfg["variance"]
    cv = pool_cv([inp.logs for inp in inputs], vc["min_games"])
    for inp in inputs:
        pr = project(inp, baseline, cfg)
        s.add(PlayerProjection(run_id=run.run_id, player_id=pr.player_id, per_game=pr.per_game, expected_games=pr.expected_games,
                               rest_of_season=pr.rest_of_season, availability_rate=pr.availability_rate, p_plays=pr.p_plays,
                               injury_status=pr.injury_status, games_played=pr.games_played,
                               expected_return=pr.expected_return, games_out=pr.games_out, missed_share=pr.missed_share,
                               detail={k: v for k, v in pr.detail.items() if k in ("minutes", "usage")}))
        if kind == "current":  # variance feeds head-to-head odds, which only use the current run
            s.add(PlayerVariance(run_id=run.run_id, player_id=pr.player_id, sd=game_sd(inp.logs, pr.per_game, cv, vc["shrink_games"])))
    s.flush()
    return run.run_id


def value_inputs(s: Session, run_id: int, on: date) -> list[PlayerInput]:
    from .sentiment import player_sentiment
    rows = s.execute(select(PlayerProjection, Player).join(Player, Player.player_id == PlayerProjection.player_id)
                     .where(PlayerProjection.run_id == run_id))
    sent = player_sentiment(s, on)
    from ..db import PlayerAvailability
    # Only for today's values: weekly history before the news stays as it was.
    long_term = {} if on < eastern_today() - timedelta(days=1) else {
        av.player_id: ("career" if av.manual_override == "retired" else "season" if av.manual_override == "season" else av.long_term)
        for av in s.scalars(select(PlayerAvailability))}
    return [
        PlayerInput(player_id=pp.player_id, age=age_at(p.birthdate, on), positions=p.eligible, per_game=pp.per_game,
                    expected_games=pp.expected_games, availability_rate=pp.availability_rate, injury_status=pp.injury_status,
                    missed_share=pp.missed_share, sentiment=sent.get(pp.player_id),
                    long_term=long_term.get(pp.player_id))
        for pp, p in rows
    ]


def store_default_values(s: Session, run_id: int, on: date, cfg: dict[str, Any]) -> dict[str, Any]:
    valued, meta = value_players(value_inputs(s, run_id, on), ValuationSettings(cats=NINE_CAT), cfg)
    for v in valued:
        s.add(PlayerValue(run_id=run_id, league_id=DEFAULT_LEAGUE_ID, player_id=v.player_id, value=v.value,
                          value_total=v.value_total, value_per_game=v.value_per_game, vorp_total=v.vorp_total,
                          vorp_per_game=v.vorp_per_game, z_by_cat=v.z, rank_total=v.rank_total, rank_per_game=v.rank_per_game))
    return meta


def checkpoint_dates(season_start: date, today: date, weeks: int = 8) -> list[date]:
    """Weekly 'as of' dates for value history, oldest first, starting a week into the season."""
    out = [today - timedelta(days=7 * k) for k in range(weeks, 0, -1)]
    return [d for d in out if d >= season_start + timedelta(days=7)]


def eastern_today() -> date:
    """NBA game dates are US Eastern; every as-of date uses the same calendar."""
    return datetime.now(EASTERN).date()


def nightly_recompute(s: Session, today: date | None = None, trigger: str = "nightly") -> dict[str, Any]:
    cfg = load_config()
    today = today or eastern_today()
    with job_run(s, "nightly_recompute", None) as run:
        start = s.scalar(select(func.min(NbaGame.game_date)).where(NbaGame.season == cfg["season"]["current"]))
        if start is None:
            raise RuntimeError("no schedule loaded; run sync_schedule first")
        h = config_hash(cfg)
        made = 0
        for d in checkpoint_dates(start, today):
            # Finished weeks don't change, so a checkpoint is computed once per config version.
            exists = s.scalar(select(ProjectionRun.run_id).where(ProjectionRun.kind == "checkpoint", ProjectionRun.as_of_date == d,
                                                                ProjectionRun.config_hash == h))
            if not exists:
                run_projections(s, d, "checkpoint", trigger, cfg)
                made += 1
        run_id = run_projections(s, today, "current", trigger, cfg)
        meta = store_default_values(s, run_id, today, cfg)
        run.rows = meta.get("ranked", 0)
        if not run.rows:
            raise RuntimeError("recompute ranked no players")
        # Phase 3: team strength, power rankings and playoff odds for every league, on the new run.
        from .leagues import recompute_all_leagues  # local import: leagues imports this module
        leagues = recompute_all_leagues(s, today)
        return {"run_id": run_id, "checkpoints_added": made, **meta, "leagues": leagues}


def incremental_recompute(s: Session, trigger: str, today: date | None = None) -> dict[str, Any]:
    """Event-driven recompute (brief §3): a new current projection run, default values and every league's team
    strength. No history checkpoints (those only change nightly). A full re-projection takes a few seconds at this
    scale, so it's used instead of a per-player partial update (DECISIONS D27); it is idempotent."""
    cfg = load_config()
    today = today or eastern_today()
    with job_run(s, "incremental_recompute", None) as run:
        run_id = run_projections(s, today, "current", trigger, cfg)
        meta = store_default_values(s, run_id, today, cfg)
        from .leagues import recompute_all_leagues
        leagues = recompute_all_leagues(s, today)
        run.rows = meta.get("ranked", 0)
        return {"run_id": run_id, "leagues": len(leagues)}
