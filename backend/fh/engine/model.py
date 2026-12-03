"""A league as pure data, and everything computed from it: lineups, weekly team projections, league strength,
power rankings and playoff odds (brief §6). Team rankings and trade evaluation (§7) both run on this, so a
trade is judged by exactly the same machinery as the standings. No database or network access here.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from .league import LeagueSettings, Week
from .lineup import LineupPlayer, optimize_day, optimize_week
from .matchup import MatchupTable, factors as matchup_table_factors, group_of
from .simulation import SimResult, simulate_season
from .team_strength import (
    COUNTING, TeamWeek, category_value, matchup_odds, power_scores, project_team_week,
)
from .valuation import LOWER_IS_BETTER, PROJ_KEY


@dataclass
class PlayerModel:
    player_id: int
    name: str
    positions: list[str]
    nba_team: str | None
    lineup_value: float  # per-game value under the league's scoring (z-sum or fantasy points)
    value: float  # 12–100 display value under the league's scoring
    z: dict[str, float]  # per-category z-scores (category leagues)
    per_game: dict[str, float]
    sd: dict[str, float]
    availability_rate: float
    injury_status: str
    projected: bool = True
    expected_return: date | None = None  # Out players: the source's projected return date
    sentiment: float = 0.0  # expert sentiment −1..+1 under the league's format (D39); only trade evaluation uses it
    value_ros: float = 0.0  # 12–100 rest-of-season display value (D66)
    games_share: float = 1.0  # credited rest-of-season games ÷ team games left (missed-games history and known absences)
    near_factor: float = 1.0  # next week's production ÷ rest-of-season per game: teammates out or back this week (D67)
    game_status: tuple[date, str] | None = None  # the injury note's word on one named game (D73): out / doubtful / ...
    fp_sd: float | None = None  # lock-in leagues: game-to-game fantasy-point spread under the league's scoring (D75)


@dataclass
class LeagueModel:
    settings: LeagueSettings
    team_ids: list[int]
    team_names: dict[int, str]
    rosters: dict[int, list[int]]  # active players (IR excluded)
    ir: dict[int, list[int]]
    punts: dict[int, list[str]]  # declared punted categories per team
    players: dict[int, PlayerModel]  # every player with a projection, rostered or not
    weeks: list[Week]
    playing: dict[date, set[str]]
    as_of: date  # projections cover games on/after this date
    today: date
    schedule: dict[int, list[tuple[int, int]]]  # week -> matchups
    records: dict[int, dict[str, int]]
    all_play: dict[int, dict[str, int]]
    points_for: dict[int, float]
    completed_weeks: int
    partial: dict[int, dict[str, float]]  # current week: real totals so far per team
    cfg: dict[str, Any]
    acquisition: dict[str, Any] | None = None  # the league's pickup rules (synced leagues), for streaming spots
    opponents: dict[date, dict[str, tuple[str, bool]]] = field(default_factory=dict)  # day -> team -> (opponent, home)
    matchup: MatchupTable | None = None  # pace and defense tables for the opponent adjustment (D72)
    board: dict[int, float] = field(default_factory=dict)  # lock-in leagues: each player's score on the board this week (D75)
    board_locked: set[int] = field(default_factory=set)  # ... and those known to be locked
    board_teams: dict[int, float] = field(default_factory=dict)  # ... and each team's total on the board

    @property
    def cats(self) -> list[str]:
        return [] if self.settings.scoring_type == "points" else list(self.settings.categories)

    @property
    def keys(self) -> list[str]:
        return ["fpts"] if self.settings.scoring_type == "points" else self.cats

    @property
    def weights(self) -> dict[str, float] | None:
        return dict(self.settings.points_weights) if self.settings.scoring_type == "points" else None

    @property
    def each_category(self) -> bool:
        return self.settings.scoring_type != "points" and self.settings.matchup_format == "each_category"

    @property
    def eligibility(self) -> dict[str, list[str]]:
        return self.cfg["lineup"]["eligibility"]

    @property
    def remaining_weeks(self) -> list[Week]:
        return [w for w in self.weeks if w.number <= self.settings.regular_season_weeks and w.end >= self.today]

    @property
    def current_week(self) -> Week | None:
        return next((w for w in self.remaining_weeks if w.start < self.as_of), None)

    def rostered(self) -> set[int]:
        return {p for r in list(self.rosters.values()) + list(self.ir.values()) for p in r}

    def free_agents(self, exclude: set[int] | None = None) -> list[PlayerModel]:
        taken = self.rostered() | (exclude or set())
        # Negative ids are streaming-spot stand-ins (trades), never real free agents.
        return sorted((p for pid, p in self.players.items() if pid > 0 and pid not in taken and p.projected), key=lambda p: -p.lineup_value)


# ---------------------------------------------------------------- lineups & projections

def lineup_availability(m: "LeagueModel", p: "PlayerModel") -> float:
    """Chance a healthy player plays a given game, for lineups, trades and matchups (D53): his track record of missed
    games counts `lineup_track_record_weight` as much (1 = all of it), the same toning-down the Balanced value
    source uses. Current injuries are handled separately, by status and return date."""
    w = float(m.cfg["availability"].get("lineup_track_record_weight", 1.0))
    return 1.0 - w * (1.0 - p.availability_rate)


def lineup_players(m: LeagueModel, roster: list[int], from_day: date, availability: bool = True) -> list[LineupPlayer]:
    """Roster as optimizer inputs. With availability, injuries apply to the next scheduled games (DECISIONS D7)."""
    acfg = m.cfg["availability"]
    out = []
    for pid in roster:
        p = m.players.get(pid)
        if p is None:
            continue
        lp = LineupPlayer(pid, p.positions, p.nba_team, p.lineup_value)
        if not p.projected:
            lp.p_default = 0.0
        elif availability:
            lp.p_default = lineup_availability(m, p)
            # The injury window counts from the projection date, not from the week being projected: an Out player
            # misses his next few games and is then back (DECISIONS D7), in every week we project.
            upcoming = sorted(d for d, teams in m.playing.items() if d >= m.as_of and p.nba_team in teams)
            if p.injury_status == "out":
                # Misses every game before his projected return date; without one, a default stretch (D7). Still
                # listed Out = misses his next game too, even when that date has passed (D73).
                missed = ([d for d in upcoming if d < p.expected_return] if p.expected_return
                          else upcoming[: int(acfg["out_default_games_missed"])])
                for d in missed + upcoming[:1]:
                    lp.p_by_day[d] = 0.0
            elif p.injury_status in acfg and upcoming:
                lp.p_by_day[upcoming[0]] = acfg[p.injury_status]
            # The note names his next game: its word wins for that game ("doubtful for Sunday's game", D73).
            gs = p.game_status
            # A player still listed Out only comes off zero when the note says probable (3 of 3 played; Out with any
            # other note: 0 of 152).
            if (gs and upcoming and gs[0] == upcoming[0] and gs[1] in acfg and p.injury_status != "healthy"
                    and (p.injury_status != "out" or gs[1] == "probable")):
                lp.p_by_day[upcoming[0]] = acfg[gs[1]]
        out.append(lp)
    return out


def actual_totals(m: LeagueModel, roster: list[int], days: list[date], logs: dict[tuple[int, date], dict[str, float]]) -> dict[str, float]:
    """Real stats from the lineup an auto-manager would have set each day (chosen before tip-off from projections,
    no hindsight about who played). A started player who sat out scores nothing (DECISIONS D17)."""
    tot = {k: 0.0 for k in COUNTING}
    started = 0
    if not days:
        tot["_games"] = 0
        return tot
    lps = lineup_players(m, roster, days[0], availability=False)
    for d in days:
        cands = [p for p in lps if p.nba_team in m.playing.get(d, set())]
        for pid in optimize_day(cands, d, m.settings.starting_slots, m.eligibility):
            line = logs.get((pid, d))
            if line and line.get("min", 0) > 0:
                started += 1
                for k in COUNTING:
                    tot[k] += line.get(k, 0.0)
    tot["_games"] = started
    return tot


def scores_from_totals(m: LeagueModel, tot: dict[str, float]) -> dict[str, float]:
    out = {c: category_value(tot, c) for c in m.cats}
    if m.weights:
        out["fpts"] = sum(tot[PROJ_KEY.get(k, k)] * w for k, w in m.weights.items() if PROJ_KEY.get(k, k) in tot)
    out["games"] = tot.get("_games", 0)
    return out


def lockin_plans(m: LeagueModel, roster: list[int], week: Week) -> dict[int, Any]:
    """Each player's lock-in plan for the week (D75): expected locked score, its variance, and the score that's worth
    locking after each remaining game. This week, a score already on the board can still be locked."""
    from .lockin import Game, plan_player
    lc = m.cfg.get("lockin") or {}
    shrink, cv = float(lc.get("sd_shrink", 0.5)), float(lc.get("fallback_cv", 0.35))
    start = max(week.start, m.as_of)
    days = [d for d in week.days() if d >= start]
    before = [d for d in week.days() if d < start]
    near = bool(week is m.current_week or (m.remaining_weeks and week is m.remaining_weeks[0]))
    lps = {lp.player_id: lp for lp in lineup_players(m, roster, start)}
    out = {}
    for pid in roster:
        p, lp = m.players.get(pid), lps.get(pid)
        if p is None or lp is None:
            continue
        games = []
        for d in days:
            if p.nba_team in m.playing.get(d, set()):
                _, mu = game_line(m, pid, 1.0, near, d)
                mu = max(mu or 0.0, 0.0)
                games.append(Game(d, lp.p(d), mu, p.fp_sd if p.fp_sd else cv * mu))
        current = None  # a score he made from a starting slot this week, still lockable (bench games never count)
        if week is m.current_week and pid in m.board and any(p.nba_team in m.playing.get(d, set()) for d in before):
            current = m.board[pid]
        # Lock decisions and expected scores use the league-typical spread for everyone: a player's own past spread
        # didn't change what the lock rule banked (D76). His own spread still sets the variance (matchup odds).
        out[pid] = (plan_player(games, shrink, current, pid in m.board_locked, cv=cv), games)
    return out


def project_week_lockin(m: LeagueModel, roster: list[int], week: Week) -> TeamWeek:
    """A lock-in week: the starting slots go to the players with the best expected locked scores, and the team's
    total is the sum of theirs (D75)."""
    plans = lockin_plans(m, roster, week)
    cands = [LineupPlayer(pid, m.players[pid].positions, m.players[pid].nba_team, pl.value) for pid, (pl, _) in plans.items()]
    chosen = optimize_day(cands, week.start, m.settings.starting_slots, m.eligibility)
    tot = {k: 0.0 for k in COUNTING}
    starts, detail = {}, {}
    mean = var = 0.0
    for pid, (pl, games) in plans.items():
        p = m.players[pid]
        base = sum(p.per_game.get(PROJ_KEY.get(k, k), 0.0) * w for k, w in (m.weights or {}).items())
        nxt = next(((g, t) for g, t in zip(games, pl.thresholds) if g.p > 0), None)
        detail[pid] = {"value": round(pl.value, 2), "sd": round(pl.var ** 0.5, 2), "slot": chosen.get(pid),
                       "current": pl.current, "lock_now": pl.lock_now, "locked": pl.locked, "games_left": len(games),
                       "next": {"date": nxt[0].day.isoformat(), "fpts": round(nxt[0].mu, 2), "p_play": round(nxt[0].p, 3),
                                "lock_at": nxt[1], "opp": opponent_info(m, pid, nxt[0].day)} if nxt and not pl.locked and not pl.lock_now else None}
        if pid not in chosen:
            continue
        mean += pl.value
        var += pl.var
        starts[pid] = pl.value / base if base > 0 else 0.0  # in "games" of his per-game line, so totals add up to the mean
        for k in COUNTING:
            tot[k] += p.per_game.get(k, 0.0) * starts[pid]
    return TeamWeek({"fpts": mean}, {"fpts": var}, {"totals": tot, "starts": starts, "daily": {}, "games": float(len(chosen)),
                                                    "lockin": detail})


def project_week(m: LeagueModel, roster: list[int], week: Week, actual: dict[str, float] | None = None) -> TeamWeek:
    if m.settings.lock_in and m.weights:  # the board already holds this week's scores; `actual` doesn't apply
        return project_week_lockin(m, roster, week)
    start = max(week.start, m.as_of)
    days = [d for d in week.days() if d >= start]
    lu = optimize_week(lineup_players(m, roster, start), days, m.playing, m.settings.starting_slots, m.eligibility,
                       m.settings.weekly_games_limit)
    near = week is m.current_week or (m.remaining_weeks and week is m.remaining_weeks[0])  # teammates' absences this week
    per_game = {pid: ({k: v * p.near_factor for k, v in p.per_game.items()} if near and p.near_factor != 1.0 else p.per_game)
                for pid, p in m.players.items() if pid in lu.starts}
    if near and m.matchup is not None:  # this week's opponents (D72): average factor over the days he starts
        by_id = {lp.player_id: lp for lp in lineup_players(m, roster, start)}
        for pid in list(per_game):
            wsum, acc = 0.0, {}
            for d in days:
                if pid not in lu.daily.get(d, {}) or pid not in by_id:
                    continue
                w = by_id[pid].p(d)
                f = matchup_factors(m, pid, d)
                if w <= 0:
                    continue
                wsum += w
                for k in per_game[pid]:
                    acc[k] = acc.get(k, 0.0) + w * f.get(k, 1.0)
            if wsum > 0:
                per_game[pid] = {k: v * acc.get(k, wsum) / wsum for k, v in per_game[pid].items()}
    sd = {pid: p.sd for pid, p in m.players.items() if pid in lu.starts}
    tw = project_team_week(lu.starts, per_game, sd, m.cats, m.weights)
    tw.detail["starts"] = lu.starts
    tw.detail["daily"] = lu.daily
    if not actual:
        return tw
    # Part of the week is already played: real totals so far + projection for the remaining days.
    proj_tot = tw.detail["totals"]
    tot = {k: proj_tot[k] + actual.get(k, 0.0) for k in COUNTING}
    mean = {c: category_value(tot, c) for c in m.cats}
    var = dict(tw.var)
    for c, a in (("fgp", "fga"), ("ftp", "fta")):
        if c in var and tot[a]:
            var[c] *= (proj_tot[a] / tot[a]) ** 2  # only the unplayed attempts are uncertain
    if m.weights:
        mean["fpts"] = sum(tot[PROJ_KEY.get(k, k)] * w for k, w in m.weights.items() if PROJ_KEY.get(k, k) in tot)
    return TeamWeek(mean, var, {**tw.detail, "totals": tot, "games": tw.detail["games"] + actual.get("_games", 0)})


def project_season(m: LeagueModel, rosters: dict[int, list[int]], teams: list[int] | None = None,
                   base: list[dict[int, TeamWeek]] | None = None) -> list[dict[int, TeamWeek]]:
    """Weekly projections for every remaining week. Only `teams` are recomputed; others are taken from `base`."""
    teams = teams if teams is not None else list(rosters)
    cur = m.current_week
    out = []
    for i, w in enumerate(m.remaining_weeks):
        wk = dict(base[i]) if base else {}
        for t in teams:
            wk[t] = project_week(m, rosters[t], w, m.partial.get(t) if w is cur else None)
        out.append(wk)
    return out


# ---------------------------------------------------------------- strength measures

def share_vs(m: LeagueModel, a: TeamWeek, b: TeamWeek, cats: list[str] | None = None) -> float:
    """A's expected share of the matchup against B: categories won / categories (each-category leagues) or P(win)."""
    cats = cats if cats is not None else m.cats
    o = matchup_odds(a, b, m.settings.scoring_type, cats)
    if m.each_category:
        return o.exp_cat_wins / max(len(cats), 1)
    return o.p_win


def projected_strength(m: LeagueModel, weekly: list[dict[int, TeamWeek]], team: int, cats: list[str] | None = None) -> float:
    shares = [share_vs(m, wk[team], wk[u], cats) for wk in weekly for u in wk if u != team]
    return sum(shares) / len(shares) if shares else 0.5


def category_profile(m: LeagueModel, weekly: list[dict[int, TeamWeek]], team: int) -> dict[str, dict[str, float]]:
    """Per scoring key: average weekly projected value and average P(win it) against every other team."""
    out = {}
    for k in m.keys:
        means = [wk[team].mean[k] for wk in weekly]
        probs = []
        for wk in weekly:
            for u in wk:
                if u != team:
                    probs.append(matchup_odds(wk[team], wk[u], m.settings.scoring_type, [k] if k != "fpts" else []).cat_probs[k])
        out[k] = {"weekly": sum(means) / len(means) if means else 0.0, "p_win": sum(probs) / len(probs) if probs else 0.5}
    return out


def detect_punts(profile: dict[str, dict[str, float]], threshold: float) -> list[str]:
    """Categories a team is effectively conceding: it wins them less than `threshold` of the time against the league."""
    return [k for k, v in profile.items() if k != "fpts" and v["p_win"] < threshold]


def strength_sd(m: LeagueModel) -> dict[str, float]:
    sc = m.cfg["simulation"]
    return {"share": sc["strength_sd_share"], "pct": sc["strength_sd_pct"], "ratio": sc["strength_sd_ratio"]}


def simulate(m: LeagueModel, weekly: list[dict[int, TeamWeek]], sims: int, seed: int) -> SimResult | None:
    if m.settings.scoring_type == "roto" or not weekly:
        return None
    sched = [m.schedule.get(w.number, []) for w in m.remaining_weeks]
    return simulate_season(m.team_ids, m.records, sched, weekly, m.settings.scoring_type, m.cats, m.each_category,
                           m.settings.playoff_teams, sims, seed, dict(m.points_for), strength_sd(m))


def roto_points(season_totals: dict[int, dict[str, float]], cats: list[str]) -> dict[int, float]:
    pts: dict[int, float] = {t: 0.0 for t in season_totals}
    teams = list(season_totals)
    for c in cats:
        vals = {t: category_value(season_totals[t], c) for t in teams}
        for t in teams:
            worse = sum(1 for u in teams if (vals[u] < vals[t] if c not in LOWER_IS_BETTER else vals[u] > vals[t]))
            ties = sum(1 for u in teams if u != t and abs(vals[u] - vals[t]) < 1e-9)
            pts[t] += worse + 1 + 0.5 * ties  # n points for 1st … 1 for last
    return pts


@dataclass
class LeagueStrength:
    weekly: list[dict[int, TeamWeek]]
    projected: dict[int, float]
    sim: SimResult | None
    power: dict[int, dict[str, float]]
    order: list[int]
    extra: dict[str, Any] = field(default_factory=dict)


def league_strength(m: LeagueModel, sims: int, seed: int, roto_actual: dict[int, dict[str, float]] | None = None) -> LeagueStrength:
    weekly = project_season(m, m.rosters)
    if m.settings.scoring_type == "roto":
        season_tot = {t: dict((roto_actual or {}).get(t, {})) for t in m.team_ids}
        for t in m.team_ids:
            for wk in weekly:
                for k, v in wk[t].detail["totals"].items():
                    season_tot[t][k] = season_tot[t].get(k, 0.0) + v
        rp = roto_points(season_tot, m.cats)
        n = len(m.team_ids)
        projected = {t: (rp[t] - len(m.cats)) / (len(m.cats) * max(n - 1, 1)) for t in m.team_ids}
        sim = None
    else:
        projected = {t: projected_strength(m, weekly, t) for t in m.team_ids}
        sim = simulate(m, weekly, sims, seed)
    power = power_scores(m.records, m.all_play, projected, m.cfg["power_rankings"], m.completed_weeks, m.settings.regular_season_weeks)
    order = sorted(m.team_ids, key=lambda t: -power[t]["score"])
    return LeagueStrength(weekly, projected, sim, power, order)


def with_rosters(m: LeagueModel, rosters: dict[int, list[int]]) -> LeagueModel:
    m2 = copy.copy(m)
    m2.rosters = {t: list(r) for t, r in rosters.items()}
    return m2


def matchup_factors(m: LeagueModel, pid: int, d: date) -> dict[str, float]:
    """Per-stat opponent multipliers for one player's game on day `d` (empty = no adjustment)."""
    p = m.players.get(pid)
    opp = m.opponents.get(d, {}).get(p.nba_team) if p and p.nba_team else None
    if not opp:
        return {}
    return matchup_table_factors(m.matchup, p.nba_team, opp[0], group_of(p.positions), m.cfg["projection"].get("matchup", {}))


def opponent_info(m: LeagueModel, pid: int, d: date) -> dict[str, Any] | None:
    """Who he faces on `d`, home or away, and how much the matchup moves his projection (fantasy points, or points)."""
    p = m.players.get(pid)
    opp = m.opponents.get(d, {}).get(p.nba_team) if p and p.nba_team else None
    if not opp:
        return None
    f = matchup_factors(m, pid, d)
    if m.weights:
        base = sum(p.per_game.get(PROJ_KEY.get(k, k), 0.0) * w for k, w in m.weights.items())
        adj = sum(p.per_game.get(PROJ_KEY.get(k, k), 0.0) * w * f.get(PROJ_KEY.get(k, k), 1.0) for k, w in m.weights.items())
        change = adj / base - 1 if base else 0.0
    else:
        change = f.get("pts", 1.0) - 1
    return {"team": opp[0], "home": opp[1], "change": round(change, 3)}


def game_line(m: LeagueModel, pid: int, prob: float, near: bool = True, day: date | None = None) -> tuple[dict[str, float], float | None]:
    """One game's projected line: per-game projection × chance to play (× this week's teammate-minutes factor, × the
    opponent adjustment for that day's game, D72)."""
    p = m.players[pid]
    f = p.near_factor if near else 1.0
    mf = matchup_factors(m, pid, day) if (near and day is not None) else {}
    line = {k: p.per_game.get(k, 0.0) * f * prob * mf.get(k, 1.0) for k in COUNTING}
    fpts = sum(line.get(PROJ_KEY.get(k, k), 0.0) * w for k, w in m.weights.items() if PROJ_KEY.get(k, k) in line) if m.weights else None
    return line, fpts


def next_game(m: LeagueModel, pid: int, days: list[date]) -> dict[str, Any] | None:
    """A player's next game among `days` with his projected line, or None."""
    p = m.players[pid]
    lps = lineup_players(m, [pid], days[0]) if days else []
    for d in days:
        if p.nba_team not in m.playing.get(d, set()):
            continue
        prob = lps[0].p(d) if lps else 0.0
        if prob <= 0:
            continue
        line, fpts = game_line(m, pid, prob, day=d)
        return {"date": d.isoformat(), "p_play": round(prob, 3), "stats": {k: round(v, 2) for k, v in line.items()},
                "fpts": round(fpts, 2) if fpts is not None else None, "opp": opponent_info(m, pid, d)}
    return None


def daily_breakdown(m: LeagueModel, roster: list[int], week: Week) -> list[dict[str, Any]]:
    """The week's remaining days, player by player (D70): who starts in the optimal lineup, his chance to play, and
    his projected line (per-game projection × chance to play; this week's teammate-minutes factor included). The
    days' totals add up to the weekly projection the matchup odds use."""
    start = max(week.start, m.as_of)
    days = [d for d in week.days() if d >= start]
    lps = lineup_players(m, roster, start)
    by_id = {lp.player_id: lp for lp in lps}
    lu = optimize_week(lps, days, m.playing, m.settings.starting_slots, m.eligibility, m.settings.weekly_games_limit)
    near = week is m.current_week or (m.remaining_weeks and week is m.remaining_weeks[0])
    out = []
    for d in days:
        playing = m.playing.get(d, set())
        rows = []
        for pid in roster:
            p = m.players.get(pid)
            if p is None or p.nba_team not in playing:
                continue
            slot = lu.daily.get(d, {}).get(pid)
            prob = by_id[pid].p(d) if pid in by_id else 0.0
            line, fpts = game_line(m, pid, prob, bool(near), d)
            rows.append({"player_id": str(pid), "name": p.name, "nba_team": p.nba_team, "slot": slot, "p_play": round(prob, 3),
                         "injury_status": p.injury_status, "opp": opponent_info(m, pid, d),
                         "stats": {k: round(v, 2) for k, v in line.items()}, "fpts": round(fpts, 2) if fpts is not None else None})
        rows.sort(key=lambda r: (r["slot"] is None, -(r["fpts"] or 0.0)))
        started = [r for r in rows if r["slot"]]
        tot = {k: round(sum(r["stats"][k] for r in started), 2) for k in COUNTING}
        out.append({"date": d.isoformat(), "players": rows, "totals": tot,
                    "fpts": round(sum(r["fpts"] or 0.0 for r in started), 2) if m.weights else None})
    return out
