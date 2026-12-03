"""Rest-of-season projections (brief §5.2). Pure functions: data in, data out.

per-minute rate × projected minutes, where each rate is a shrinkage blend of this season and a prior
(last season, or a pool baseline for players without one), nudged toward recent form.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any

# Per-minute counting stats we project. Makes are derived from attempts × projected percentage.
RATE_STATS = ("pts", "reb", "ast", "stl", "blk", "fg3m", "tov", "fga", "fta", "fg3a", "oreb", "dreb")
COUNTING_OUT = RATE_STATS + ("fgm", "ftm")
INJURED = ("out", "doubtful", "questionable", "day_to_day", "probable")


@dataclass
class GameLine:
    game_date: date
    minutes: float
    stats: dict[str, float]  # keys from db.STAT_COLUMNS
    starter: bool | None = None
    team_poss: float | None = None  # his team's FGA + 0.44·FTA + TOV that game (for usage rate)
    team_minutes: float | None = None  # his team's total player minutes that game (240 in regulation)
    team: str | None = None  # his NBA team that game


@dataclass
class PriorSeason:
    games: float
    minutes: float
    totals: dict[str, float]
    team_games: float = 82
    mpg: float | None = None  # aged minutes per game (career priors); None = minutes / games
    gap: bool = False  # last season missing or short: this season's games take over sooner
    info: dict[str, Any] | None = None  # which seasons, weights and age adjustments made this prior


@dataclass
class ProjectionInput:
    player_id: int
    logs: list[GameLine]  # this season, only games before as_of; DNPs excluded by the caller
    prior: PriorSeason | None
    injury_status: str  # healthy | out | doubtful | questionable | day_to_day | probable
    team_games_played: int  # team games before as_of
    team_games_remaining: int
    expected_return: date | None = None  # source's projected return date (Out players)
    remaining_game_dates: list[date] | None = None  # the team's remaining game dates, to count games before a return
    team_dates: list[date] | None = None  # his team's completed game dates this season (to find absences)
    minutes_cap: float | None = None  # a minutes restriction from the news (D68)


@dataclass
class Baseline:
    """Pool-average rates for players with no prior season."""
    rates: dict[str, float]
    fg_pct: float
    ft_pct: float
    minutes_per_game: float


@dataclass
class Projection:
    player_id: int
    per_game: dict[str, float]
    expected_games: float
    rest_of_season: dict[str, float]
    availability_rate: float
    p_plays: float
    injury_status: str
    games_played: int
    detail: dict[str, Any] = field(default_factory=dict)
    expected_return: date | None = None
    games_out: int | None = None  # team games expected to be missed
    missed_share: float | None = None  # games_out / team games remaining


def _sum(logs: list[GameLine], k: str) -> float:
    return sum(g.stats.get(k, 0.0) for g in logs)


def absence_streaks(logs: list[GameLine], team_dates: list[date] | None) -> list[tuple[date, date, int]]:
    """Runs of consecutive team games the player missed: (first missed, last missed, games)."""
    if not team_dates:
        return []
    played = {g.game_date for g in logs}
    out, run = [], []
    for d in sorted(team_dates):
        if d in played:
            if run:
                out.append((run[0], run[-1], len(run)))
            run = []
        else:
            run.append(d)
    if run:
        out.append((run[0], run[-1], len(run)))
    return out


def usage_rate(logs: list[GameLine]) -> float | None:
    """Share of his team's possessions he used while on the floor (FGA + 0.44·FTA + TOV), minutes-weighted."""
    num = mins = 0.0
    for g in logs:
        if g.team_poss and g.team_minutes and g.minutes > 0:
            num += (g.stats.get("fga", 0.0) + 0.44 * g.stats.get("fta", 0.0) + g.stats.get("tov", 0.0)) * (g.team_minutes / 5) / g.team_poss
            mins += g.minutes
    return num / mins if mins else None


def build_baseline(priors: list[PriorSeason], min_minutes: float, minutes_per_game: float) -> Baseline:
    pool = [p for p in priors if p.minutes >= min_minutes]
    mins = sum(p.minutes for p in pool) or 1.0
    tot = lambda k: sum(p.totals.get(k, 0.0) for p in pool)  # noqa: E731
    return Baseline(
        rates={k: tot(k) / mins for k in RATE_STATS},
        fg_pct=tot("fgm") / (tot("fga") or 1.0),
        ft_pct=tot("ftm") / (tot("fta") or 1.0),
        minutes_per_game=minutes_per_game,
    )


def _blend(season: float, m_season: float, prior: float, k: float, recent: float | None, alpha: float) -> float:
    w = m_season / (m_season + k) if m_season > 0 else 0.0
    blended = w * season + (1 - w) * prior
    return blended if recent is None else (1 - alpha) * blended + alpha * recent


def availability_rate(inp: ProjectionInput, acfg: dict[str, float]) -> float:
    """Share of team games the player has played, clamped to the configured band.

    This season: a stretch of `injury_streak_games`+ straight missed games that he has since returned from is an
    injury that's over, so it's left out instead of being projected to repeat (current injuries are handled by
    status and return date). Last season, where the stretches aren't known, counts `prior_weight` as much."""
    games = float(len(inp.logs))
    team_games = float(inp.team_games_played)
    streak = int(acfg.get("injury_streak_games", 0) or 0)
    if streak and inp.team_dates:
        last_played = max((g.game_date for g in inp.logs), default=None)
        healed = [n for a, b, n in absence_streaks(inp.logs, inp.team_dates) if n >= streak and last_played and b < last_played]
        team_games -= sum(healed)
    if inp.prior and inp.prior.games > 0:
        w = float(acfg.get("prior_weight", 1.0))
        games += w * inp.prior.games
        team_games += w * inp.prior.team_games
    if team_games < 10:
        return acfg["healthy_default"]
    return min(max(games / team_games, acfg["healthy_floor"]), acfg["healthy_cap"])


def games_missed(status: str, remaining: int, acfg: dict[str, float], expected_return: date | None = None,
                 remaining_dates: list[date] | None = None) -> int:
    """Team games an Out player misses: every game before the source's projected return date when there is one,
    otherwise the configured default (DECISIONS D7)."""
    if status != "out":
        return 0
    if expected_return is not None and remaining_dates is not None:
        # Listed Out = misses his next game even when the source's return date has passed (D73: 0 of 152 played).
        return min(remaining, max(1, sum(1 for d in remaining_dates if d < expected_return)))
    return min(remaining, int(acfg["out_default_games_missed"]))


def expected_games(status: str, remaining: int, healthy: float, acfg: dict[str, float], expected_return: date | None = None,
                   remaining_dates: list[date] | None = None) -> tuple[float, float]:
    """Return (expected games, P(plays the next game)).

    Out: misses the games before his projected return date (or a default stretch without one), then is back to
    his healthy availability rate. Other statuses cover the next game only.
    """
    if remaining <= 0:
        return 0.0, 0.0
    if status == "out":
        missed = games_missed(status, remaining, acfg, expected_return, remaining_dates)
        return (remaining - missed) * healthy, 0.0
    if status in INJURED:
        p_next = acfg[status]
        return p_next + (remaining - 1) * healthy, p_next
    return remaining * healthy, healthy


USAGE_STATS = ("pts", "fga", "fta", "fg3a", "fg3m", "tov")


def development(prior: PriorSeason | None, mpg: float, rates: dict[str, float], pc: dict[str, Any]) -> tuple[float, dict[str, Any] | None]:
    """In-season development (D55): young players keep improving during the season, veterans don't (2025-26 backtest:
    rookies projected for 24+ minutes beat their per-minute projection by 5–9%, bench rookies their minutes by 11–15%,
    second-year players their per-minute projection by 3–7%; veterans flat). Rookie = no NBA prior season;
    second-year = only last season on record, aged 23 or younger then. Counting rates (not shooting %) and minutes."""
    dc = pc.get("development") or {}
    if not dc.get("enabled"):
        return mpg, None
    seasons = (prior.info or {}).get("seasons", []) if prior else []
    rookie = prior is None
    sophomore = bool(prior) and len(seasons) == 1 and (seasons[0].get("age") or 99) <= int(dc.get("sophomore_max_age", 23))
    if not (rookie or sophomore):
        return mpg, None
    r = float(dc["rookie_rate"] if rookie else dc["sophomore_rate"])
    m = float(dc.get("rookie_bench_minutes", 0.0)) if rookie and float(dc["bench_min"]) <= mpg < float(dc["bench_max"]) else 0.0
    for s in rates:
        rates[s] *= 1 + r
    return mpg * (1 + m), {"kind": "rookie" if rookie else "second-year", "rate_pct": round(100 * r, 1), "minutes_pct": round(100 * m, 1)}


def adjust_minutes(logs: list[GameLine], inp: ProjectionInput, mpg: float, prior_mpg: float | None,
                   pc: dict[str, Any]) -> tuple[float, dict[str, Any]]:
    """Two role signals the blend reacts to slowly.

    Return from an absence: while his minutes climb back after `ramp` straight missed games, project toward his
    pre-absence minutes (or last season's when he missed the start), keeping `carry` of the remaining gap.
    Starting role: a new starter (or a starter sent to the bench) moves `role_weight` of the way to his last 5."""
    rc = pc.get("ramp") or {}
    info: dict[str, Any] = {}
    if rc.get("enabled") and logs and inp.team_dates:
        streaks = [x for x in absence_streaks(logs, inp.team_dates) if x[2] >= int(rc["min_absence_games"]) and x[1] < logs[-1].game_date]
        if streaks:
            start, end, missed = streaks[-1]
            since = [g for g in logs if g.game_date > end]
            before = [g for g in logs if g.game_date < start]
            played = {g.game_date for g in logs}
            missed_since = sum(1 for d in inp.team_dates if d > end and d not in played)
            base0 = (sum(g.minutes for g in before) / len(before)) if len(before) >= int(rc["min_games_before"]) else prior_mpg
            # A bench player who drops out of the rotation isn't returning from an injury: no ramp for him (D78).
            real_role = (base0 or 0.0) >= float(rc.get("min_base_minutes", 0.0))
            # Back, then out again: not a return in progress.
            still_back = missed_since <= int(rc.get("max_missed_since", 99))
            if 1 <= len(since) <= int(rc["window_games"]) and real_role and still_back:
                base = base0
                last = since[-3:]
                last_mpg = sum(g.minutes for g in last) / len(last)
                first_mpg = sum(g.minutes for g in since[:3]) / len(since[:3])
                rising = last_mpg >= first_mpg - 1.0
                # Still climbing toward his old level: keep `carry` of the gap. Already past it and still rising: his
                # current minutes are the best evidence (the old level was a floor, not a ceiling).
                past_ok = len(since) >= int(rc.get("min_games_past_base", 1))  # one big game isn't a new role (D78)
                target = ((last_mpg if past_ok else None) if base and last_mpg >= base
                          else base - (base - last_mpg) * float(rc["carry"])) if base else None
                if target and target > mpg and rising:
                    info = {"ramp": {"missed": missed, "games_back": len(since), "before": round(base, 1),
                                     "last3": round(last_mpg, 1), "blend": round(mpg, 1), "projected": round(target, 1)}}
                    mpg = target
    roc = pc.get("role") or {}
    starts = [g for g in logs if g.starter is not None]
    if roc.get("enabled") and len(starts) >= 8:
        last5 = starts[-5:]
        earlier = starts[:-5]
        share_before = sum(1 for g in earlier if g.starter) / len(earlier)
        n_last = sum(1 for g in last5 if g.starter)
        last5_mpg = sum(g.minutes for g in last5) / len(last5)
        change = ("promoted" if n_last >= 4 and share_before < 0.5 and last5_mpg > mpg
                  else "demoted" if n_last <= 1 and share_before >= 0.7 and last5_mpg < mpg else None)
        if change:
            new = mpg + float(roc["weight"]) * (last5_mpg - mpg)
            info["role"] = {"change": change, "starts_last5": n_last, "start_share_before": round(share_before, 2),
                            "last5": round(last5_mpg, 1), "from": round(mpg, 1), "projected": round(new, 1)}
            mpg = new
    if logs:
        info["starts"] = {"season": sum(1 for g in starts if g.starter), "games": len(starts),
                          "last5": sum(1 for g in starts[-5:] if g.starter)}
    return mpg, info


def usage_adjustment(logs: list[GameLine], pc: dict[str, Any]) -> tuple[float, dict[str, Any]]:
    """Usage over the last N games vs. the season: a bounded multiplier on usage-driven per-minute rates."""
    uc = pc.get("usage") or {}
    season = usage_rate(logs)
    recent_logs = logs[-int(uc.get("recent_games", 5)):]
    recent = usage_rate(recent_logs)
    info = {"season": round(season * 100, 1) if season else None, "recent": round(recent * 100, 1) if recent else None}
    if not uc.get("enabled") or not season or not recent or len(logs) < int(uc["min_games"]):
        return 1.0, info
    cap = float(uc["max_change"])
    mult = 1.0 + max(-cap, min(cap, float(uc["weight"]) * (recent / season - 1.0)))
    info["multiplier"] = round(mult, 3)
    return mult, info


def project(inp: ProjectionInput, baseline: Baseline, cfg: dict[str, Any]) -> Projection:
    pc, acfg = cfg["projection"], cfg["availability"]
    k, k_att, alpha, n_recent = pc["k"], pc["k_attempts"], pc["alpha"], pc["recent_games"]

    logs = sorted(inp.logs, key=lambda g: g.game_date)
    recent = logs[-n_recent:]
    m_season = sum(g.minutes for g in logs)
    m_recent = sum(g.minutes for g in recent)

    prior = inp.prior if inp.prior and inp.prior.minutes > 0 else None
    if prior:
        p_min = prior.minutes
        prior_rate = {s: prior.totals.get(s, 0.0) / p_min for s in RATE_STATS}
        prior_fg = prior.totals.get("fgm", 0.0) / prior.totals["fga"] if prior.totals.get("fga") else baseline.fg_pct
        prior_ft = prior.totals.get("ftm", 0.0) / prior.totals["fta"] if prior.totals.get("fta") else baseline.ft_pct
        prior_mpg = prior.mpg if prior.mpg else (p_min / prior.games if prior.games else baseline.minutes_per_game)
        if prior.gap:  # an old prior is a less certain guide: lower its strength
            gk = float((pc.get("career") or {}).get("gap_k_factor", 1.0))
            k = {s_: v * gk for s_, v in k.items()}
            k_att = {s_: v * gk for s_, v in k_att.items()}
    else:
        prior_rate, prior_fg, prior_ft, prior_mpg = baseline.rates, baseline.fg_pct, baseline.ft_pct, baseline.minutes_per_game
        # No NBA history (rookies): the pool baseline is a generic bench player, a weak guide to a rookie who's
        # starting, so his own games take over sooner (D55).
        npc = pc.get("no_prior") or {}
        nk, nkm = float(npc.get("k_factor", 1.0)), float(npc.get("k_factor_minutes", 1.0))
        k = {s_: v * (nkm if s_ == "min" else nk) for s_, v in k.items()}  # shooting % keeps its usual shrinkage

    rates: dict[str, float] = {}
    for s in RATE_STATS:
        season_rate = _sum(logs, s) / m_season if m_season else 0.0
        recent_rate = _sum(recent, s) / m_recent if m_recent else None
        rates[s] = _blend(season_rate, m_season, prior_rate[s], k[s], recent_rate, alpha)

    def pct(made: str, att: str, prior_pct: float, kk: float) -> float:
        a_season = _sum(logs, att)
        a_recent = _sum(recent, att)
        season = _sum(logs, made) / a_season if a_season else 0.0
        rec = _sum(recent, made) / a_recent if a_recent else None
        return _blend(season, a_season, prior_pct, kk, rec, alpha)

    fg_pct = pct("fgm", "fga", prior_fg, k_att["fg_pct"])
    ft_pct = pct("ftm", "fta", prior_ft, k_att["ft_pct"])

    gp = len(logs)
    season_mpg = m_season / gp if gp else 0.0
    recent_mpg = m_recent / len(recent) if recent else None
    # Minutes react to role changes faster than per-minute rates do, so they get their own recency weight.
    mpg = _blend(season_mpg, m_season, prior_mpg, k["min"], recent_mpg, pc.get("alpha_minutes", alpha))

    adjust: dict[str, Any] = {}
    mpg, adjust["minutes"] = adjust_minutes(logs, inp, mpg, prior_mpg if prior else None, pc)
    mpg, dev = development(prior, mpg, rates, pc)
    if dev:
        adjust["development"] = dev
    if inp.minutes_cap and mpg > inp.minutes_cap:
        adjust["minutes"] = {**(adjust.get("minutes") or {}), "restriction": {"cap": inp.minutes_cap, "from": round(mpg, 1)}}
        mpg = inp.minutes_cap
    usg_mult, adjust["usage"] = usage_adjustment(logs, pc)
    for s in USAGE_STATS:
        rates[s] *= usg_mult

    per_game = {s: rates[s] * mpg for s in RATE_STATS}
    per_game["fgm"] = per_game["fga"] * fg_pct
    per_game["ftm"] = per_game["fta"] * ft_pct
    per_game["fg_pct"] = fg_pct
    per_game["ft_pct"] = ft_pct
    per_game["min"] = mpg

    healthy = availability_rate(inp, acfg)
    exp_games, p_next = expected_games(inp.injury_status, inp.team_games_remaining, healthy, acfg,
                                       inp.expected_return, inp.remaining_game_dates)
    out_games = games_missed(inp.injury_status, inp.team_games_remaining, acfg, inp.expected_return, inp.remaining_game_dates)
    ros = {s: per_game[s] * exp_games for s in COUNTING_OUT}
    ros["min"] = mpg * exp_games
    ros["fg_pct"], ros["ft_pct"] = fg_pct, ft_pct

    return Projection(
        player_id=inp.player_id,
        per_game={k_: round(v, 4) for k_, v in per_game.items()},
        expected_games=round(exp_games, 2),
        rest_of_season={k_: round(v, 2) for k_, v in ros.items()},
        availability_rate=round(healthy, 4),
        p_plays=round(p_next, 4),
        injury_status=inp.injury_status,
        games_played=gp,
        detail={"season_minutes": m_season, "has_prior": prior is not None, **adjust,
                **({"career": prior.info} if prior and prior.info else {})},
        expected_return=inp.expected_return if inp.injury_status == "out" else None,
        games_out=out_games if inp.injury_status == "out" else None,
        missed_share=round(out_games / inp.team_games_remaining, 4) if inp.injury_status == "out" and inp.team_games_remaining else None,
    )


# ---------------------------------------------------------------- game-to-game variance (Phase 3, brief §6.3)

SD_STATS = ("pts", "reb", "ast", "stl", "blk", "fg3m", "tov", "fgm", "fga", "ftm", "fta")


def pool_cv(all_logs: list[list[GameLine]], min_games: int) -> dict[str, float]:
    """Median coefficient of variation (SD / mean) per stat across players with enough games."""
    out = {}
    for k in SD_STATS:
        cvs = []
        for logs in all_logs:
            if len(logs) < min_games:
                continue
            xs = [g.stats.get(k, 0.0) for g in logs]
            m = sum(xs) / len(xs)
            if m > 0.05:
                sd = (sum((x - m) ** 2 for x in xs) / (len(xs) - 1)) ** 0.5
                cvs.append(sd / m)
        cvs.sort()
        out[k] = cvs[len(cvs) // 2] if cvs else 0.6
    return out


def game_sd(logs: list[GameLine], projected: dict[str, float], cv: dict[str, float], shrink_games: float) -> dict[str, float]:
    """Per-game SD per stat: the player's own sample SD blended with pool CV × projected mean, weighted by games."""
    n = len(logs)
    out = {}
    for k in SD_STATS:
        prior_var = (cv[k] * projected.get(k, 0.0)) ** 2
        if n >= 2:
            xs = [g.stats.get(k, 0.0) for g in logs]
            m = sum(xs) / n
            own_var = sum((x - m) ** 2 for x in xs) / (n - 1)
            var = (n * own_var + shrink_games * prior_var) / (n + shrink_games)
        else:
            var = prior_var
        out[k] = round(var ** 0.5, 4)
    return out
