"""Waiver-wire advice for one team: pickups for the rest of the season, streamers for this week, and who to drop.

Every candidate is judged by the same team model as trades and matchups: the roster with the pickup (and without
the drop) is re-optimized day by day for the week's remaining games. On top of that, four signals the projection
only partly reflects are shown and folded into the pickup score:
  - minutes trend: last 5 games vs. season (a role already growing)
  - opportunity: Out teammates at his positions and the minutes they leave behind (a role that could grow)
  - crowd sentiment: ESPN-wide % owned and its change over the past week (managers adding him)
  - rest-of-season value vs. the player you'd drop
"""

from __future__ import annotations

import time
from collections import defaultdict
from datetime import date, datetime
from typing import Any

from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from ..config import load_config
from ..db import GameLog, League, NbaGame, PlayerIdMap, PlayerProjection
from ..engine.model import LeagueModel, next_game, project_week
from ..engine.team_strength import matchup_odds
from ..sources.espn import EASTERN
from .leagues import latest_run, load_model

_ownership: dict[str, Any] = {"at": 0.0, "data": {}, "error": None}


def ownership(s: Session) -> tuple[dict[int, dict[str, float]], str | None]:
    """ESPN ownership by our player id, cached for an hour. Failure only removes the sentiment signal."""
    from ..sources.espn_fantasy import fetch_ownership
    if time.time() - _ownership["at"] > 3600:
        try:
            _ownership["data"] = fetch_ownership(load_config()["season"]["espn_year"])
            _ownership["error"] = None
        except Exception as e:  # noqa: BLE001
            _ownership["error"] = str(e)
        _ownership["at"] = time.time()
    ids = dict(s.execute(select(PlayerIdMap.source_player_id, PlayerIdMap.player_id).where(PlayerIdMap.source == "espn")).all())
    return {ids[k]: v for k, v in _ownership["data"].items() if k in ids}, _ownership["error"]


def recent_form(s: Session, player_ids: list[int], season: str, weights: dict[str, float] | None) -> dict[int, dict[str, float]]:
    """Minutes (and fantasy points, in points leagues) over the last 5 games played vs. the whole season."""
    from .leagues import LOG_TO_STAT
    rows = s.execute(select(GameLog, NbaGame.game_date).join(NbaGame, NbaGame.game_id == GameLog.game_id)
                     .where(GameLog.player_id.in_(player_ids), GameLog.is_final.is_(True), GameLog.did_not_play.is_(False),
                            NbaGame.season == season).order_by(desc(NbaGame.game_date))).all()
    logs: dict[int, list[GameLog]] = defaultdict(list)
    for gl, _d in rows:
        logs[gl.player_id].append(gl)

    def fp(gl: GameLog) -> float:
        # Point weights use "tpm" for threes; box scores use "fg3m".
        return sum(float(getattr(gl, k)) * (weights or {}).get({"fg3m": "tpm"}.get(LOG_TO_STAT[k], LOG_TO_STAT[k]), 0.0) for k in LOG_TO_STAT)
    out = {}
    for pid, gls in logs.items():
        last = gls[:5]
        out[pid] = {"gp": len(gls), "min_season": sum(g.minutes for g in gls) / len(gls), "min_recent": sum(g.minutes for g in last) / len(last)}
        if weights:
            out[pid] |= {"fp_season": sum(fp(g) for g in gls) / len(gls), "fp_recent": sum(fp(g) for g in last) / len(last)}
    return out


def pickup_allowance(s: Session, league: League, team_id: int, days_left: int, today: date) -> dict[str, Any] | None:
    """What the league's own rules leave this team this week (None: no synced rules, so no limit is assumed)."""
    from ..db import FantasyTeam, LeagueTransaction
    ext = league.external or {}
    acq = ext.get("acquisition") or {}
    if not ext.get("platform"):
        return None
    from ..sources.espn_fantasy import matchup_limit
    period = str(ext.get("current_period"))
    wd = (ext.get("week_dates") or {}).get(period)
    days = (date.fromisoformat(wd[1]) - date.fromisoformat(wd[0])).days + 1 if wd else 7
    limit = (acq.get("matchup_limits") or {}).get(period, matchup_limit(acq, days))
    per = "matchup"
    team = s.get(FantasyTeam, team_id)
    counts = (team.external or {}).get("counts", {}) if team else {}
    season_left = None if acq.get("season_limit") is None else max(0, int(acq["season_limit"]) - int(counts.get("acquisitions", 0)))
    out: dict[str, Any] = {"limit": limit, "per": per, "season_left": season_left, "type": acq.get("type"),
                           "waiver_hours": acq.get("waiver_hours"), "as_of": ext.get("synced_at")}
    if limit is None:
        out.update(left_this_week=season_left, left_today=season_left,
                   text="No weekly pickup limit" + (f"; {season_left} left this season" if season_left is not None else ""))
        return out
    # One pool for the whole matchup, no daily cap. Used = ESPN's own count of this team's adds this matchup.
    used = int(((team.external or {}).get("adds_by_period", {}) if team else {}).get(period, 0))
    left = max(0, int(limit) - used)
    out.update(limit=limit, used_this_week=used, left_this_week=left, left_today=left,
               text=f"{int(limit)} pickup{'s' if limit != 1 else ''} this matchup: {used} used, {left} left")
    if season_left is not None:
        out["left_this_week"] = min(out["left_this_week"], season_left)
        out["left_today"] = min(out["left_today"], season_left)
    return out


def week_games(m: LeagueModel, pid: int, days: list[date]) -> int:
    p = m.players[pid]
    games = [d for d in days if p.nba_team in m.playing.get(d, set())]
    if p.injury_status == "out":
        games = [d for d in games if p.expected_return and d >= p.expected_return]
    return len(games)


def waiver_report(s: Session, league: League, team_id: int, settings: Any = None, today: date | None = None,
                  own: dict[int, dict[str, float]] | None = None) -> dict[str, Any]:
    cfg = load_config()
    m = load_model(s, league, today or datetime.now(EASTERN).date(), finalize=False, settings=settings)
    week = m.remaining_weeks[0] if m.remaining_weeks else None
    if week is None:
        return {"week": None, "pickups": [], "streamers": [], "drops": []}
    cur = week is m.current_week
    days = [d for d in week.days() if d >= max(week.start, m.as_of)]
    roster = list(m.rosters[team_id])
    opp = next((b if a == team_id else a for a, b in m.schedule.get(week.number, []) if team_id in (a, b)), None)
    opp_week = project_week(m, m.rosters[opp], week, m.partial.get(opp) if cur else None) if opp else None
    points = m.settings.scoring_type == "points"
    roto = m.settings.scoring_type == "roto"

    def metric(tw) -> float:
        if points:
            return tw.mean["fpts"]
        if opp_week is None or roto:
            return 0.0
        return matchup_odds(tw, opp_week, m.settings.scoring_type, m.cats).exp_cat_wins

    base = project_week(m, roster, week, m.partial.get(team_id) if cur else None)
    base_metric = metric(base)
    starts = base.detail.get("starts", {})

    # Who could go: the lowest-value players, plus anyone out for the rest of the season. A player who is Out but comes
    # back before the season ends is never dropped just because a streamer beats him this week (he has 0 games); he
    # can only go if a pickup is worth more over the rest of the season (DECISIONS D47).
    last_day = max((w.end for w in m.weeks), default=m.as_of)

    def season_over(pid: int) -> bool:
        p = m.players[pid]
        return p.injury_status == "out" and p.expected_return is not None and p.expected_return > last_day

    def coming_back(pid: int) -> bool:
        p = m.players[pid]
        return p.injury_status == "out" and not season_over(pid)

    by_value = sorted((p for p in roster if p in m.players), key=lambda p: m.players[p].lineup_value)
    long_out = [p for p in roster if p in m.players and season_over(p)]
    drops = list(dict.fromkeys(by_value[:5] + long_out))[:6]
    # IR: a free IR slot and an Out player on the active roster = move him there instead of dropping anyone.
    ir_slots = int(m.settings.roster_slots.get("IR", 0) or 0)
    ir_free = max(0, ir_slots - len(m.ir.get(team_id, [])))
    ir_moves = [{"player_id": str(p), "name": m.players[p].name,
                 "return": m.players[p].expected_return.isoformat() if m.players[p].expected_return else None}
                for p in sorted((p for p in roster if p in m.players and m.players[p].injury_status == "out"),
                                key=lambda p: m.players[p].expected_return or date.max, reverse=True)][:ir_free]  # longest absence first
    to_ir = {int(x["player_id"]) for x in ir_moves}
    drops = [d for d in drops if d not in to_ir]  # an IR move opens the spot; no need to drop him

    own = own if own is not None else ownership(s)[0]
    fas = m.free_agents()
    pool = fas[:30]
    trending = sorted((p for p in fas[30:150] if own.get(p.player_id, {}).get("change", 0) > 0.5), key=lambda p: -own[p.player_id]["change"])[:10]
    # Players whose role grows with a teammate out (D67): the projection's teammate-minutes change for this week.
    run = latest_run(s)
    mates = {r.player_id: ((r.detail or {}).get("teammates") or {}) for r in s.scalars(
        select(PlayerProjection).where(PlayerProjection.run_id == run.run_id))}
    opportunity = sorted((p for p in fas[30:200] if mates.get(p.player_id, {}).get("near", 0) >= 1.0),
                         key=lambda p: -mates[p.player_id]["near"])[:10]
    cands = list({p.player_id: p for p in pool + trending + opportunity}.values())
    form = recent_form(s, [p.player_id for p in cands] + drops, league.season, m.weights if points else None)

    def opp_for(pid: int) -> list[dict[str, Any]]:
        """Teammates whose absence (or return) moves this player's minutes this week."""
        return [{"player_id": b["player_id"], "name": b["name"], "status": b["status"],
                 "return": m.players[int(b["player_id"])].expected_return.isoformat()
                 if int(b["player_id"]) in m.players and m.players[int(b["player_id"])].expected_return else None,
                 "minutes": round(b["near"], 1)}
                for b in mates.get(pid, {}).get("because", []) if abs(b["near"]) >= 0.5]

    def role_bonus(pid: int) -> float:
        """Value points for minutes gained this week from teammates out (bounded; losses count less)."""
        g = mates.get(pid, {}).get("near", 0.0)
        return min(6.0, 1.5 * g) if g > 0 else max(-3.0, 0.75 * g)

    tol = float((cfg.get("waivers") or {}).get("stream_ros_tolerance", 3.0))
    opts: dict[int, dict[int, tuple[float, float, float]]] = {}  # free agent -> drop -> (week gain, ros gain, starts)
    sig: dict[int, float] = {}  # free agent -> signal bonus, before the drop's own role bonus
    cand_by_id = {f.player_id: f for f in cands}

    def make(fid: int, d: int, gain: float, ros: float, f_starts: float) -> dict[str, Any]:
        f = cand_by_id[fid]
        fm, o = form.get(fid, {}), own.get(fid, {})
        min_trend = fm.get("min_recent", 0) - fm.get("min_season", 0) if fm.get("gp", 0) >= 5 else 0.0
        opps = opp_for(fid)
        reasons = []
        if f.injury_status == "out":
            reasons.append(f"Out{' until ' + f.expected_return.isoformat() if f.expected_return else ''}: stash only")
        if ros > 0:
            reasons.append(f"{ros:+.0f} value over {m.players[d].name}")
        if min_trend >= 3:
            reasons.append(f"Minutes up: {fm['min_recent']:.0f} last 5 (season {fm['min_season']:.0f})")
        elif min_trend <= -4:
            reasons.append(f"Minutes down: {fm['min_recent']:.0f} last 5 (season {fm['min_season']:.0f})")
        if points and fm.get("fp_recent") is not None and fm.get("gp", 0) >= 5 and fm["fp_recent"] - fm["fp_season"] >= 4:
            reasons.append(f"Hot: {round(fm['fp_recent'], 1):g} FP last 5 (season {round(fm['fp_season'], 1):g})")
        for x in [x for x in opps if x["minutes"] > 0][:2]:
            when = f" until {x['return']}" if x["return"] else ""
            reasons.append(f"{x['name']} {x['status'].replace('_', '-')}{when}: {x['minutes']:+.1f} min a game")
        if o.get("change", 0) >= 2:
            reasons.append(f"Trending up: {o['owned']:.0f}% owned ({o['change']:+.1f} this week)")
        elif o.get("change", 0) <= -3:
            reasons.append(f"Trending down ({o['change']:+.1f} owned this week)")
        return {
            "player_id": str(fid), "name": f.name, "value": round(f.value, 1), "nba_team": f.nba_team,
            "injury_status": f.injury_status,
            "games_this_week": week_games(m, fid, days), "starts_this_week": round(f_starts, 1),
            "next_game": next_game(m, fid, days),
            "week_gain": round(gain, 2), "ros_gain": round(ros, 1), "score": round(ros + sig[fid] - max(0.0, role_bonus(d)), 1),
            "drop": {"player_id": str(d), "name": m.players[d].name, "value": round(m.players[d].value, 1),
                     "games_this_week": week_games(m, d, days), "injury_status": m.players[d].injury_status},
            "signals": {"min_recent": round(fm.get("min_recent", 0), 1) if fm else None, "min_season": round(fm.get("min_season", 0), 1) if fm else None,
                        "fp_recent": round(fm["fp_recent"], 2) if fm.get("fp_recent") is not None else None,
                        "fp_season": round(fm["fp_season"], 2) if fm.get("fp_season") is not None else None,
                        "owned": o.get("owned"), "owned_change": o.get("change"), "opportunity": opps},
            "reasons": reasons,
        }

    results = []
    for f in cands:
        fid = f.player_id
        options = []
        for d in drops:
            new = [p for p in roster if p != d] + [fid]
            tw = project_week(m, new, week, m.partial.get(team_id) if cur else None)
            options.append((d, metric(tw) - base_metric, f.value - m.players[d].value, tw.detail.get("starts", {}).get(fid, 0.0)))
        if not options:
            continue
        opts[fid] = {d: (g, r, st) for d, g, r, st in options}
        fm, o = form.get(fid, {}), own.get(fid, {})
        min_trend = fm.get("min_recent", 0) - fm.get("min_season", 0) if fm.get("gp", 0) >= 5 else 0.0
        # Pickup score in value points (12–100 scale): rest-of-season gap, plus bounded bonuses for the signals. A drop
        # whose own minutes grow this week (teammate out) counts against the swap the same way.
        sig[fid] = (max(-4.0, min(6.0, min_trend * 0.6)) + role_bonus(fid) + max(-3.0, min(6.0, o.get("change", 0.0) / 2))
                    - (6.0 if f.injury_status == "out" else 0.0))  # a stash helps later, not now
        # A drop is permanent, so a week's games never justify losing real rest-of-season value (D70): streaming may
        # only cost someone within `stream_ros_tolerance` of the streamer's own value. A player with no games left
        # this week is not a reason to drop him.
        by_ros = max(options, key=lambda o: o[2])
        streamable = [o for o in options if o[2] >= -tol and not coming_back(o[0])]
        by_week = max(streamable, key=lambda o: o[1]) if streamable else None
        if by_ros[2] > 0 or by_week is None:
            d, gain, ros, f_starts = by_ros
            if ros < -tol:
                gain = 0.0  # not a stream either: no acceptable drop this week
        else:
            d, gain, ros, f_starts = by_week
        results.append(make(fid, d, gain, ros, f_starts))

    # One drop per pickup (D71): you can't drop the same player for every pickup. The best pickup replaces the weakest
    # player it beats, the next best the weakest one left, and so on, so a roster with several weak spots shows them all.
    weakest_first = sorted(drops, key=lambda d: m.players[d].value)
    min_gain = float((cfg.get("waivers") or {}).get("drop_min_gain", 3.0))  # a drop has to be a real upgrade
    # ...and the replacement has to be worth more over the rest of the season: a drop is permanent, so an even swap
    # (+0) or a worse player is never a drop, however good this week's schedule looks (owner's call, D71).
    min_ros = float((cfg.get("waivers") or {}).get("drop_min_ros", 1.0))
    taken: dict[int, dict[str, Any]] = {}  # drop -> the pickup that replaces him
    for i, r in sorted(enumerate(results), key=lambda x: -x[1]["score"]):
        if r["score"] < min_gain:
            break
        fid = int(r["player_id"])
        for d in weakest_first:
            if d in taken:
                continue
            gain, ros, f_starts = opts[fid][d]
            if ros >= min_ros and ros + sig[fid] - max(0.0, role_bonus(d)) >= min_gain:
                results[i] = taken[d] = make(fid, d, gain, ros, f_starts)
                break

    eps = 3.0 if points else 0.08  # a stream has to beat the current roster by a real margin this week
    pickups = sorted((r for r in results if r["score"] > 0), key=lambda r: -r["score"])[:8]
    top = {r["player_id"] for r in pickups[:3]}  # don't repeat the headline pickups as streamers
    streamers = sorted((r for r in results if r["week_gain"] > eps and r["ros_gain"] >= -tol and r["player_id"] not in top),
                       key=lambda r: -r["week_gain"])[:6]
    drop_rows = []
    used = {r["player_id"] for r in taken.values()}  # each free agent fills one spot
    for d in weakest_first:
        best_pick = taken.get(d)
        best_stream = None
        if not coming_back(d) and not (role_bonus(d) >= 1.5 and not best_pick):  # 0 games = the injury; more minutes = keep
            pool_s = [(fid, o[d]) for fid, o in opts.items() if str(fid) not in used and d in o
                      and o[d][0] > eps and o[d][1] >= min_ros]
            if pool_s:
                fid, (g, _, _) = max(pool_s, key=lambda x: x[1][0])
                used.add(str(fid))
                best_stream = {"name": cand_by_id[fid].name, "week_gain": round(g, 2), "games_this_week": week_games(m, fid, days),
                               "player_id": str(fid)}
        if not (best_pick or best_stream):
            continue
        p = m.players[d]
        why = []
        if best_pick:
            ros = best_pick["ros_gain"]
            extra = next((x for x in best_pick["reasons"] if not x.startswith(("+", "-", "Out"))), None)
            if ros >= 3 or not extra:
                why.append(f"{best_pick['name']} is {ros:+.0f} value")
            else:  # a small value edge: say what tips it
                why.append(f"{best_pick['name']} is {ros:+.0f} value. {extra}")
        if best_stream:
            why.append(f"Stream {best_stream['name']}: {best_stream['week_gain']:+.1f} {'FP' if points else 'cats'} this week "
                       f"({best_stream['games_this_week']} games vs. {week_games(m, d, days)})")
        drop_rows.append({"player_id": str(d), "name": p.name, "value": round(p.value, 1), "injury_status": p.injury_status,
                          "games_this_week": week_games(m, d, days), "starts_this_week": round(starts.get(d, 0.0), 1),
                          "replace_with": (best_pick or best_stream)["player_id"], "why": why})
    adds = pickup_allowance(s, league, team_id, len(days), today or datetime.now(EASTERN).date())
    if adds and adds.get("left_this_week") == 0:
        streamers = []  # nothing can be added this week; pickups still matter for next week
    return {
        "week": {"number": week.number, "start": week.start.isoformat(), "end": week.end.isoformat(), "days_left": len(days)},
        "adds": adds,
        "unit": "fantasy points" if points else ("categories" if not roto else "value"),
        "baseline": round(base_metric, 2), "opponent": m.team_names.get(opp) if opp else None,
        "pickups": pickups, "streamers": streamers, "drops": drop_rows, "ir_moves": ir_moves, "ir_slots": ir_slots,
        "sentiment_available": bool(own),
    }
