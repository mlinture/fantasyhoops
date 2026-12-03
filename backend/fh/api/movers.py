"""Risers and fallers: who gained or lost the most value over a window, under the caller's own scoring, and why.

The "then" value is the weekly checkpoint run (projections made with only the games before that date), valued under
the same settings as "now", so a move is the model changing its mind, not a change of scoring. Each move is explained
from the two projections (minutes, the stats that moved the value, expected games, injury status) and from what he
actually did in the window.
"""

from __future__ import annotations

from datetime import date
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import load_config
from ..db import League, NbaTeam, Player, PlayerProjection, RosterEntry
from ..engine.valuation import Valued
from .main import (_line, _season_logs, checkpoint_runs, current_run, db, iso, parse_settings, player_payload,
                   valued_for)

router = APIRouter(prefix="/api", tags=["movers"])

# Stat names: projection keys → the frontend's labels, and the weights' keys.
LABEL = {"pts": "PTS", "reb": "REB", "ast": "AST", "stl": "STL", "blk": "BLK", "fg3m": "3PM", "tov": "TO",
         "fgm": "FGM", "fga": "FGA", "ftm": "FTM", "fta": "FTA", "oreb": "OREB", "dreb": "DREB"}
CAT_LABEL = {"pts": "PTS", "reb": "REB", "ast": "AST", "stl": "STL", "blk": "BLK", "tpm": "3PM", "tov": "TO",
             "fgp": "FG%", "ftp": "FT%", "fgm": "FGM", "ftm": "FTM", "ato": "A/TO", "oreb": "OREB", "dreb": "DREB"}
WEIGHT_KEY = {"tpm": "fg3m"}


def _stat_drivers(st, v_now: Valued, v_then: Valued, pg_now: dict[str, float], pg_then: dict[str, float]) -> list[dict[str, Any]]:
    """What moved his per-game value, biggest first. Points: weight × change in the projected stat.
    Categories: change in each counted category's z-score."""
    out = []
    if st.scoring == "points":
        for k, w in (st.weights or {}).items():
            key = WEIGHT_KEY.get(k, k)
            if not w or key not in pg_now and key not in pg_then:
                continue
            a, b = pg_then.get(key, 0.0), pg_now.get(key, 0.0)
            eff = w * (b - a)
            if abs(eff) >= 0.05:
                out.append({"stat": LABEL.get(key, key.upper()), "from": round(a, 1), "to": round(b, 1), "effect": round(eff, 2), "unit": "FP"})
    else:
        for c in st.cats:
            if c in st.punt:
                continue
            a, b = v_then.z.get(c, 0.0), v_now.z.get(c, 0.0)
            if abs(b - a) >= 0.05:
                out.append({"stat": CAT_LABEL.get(c, c.upper()), "from": round(a, 2), "to": round(b, 2), "effect": round(b - a, 2), "unit": "z"})
    out.sort(key=lambda x: -abs(x["effect"]))
    return out


def _reasons(st, mode, v_now, v_then, pp_now: PlayerProjection, pp_then: PlayerProjection, played: dict | None,
             before: dict | None, drivers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Short, factual reasons for the move, most important first. Each has a kind (for the UI's icon/colour)."""
    r: list[dict[str, Any]] = []
    s_then, s_now = pp_then.injury_status or "healthy", pp_now.injury_status or "healthy"
    if s_then != s_now:
        r.append({"kind": "injury", "good": s_now == "healthy" or (s_then == "out"),
                  "text": ("Healthy again" if s_now == "healthy" else f"Now {s_now.replace('_', '-')}")
                          + (f", ~{pp_now.games_out} game{'s' if pp_now.games_out != 1 else ''}" if s_now == "out" and pp_now.games_out else "")})
    m_then, m_now = pp_then.per_game.get("min", 0.0), pp_now.per_game.get("min", 0.0)
    if abs(m_now - m_then) >= 1.0:
        r.append({"kind": "minutes", "good": m_now > m_then, "text": f"Minutes {m_then:.1f} → {m_now:.1f}"})
    role = ((pp_now.detail or {}).get("minutes") or {})
    if role.get("ramp"):
        x = role["ramp"]
        r.append({"kind": "role", "good": True, "text": f"Back after {x['missed']} games out, minutes rising ({x['last3']} last 3)"})
    if role.get("role"):
        x = role["role"]
        r.append({"kind": "role", "good": x["change"] == "promoted",
                  "text": ("Now starting" if x["change"] == "promoted" else "Moved to the bench") + f" ({x['starts_last5']} of last 5 starts)"})
    u = (pp_now.detail or {}).get("usage") or {}
    if u.get("multiplier") and abs(u["multiplier"] - 1) >= 0.02 and u.get("recent") and u.get("season"):
        r.append({"kind": "usage", "good": u["multiplier"] > 1, "text": f"Usage {u['season']}% → {u['recent']}% last 5"})
    if drivers:
        top = [d for d in drivers[:3] if (d["effect"] > 0) == (v_now.value >= v_then.value)] or drivers[:1]
        parts = []
        for d in top:
            if d["unit"] == "FP":
                parts.append(f"{d['stat']} {d['from']} → {d['to']} ({'+' if d['effect'] >= 0 else '−'}{abs(d['effect']):.1f} FP)")
            else:
                parts.append(f"{d['stat']} {'+' if d['effect'] >= 0 else '−'}{abs(d['effect']):.2f}")
        r.append({"kind": "stats", "good": v_now.value_per_game >= v_then.value_per_game, "text": ", ".join(parts)})
    if mode == "total" and abs(pp_now.expected_games - pp_then.expected_games) >= 3:
        r.append({"kind": "games", "good": pp_now.expected_games > pp_then.expected_games,
                  "text": f"Games left {pp_then.expected_games:.0f} → {pp_now.expected_games:.0f}"})
    key = "fpts" if st.scoring == "points" else "min"
    unit = "FP" if key == "fpts" else "min"
    if played:
        b = played[key]
        games = f"{played['gp']} game{'s' if played['gp'] != 1 else ''}"
        # First games this season: judged against what he was projected for then.
        ref = before[key] if before else (v_then.fpts if key == "fpts" else pp_then.per_game.get("min", 0.0))
        r.append({"kind": "played", "good": b >= ref,
                  "text": f"{b:.1f} {unit}/game over {games}"
                          + (f" (was {before[key]:.1f})" if before else " (season debut)")})
    elif before:
        r.append({"kind": "played", "good": False, "text": "Hasn't played lately"})
    else:
        r.append({"kind": "played", "good": False, "text": "Hasn't played this season"})
    return r


@router.get("/movers")
def movers(
    format: str = "redraft", source: str = "model", scoring: str = "cats", cats: str | None = None,
    weights: str | None = None, punt: str | None = None, mode: Literal["per_game", "total"] = "per_game",
    weeks: int = Query(4, ge=1, le=8, description="window: compare with the checkpoint this many weeks ago"),
    limit: int = Query(15, ge=1, le=100), pool: int | None = Query(None, ge=20, le=600),
    league_id: int | None = None, s: Session = Depends(db),
) -> dict[str, Any]:
    from .main import resolve_settings
    st, _, pos, pos_tag = resolve_settings(s, league_id, format, source, scoring, cats, weights, punt)
    cfg = load_config()
    mc = cfg.get("movers", {})
    pool = pool or int(mc.get("pool_rank", 200))
    run = current_run(s)
    checkpoints = checkpoint_runs(s, run.as_of_date)
    available = sorted({(run.as_of_date - c.as_of_date).days // 7 for c in checkpoints})
    if not checkpoints:
        return {"as_of_date": run.as_of_date.isoformat(), "data_as_of": iso(run.data_as_of), "weeks": None,
                "available_weeks": [], "risers": [], "fallers": [], "note": "No value history yet (it builds weekly)."}
    weeks = min(available, key=lambda w: (abs(w - weeks), -w))
    base = next(c for c in checkpoints if (run.as_of_date - c.as_of_date).days == 7 * weeks)

    now_v, _ = valued_for(s, run, st, pos, pos_tag)
    then_v, _ = valued_for(s, base, st, pos, pos_tag)
    total = mode == "total"
    shown = (lambda v: v.value_total_display) if total else (lambda v: v.value)
    rank = (lambda v: v.rank_total) if total else (lambda v: v.rank_per_game)
    then = {v.player_id: v for v in then_v}
    cand = [v for v in now_v if v.player_id in then and min(rank(v), rank(then[v.player_id])) <= pool]
    ids = [v.player_id for v in cand]

    pp_now = {p.player_id: p for p in s.scalars(select(PlayerProjection).where(PlayerProjection.run_id == run.run_id, PlayerProjection.player_id.in_(ids)))}
    pp_then = {p.player_id: p for p in s.scalars(select(PlayerProjection).where(PlayerProjection.run_id == base.run_id, PlayerProjection.player_id.in_(ids)))}
    cand = [v for v in cand if v.player_id in pp_now and v.player_id in pp_then]
    cand.sort(key=lambda v: shown(v) - shown(then[v.player_id]), reverse=True)
    moved = lambda v: round(shown(v) - shown(then[v.player_id]), 1)  # noqa: E731 - as displayed
    risers = [v for v in cand[:limit] if moved(v) > 0]
    fallers = [v for v in reversed(cand[-limit:]) if moved(v) < 0]
    pick = [v.player_id for v in risers + fallers]

    owners: dict[int, int] = {}
    if league_id is not None:
        from .security import can_see
        if not can_see(s.get(League, league_id)):
            raise HTTPException(404, "league not found")
        owners = {e.player_id: e.fantasy_team_id for e in s.scalars(select(RosterEntry).where(RosterEntry.league_id == league_id))}
    players = {p.player_id: p for p in s.scalars(select(Player).where(Player.player_id.in_(pick)))}
    teams = {t.nba_team_id: t for t in s.scalars(select(NbaTeam))}
    logs = _season_logs(s, pick, before=run.as_of_date)
    w = st.weights or {}

    def row(v: Valued) -> dict[str, Any]:
        pid = v.player_id
        t = then[pid]
        games = sorted(logs.get(pid, []))
        in_window = [g for g in games if g[0] >= base.as_of_date]
        earlier = [g for g in games if g[0] < base.as_of_date]
        played, before = _line(in_window, w), _line(earlier, w)
        drivers = _stat_drivers(st, v, t, pp_now[pid].per_game, pp_then[pid].per_game)
        return {
            "player": player_payload(players[pid], pp_now[pid], teams, s, pos.get(pid)),
            "value": round(shown(v), 1), "value_then": round(shown(t), 1), "change": round(shown(v) - shown(t), 1),
            "rank": rank(v), "rank_then": rank(t),
            "fpts": round(v.fpts, 2), "fpts_then": round(t.fpts, 2),
            "drivers": drivers[:6],
            "reasons": _reasons(st, mode, v, t, pp_now[pid], pp_then[pid], played, before, drivers),
            "window": played, "before": before,
            **({"ownerTeamId": owners.get(pid)} if league_id is not None else {}),
        }

    return {
        "as_of_date": run.as_of_date.isoformat(), "data_as_of": iso(run.data_as_of),
        "since": base.as_of_date.isoformat(), "weeks": weeks, "available_weeks": available,
        "mode": mode, "pool": pool, "risers": [row(v) for v in risers], "fallers": [row(v) for v in fallers],
    }
