"""Leagues ↔ engine glue: create leagues and rosters, build the pure LeagueModel from the database, finalize
completed weeks from real box scores, and store team strength / power rankings / playoff odds."""

from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from ..config import load_config
from ..db import (
    FantasyTeam, GameLog, League, Matchup, NbaGame, Player, PlayerProjection, PlayerVariance, ProjectionRun, RosterEntry,
    TeamStrength,
)
from ..engine.bonuses import game_events
from ..engine.league import LeagueSettings, Week, round_robin, season_weeks
from ..engine.model import LeagueModel, PlayerModel, actual_totals, league_strength, scores_from_totals
from ..engine.team_strength import COUNTING, all_play, compare
from ..engine.valuation import value_players
from .recompute import value_inputs

# Box-score columns → the stat keys the team model uses
LOG_TO_STAT = {"pts": "pts", "reb": "reb", "ast": "ast", "stl": "stl", "blk": "blk", "fg3m": "fg3m", "tov": "tov",
               "fgm": "fgm", "fga": "fga", "ftm": "ftm", "fta": "fta"}


def default_settings(cfg: dict[str, Any] | None = None) -> LeagueSettings:
    return LeagueSettings.from_json(dict((cfg or load_config())["league_defaults"]))


def settings_of(league: League) -> LeagueSettings:
    return LeagueSettings.from_json(league.settings)


def latest_run(s: Session) -> ProjectionRun:
    run = s.scalar(select(ProjectionRun).where(ProjectionRun.kind == "current").order_by(ProjectionRun.run_id.desc()).limit(1))
    if run is None:
        raise RuntimeError("no projections yet")
    return run


# ---------------------------------------------------------------- calendar & logs

def games_share(v, pp) -> float:  # noqa: ANN001
    """Credited rest-of-season games (value source) ÷ team games left (D66): 1 for a healthy everyday player."""
    if not v or not pp:
        return 0.0
    rate = pp.availability_rate or 1.0
    team_left = pp.expected_games / rate + (pp.games_out or 0)
    credited = float((v.explain or {}).get("expected_games", pp.expected_games))
    return max(0.0, min(1.0, credited / team_left)) if team_left > 0 else 0.0


def league_calendar(s: Session, league: League) -> tuple[list[Week], dict[date, set[str]]]:
    """The league's weeks: synced leagues use the platform's own matchup periods (some span two calendar weeks)."""
    weeks, playing = calendar(s, league.season)
    ext = league.external or {}
    if ext.get("week_dates"):
        weeks = [Week(int(n), date.fromisoformat(a), date.fromisoformat(b))
                 for n, (a, b) in sorted(ext["week_dates"].items(), key=lambda kv: int(kv[0]))]
    return weeks, playing


def league_positions(league: League) -> dict[int, list[str]]:
    """A synced league's own position eligibility (its platform's), when the platform gives one (Sleeper)."""
    return {int(k): list(v) for k, v in ((league.external or {}).get("positions") or {}).items() if v}


def calendar(s: Session, season: str) -> tuple[list[Week], dict[date, set[str]]]:
    games = list(s.scalars(select(NbaGame).where(NbaGame.season == season, NbaGame.status != "postponed")))
    if not games:
        raise RuntimeError("no schedule loaded")
    playing: dict[date, set[str]] = defaultdict(set)
    for g in games:
        playing[g.game_date] |= {g.home_team_id, g.away_team_id}
    from .schedule_fill import tbd_games  # games the NBA hasn't scheduled yet, as estimates (D49)
    for d, t in tbd_games(s, season):
        playing[d].add(t)
    return season_weeks(min(g.game_date for g in games), max(g.game_date for g in games)), dict(playing)


def opponents_by_day(s: Session, season: str) -> dict[date, dict[str, tuple[str, bool]]]:
    """Day -> NBA team -> (opponent, home?) from the schedule (D72)."""
    out: dict[date, dict[str, tuple[str, bool]]] = defaultdict(dict)
    for g in s.scalars(select(NbaGame).where(NbaGame.season == season, NbaGame.status != "postponed")):
        out[g.game_date][g.home_team_id] = (g.away_team_id, True)
        out[g.game_date][g.away_team_id] = (g.home_team_id, False)
    return dict(out)


def note_game_status(s: Session, player_ids: list[int]) -> dict[int, tuple[date, str]]:
    """Each player's latest injury note, read for a named game and its status (D73)."""
    from zoneinfo import ZoneInfo
    from ..db import InjuryReport
    from .injury_notes import game_status
    if not player_ids:
        return {}
    latest: dict[int, InjuryReport] = {}
    for r in s.scalars(select(InjuryReport).where(InjuryReport.player_id.in_(player_ids)).order_by(InjuryReport.report_time)):
        latest[r.player_id] = r
    et = ZoneInfo("America/New_York")
    out = {}
    for pid, r in latest.items():
        t = r.report_time if r.report_time.tzinfo else r.report_time.replace(tzinfo=ZoneInfo("UTC"))
        gs = game_status(r.description, t.astimezone(et).date())
        if gs:
            out[pid] = gs
    return out


_MATCHUP_CACHE: dict[tuple[str, date, int], Any] = {}


def matchup_table(s: Session, season: str, as_of: date):
    """Pace and defense tables from this season's finished games before `as_of` (D72), cached until new games land."""
    from ..engine.matchup import Line, build_table, group_of
    from ..db import GameLog, Player
    n = s.scalar(select(func.count()).select_from(GameLog).join(NbaGame, NbaGame.game_id == GameLog.game_id)
                 .where(NbaGame.season == season, NbaGame.game_date < as_of, GameLog.is_final.is_(True))) or 0
    key = (season, as_of, int(n))
    if key in _MATCHUP_CACHE:
        return _MATCHUP_CACHE[key]
    rows = s.execute(select(GameLog, Player.positions).join(NbaGame, NbaGame.game_id == GameLog.game_id)
                     .join(Player, Player.player_id == GameLog.player_id)
                     .where(NbaGame.season == season, NbaGame.game_date < as_of, GameLog.is_final.is_(True),
                            GameLog.minutes > 0, GameLog.team_id.is_not(None))).all()
    lines = [Line(gl.game_id, gl.team_id, gl.minutes,
                  {k: float(getattr(gl, k) or 0) for k in ("pts", "reb", "ast", "stl", "blk", "fg3m", "tov", "fga", "fta", "oreb")},
                  group_of(pos)) for gl, pos in rows]
    t = build_table(lines)
    _MATCHUP_CACHE.clear()  # keep one
    _MATCHUP_CACHE[key] = t
    return t


def daily_logs(s: Session, player_ids: set[int], start: date, end: date) -> dict[tuple[int, date], dict[str, float]]:
    if start > end or not player_ids:
        return {}
    q = (select(GameLog, NbaGame.game_date).join(NbaGame, NbaGame.game_id == GameLog.game_id)
         .where(GameLog.player_id.in_(player_ids), NbaGame.game_date >= start, NbaGame.game_date <= end, GameLog.is_final.is_(True)))
    out = {}
    for gl, d in s.execute(q):
        line = {LOG_TO_STAT[k]: float(getattr(gl, k)) for k in LOG_TO_STAT}
        out[(gl.player_id, d)] = line | game_events(line) | {"min": gl.minutes}  # bonus events too (D75)
    return out


def fp_spreads(s: Session, season: str, weights: dict[str, float], as_of: date, cfg: dict[str, Any]) -> dict[int, float]:
    """Lock-in leagues (D75): each player's game-to-game fantasy-point spread under the league's scoring, from his
    last `recent_games` games, blended with the typical spread (fallback_cv × his mean) worth `sd_prior_games`."""
    import math
    from ..engine.valuation import PROJ_KEY
    lc = cfg.get("lockin") or {}
    n_recent, k, cv = int(lc.get("recent_games", 30)), float(lc.get("sd_prior_games", 10)), float(lc.get("fallback_cv", 0.35))
    q = (select(GameLog, NbaGame.game_date).join(NbaGame, NbaGame.game_id == GameLog.game_id)
         .where(NbaGame.season == season, NbaGame.game_date < as_of, GameLog.is_final.is_(True), GameLog.minutes > 0)
         .order_by(NbaGame.game_date))
    games: dict[int, list[float]] = defaultdict(list)
    for gl, _ in s.execute(q):
        line = {LOG_TO_STAT[c]: float(getattr(gl, c)) for c in LOG_TO_STAT}
        line |= game_events(line)
        games[gl.player_id].append(sum(line.get(PROJ_KEY.get(c, c), 0.0) * w for c, w in weights.items()))
    out = {}
    for pid, xs in games.items():
        xs = xs[-n_recent:]
        n = len(xs)
        if n < 2:
            continue
        mu = sum(xs) / n
        own = sum((x - mu) ** 2 for x in xs) / (n - 1)
        out[pid] = math.sqrt(((n - 1) * own + k * (cv * max(mu, 0.0)) ** 2) / (n - 1 + k))
    return out


# ---------------------------------------------------------------- creating leagues & rosters

def create_league(s: Session, name: str, settings: LeagueSettings, team_names: list[str], rosters: list[list[int]] | None = None,
                  is_sample: bool = False) -> League:
    errs = settings.validate()
    if len(team_names) != settings.num_teams:
        errs.append(f"{len(team_names)} team names for a {settings.num_teams}-team league")
    if errs:
        raise ValueError("; ".join(errs))
    league = League(name=name, settings=settings.to_json(), season=load_config()["season"]["current"], is_sample=is_sample)
    s.add(league)
    s.flush()
    teams = []
    for n in team_names:
        t = FantasyTeam(league_id=league.league_id, name=n)
        s.add(t)
        teams.append(t)
    s.flush()
    for t, ids in zip(teams, rosters or [[] for _ in teams]):
        for pid in ids:
            add_player(s, league, t, pid)
    for week_no, pairs in enumerate(round_robin([t.fantasy_team_id for t in teams], settings.regular_season_weeks), start=1):
        for a, b in pairs:
            s.add(Matchup(league_id=league.league_id, week=week_no, team_a=a, team_b=b))
    s.flush()
    return league


def add_player(s: Session, league: League, team: FantasyTeam, player_id: int, slot: str = "BENCH") -> RosterEntry:
    if s.get(Player, player_id) is None:
        raise ValueError(f"unknown player {player_id}")
    taken = s.scalar(select(RosterEntry).where(RosterEntry.league_id == league.league_id, RosterEntry.player_id == player_id))
    if taken:
        raise ValueError(f"player {player_id} is already on team {taken.fantasy_team_id} in this league")
    count = s.scalar(select(func.count()).select_from(RosterEntry).where(RosterEntry.fantasy_team_id == team.fantasy_team_id,
                                                                          RosterEntry.slot != "IR")) or 0
    if slot != "IR" and count >= settings_of(league).roster_size:
        raise ValueError(f"roster is full ({settings_of(league).roster_size} active spots)")
    e = RosterEntry(fantasy_team_id=team.fantasy_team_id, player_id=player_id, league_id=league.league_id, slot=slot)
    s.add(e)
    s.flush()
    return e


def drop_player(s: Session, team: FantasyTeam, player_id: int) -> None:
    e = s.get(RosterEntry, (team.fantasy_team_id, player_id))
    if e is None:
        raise ValueError("player is not on this team")
    s.delete(e)
    s.flush()


def delete_league(s: Session, league: League) -> None:
    """Remove a league and everything stored with it (teams, rosters, results, trades, stored platform cookies)."""

    from ..db import (FantasyTeam, LeagueTransaction, Matchup, Notification, RosterEntry, TeamStrength, Trade, TradeAuditLog,
                      TradeItem, TradeVote)
    lid = league.league_id
    trade_ids = select(Trade.trade_id).where(Trade.league_id == lid)
    for model in (TradeItem, TradeAuditLog, TradeVote):
        s.execute(delete(model).where(model.trade_id.in_(trade_ids)))
    for model in (Notification, Trade, TeamStrength, LeagueTransaction, Matchup, RosterEntry, FantasyTeam):
        s.execute(delete(model).where(model.league_id == lid))
    s.delete(league)
    s.flush()


# ---------------------------------------------------------------- building the model

def load_model(s: Session, league: League, today: date, run: ProjectionRun | None = None, finalize: bool = True,
               settings: LeagueSettings | None = None) -> LeagueModel:
    """`settings` overrides the league's own (used for the sample league, which follows the viewer's scoring)."""
    cfg = load_config()
    run = run or latest_run(s)
    settings = settings or settings_of(league)
    teams = list(s.scalars(select(FantasyTeam).where(FantasyTeam.league_id == league.league_id).order_by(FantasyTeam.fantasy_team_id)))
    team_ids = [t.fantasy_team_id for t in teams]
    rosters: dict[int, list[int]] = {t: [] for t in team_ids}
    ir: dict[int, list[int]] = {t: [] for t in team_ids}
    for e in s.scalars(select(RosterEntry).where(RosterEntry.league_id == league.league_id)):
        (ir if e.slot == "IR" else rosters)[e.fantasy_team_id].append(e.player_id)

    projections = {pp.player_id: pp for pp in s.scalars(select(PlayerProjection).where(PlayerProjection.run_id == run.run_id))}
    sds = {v.player_id: v.sd for v in s.scalars(select(PlayerVariance).where(PlayerVariance.run_id == run.run_id))}
    valued, _ = value_players(value_inputs(s, run.run_id, run.as_of_date), settings.valuation_settings(), cfg)
    vmap = {v.player_id: v for v in valued}
    floor = min((v.value_per_game for v in valued), default=0.0) - 1.0  # unranked players start last
    rostered = {p for r in list(rosters.values()) + list(ir.values()) for p in r}
    wanted = set(projections) | rostered
    people = {p.player_id: p for p in s.scalars(select(Player).where(Player.player_id.in_(wanted)))}
    league_pos = league_positions(league)  # the platform's eligibility, not ours
    players: dict[int, PlayerModel] = {}
    for pid in wanted:
        p, pp, v = people.get(pid), projections.get(pid), vmap.get(pid)
        if p is None or (pp is None and pid not in rostered):
            continue
        players[pid] = PlayerModel(
            player_id=pid, name=p.full_name, positions=league_pos.get(pid) or p.eligible, nba_team=p.nba_team_id,
            lineup_value=v.value_per_game if v else floor, value=v.value if v else 12.0, z=v.z if v else {},
            per_game={k: pp.per_game.get(k, 0.0) for k in COUNTING} if pp else {k: 0.0 for k in COUNTING},
            sd=sds.get(pid, {}), availability_rate=pp.availability_rate if pp else 0.0,
            injury_status=pp.injury_status if pp else "out", projected=pp is not None and v is not None,
            expected_return=pp.expected_return if pp else None,
            value_ros=v.value_total_display if v else 12.0,
            games_share=games_share(v, pp),
            near_factor=float(((pp.detail or {}).get("teammates") or {}).get("near_factor", 1.0)) if pp else 1.0,
            sentiment=v.explain.get("sentiment", {}).get("score", 0.0) if v else 0.0,
        )

    weeks, playing = league_calendar(s, league)
    schedule: dict[int, list[tuple[int, int]]] = defaultdict(list)
    for mt in s.scalars(select(Matchup).where(Matchup.league_id == league.league_id)):
        schedule[mt.week].append((mt.team_a, mt.team_b))
    m = LeagueModel(
        settings=settings, team_ids=team_ids, team_names={t.fantasy_team_id: t.name for t in teams}, rosters=rosters, ir=ir,
        punts={t.fantasy_team_id: list(t.punted_categories or []) for t in teams}, players=players, weeks=weeks,
        playing=playing, as_of=run.as_of_date, today=today, schedule=dict(schedule),
        records={t: {"w": 0, "l": 0, "t": 0} for t in team_ids}, all_play={t: {"w": 0, "l": 0, "t": 0} for t in team_ids},
        points_for={t: 0.0 for t in team_ids}, completed_weeks=0, partial={}, cfg=cfg,
        acquisition=(league.external or {}).get("acquisition"),
    )
    m.opponents = opponents_by_day(s, league.season)
    for pid, gs in note_game_status(s, [pid for pid, p in m.players.items() if p.injury_status != "healthy"]).items():
        m.players[pid].game_status = gs
    m.matchup = matchup_table(s, league.season, run.as_of_date)
    if settings.lock_in and settings.scoring_type == "points":  # D75
        for pid, sd in fp_spreads(s, league.season, dict(settings.points_weights), run.as_of_date, cfg).items():
            if pid in m.players:
                m.players[pid].fp_sd = sd
        cur_w = m.current_week
        board = (league.external or {}).get("board") or {}
        if cur_w and int(board.get("week") or 0) == cur_w.number:  # the platform's scores for this week, synced
            m.board = {int(k): float(v) for k, v in (board.get("scores") or {}).items()}
            m.board_locked = {int(k) for k in board.get("locked") or []}
            m.board_teams = {int(k): float(v) for k, v in (board.get("team_points") or {}).items()}
    if finalize:
        finalize_weeks(s, league, m)
    fill_results(s, league, m)
    cur = m.current_week
    if cur:
        played = [d for d in cur.days() if d < m.as_of]
        if played:
            logs = daily_logs(s, m.rostered(), played[0], played[-1])
            m.partial = {t: actual_totals(m, rosters[t], played, logs) for t in team_ids}
    return m


def finalize_weeks(s: Session, league: League, m: LeagueModel) -> int:
    """Score every completed regular-season week that has no result yet."""
    if league.external:  # synced leagues take their results from the platform
        return 0
    done = 0
    for w in m.weeks:
        if w.number > m.settings.regular_season_weeks or w.end >= m.today:
            continue
        matchups = list(s.scalars(select(Matchup).where(Matchup.league_id == league.league_id, Matchup.week == w.number)))
        # Results store each team's raw weekly totals too, so records can be re-scored under other settings
        # (older results without them are recomputed).
        if not matchups or all(x.result and "all_totals" in x.result for x in matchups):
            continue
        logs = daily_logs(s, m.rostered(), w.start, w.end)
        totals = {t: actual_totals(m, m.rosters[t], w.days(), logs) for t in m.team_ids}
        scores = {t: scores_from_totals(m, totals[t]) for t in m.team_ids}
        for x in matchups:
            res = compare(scores[x.team_a], scores[x.team_b], m.settings.scoring_type, m.cats, m.each_category)
            x.result = {"a": scores[x.team_a], "b": scores[x.team_b], "a_wins": res["a"], "b_wins": res["b"], "ties": res["t"],
                        "all_scores": {str(k): v for k, v in scores.items()},
                        "all_totals": {str(k): v for k, v in totals.items()}}
        done += 1
    s.flush()
    return done


def fill_results(s: Session, league: League, m: LeagueModel) -> None:
    """Records, points-for and all-play from completed weeks, scored under the model's settings (which may differ
    from the stored results' when the sample league follows the viewer's scoring)."""
    done_weeks = [w for w in m.weeks if w.number <= m.settings.regular_season_weeks and w.end < m.today]
    m.completed_weeks = len(done_weeks)
    for w in done_weeks:
        week_scores: dict[int, dict[str, float]] = {}
        for x in s.scalars(select(Matchup).where(Matchup.league_id == league.league_id, Matchup.week == w.number)):
            if not x.result:
                continue
            if "all_totals" in x.result:
                week_scores = {int(k): scores_from_totals(m, v) for k, v in x.result["all_totals"].items()}
                sa, sb = week_scores[x.team_a], week_scores[x.team_b]
                res = compare(sa, sb, m.settings.scoring_type, m.cats, m.each_category)
                result = {"a": sa, "b": sb, "a_wins": res["a"], "b_wins": res["b"], "ties": res["t"]}
            else:
                result = x.result
                week_scores = {int(k): v for k, v in x.result.get("all_scores", {}).items()}
            for side, tid, mine, theirs in (("a", x.team_a, "a_wins", "b_wins"), ("b", x.team_b, "b_wins", "a_wins")):
                m.records[tid]["w"] += result[mine]
                m.records[tid]["l"] += result[theirs]
                m.records[tid]["t"] += result["ties"]
                m.points_for[tid] += result[side].get("fpts", result[mine])
        if week_scores and m.settings.scoring_type != "roto":
            for t, r in all_play(week_scores, m.settings.scoring_type, m.cats, m.each_category).items():
                for k in r:
                    m.all_play[t][k] += r[k]


def roto_actual(s: Session, m: LeagueModel) -> dict[int, dict[str, float]]:
    """Real season totals from opening night up to the current week (rotisserie standings)."""
    cur = m.current_week
    played = [d for w in m.weeks for d in w.days() if d < (cur.start if cur else m.as_of)]
    if not played:
        return {}
    logs = daily_logs(s, m.rostered(), played[0], played[-1])
    out = {}
    for t in m.team_ids:
        tot = actual_totals(m, m.rosters[t], played, logs)
        out[t] = {k: v for k, v in tot.items() if k in COUNTING}
    return out


# ---------------------------------------------------------------- team strength (the nightly job)

def compute_team_strength(s: Session, league: League, today: date, sims: int | None = None) -> dict[str, Any]:
    cfg = load_config()
    run = latest_run(s)
    m = load_model(s, league, today, run)
    ls = league_strength(m, sims or cfg["simulation"]["sims"], cfg["simulation"]["seed"],
                         roto_actual(s, m) if m.settings.scoring_type == "roto" else None)
    s.execute(delete(TeamStrength).where(TeamStrength.run_id == run.run_id, TeamStrength.league_id == league.league_id))
    this_week = ls.weekly[0] if ls.weekly else {}
    for rank, t in enumerate(ls.order, start=1):
        tw = this_week.get(t)
        exp_vs = ls.projected[t] * (len(m.cats) if m.each_category else 1)
        s.add(TeamStrength(
            run_id=run.run_id, fantasy_team_id=t, league_id=league.league_id,
            weekly_proj={"week": m.remaining_weeks[0].number if m.remaining_weeks else None, "mean": tw.mean if tw else {},
                         "sd": {k: v ** 0.5 for k, v in tw.var.items()} if tw else {}, "games": tw.detail.get("games") if tw else 0},
            exp_cat_wins_vs_league=round(exp_vs, 4),
            playoff_pct=ls.sim.playoff_pct[t] if ls.sim else None,
            exp_seed=ls.sim.exp_seed[t] if ls.sim else None,
            exp_final_wins=ls.sim.exp_final_wins[t] if ls.sim else None,
            all_play_record=m.all_play[t], record=m.records[t],
            power_score=round(ls.power[t]["score"], 4), power_rank=rank,
            detail={"power": ls.power[t], "seed_dist": ls.sim.seed_dist[t] if ls.sim else None, "points_for": m.points_for.get(t, 0.0)},
        ))
    s.flush()
    return {"league_id": league.league_id, "completed_weeks": m.completed_weeks, "remaining_weeks": len(m.remaining_weeks),
            "sims": ls.sim.sims if ls.sim else 0, "run_id": run.run_id}


def recompute_all_leagues(s: Session, today: date) -> list[dict[str, Any]]:
    return [compute_team_strength(s, lg, today) for lg in s.scalars(select(League))]
