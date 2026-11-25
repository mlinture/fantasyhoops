"""Monte Carlo playoff odds (brief §6.5). Pure functions; vectorized across simulations.

Each remaining week, every matchup's outcome is sampled from the normal model in team_strength (per category, or
points). Standings: win percentage, then points-for (points leagues) or total categories won (most-categories
leagues), then a random draw. each_category leagues already count every category as a W/L, so the random draw
is the only tiebreak there. Real leagues' tiebreakers vary; this is the documented default.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .team_strength import TeamWeek
from .valuation import LOWER_IS_BETTER


@dataclass
class SimResult:
    playoff_pct: dict[int, float]
    exp_seed: dict[int, float]
    exp_final_wins: dict[int, float]
    seed_dist: dict[int, list[float]]  # P(finishing 1st … nth)
    sims: int
    seed: int


def simulate_season(
    teams: list[int],
    records: dict[int, dict[str, int]],
    remaining: list[list[tuple[int, int]]],
    weekly: list[dict[int, TeamWeek]],  # aligned with `remaining`: each team's projection for that week
    scoring_type: str,
    cats: list[str],
    each_category: bool,
    playoff_teams: int,
    sims: int,
    seed: int,
    points_for: dict[int, float] | None = None,
    strength_sd: dict[str, float] | None = None,
) -> SimResult:
    rng = np.random.default_rng(seed)
    idx = {t: i for i, t in enumerate(teams)}
    n = len(teams)
    W = np.tile(np.array([records[t]["w"] + 0.5 * records[t]["t"] for t in teams], dtype=float), (sims, 1))
    G = np.tile(np.array([records[t]["w"] + records[t]["l"] + records[t]["t"] for t in teams], dtype=float), (sims, 1))
    PF = np.tile(np.array([(points_for or {}).get(t, 0.0) for t in teams], dtype=float), (sims, 1))
    start_w = W[0].copy()

    keys = ["fpts"] if scoring_type == "points" else cats
    sign = np.array([-1.0 if k in LOWER_IS_BETTER else 1.0 for k in keys])

    # Season-long strength shock per sim × team × key (see strength_sd in config): shared by all of a team's weeks.
    shock = np.zeros((sims, n, len(keys)))
    if strength_sd and weekly:
        for t, i in idx.items():
            for j, k in enumerate(keys):
                typical = float(np.mean([abs(w[t].mean[k]) for w in weekly if t in w]))
                if k in ("fgp", "ftp"):
                    sd = strength_sd.get("pct", 0.0)
                elif k == "ato":
                    sd = strength_sd.get("ratio", 0.0) * typical
                else:
                    sd = strength_sd.get("share", 0.0) * typical
                shock[:, i, j] = rng.normal(0.0, sd, size=sims)

    for matchups, proj in zip(remaining, weekly):
        for a, b in matchups:
            ma = np.array([proj[a].mean[k] for k in keys]); va = np.array([proj[a].var.get(k, 0.0) for k in keys])
            mb = np.array([proj[b].mean[k] for k in keys]); vb = np.array([proj[b].var.get(k, 0.0) for k in keys])
            xa = rng.normal(ma + shock[:, idx[a], :], np.sqrt(va))
            xb = rng.normal(mb + shock[:, idx[b], :], np.sqrt(vb))
            a_wins = ((xa - xb) * sign) > 0  # continuous samples: ties have probability zero
            ia, ib = idx[a], idx[b]
            if scoring_type == "points":
                wa = a_wins[:, 0].astype(float)
                W[:, ia] += wa; W[:, ib] += 1 - wa  # noqa: E702
                G[:, ia] += 1; G[:, ib] += 1  # noqa: E702
                PF[:, ia] += xa[:, 0]; PF[:, ib] += xb[:, 0]  # noqa: E702
            else:
                ca = a_wins.sum(axis=1).astype(float)
                cb = len(keys) - ca
                if each_category:
                    W[:, ia] += ca; W[:, ib] += cb  # noqa: E702
                    G[:, ia] += len(keys); G[:, ib] += len(keys)  # noqa: E702
                else:
                    wa = (ca > cb) + 0.5 * (ca == cb)
                    W[:, ia] += wa; W[:, ib] += 1 - wa  # noqa: E702
                    G[:, ia] += 1; G[:, ib] += 1  # noqa: E702
                    PF[:, ia] += ca; PF[:, ib] += cb  # noqa: E702

    pct = np.where(G > 0, W / np.maximum(G, 1), 0.5)
    # Lexicographic standings key: win %, then points-for / categories won, then a random draw.
    pf_scaled = PF / (np.abs(PF).max() + 1.0) * 1e-6
    key = pct + pf_scaled + rng.random((sims, n)) * 1e-9
    order = np.argsort(-key, axis=1)  # order[s, k] = team index finishing k-th
    rank = np.empty_like(order)
    rank[np.arange(sims)[:, None], order] = np.arange(n)[None, :]

    seed_dist = np.stack([(rank == k).mean(axis=0) for k in range(n)], axis=1)  # [team, place]
    playoff = (rank < playoff_teams).mean(axis=0)
    return SimResult(
        playoff_pct={t: float(playoff[i]) for t, i in idx.items()},
        exp_seed={t: float(rank[:, i].mean() + 1) for t, i in idx.items()},
        exp_final_wins={t: float(start_w[i] + (W[:, i] - start_w[i]).mean()) for t, i in idx.items()},
        seed_dist={t: seed_dist[i].round(4).tolist() for t, i in idx.items()},
        sims=sims,
        seed=seed,
    )
