"""Player valuation (brief §5.3–5.6) — the one place player value is computed.

Rankings, team strength and trades must all call into this module. Pure functions only.

What's kept from the original app (see DECISIONS.md): the category z-score method (volume-weighted FG%/FT%,
negated TO), the value-source availability multipliers, the 12–100 display scale, the dynasty age curve,
and the tier rule. What's added from the brief: projections as input, an iterated top-N pool for z-score
means/SDs, replacement level and VORP (per game and rest-of-season), and per-game vs total rankings.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any, Literal

import numpy as np

# Category keys match the frontend's (src/lib/league.ts).
ALL_CATS = ("pts", "reb", "ast", "stl", "blk", "tpm", "fgp", "ftp", "tov", "ato", "fgm", "ftm")
LOWER_IS_BETTER = ("tov",)
PTS_STATS = ("pts", "reb", "ast", "stl", "blk", "tpm", "tov", "fgm", "fga", "ftm", "fta",
             "dd", "td", "pts40", "pts50", "reb20", "ast15")  # the last six: bonus events per game (engine/bonuses.py)
NINE_CAT = ("pts", "reb", "ast", "stl", "blk", "tpm", "fgp", "ftp", "tov")
# Our projection keys for the frontend's stat names.
PROJ_KEY = {"tpm": "fg3m"}

Format = Literal["dynasty", "redraft"]
Mode = Literal["per_game", "total"]


@dataclass
class ValuationSettings:
    scoring: Literal["cats", "points"] = "cats"
    cats: tuple[str, ...] = NINE_CAT
    weights: dict[str, float] = field(default_factory=dict)  # points leagues, keyed by PTS_STATS
    format: Format = "redraft"
    source: str = "model"  # value source id, from config [valuation.sources]
    num_teams: int | None = None  # None = config default
    roster_spots: int | None = None
    punt: tuple[str, ...] = ()  # categories to ignore (team-specific value, brief §5.4.6)
    lock_in: bool = False  # points: one locked game per player per week counts (D75)


@dataclass
class PlayerInput:
    player_id: int
    age: int | None
    positions: list[str]
    per_game: dict[str, float]  # from projections
    expected_games: float
    availability_rate: float
    injury_status: str
    missed_share: float | None = None  # Out with a known return date: share of remaining team games he misses
    long_term: str | None = None  # "career" (retired / stepped away) or "season" (season over), from the injury note (D61)
    sentiment: dict[str, Any] | None = None  # expert takes: {"redraft": -1..1, "dynasty": -1..1, "takes": [...]} (D39)


@dataclass
class Valued:
    player_id: int
    value: float  # 12–100 display value (per-game ranking, the original app's scale)
    value_total_display: float  # 12–100 display value for the rest-of-season ranking
    value_per_game: float  # z-sum (cats) or fantasy points per game (points)
    value_total: float  # value_per_game × expected games
    vorp_per_game: float
    vorp_total: float
    z: dict[str, float]  # every category, so the UI can show any of them
    fpts: float  # fantasy points per game under the league's weights (0 in cats leagues without weights)
    rank_per_game: int = 0
    rank_total: int = 0
    tier: int = 0
    tier_total: int = 0
    pos_rank: str = ""
    pos_rank_total: str = ""
    explain: dict[str, Any] = field(default_factory=dict)  # every intermediate number, for the UI's breakdown


@dataclass
class PoolStats:
    mean: dict[str, float]
    sd: dict[str, float]
    fg_pct: float
    ft_pct: float
    size: int
    iterations: int
    converged: bool


# ---------------------------------------------------------------- category math

def cat_raw(pg: dict[str, float], cat: str, pool_fg: float, pool_ft: float) -> float:
    if cat == "fgp":
        return (pg["fg_pct"] - pool_fg) * pg["fga"]  # volume-weighted impact
    if cat == "ftp":
        return (pg["ft_pct"] - pool_ft) * pg["fta"]
    if cat == "ato":
        return pg["ast"] / max(pg["tov"], 0.5)
    return pg[PROJ_KEY.get(cat, cat)]


def _pool_stats(players: list[PlayerInput], idx: np.ndarray) -> tuple[float, float, dict[str, float], dict[str, float]]:
    pool = [players[i] for i in idx]
    fga = sum(p.per_game["fga"] for p in pool)
    fta = sum(p.per_game["fta"] for p in pool)
    pool_fg = sum(p.per_game["fgm"] for p in pool) / fga if fga else 0.0  # Σ makes / Σ attempts, not mean of %
    pool_ft = sum(p.per_game["ftm"] for p in pool) / fta if fta else 0.0
    mean, sd = {}, {}
    for c in ALL_CATS:
        vals = np.array([cat_raw(p.per_game, c, pool_fg, pool_ft) for p in pool])
        mean[c] = float(vals.mean()) if len(vals) else 0.0
        s = float(vals.std()) if len(vals) else 0.0
        sd[c] = s if s > 1e-9 else 1.0
    return pool_fg, pool_ft, mean, sd


def z_matrix(players: list[PlayerInput], pool_fg: float, pool_ft: float, mean: dict[str, float], sd: dict[str, float]) -> dict[str, np.ndarray]:
    out = {}
    for c in ALL_CATS:
        raw = np.array([cat_raw(p.per_game, c, pool_fg, pool_ft) for p in players])
        z = (raw - mean[c]) / sd[c]
        out[c] = -z if c in LOWER_IS_BETTER else z
    return out


def h2h_total(z: dict[str, np.ndarray], cats: tuple[str, ...], hc: dict[str, Any] | None) -> tuple[np.ndarray, dict[str, Any]]:
    """Category total for head-to-head play (D58). Per-category z-scores stay as they are; the total changes two ways:
    1. Tails compressed: beyond ±`tail_start`, a z-score counts `tail_slope` as much. Category distributions are
       heavy-tailed, not normal, and in H2H winning a category by a mile still wins one category.
    2. A star's worst category is partly forgiven: whoever owns a star builds around (punts) the category the star
       hurts most. Forgiveness is up to `punt_weight` of that category, scaled by how good the player is apart
       from it (full at the pool's `punt_full_rank`, none at `punt_zero_rank` and below)."""
    if not hc or not hc.get("enabled"):
        return sum(z[c] for c in cats), {}
    k, sl = float(hc["tail_start"]), float(hc["tail_slope"])
    zc = {c: np.where(np.abs(z[c]) > k, np.sign(z[c]) * (k + (np.abs(z[c]) - k) * sl), z[c]) for c in cats}
    total = sum(zc[c] for c in cats)
    mat = np.vstack([zc[c] for c in cats])
    worst_i = mat.argmin(axis=0)
    worst = mat.min(axis=0)
    base = total - worst  # the player's value with his worst category punted
    srt = np.sort(base)[::-1]
    hi = float(srt[min(int(hc["punt_full_rank"]), len(srt) - 1)])
    lo = float(srt[min(int(hc["punt_zero_rank"]), len(srt) - 1)])
    share = np.clip((base - lo) / ((hi - lo) or 1.0), 0.0, 1.0) * float(hc["punt_weight"])
    forgiven = np.where(worst < 0, -worst * share, 0.0)
    return total + forgiven, {"compressed": zc, "worst_cat": [cats[i] for i in worst_i], "worst_z": worst, "forgiven": forgiven}


def category_values(players: list[PlayerInput], cats: tuple[str, ...], pool_size: int, iterations: int,
                    hc: dict[str, Any] | None = None) -> tuple[dict[str, np.ndarray], np.ndarray, PoolStats]:
    """Z-scores against an iterated top-N pool (brief §5.4.1): score everyone, keep the top N, recompute the
    pool's means and SDs, repeat until the pool stops changing."""
    n = len(players)
    idx = np.arange(n)
    prev: set[int] | None = None
    converged = False
    it = 0
    for it in range(1, max(iterations, 1) + 1):
        pool_fg, pool_ft, mean, sd = _pool_stats(players, idx)
        z = z_matrix(players, pool_fg, pool_ft, mean, sd)
        total, _ = h2h_total(z, cats, hc)
        idx = np.argsort(-total, kind="stable")[: min(pool_size, n)]
        cur = set(idx.tolist())
        if cur == prev:
            converged = True
            break
        prev = cur
    # Final pass so z-scores are measured against the final pool.
    pool_fg, pool_ft, mean, sd = _pool_stats(players, idx)
    z = z_matrix(players, pool_fg, pool_ft, mean, sd)
    total, info = h2h_total(z, cats, hc)
    if info:
        z = {**z, "_h2h": info}  # type: ignore[dict-item]
    return z, total, PoolStats(mean, sd, pool_fg, pool_ft, len(idx), it, converged)


def lockin_weeks(players: list[PlayerInput], games: np.ndarray, cfg: dict[str, Any]) -> np.ndarray:
    """Lock-in leagues (D75): a player's rest of season is worth (weeks he's around) × (a typical week's locked score
    ÷ his per-game mean), not games × per game. More games in a week only add more chances at one good score, and a
    missed game costs little when another follows."""
    from .lockin import week_factor
    lc = cfg.get("lockin") or {}
    per_week = float(lc.get("games_per_week", 3.5))
    cv, shrink = float(lc.get("fallback_cv", 0.35)), float(lc.get("sd_shrink", 0.5))
    cache: dict[float, float] = {}
    out = np.zeros(len(players))
    for i, p in enumerate(players):
        rate = p.availability_rate
        possible = p.expected_games / rate if rate > 0 else p.expected_games
        if possible <= 0:
            continue
        prob = round(min(max(games[i] / possible, 0.0), 1.0), 2)
        if prob not in cache:
            cache[prob] = week_factor(per_week, prob, cv, shrink)
        out[i] = possible / per_week * cache[prob]
    return out


def fantasy_points(pg: dict[str, float], weights: dict[str, float]) -> float:
    return sum(pg.get(PROJ_KEY.get(k, k), 0.0) * weights.get(k, 0.0) for k in PTS_STATS)


# ---------------------------------------------------------------- display scale (original app)

def normalize(xs: np.ndarray) -> np.ndarray:
    lo, hi = float(xs.min()), float(xs.max())
    return 12 + 88 * (xs - lo) / ((hi - lo) or 1.0)


def age_multiplier(age: int | None, curve: list[list[float]]) -> float:
    if age is None:
        return 1.0
    for max_age, mult in curve:
        if age <= max_age:
            return mult
    return curve[-1][1]


def source_games(p: PlayerInput, source: dict[str, float]) -> float:
    """Rest-of-season games credited under a value source. The projection's expected games assume he keeps missing
    games at his track-record rate; `games_weight` says how much of that the source believes (Durability 1,
    Balanced ½, Per-Game 0 = every remaining game he isn't known to be out for). Known injuries always count."""
    w = float(source.get("games_weight", 1.0))
    rate = p.availability_rate
    if rate <= 0 or w >= 1.0:
        return p.expected_games
    possible = p.expected_games / rate  # remaining games minus known absences
    return possible * (1.0 - w * (1.0 - rate))


def availability_multiplier(p: PlayerInput, source: dict[str, float], fmt: Format, full_credit: float) -> float:
    if p.long_term == "career":  # retired or stepped away: no value now or later (D61)
        return float(source.get("out_career", 0.0))
    played = min(p.availability_rate / full_credit, 1.0)
    m = source["base"] + source["slope"] * played
    if p.injury_status == "out":
        if p.missed_share is not None:
            # Known return date: the penalty scales with how much of the remaining season he misses. Out for
            # three days ≈ no penalty; out for the season ≈ the source's full-season multiplier in redraft, and the
            # source's dynasty penalty in dynasty (the long-term view barely cares about a short absence).
            # Curved (D47): missing a quarter of the season costs little, missing all of it costs everything, and the
            # discount shrinks every day he gets closer to his return.
            full = source.get("out_redraft_season", source["out_redraft"]) if fmt == "redraft" else source["out_dynasty"]
            m *= 1 - (p.missed_share ** float(source.get("out_curve", 1.0))) * (1 - full)
        else:
            m *= source["out_dynasty" if fmt == "dynasty" else "out_redraft"]
    return m


def display_scale(score: np.ndarray, players: list[PlayerInput], fmt: Format, dyn: dict[str, Any]) -> np.ndarray:
    return display_scale_steps(score, players, fmt, dyn)[0]


def display_scale_steps(score: np.ndarray, players: list[PlayerInput], fmt: Format, dyn: dict[str, Any]) -> tuple[np.ndarray, list[dict[str, float]]]:
    """12–100 display scale, plus every intermediate number per player (for the "how is this calculated" view)."""
    lo, hi = float(score.min()), float(score.max())
    s = normalize(score)
    steps = [{"score": float(x), "pool_low": lo, "pool_high": hi, "scaled": float(v)} for x, v in zip(score, s)]
    if fmt == "dynasty":
        mult = [age_multiplier(p.age, dyn["age_curve"]) for p in players]
        bonus = [max(0, dyn["youth_bonus_below_age"] - (p.age or 99)) * dyn["youth_bonus_per_year"] for p in players]
        pre = np.array([v * m + b for v, m, b in zip(s, mult, bonus)])
        lo2, hi2 = float(pre.min()), float(pre.max())
        s = normalize(pre)
        for st, m, b, x, v in zip(steps, mult, bonus, pre, s):
            st.update(age_mult=m, youth_bonus=b, dynasty_score=float(x), dynasty_low=lo2, dynasty_high=hi2, final=float(v))
    else:
        for st, v in zip(steps, s):
            st["final"] = float(v)
    return np.round(s, 1), steps


def assign_tiers(values: list[float], gap: float, max_size: int) -> list[int]:
    tiers, tier, size = [], 1, 0
    for i, v in enumerate(values):
        if i > 0 and (values[i - 1] - v > gap or size >= max_size):
            tier += 1
            size = 0
        tiers.append(tier)
        size += 1
    return tiers


# ---------------------------------------------------------------- main entry

def value_players(players: list[PlayerInput], settings: ValuationSettings, cfg: dict[str, Any]) -> tuple[list[Valued], dict[str, Any]]:
    vc = cfg["valuation"]
    players = [p for p in players if p.per_game.get("min", 0) >= vc["min_projected_minutes"]]
    if not players:
        return [], {"pool_size": 0}
    num_teams = settings.num_teams or vc["num_teams"]
    roster = settings.roster_spots or vc["roster_spots"]
    pool_n = num_teams * roster

    cats = tuple(c for c in (settings.cats or NINE_CAT) if c in ALL_CATS and c not in settings.punt) or NINE_CAT
    z, ztotal, pool = category_values(players, cats, pool_n, vc["pool_iterations"], vc.get("h2h"))
    h2h = z.pop("_h2h", None) if isinstance(z, dict) else None  # type: ignore[arg-type]
    weights = settings.weights or {}
    fpts = np.array([fantasy_points(p.per_game, weights) for p in players]) if weights else np.zeros(len(players))
    per_game = ztotal if settings.scoring == "cats" else fpts
    src = vc["sources"].get(settings.source) or vc["sources"]["model"]
    games = np.array([source_games(p, src) for p in players])
    total = per_game * games
    if settings.lock_in and settings.scoring == "points":
        total = per_game * lockin_weeks(players, games, cfg)

    # Replacement level: the best player likely on waivers, i.e. player #N+1 (brief §5.5).
    def replacement(xs: np.ndarray) -> float:
        srt = np.sort(xs)[::-1]
        return float(srt[min(pool_n, len(srt) - 1)])
    vorp_pg = per_game - replacement(per_game)
    vorp_tot = total - replacement(total)

    # Display value, per-game ranking — the original recipe (score × availability multiplier), with one fix:
    # multiplying a *negative* z-sum by a factor < 1 moved it toward zero, i.e. missing games *raised* the value.
    # Now the penalty always lowers the score by the same fraction of its size: x·m for x ≥ 0 (unchanged),
    # x·(2 − m) for x < 0. (Shifting everything positive first was tried and rejected: it inflates the
    # penalty for stars, e.g. an Out superstar fell from 4th to 26th.)
    avail = np.array([availability_multiplier(p, src, settings.format, vc["availability"]["full_credit_rate"]) for p in players])
    adjusted = np.where(per_game >= 0, per_game * avail, per_game * (2 - avail))
    # Done for good (any format) or for the season (redraft): the bottom of the pool, not "zero", which in category
    # leagues is an average player (D61).
    gone = np.array([p.long_term == "career" or (p.long_term == "season" and settings.format == "redraft") for p in players])
    if gone.any():
        adjusted = np.where(gone, adjusted.min(), adjusted)
        total = np.where(gone, total.min(), total)
    shown, steps_pg = display_scale_steps(adjusted, players, settings.format, vc["dynasty"])
    # Rest-of-season ranking: expected games already carry availability, so no source multiplier here.
    shown_total, steps_tot = display_scale_steps(total - total.min(), players, settings.format, vc["dynasty"])
    rep_pg, rep_tot = replacement(per_game), replacement(total)

    # Expert sentiment (D39): a bounded nudge on the display value, after scaling, so it moves a player at most
    # ±max_points (about a tier) and never touches projections, VORP or anything the trade/waiver engines use.
    sc = cfg.get("sentiment") or {}
    max_pts = float(sc.get("max_points", 0.0)) if sc.get("enabled") else 0.0
    sent = np.array([(p.sentiment or {}).get(settings.format, 0.0) for p in players])
    nudge = np.round(sent * max_pts, 1)
    shown = np.clip(shown + nudge, 12.0, 100.0)
    shown_total = np.clip(shown_total + nudge, 12.0, 100.0)

    out = [
        Valued(
            player_id=p.player_id,
            value=float(shown[i]),
            value_total_display=float(shown_total[i]),
            value_per_game=round(float(per_game[i]), 4),
            value_total=round(float(total[i]), 3),
            vorp_per_game=round(float(vorp_pg[i]), 4),
            vorp_total=round(float(vorp_tot[i]), 3),
            z={c: round(float(z[c][i]), 3) for c in ALL_CATS},
            fpts=round(float(fpts[i]), 2),
            explain={
                "per_game_score": float(per_game[i]), "availability_multiplier": float(avail[i]),
                **({"h2h": {"raw_total": round(float(sum(z[c][i] for c in cats)), 3), "worst_cat": h2h["worst_cat"][i],
                            "worst_z": round(float(h2h["worst_z"][i]), 2), "forgiven": round(float(h2h["forgiven"][i]), 2),
                            "compressed": {c: round(float(h2h["compressed"][c][i]), 2) for c in cats
                                           if abs(float(h2h["compressed"][c][i]) - float(z[c][i])) > 0.005}}}
                   if h2h and settings.scoring == "cats" else {}),
                "adjusted_score": float(adjusted[i]), "per_game_scale": steps_pg[i],
                "expected_games": float(games[i]), "projected_games": p.expected_games, "games_weight": float(src.get("games_weight", 1.0)), "total_score": float(total[i]), "total_floor": float(total.min()),
                "total_scale": steps_tot[i], "replacement_per_game": rep_pg, "replacement_total": rep_tot,
                "sentiment": {"score": float(sent[i]), "points": float(nudge[i]), "max_points": max_pts,
                              "summary": (p.sentiment or {}).get("summary")},
            },
        )
        for i, p in enumerate(players)
    ]
    by_id = {p.player_id: p for p in players}

    def rank(key, rank_attr: str, tier_attr: str, pos_attr: str, display_attr: str) -> None:
        ordered = sorted(out, key=key)
        tiers = assign_tiers([getattr(v, display_attr) for v in ordered], vc["tier_gap"], vc["tier_max_size"])
        pos_count: dict[str, int] = {}
        for i, v in enumerate(ordered):
            setattr(v, rank_attr, i + 1)
            setattr(v, tier_attr, tiers[i])
            primary = (by_id[v.player_id].positions or ["?"])[0]
            pos_count[primary] = pos_count.get(primary, 0) + 1
            setattr(v, pos_attr, f"{primary}{pos_count[primary]}")

    # Per-game ranking sorts by the display value, as the app always has. The total ranking sorts by
    # value_total_display, which in redraft is a monotonic transform of VORP total (brief §5.5: sort by VORP);
    # in dynasty it also carries the age curve.
    rank(lambda v: (-v.value, -v.vorp_per_game), "rank_per_game", "tier", "pos_rank", "value")
    rank(lambda v: (-v.value_total_display, -v.vorp_total), "rank_total", "tier_total", "pos_rank_total", "value_total_display")

    meta = {
        "pool_size": pool.size, "pool_iterations": pool.iterations, "pool_converged": pool.converged,
        "pool_fg_pct": round(pool.fg_pct, 4), "pool_ft_pct": round(pool.ft_pct, 4),
        "replacement_per_game": round(replacement(per_game), 4), "replacement_total": round(replacement(total), 3),
        "cats": list(cats), "ranked": len(out),
    }
    return out, meta


def age_at(birthdate: date | None, on: date) -> int | None:
    if birthdate is None:
        return None
    return on.year - birthdate.year - ((on.month, on.day) < (birthdate.month, birthdate.day))
