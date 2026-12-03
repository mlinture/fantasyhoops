"""Trade evaluation and suggestions (brief §7.1–7.4). Pure functions over a LeagueModel.

Never sums player values. Each team's roster is rebuilt (with forced drops / free-agent pickups to stay at the
roster limit), the whole rest of the season is re-projected through the same lineup optimizer and team model
as the standings, and the trade is judged by the *change* in each team's projected outcome:
expected category wins (or win probability) per week against the league, per-category changes, and playoff odds.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from itertools import combinations
from typing import Any

from .model import (
    LeagueModel, PlayerModel, category_profile, detect_punts, project_season, project_week, projected_strength, simulate,
    with_rosters,
)
from .team_strength import TeamWeek
from .valuation import ALL_CATS


@dataclass(frozen=True)
class TradeItem:
    from_team: int
    to_team: int
    player_id: int


@dataclass
class RosterChange:
    after: list[int]
    forced_drops: list[int]
    pickups: list[int]


@dataclass
class TeamOutcome:
    team_id: int
    strength_before: float  # share of matchups won per week vs the league (all categories)
    strength_after: float
    eval_strength_before: float  # same, ignoring this team's punted categories (how the team itself values it)
    eval_strength_after: float
    playoff_before: float | None
    playoff_after: float | None
    categories: dict[str, dict[str, float]]  # per key: weekly before/after and P(win) before/after
    punts: list[str]
    punts_detected: list[str]
    sent: list[int]
    received: list[int]
    forced_drops: list[int]
    pickups: list[int]

    @property
    def delta(self) -> float:
        return self.eval_strength_after - self.eval_strength_before

    @property
    def playoff_delta(self) -> float | None:
        if self.playoff_before is None or self.playoff_after is None:
            return None
        return self.playoff_after - self.playoff_before


@dataclass
class TradeEvaluation:
    teams: dict[int, TeamOutcome]
    flags: list[dict[str, Any]]
    summary: list[str]
    valid: bool = True
    errors: list[str] = field(default_factory=list)
    names: dict[int, str] = field(default_factory=dict)  # stand-ins created for this evaluation (streaming spots)
    market: dict[str, Any] | None = None  # would the managers agree? (D57)


# ---------------------------------------------------------------- validation & roster changes

def validate_items(m: LeagueModel, items: list[TradeItem]) -> list[str]:
    errs = []
    if not items:
        errs.append("a trade needs at least one player")
    seen = set()
    for it in items:
        if it.player_id in seen:
            errs.append(f"player {it.player_id} appears twice")
        seen.add(it.player_id)
        if it.from_team == it.to_team:
            errs.append("a player can't be traded to the team that already has the player")
        if it.from_team not in m.rosters or it.to_team not in m.rosters:
            errs.append("unknown team in trade")
        elif it.player_id not in m.rosters[it.from_team] and it.player_id not in m.ir.get(it.from_team, []):
            errs.append(f"{m.players[it.player_id].name if it.player_id in m.players else it.player_id} isn't on that team")
    teams = {it.from_team for it in items} | {it.to_team for it in items}
    if len(teams) < 2:
        errs.append("a trade needs two teams")
    # Every team in a trade both sends and receives at least one player (uneven, e.g. 2-for-1, is fine; 1-for-0 isn't).
    for t in sorted(teams):
        name = m.team_names.get(t, f"team {t}") if hasattr(m, "team_names") else f"team {t}"
        if not any(it.from_team == t for it in items):
            errs.append(f"{name} has to send at least one player")
        if not any(it.to_team == t for it in items):
            errs.append(f"{name} has to receive at least one player")
    return errs


def streaming_enabled(m: LeagueModel) -> bool:
    return bool((m.cfg.get("trades") or {}).get("streaming", {}).get("enabled"))


def stream_adds_per_week(m: LeagueModel) -> float:
    """Pickups a team can make in a week under the league's rules (unknown rules: the configured default)."""
    acq = m.acquisition or {}
    limit = acq.get("limit")
    if not acq:
        return float(m.cfg["trades"]["streaming"]["default_adds_per_week"])
    if limit is None:
        return 99.0  # no weekly limit
    from ..sources.espn_fantasy import matchup_limit
    return float(matchup_limit(acq, 7) or 0)  # a full Monday–Sunday matchup


def streamer(m: LeagueModel, team_id: int, k: int, roster: list[int], tag: str) -> int:
    """Team `team_id`'s k-th streaming spot (0-based) as a stand-in player, for the roster `roster` (tag: "b" before /
    "a" after a trade). Its line is `quality` × the average of the best `pool` healthy free agents. It plays on the
    team's thinnest nights first (fewest of its own players with a game, i.e. the most open lineup slots; then the
    nights with the most NBA games to pick from), as a streamer would. Spots share the team's weekly pickup capacity
    (adds × `games_per_add`, one game a day at most per spot): spot 0 gets up to a game a day, spot 1 the remainder."""
    sid = -(team_id * 100 + k * 10 + (1 if tag == "a" else 0) + 1)
    sc = m.cfg["trades"]["streaming"]
    if "_stream_line" not in m.__dict__:
        fas = [p for p in m.free_agents() if p.injury_status != "out"][: int(sc["pool"])]
        n = len(fas) or 1
        q = float(sc.get("quality", 1.0))
        keys = set().union(*(p.per_game for p in fas)) if fas else set()
        pg = {key: q * sum(p.per_game.get(key, 0.0) for p in fas) / n for key in keys}
        for pct in ("fg_pct", "ft_pct"):  # percentages are rates, not volume: no quality scaling
            if pct in pg and q:
                pg[pct] /= q
        sd = {key: sum(p.sd.get(key, 0.0) for p in fas) / n for key in set().union(*(p.sd for p in fas))} if fas else {}
        m.__dict__["_stream_line"] = (pg, sd, q * sum(p.lineup_value for p in fas) / n, q * sum(p.value for p in fas) / n)
    per_game, sd, lineup_value, value = m.__dict__["_stream_line"]
    nba = f"__STREAM{team_id}_{k}{tag}"
    if not m.__dict__.get("_own_playing"):  # never mark game days on a calendar another model shares
        m.playing = {d: set(v) for d, v in m.playing.items()}
        m.__dict__["_own_playing"] = True
    for d in list(m.playing):  # (re)build this stand-in's schedule for this roster
        if nba in m.playing[d]:
            m.playing[d] = m.playing[d] - {nba}
    cap = stream_adds_per_week(m) * float(sc["games_per_add"])
    games_per_week = []
    for w in m.weeks:
        days = [d for d in w.days() if d >= m.as_of and m.playing.get(d)]
        days.sort(key=lambda d: (sum(1 for p in roster if p > 0 and p in m.players and m.players[p].nba_team in m.playing[d]),
                                 -len(m.playing[d])))
        n_days = int(max(0.0, min(len(days), cap - k * len(days))))
        for d in days[:n_days]:
            m.playing[d] = set(m.playing[d]) | {nba}
        if days:
            games_per_week.append(n_days)
    gpw = sum(games_per_week) / len(games_per_week) if games_per_week else 0.0
    from .model import PlayerModel
    m.players[sid] = PlayerModel(
        player_id=sid, name=f"Streaming spot (~{gpw:.0f} games a week)", positions=["PG", "SG", "SF", "PF", "C"], nba_team=nba,
        lineup_value=lineup_value, value=value, z={}, per_game=per_game, sd=sd,
        availability_rate=1.0, injury_status="healthy", projected=True)
    return sid


def roster_limit(m: LeagueModel, team_id: int, roster: list[int]) -> int:
    """Active roster size, plus any free IR slots the team can fill with its Out players (D54)."""
    free_ir = max(0, int(m.settings.roster_slots.get("IR", 0) or 0) - len(m.ir.get(team_id, [])))
    outs = sum(1 for p in roster if p in m.players and m.players[p].injury_status == "out")
    return m.settings.roster_size + min(free_ir, outs)


def waiver_order(m: LeagueModel) -> list[int]:
    """Teams in waiver priority: worst record first (how ESPN orders waivers by default)."""
    def pct(t: int) -> float:
        r = m.records.get(t, {})
        g = r.get("w", 0) + r.get("l", 0) + r.get("t", 0)
        return (r.get("w", 0) + 0.5 * r.get("t", 0)) / g if g else 0.5
    return sorted(m.team_ids, key=lambda t: (pct(t), t))


def waiver_upgrades(m: LeagueModel, roster: list[int], team_id: int | None = None, claim: bool = False) -> list[int]:
    """A roster is worth at least what's on waivers (DECISIONS D51): a healthy player clearly worse than the best
    available free agent is swapped for him (up to `waiver_upgrades` per team), the same way before and after a trade.
    Otherwise a trade that pushes such a player off the roster is credited with an upgrade the team could make for free."""
    tc = m.cfg.get("trades") or {}
    n = int(tc.get("waiver_upgrades", 0))
    if n <= 0:
        return roster
    if "_fa_pool" not in m.__dict__:
        m.__dict__["_fa_pool"] = [p.player_id for p in m.free_agents() if p.injury_status != "out"][:200]  # deep enough that waiver order never runs it dry
    vals = sorted(abs(m.players[p].lineup_value) for p in roster if p > 0 and p in m.players)
    margin = float(tc.get("waiver_margin_share", 0.08)) * (vals[len(vals) // 2] if vals else 0.0)
    r = list(roster)
    # Each free agent can only be on one team (D56): the baseline hands them out in waiver order; afterwards a team can
    # use the ones it claimed or nobody claimed, never another team's.
    owner = m.__dict__.setdefault("_fa_owner", {})
    pool = [f for f in m.__dict__["_fa_pool"] if f not in r and owner.get(f, team_id) == team_id]
    taken: list[int] = []
    # An open roster spot (e.g. after sending 2 for 1) is filled by holding the best free agent; the team's pickups are
    # already used streaming its weakest spot, so a second streamed spot would get few games.
    # Open spots are filled up to the active roster size only. A free IR slot avoids forced drops (apply_trade), but
    # it doesn't create a season-long extra spot: the injured player comes back and the stopgap goes (D56).
    limit = m.settings.roster_size
    while len(r) < limit and pool:
        taken.append(pool[0])
        r.append(pool.pop(0))
    for _ in range(n):
        # Injured players count too, at their healthy value: one who isn't worth rostering even when healthy is a
        # dead spot any manager would cut. An injured star is worth more than any free agent and stays (D54).
        cands = [p for p in r if p > 0 and p in m.players]
        if not cands or not pool:
            break
        worst = min(cands, key=lambda p: m.players[p].lineup_value)
        best = pool[0]
        if m.players[best].lineup_value - m.players[worst].lineup_value <= margin:
            break
        r[r.index(worst)] = best
        taken.append(pool.pop(0))
    if claim and team_id is not None:
        for f in taken:
            owner[f] = team_id
    return r


def weekly_worth(m: LeagueModel, pid: int) -> float:
    """A rough weekly contribution for choosing which spot to stream: lineup value × games a week."""
    p = m.players[pid]
    return p.lineup_value * weekly_games(m, p)


def streamed_roster(m: LeagueModel, team_id: int, roster: list[int], tag: str) -> tuple[list[int], list[int]]:
    """How a team uses its pickups (DECISIONS D48), the same way before and after a trade: open roster spots are
    streamed first; then its weakest healthy player is streamed over too, if a streamer is worth more to it. Returns
    (roster with stand-ins, the stand-ins)."""
    r = waiver_upgrades(m, list(roster), team_id, claim=(tag == "b"))
    filled = [p for p in r[len(roster):]]  # free agents held in open spots (shown as pickups)
    if not streaming_enabled(m) or stream_adds_per_week(m) <= 0:
        return r, filled
    added = list(filled)
    for k in range(max(0, m.settings.roster_size - len(r))):
        sid = streamer(m, team_id, k, r, tag)
        r.append(sid)
        added.append(sid)
    k = len([p for p in added if p < 0])
    healthy = [p for p in r if p > 0 and p in m.players and m.players[p].injury_status != "out"]
    if healthy:
        # The weakest spot is the player who adds least to the lineup he'd actually get into (projected starts ×
        # value), not the one with the fewest scheduled games: a player who's always benched is the one to cut.
        starts = _lineup_starts(m, r)
        weakest = min(healthy, key=lambda p: (m.players[p].lineup_value * starts.get(p, 0.0), m.players[p].lineup_value))
        rest = [p for p in r if p != weakest]
        sid = streamer(m, team_id, k, rest, tag)
        if _lineup_worth(m, rest + [sid]) > _lineup_worth(m, r):
            r = rest + [sid]
            added.append(sid)
    return r, added


def _sample_weeks(m: LeagueModel) -> list:
    """The next few full weeks: one week's schedule is too noisy to decide who's worth a roster spot (D54)."""
    w = m.remaining_weeks
    full = w[1:] if len(w) > 1 else w
    return full[: int((m.cfg.get("trades") or {}).get("roster_sample_weeks", 4))]


def _lineup_starts(m: LeagueModel, roster: list[int]) -> dict[int, float]:
    """Average projected starts per week over the sample weeks."""
    weeks = _sample_weeks(m)
    out: dict[int, float] = {}
    for w in weeks:
        for p, n in project_week(m, roster, w).detail["starts"].items():
            out[p] = out.get(p, 0.0) + n / len(weeks)
    return out


def _lineup_worth(m: LeagueModel, roster: list[int]) -> float:
    """Value the lineup actually puts on the floor in a typical week: Σ value × projected starts."""
    return sum(m.players[p].lineup_value * n for p, n in _lineup_starts(m, roster).items() if p in m.players)


def apply_trade(m: LeagueModel, items: list[TradeItem], drops: dict[int, list[int]] | None = None) -> dict[int, RosterChange]:
    """New active rosters. Over the limit: drop the lowest-value players (or the drops the team chose).
    Under the limit: add the best available free agents (brief §7.1)."""
    limit = m.settings.roster_size
    teams = sorted({it.from_team for it in items} | {it.to_team for it in items})
    after = {t: [p for p in m.rosters[t] if not any(it.player_id == p and it.from_team == t for it in items)] for t in teams}
    for it in items:
        after[it.to_team].append(it.player_id)
    out: dict[int, RosterChange] = {}
    released: set[int] = set()
    for t in teams:
        chosen = [p for p in (drops or {}).get(t, []) if p in after[t]]
        forced = list(chosen)
        roster = [p for p in after[t] if p not in chosen]
        # Same roster size as the "before" picture (D56): IR isn't used to dodge a forced drop on one side only.
        while len(roster) > limit:
            worst = min(roster, key=lambda p: m.players[p].lineup_value if p in m.players else float("-inf"))
            roster.remove(worst)
            forced.append(worst)
        released |= set(forced)
        out[t] = RosterChange(roster, forced, [])
    # With streaming on, open spots (and the weakest spot, if it's worth streaming) are streamed: see streamed_roster.
    if streaming_enabled(m):
        for t in teams:
            out[t].after, out[t].pickups = streamed_roster(m, t, out[t].after, "a")
        return out
    # Otherwise: pickups after all drops are known (a player dropped in this trade is fair game: he's on waivers).
    taken: set[int] = set()
    for t in teams:
        need = limit - len(out[t].after)
        if need <= 0:
            continue
        pool = m.free_agents(exclude=taken | {it.player_id for it in items}) + [m.players[p] for p in released if p in m.players]
        pool = sorted({p.player_id: p for p in pool if p.player_id not in taken and p.player_id not in out[t].after}.values(),
                      key=lambda p: -p.lineup_value)
        for p in pool[:need]:
            out[t].after.append(p.player_id)
            out[t].pickups.append(p.player_id)
            taken.add(p.player_id)
    return out


# ---------------------------------------------------------------- evaluation

@dataclass
class Baseline:
    """A league's 'before' projection, reusable across many candidate trades."""
    weekly: list[dict[int, TeamWeek]]
    sim_playoff: dict[int, float] | None
    rosters: dict[int, list[int]] | None = None  # the "before" rosters as projected (with streaming spots)
    streams: dict[int, list[int]] | None = None
    playoff_weekly: list[dict[int, TeamWeek]] | None = None  # the fantasy playoff weeks (D50)
    fa_owner: dict[int, int] | None = None  # which team claimed each free agent in the baseline (D56)


def sentiment_view(m: LeagueModel) -> LeagueModel:
    """The league as trade evaluation sees it (D39): each player's projected production is tilted by his expert
    sentiment, ±[sentiment].trade_production_pct at ±1. Before and after use the same tilt, so it only matters for
    players who change teams. Standings, matchup odds and the My Team page use the untilted model."""
    sc = m.cfg.get("sentiment") or {}
    pct = float(sc.get("trade_production_pct", 0.0)) if sc.get("enabled") else 0.0
    if not pct or getattr(m, "_sentiment_view", False):
        return m
    players = {pid: replace(p, per_game={k: v * (1 + pct * p.sentiment) for k, v in p.per_game.items()}) if p.sentiment else p
               for pid, p in m.players.items()}
    m2 = with_rosters(m, m.rosters)
    m2.players = players
    m2._sentiment_view = True  # type: ignore[attr-defined]
    return m2


def baseline(m: LeagueModel, sims: int, seed: int) -> Baseline:
    m = sentiment_view(m)
    rosters, streams = dict(m.rosters), {}
    m.__dict__["_fa_owner"] = {}
    for t in waiver_order(m):
        rosters[t], streams[t] = streamed_roster(m, t, m.rosters[t], "b")
    mb = with_rosters(m, rosters)
    weekly = project_season(mb, rosters)
    sim = simulate(m, weekly, sims, seed) if sims else None
    return Baseline(weekly, sim.playoff_pct if sim else None, rosters, streams, project_playoffs(mb, rosters),
                    dict(m.__dict__.get("_fa_owner", {})))


def playoff_weeks(m: LeagueModel) -> list:
    """The league's fantasy playoff weeks still ahead (after the regular season)."""
    return [w for w in m.weeks if w.number > m.settings.regular_season_weeks and w.end >= m.today]


def project_playoffs(m: LeagueModel, rosters: dict[int, list[int]], teams: list[int] | None = None,
                     base: list[dict[int, TeamWeek]] | None = None) -> list[dict[int, TeamWeek]]:
    if not float((m.cfg.get("trades") or {}).get("playoff_week_weight", 0.0)):
        return []
    out = []
    for i, w in enumerate(playoff_weeks(m)):
        wk = dict(base[i]) if base and i < len(base) else {}
        for t in (teams if teams is not None else list(rosters)):
            wk[t] = project_week(m, rosters[t], w)
        out.append(wk)
    return out


def verdict_strength(m: LeagueModel, weekly: list[dict[int, TeamWeek]], playoff: list[dict[int, TeamWeek]] | None, team: int,
                     cats: list[str] | None = None) -> float:
    """Average weekly win chance (or category share) over the rest of the regular season AND the fantasy playoff weeks,
    each playoff week counting `playoff_week_weight` regular weeks: those are the weeks that decide the title (D50)."""
    from .model import share_vs
    wpo = float((m.cfg.get("trades") or {}).get("playoff_week_weight", 0.0))
    num = den = 0.0
    for wks, w in ((weekly, 1.0), (playoff or [], wpo)):
        for wk in wks:
            shares = [share_vs(m, wk[team], wk[u], cats) for u in wk if u != team]
            if shares:
                num += w * sum(shares) / len(shares)
                den += w
    return num / den if den else 0.5


def team_punts(m: LeagueModel, team: int, profile: dict[str, dict[str, float]]) -> tuple[list[str], list[str]]:
    detected = detect_punts(profile, m.cfg["trades"]["punt_detect_p_win"])
    declared = [c for c in m.punts.get(team, []) if c in m.cats]
    return (declared or detected), detected


def evaluate_trade(m: LeagueModel, items: list[TradeItem], sims: int, seed: int, base: Baseline | None = None,
                   drops: dict[int, list[int]] | None = None) -> TradeEvaluation:
    errs = validate_items(m, items)
    if errs:
        return TradeEvaluation({}, [], [], valid=False, errors=errs)
    m = sentiment_view(m)
    base = base or baseline(m, sims, seed)
    m.__dict__["_fa_owner"] = dict(base.fa_owner or {})  # the same claims as the "before" picture, on this model copy
    changes = apply_trade(m, items, drops)
    teams = list(changes)
    new_rosters = {**(base.rosters or m.rosters), **{t: c.after for t, c in changes.items()}}
    m_after = with_rosters(m, new_rosters)
    after_weekly = project_season(m_after, new_rosters, teams=teams, base=base.weekly)
    after_po = project_playoffs(m_after, new_rosters, teams=teams, base=base.playoff_weekly) if base.playoff_weekly is not None else []
    # Same seed before and after (common random numbers): differences come from the trade, not simulation noise.
    after_sim = simulate(m_after, after_weekly, sims, seed) if sims and base.sim_playoff is not None else None

    outcomes: dict[int, TeamOutcome] = {}
    for t in teams:
        prof_b = category_profile(m, base.weekly, t)
        prof_a = category_profile(m_after, after_weekly, t)
        punts, detected = team_punts(m, t, prof_b)
        eval_cats = [c for c in m.cats if c not in punts] or m.cats
        outcomes[t] = TeamOutcome(
            team_id=t,
            strength_before=projected_strength(m, base.weekly, t),
            strength_after=projected_strength(m_after, after_weekly, t),
            eval_strength_before=verdict_strength(m, base.weekly, base.playoff_weekly, t, eval_cats if m.cats else None),
            eval_strength_after=verdict_strength(m_after, after_weekly, after_po, t, eval_cats if m.cats else None),
            playoff_before=base.sim_playoff[t] if base.sim_playoff else None,
            playoff_after=after_sim.playoff_pct[t] if after_sim else None,
            categories={k: {"weekly_before": prof_b[k]["weekly"], "weekly_after": prof_a[k]["weekly"],
                            "p_win_before": prof_b[k]["p_win"], "p_win_after": prof_a[k]["p_win"]} for k in prof_b},
            punts=punts, punts_detected=detected,
            sent=[it.player_id for it in items if it.from_team == t],
            received=[it.player_id for it in items if it.to_team == t],
            forced_drops=changes[t].forced_drops,
            # Only the streaming spots the trade adds: both projections already stream the team's weakest spot.
            pickups=changes[t].pickups[: max(0, len(changes[t].pickups) - len((base.streams or {}).get(t, [])))]
            if streaming_enabled(m) else changes[t].pickups,
        )
    flags = fairness_flags(m, outcomes)
    stand_ins = {p: m.players[p].name for o in outcomes.values() for p in o.pickups if p < 0 and p in m.players}
    notes = []
    po = playoff_weeks(m)
    wpo = float((m.cfg.get("trades") or {}).get("playoff_week_weight", 0.0))
    if po and wpo and base.playoff_weekly:
        notes.append(f"The verdict covers the rest of the regular season and the fantasy playoffs ({po[0].start:%b %-d} – {po[-1].end:%b %-d}), "
                     f"with each playoff week counting {wpo:g}× a regular week.")
    if streaming_enabled(m) and stream_adds_per_week(m) > 0:
        notes.append(f"Before and after, each team is assumed to replace players clearly worse than the best free agents, fill open "
                     f"spots with free agents, and use its {stream_adds_per_week(m):g} pickups a week streaming its weakest spot, so a "
                     "trade only gets credit for upgrades a team couldn't make off waivers.")
    return TradeEvaluation(outcomes, flags, summarize(m, outcomes) + sentiment_note(m, items) + notes, names=stand_ins,
                           market=market_check(m, items))


def fp_text(v: float) -> str:
    """Fantasy points as scored (no rounding to whole points): 1,099.5 not 1,100."""
    return f"{round(v, 2):,.2f}".rstrip("0").rstrip(".")


def fairness_flags(m: LeagueModel, outcomes: dict[int, TeamOutcome]) -> list[dict[str, Any]]:
    """Advisory flags (brief §7.3); they route a trade to review but never veto it on their own."""
    tc = m.cfg["trades"]
    flags = []
    deltas = {t: o.playoff_delta for t, o in outcomes.items() if o.playoff_delta is not None}
    if deltas:
        gain_t = max(deltas, key=deltas.get)
        loss_t = min(deltas, key=deltas.get)
        if deltas[gain_t] * 100 > tc["flag_playoff_gain_pp"] and -deltas[loss_t] * 100 > tc["flag_playoff_drop_pp"]:
            flags.append({"kind": "playoff_swing", "message":
                          f"playoff odds {m.team_names[gain_t]} {deltas[gain_t]:+.0%}, {m.team_names[loss_t]} {deltas[loss_t]:+.0%}"})
    # A side that sends more players than it gets frees roster spots, each worth about a replacement-level pickup;
    # without this credit every lopsided-count trade (2-for-1, 3-for-1) would look like a giveaway.
    fa = m.free_agents()
    replacement = fa[0].value if fa else 0.0
    for t, o in outcomes.items():
        sent = sum(m.players[p].value for p in o.sent if p in m.players)
        got = sum(m.players[p].value for p in o.received if p in m.players)
        spots = len(o.sent) - len(o.received)
        gap = (sent - got) - spots * replacement
        if gap > tc["flag_value_gap"]:
            flags.append({"kind": "value_gap", "team_id": t, "message":
                          f"{m.team_names[t]} gives {sent:.0f} value for {got:.0f}"
                          + (f" (+{spots} open spot{'s' if spots > 1 else ''})" if spots > 0 else "")})
    return flags


def player_tiers(m: LeagueModel) -> dict[int, int]:
    """Tier of every player, the same way the rankings draw tiers (a new tier at a value gap or a full tier)."""
    if "_tiers" not in m.__dict__:
        from .valuation import assign_tiers
        vc = m.cfg["valuation"]
        w = float(((m.cfg.get("trades") or {}).get("market") or {}).get("per_game_weight", 0.5))
        blend = {pid: w * p.value + (1 - w) * (p.value_ros or p.value) for pid, p in m.players.items()}  # per game + rest of season (D66)
        ranked = sorted((p for pid, p in m.players.items() if pid > 0 and p.projected), key=lambda p: -blend[p.player_id])
        tiers = assign_tiers([blend[p.player_id] for p in ranked], vc["tier_gap"], vc["tier_max_size"])
        m.__dict__["_tiers"] = {p.player_id: t for p, t in zip(ranked, tiers)}
    return m.__dict__["_tiers"]


def market_check(m: LeagueModel, items: list[TradeItem]) -> dict[str, Any] | None:
    """Would the managers agree (D57, D59)? Separate from the production verdict.

    Market value of a package: projected production above waiver level, the best player counting in full and each extra
    one less (`depth_weights`): depth is easy to find, stars aren't. Tiers set the price. Within a tier players are
    near-interchangeable, so a deal at about even value is realistic (`same_tier_tolerance`). Moving up tiers costs
    extra: `premium_per_tier` for each tier between the best player and the best one going back (capped at
    `max_premium`). More than `max_overpay` beyond that is a fleecing nobody agrees to."""
    mc = (m.cfg.get("trades") or {}).get("market") or {}
    if not mc.get("enabled"):
        return None
    if "_market_level" not in m.__dict__:  # cached: the suggestion search calls this thousands of times
        fa = sorted((p.lineup_value for p in m.free_agents() if p.injury_status != "out"), reverse=True)[:5]
        m.__dict__["_market_level"] = sum(fa) / len(fa) if fa else 0.0
    level = m.__dict__["_market_level"]
    dw = [float(x) for x in mc.get("depth_weights", [1.0, 0.6, 0.35, 0.2])]

    w_pg = float(mc.get("per_game_weight", 0.5))

    def worth(p: int) -> float:
        """Per-game production above waiver level, scaled toward the share of the rest of the season he'll play (D66)."""
        if p not in m.players:
            return 0.0
        pl = m.players[p]
        return max(0.0, pl.lineup_value - level) * (w_pg + (1 - w_pg) * pl.games_share)

    def package(ps: list[int]) -> float:
        vals = sorted((worth(p) for p in ps), reverse=True)
        return sum(v * (dw[i] if i < len(dw) else dw[-1]) for i, v in enumerate(vals))
    moved = [it for it in items if it.player_id in m.players]
    if not moved:
        return None
    tiers = player_tiers(m)
    best = max(moved, key=lambda it: m.players[it.player_id].lineup_value * (w_pg + (1 - w_pg) * m.players[it.player_id].games_share))
    star_team = best.to_team
    back = [it.player_id for it in moved if it.from_team == star_team]
    gets = package([it.player_id for it in moved if it.to_team == star_team])
    gives = package(back)
    t_star = tiers.get(best.player_id, 99)
    t_back = min((tiers.get(p, 99) for p in back), default=99)
    gap = max(0, t_back - t_star)
    premium = min(float(mc.get("max_premium", 0.4)), float(mc.get("premium_per_tier", 0.08)) * gap)
    need = gets * (1 + premium)
    low = need * (1 - float(mc.get("same_tier_tolerance", 0.15) if gap == 0 else mc.get("tolerance", 0.05)))
    high = need * (1 + float(mc.get("max_overpay", 0.3)))
    realistic = low <= gives <= high or gets <= 0
    star, st = m.players[best.player_id].name, m.team_names.get(star_team, str(star_team))
    head = f"{star} (tier {t_star}) for tier {t_back}" if gap else f"{star}, same tier"
    if realistic:
        msg = f"{head}: {gives:.1f} back for {gets:.1f}."
    elif gives < low:
        msg = f"{head}: {gives:.1f} back for {gets:.1f}. Usually takes about {need:.1f}."
    else:
        msg = f"{head}: {gives:.1f} back for {gets:.1f}. Overpaying (usual: {need:.1f})."
    return {"realistic": realistic, "star": star, "star_team": star_team, "gives": round(gives, 1), "gets": round(gets, 1),
            "need": round(need, 1), "tier_star": t_star, "tier_back": t_back, "tier_gap": gap,
            "waiver_level": round(level, 1), "message": msg}


def sentiment_note(m: LeagueModel, items: list[TradeItem]) -> list[str]:
    pct = float((m.cfg.get("sentiment") or {}).get("trade_production_pct", 0.0))
    moved = [m.players[it.player_id] for it in items if it.player_id in m.players and abs(m.players[it.player_id].sentiment) >= 0.05]
    if not pct or not moved:
        return []
    parts = [f"{p.name} {'+' if p.sentiment > 0 else '−'}{abs(p.sentiment * pct):.1%}" for p in moved]
    return [f"Sentiment tilts projected production slightly: {', '.join(parts)}."]


def summarize(m: LeagueModel, outcomes: dict[int, TeamOutcome]) -> list[str]:
    out = []
    per = "cats a week" if m.each_category else ""
    scale = len(m.cats) if m.each_category else 100.0
    for t, o in outcomes.items():
        d = o.delta * scale  # the verdict's number: rest of season + fantasy playoffs (D50)
        cats = sorted(((k, v["p_win_after"] - v["p_win_before"]) for k, v in o.categories.items() if k != "fpts"), key=lambda kv: -kv[1])
        ups = [k for k, dv in cats if dv > 0.03][:3]
        downs = [k for k, dv in reversed(cats) if dv < -0.03][:3]
        label = lambda ks: " and ".join(_lab(k) for k in ks)  # noqa: E731
        if m.each_category:
            line = f"{m.team_names[t]}: {d:+.2f} {per}"
        else:
            line = f"{m.team_names[t]}: weekly win chance {d:+.1f} pts"
            if "fpts" in o.categories:
                f = o.categories["fpts"]
                line += f" ({fp_text(f['weekly_before'])} → {fp_text(f['weekly_after'])} FP a week)"
        parts = []
        if ups:
            parts.append(f"better in {label(ups)}")
        if downs:
            parts.append(f"worse in {label(downs)}")
        if o.playoff_delta is not None:
            parts.append(f"playoffs {o.playoff_before:.0%} → {o.playoff_after:.0%}")
        if o.punts:
            parts.append(f"punting {label(o.punts)}")
        out.append(" · ".join([line, *parts]))
    return out


_LABELS = {"pts": "PTS", "reb": "REB", "ast": "AST", "stl": "STL", "blk": "BLK", "tpm": "3PM", "fgp": "FG%", "ftp": "FT%",
           "tov": "TO", "ato": "A/TO", "fgm": "FGM", "ftm": "FTM", "fpts": "points"}


def _lab(k: str) -> str:
    return _LABELS.get(k, k)


# ---------------------------------------------------------------- suggestions (brief §7.4)

def sensitivities(m: LeagueModel, weekly: list[dict[int, TeamWeek]], team: int) -> dict[str, float]:
    """∂(team's weekly share of matchups won) / ∂(one more unit of each weekly category total), averaged over
    remaining weeks and opponents. It's the slope of the same normal model the full evaluation uses."""
    import math
    out = {}
    n = max(len(m.cats), 1) if m.each_category else 1
    for k in m.keys:
        acc, cnt = 0.0, 0
        for wk in weekly:
            a = wk[team]
            for u, b in wk.items():
                if u == team:
                    continue
                sd = math.sqrt(a.var.get(k, 0.0) + b.var.get(k, 0.0)) or 1e-9
                d = (a.mean[k] - b.mean[k]) * (-1 if k in ("tov",) else 1)
                acc += math.exp(-0.5 * (d / sd) ** 2) / (math.sqrt(2 * math.pi) * sd)
                cnt += 1
        out[k] = (acc / cnt if cnt else 0.0) * (-1 if k == "tov" else 1) / n
    return out


def weekly_games(m: LeagueModel, p: PlayerModel) -> float:
    """Expected games per remaining week for a player: his NBA team's schedule × how often he plays."""
    weeks = m.remaining_weeks
    if not weeks:
        return 0.0
    days = [d for w in weeks for d in w.days() if d >= m.as_of]
    games = sum(1 for d in days if p.nba_team in m.playing.get(d, set()))
    if p.injury_status == "out":
        out_days = [d for d in days if p.nba_team in m.playing.get(d, set()) and (d < p.expected_return if p.expected_return else False)]
        games = max(0, games - (len(out_days) if p.expected_return else int(m.cfg["availability"]["out_default_games_missed"])))
    from .model import lineup_availability
    return games * lineup_availability(m, p) / len(weeks)


def lockin_games(m: LeagueModel, p: PlayerModel) -> float:
    """Lock-in leagues: a typical week's expected locked score in units of his per-game projection."""
    from .lockin import week_factor
    from .model import lineup_availability
    weeks = m.remaining_weeks
    if not weeks:
        return 0.0
    lc = m.cfg.get("lockin") or {}
    days = [d for w in weeks for d in w.days() if d >= m.as_of]
    n = sum(1 for d in days if p.nba_team in m.playing.get(d, set())) / len(weeks)
    cv = float(lc.get("fallback_cv", 0.35))  # the same spread for everyone (D76)
    share = weekly_games(m, p) / n if n else 0.0  # injuries and missed-games history
    return week_factor(max(n, 0.0), lineup_availability(m, p), cv, float(lc.get("sd_shrink", 0.5))) * min(share / max(lineup_availability(m, p), 1e-6), 1.0)


def linear_gain(m: LeagueModel, team: int, sens: dict[str, float], totals: dict[str, float], start_rate: float,
                ins: list[PlayerModel], outs: list[PlayerModel]) -> float:
    """First-order change in a team's weekly share from swapping players (the shortlist proxy)."""
    from .valuation import PROJ_KEY
    gain = 0.0
    for sign, group in ((1, ins), (-1, outs)):
        for p in group:
            g = weekly_games(m, p) * start_rate
            if m.settings.lock_in and m.weights:  # one locked game a week counts (D75): his week ≈ a few chances at one score
                g = lockin_games(m, p)
            for k, sk in sens.items():
                if k == "fpts":
                    gain += sign * sk * g * sum(p.per_game.get(PROJ_KEY.get(s, s), 0.0) * w for s, w in (m.weights or {}).items())
                elif k in ("fgp", "ftp"):
                    mk, at = ("fgm", "fga") if k == "fgp" else ("ftm", "fta")
                    team_att = totals.get(at, 0.0)
                    if team_att:
                        pct = totals[mk] / team_att
                        gain += sign * sk * g * (p.per_game.get(mk, 0.0) - pct * p.per_game.get(at, 0.0)) / team_att
                elif k == "ato":
                    continue
                else:
                    gain += sign * sk * g * p.per_game.get(PROJ_KEY.get(k, k), 0.0)
    return gain


def suggest_trades(m: LeagueModel, team: int, base: Baseline) -> list[dict[str, Any]]:
    """Trades worth offering (D57): 1-for-1, 2-for-1, 1-for-2 and 2-for-2 deals with every other team that help this
    team, that the other manager would likely accept (market check: whoever lands the best player pays for him), and
    that don't cost the other team more than `suggestion_partner_floor` on paper.

    Stage 1 scores every candidate with a first-order (linear) version of the team model; stage 2 runs the full
    evaluation on a shortlist spread across partners.
    """
    tc = m.cfg["trades"]
    profiles = {t: category_profile(m, base.weekly, t) for t in m.team_ids}
    sens = {}
    for t in m.team_ids:
        punts = team_punts(m, t, profiles[t])[0]
        sens[t] = {k: (0.0 if k in punts else v) for k, v in sensitivities(m, base.weekly, t).items()}
    first = base.weekly[0] if base.weekly else {}
    # Per-game projected weekly totals and the share of scheduled games that actually get started.
    totals = {t: {k: sum(wk[t].detail["totals"].get(k, 0.0) for wk in base.weekly) / max(len(base.weekly), 1)
                  for k in ("fgm", "fga", "ftm", "fta")} for t in m.team_ids}
    start_rate = {}
    for t in m.team_ids:
        sched = sum(weekly_games(m, m.players[p]) for p in m.rosters[t] if p in m.players) or 1.0
        starts = sum(wk[t].detail.get("games", 0.0) for wk in base.weekly) / max(len(base.weekly), 1)
        start_rate[t] = min(1.0, starts / sched)
    del first

    def top(t: int) -> list[int]:
        return sorted((p for p in m.rosters[t] if p in m.players and m.players[p].projected),
                      key=lambda p: -m.players[p].lineup_value)[: tc["suggestion_top_players"]]

    fa = m.free_agents()[:15]
    cache: dict[tuple[int, int], float] = {}

    def contrib(t: int, pid: int) -> float:
        """One player's first-order contribution to team t (cached: the search reuses it thousands of times)."""
        if (t, pid) not in cache:
            cache[(t, pid)] = linear_gain(m, t, sens[t], totals[t], start_rate[t], [m.players[pid]], [])
        return cache[(t, pid)]

    best_fa = {t: max((contrib(t, p.player_id) for p in fa), default=0.0) for t in m.team_ids}
    ranked_roster = {t: sorted((p for p in m.rosters[t] if p in m.players), key=lambda p: contrib(t, p)) for t in m.team_ids}

    def gain(t: int, out_ids: tuple[int, ...], in_ids: tuple[int, ...]) -> float:
        g = sum(contrib(t, p) for p in in_ids) - sum(contrib(t, p) for p in out_ids)
        extra = len(in_ids) - len(out_ids)
        if extra > 0:  # must drop: the least valuable remaining players
            g -= sum(contrib(t, p) for p in [p for p in ranked_roster[t] if p not in out_ids][:extra])
        elif extra < 0:  # frees a spot: the best free agent
            g += best_fa[t] * -extra
        return g

    candidates: dict[int, list[tuple[float, int, tuple[int, ...], tuple[int, ...]]]] = {}
    mine = top(team)
    for other in m.team_ids:
        if other == team:
            continue
        theirs = top(other)
        found = []
        for n_out, n_in in ((1, 1), (2, 1), (1, 2), (2, 2)):
            for give in combinations(mine, n_out):
                for get in combinations(theirs, n_in):
                    g_me, g_them = gain(team, give, get), gain(other, get, give)
                    if g_me <= 0 or g_them < -float(tc.get("suggestion_partner_floor", 0.02)):
                        continue
                    mk = market_check(m, [TradeItem(team, other, p) for p in give] + [TradeItem(other, team, p) for p in get])
                    if mk is not None and (not mk["realistic"] or mk["gets"] < 1.0):
                        continue  # the other manager wouldn't take it, or nobody in it is above waiver level (D57)
                    found.append((g_me + 0.25 * min(g_them, 0.0), other, give, get))
        found.sort(key=lambda c: -c[0])
        candidates[other] = found
    # Spread full evaluations across partners: the best few per team, then fill by proxy score.
    per_partner = max(1, tc["suggestion_candidates"] // max(1, len(candidates)))
    shortlist = [c for found in candidates.values() for c in found[:per_partner]]
    rest = sorted((c for found in candidates.values() for c in found[per_partner:]), key=lambda c: -c[0])
    shortlist += rest[: max(0, tc["suggestion_candidates"] - len(shortlist))]

    results = []
    for proxy, other, give, get in shortlist:
        items = [TradeItem(team, other, p) for p in give] + [TradeItem(other, team, p) for p in get]
        ev = evaluate_trade(m, items, sims=0, seed=0, base=base)
        if not ev.valid:
            continue
        d_me, d_them = ev.teams[team].delta, ev.teams[other].delta
        # Worth offering (D57): it helps you, the other manager would likely accept it (market check: whoever lands
        # the best player pays for him), and it isn't lopsided against them on paper either.
        floor = -float(tc.get("suggestion_partner_floor", 0.02))
        if d_me >= tc["suggestion_min_gain"] and d_them >= floor and (ev.market is None or ev.market["realistic"]):
            results.append({"partner": other, "give": list(give), "get": list(get), "delta_me": d_me, "delta_them": d_them,
                            "fairness": d_me + 0.5 * min(d_them, 0.0) + 0.25 * max(d_them, 0.0), "proxy": proxy, "evaluation": ev,
                            "market": ev.market})
    results.sort(key=lambda r: -r["fairness"])
    return results[: tc["suggestion_results"]]
