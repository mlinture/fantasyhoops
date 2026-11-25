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
                # Misses every game before his projected return date; without one, a default stretch (D7).
                missed = ([d for d in upcoming if d < p.expected_return] if p.expected_return
                          else upcoming[: int(acfg["out_default_games_missed"])])
                for d in missed:
                    lp.p_by_day[d] = 0.0
            elif p.injury_status in acfg and upcoming:
                lp.p_by_day[upcoming[0]] = acfg[p.injury_status]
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


def project_week(m: LeagueModel, roster: list[int], week: Week, actual: dict[str, float] | None = None) -> TeamWeek:
    start = max(week.start, m.as_of)
    days = [d for d in week.days() if d >= start]
    lu = optimize_week(lineup_players(m, roster, start), days, m.playing, m.settings.starting_slots, m.eligibility,
                       m.settings.weekly_games_limit)
    per_game = {pid: p.per_game for pid, p in m.players.items() if pid in lu.starts}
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
