"""Import / re-sync a Sleeper basketball league (D75): settings (with lock-in mode), teams, rosters, weekly matchups
and results, transactions, and this week's per-player scores (the lock-in board). Re-syncing replaces rosters and
matchups; team rows are kept so trades and notes survive.

Sleeper's weeks are our calendar weeks (week 1 = opening night through Sunday, then Monday–Sunday): checked on the
CypHype league, where 138 of 145 week-5 player scores equal one of his games that Monday–Sunday exactly (the other 7
within one point: stat corrections), against 11 and 5 for the weeks either side.
"""

from __future__ import annotations

from datetime import date, datetime, time, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ..config import load_config
from ..db import FantasyTeam, League, LeagueTransaction, Matchup, Player, RosterEntry
from ..engine.league import LeagueSettings
from ..idmap import normalize_name
from ..sources.espn import EASTERN
from ..sources.sleeper import (
    SleeperLeague, fetch_league, fetch_matchups, fetch_transactions, http_fetch, parse_league, players_catalog, user_id_for,
)
from .jobs import data_dir, map_player, player_for, queue_review
from .leagues import add_player, calendar, compute_team_strength
from .recompute import eastern_today

SOURCE = "sleeper"


def find_sleeper_league(s: Session, sleeper_id: str, owner: str | None = None) -> League | None:
    """This owner's copy of a Sleeper league (each browser imports its own, D79)."""
    for lg in s.scalars(select(League).where(League.external.is_not(None), League.owner_visitor_id.is_(owner) if owner is None
                                             else League.owner_visitor_id == owner)):
        if (lg.external or {}).get("platform") == "sleeper" and str(lg.external.get("league_id")) == str(sleeper_id):
            return lg
    return None


def to_settings(e: SleeperLeague, weeks: dict[int, tuple[date, date]]) -> LeagueSettings:
    # Trade deadline: Sleeper gives a week; trading closes when that NBA week's final game ends (Sleeper's help page
    # "When is my trade deadline?"). Taken as the end of that week's Sunday, Eastern.
    dl = weeks.get(e.trade_deadline_week or 0)
    return LeagueSettings(
        num_teams=e.num_teams, roster_slots=e.roster_slots, scoring_type="points", matchup_format="each_category",
        points_weights=e.points_weights, playoff_teams=min(e.playoff_teams, e.num_teams), regular_season_weeks=e.regular_season_weeks,
        trade_deadline=datetime.combine(dl[1], time(23, 59), tzinfo=EASTERN).astimezone(timezone.utc) if dl else None,
        trade_review_mode="none", lock_in=e.lock_in,
    )


def map_players(s: Session, catalog: dict[str, dict[str, Any]], wanted: set[str], review: bool = True) -> dict[str, int]:
    """Sleeper player id -> ours. Name + birth date (team as tiebreaker); never on name alone (those go to review,
    when `review`)."""
    out: dict[str, int] = {}
    todo = []
    for sid in wanted:
        pid = player_for(s, SOURCE, sid)
        if pid is not None:
            out[sid] = pid
        else:
            todo.append(sid)
    if not todo:
        return out
    pool: dict[str, list[Player]] = {}
    for p in s.scalars(select(Player)):
        pool.setdefault(p.normalized_name, []).append(p)
    for sid in todo:
        q = catalog.get(sid) or {}
        name = q.get("full_name") or f"{q.get('first_name', '')} {q.get('last_name', '')}".strip()
        same = pool.get(normalize_name(name), [])
        bd = q.get("birth_date")
        by_bd = [p for p in same if bd and p.birthdate and p.birthdate.isoformat() == bd]
        hit, conf = None, 0.0
        if len(by_bd) == 1:
            hit, conf = by_bd[0], 1.0
        elif len(by_bd) > 1:
            by_team = [p for p in by_bd if p.nba_team_id == q.get("team")]
            hit, conf = (by_team[0], 0.95) if len(by_team) == 1 else (None, 0.0)
        elif not bd or all(p.birthdate is None for p in same):
            by_team = [p for p in same if q.get("team") and p.nba_team_id == q.get("team")]
            if len(by_team) == 1:  # name + current team, with no birth date on one side to contradict it
                hit, conf = by_team[0], 0.9
        elif len(same) == 1 and same[0].birthdate and same[0].nba_team_id == q.get("team") and str(same[0].birthdate.year) == bd[:4]:
            # The only player by that name, same team and birth year, sources a few weeks apart on the day
            # (Zach Edey: 2002-03-14 here, 2002-05-14 on Sleeper).
            hit, conf = same[0], 0.85
        if hit is not None:
            map_player(s, hit.player_id, SOURCE, sid, conf)
            out[sid] = hit.player_id
        elif review:
            queue_review(s, SOURCE, sid, {"name": name, "team": q.get("team"), "birth_date": bd}, [p.player_id for p in same],
                         "no_candidate" if not same else "ambiguous")
    s.flush()
    return out


def sync_sleeper(s: Session, sleeper_id: str, username: str | None = None, fetch=http_fetch, today: date | None = None,
                 cache_dir: Path | None = None, owner: str | None = None) -> dict[str, Any]:
    today = today or eastern_today()
    cfg = load_config()
    existing = find_sleeper_league(s, sleeper_id, owner)
    raw, rosters, users, state = fetch_league(sleeper_id, fetch)
    e = parse_league(raw, rosters, users, state)
    cal, _ = calendar(s, cfg["season"]["current"])
    weeks = {w.number: (w.start, w.end) for w in cal}
    settings = to_settings(e, weeks)
    errs = settings.validate()
    if errs:
        raise ValueError("This league's settings can't be modelled yet: " + "; ".join(errs))
    cur_week = next((n for n, (a, b) in weeks.items() if a <= today <= b), None)

    lg = existing
    if lg is None:
        lg = League(name=e.name[:64], settings=settings.to_json(), season=cfg["season"]["current"], is_sample=False,
                    owner_visitor_id=owner)
        s.add(lg)
        s.flush()
    lg.name, lg.settings = e.name[:64], settings.to_json()

    catalog = players_catalog(cache_dir or data_dir(), fetch)
    wanted = {p for t in e.teams for p in t.players}
    results: dict[int, list[dict[str, Any]]] = {}
    last_week = min(e.regular_season_weeks, cur_week or e.regular_season_weeks)
    for w in range(1, e.regular_season_weeks + 1):
        try:
            results[w] = fetch_matchups(sleeper_id, w, fetch)
        except Exception:  # noqa: BLE001 - a future week Sleeper hasn't scheduled yet
            results[w] = []
    if cur_week:
        for r in results.get(cur_week, []):
            wanted |= set((r.get("players_points") or {}).keys())
    ids = map_players(s, catalog, wanted)
    # Every player on an NBA team, for Sleeper's own positions (free agents included); only rostered misses are reviewed.
    ids |= map_players(s, catalog, {sid for sid, q in catalog.items() if q.get("team") and sid not in ids}, review=False)
    positions = {str(ids[sid]): [x for x in (catalog[sid].get("fantasy_positions") or []) if x in ("PG", "SG", "SF", "PF", "C")]
                 for sid in ids if sid in catalog}

    teams = {(t.external or {}).get("sleeper_roster_id"): t for t in s.scalars(select(FantasyTeam).where(FantasyTeam.league_id == lg.league_id))}
    by_roster: dict[int, FantasyTeam] = {}
    for st in e.teams:
        t = teams.get(st.roster_id)
        if t is None:
            t = FantasyTeam(league_id=lg.league_id, name=st.name)
            s.add(t)
        t.name = st.name
        t.external = {"sleeper_roster_id": st.roster_id, "owner_id": st.owner_id, "owners": [st.owner_name], "logo": None, "abbrev": None,
                      "record": {"wins": st.wins, "losses": st.losses, "ties": st.ties, "pointsFor": st.fpts}, "lineup": {}}
        by_roster[st.roster_id] = t
    s.flush()

    s.execute(delete(RosterEntry).where(RosterEntry.league_id == lg.league_id))
    s.execute(delete(Matchup).where(Matchup.league_id == lg.league_id))
    s.flush()
    slots_in_order = [p for p in (raw.get("roster_positions") or []) if p != "BN"]
    unmapped, problems = set(), []
    for st in e.teams:
        team = by_roster[st.roster_id]
        reserve = set(st.reserve)
        starter_slot = {sid: slots_in_order[i] for i, sid in enumerate(st.starters) if i < len(slots_in_order)}
        for sid in st.players:
            pid = ids.get(sid)
            if pid is None:
                unmapped.add(sid)
                continue
            try:
                add_player(s, lg, team, pid, "IR" if sid in reserve else "BENCH")
            except ValueError as err:
                problems.append(f"{team.name}: {err}")
            team.external["lineup"][str(pid)] = "IR" if sid in reserve else starter_slot.get(sid, "BENCH")

    # Matchups: Sleeper pairs rosters by matchup_id each week; completed weeks carry the final scores.
    for w, rows in results.items():
        pairs: dict[int, list[dict[str, Any]]] = {}
        for r in rows:
            if r.get("matchup_id") is not None and int(r["roster_id"]) in by_roster:
                pairs.setdefault(int(r["matchup_id"]), []).append(r)
        done = cur_week is not None and w < cur_week
        scores = {str(by_roster[int(r["roster_id"])].fantasy_team_id): {"fpts": float(r.get("points") or 0)} for r in rows
                  if int(r["roster_id"]) in by_roster}
        for pair in pairs.values():
            if len(pair) != 2:
                continue
            a, b = pair
            res = None
            if done:
                pa, pb = float(a.get("points") or 0), float(b.get("points") or 0)
                res = {"a": {"fpts": pa}, "b": {"fpts": pb}, "a_wins": int(pa > pb), "b_wins": int(pb > pa), "ties": int(pa == pb),
                       "source": SOURCE}
                if len(scores) == len(e.teams):
                    res["all_scores"] = scores
            s.add(Matchup(league_id=lg.league_id, week=w, team_a=by_roster[int(a["roster_id"])].fantasy_team_id,
                          team_b=by_roster[int(b["roster_id"])].fantasy_team_id, result=res))
    s.flush()

    # This week's board: each starting slot's score so far (lock-in: its locked game, or its player's latest one). Only
    # a game played from a starting slot counts or can be locked, so bench players' games this week aren't on it: the
    # starters' scores add up to the team's total (checked on CypHype week 6: 220 = the opponent's nine starters).
    board: dict[str, float] = {}
    team_points: dict[str, float] = {}
    if cur_week:
        for r in results.get(cur_week, []):
            if int(r["roster_id"]) in by_roster:
                team_points[str(by_roster[int(r["roster_id"])].fantasy_team_id)] = float(r.get("points") or 0)
            for sid, pts in zip(r.get("starters") or [], r.get("starters_points") or []):
                if sid in ids and pts is not None:
                    board[str(ids[sid])] = float(pts)

    mine = None
    if username:
        uid = user_id_for(username, fetch)
        co = {int(r["roster_id"]): r.get("co_owners") or [] for r in rosters}
        mine = next((by_roster[t.roster_id].fantasy_team_id for t in e.teams if uid and (t.owner_id == uid or uid in co.get(t.roster_id, []))), None)
    elif existing:
        mine = (existing.external or {}).get("my_team_id")

    notes = []
    if e.lock_in:
        notes.append("Lock-in league: one game per player counts each week.")
    if e.trade_deadline_week:
        notes.append(f"Trade deadline: end of week {e.trade_deadline_week}.")
    lg.external = {
        "platform": SOURCE, "league_id": str(sleeper_id), "year": int(e.season) if e.season.isdigit() else None,
        "week_dates": {str(n): [a.isoformat(), b.isoformat()] for n, (a, b) in weeks.items()},
        "day1": cal[0].start.isoformat() if cal else None, "current_period": cur_week,
        "acquisition": {**e.acquisition, "matchup_limits": {}},
        "trade": {"deadline_week": e.trade_deadline_week,
                  "deadline": settings.trade_deadline.isoformat() if settings.trade_deadline else None},
        "rules": {"lock_in": e.lock_in, "reserve_slots": e.roster_slots.get("IR", 0), "playoff_week_start": e.regular_season_weeks + 1},
        "synced_at": datetime.now(timezone.utc).isoformat(), "private": False,
        "unsupported": e.unsupported, "notes": notes, "unmapped_players": len(unmapped), "my_team_id": mine,
        "username": username or ((existing.external or {}).get("username") if existing else None),
        "positions": {k: v for k, v in positions.items() if v},  # Sleeper's eligibility, used for this league only
        "board": {"week": cur_week, "scores": board, "locked": [], "team_points": team_points},
    }
    for t in by_roster.values():
        t.external = dict(t.external)
    s.flush()
    try:
        tx_count = sync_transactions(s, lg, sleeper_id, by_roster, ids, last_week, fetch)
    except Exception as err:  # noqa: BLE001 - history is a bonus; the league itself synced
        tx_count = 0
        notes.append(f"Couldn't read league activity ({err}).")
    strength = compute_team_strength(s, lg, today)
    return {"league_id": lg.league_id, "name": lg.name, "created": existing is None, "teams": len(e.teams), "transactions": tx_count,
            "my_team_id": mine, "unsupported": e.unsupported, "notes": notes + problems, "lock_in": e.lock_in,
            "unmapped_players": len(unmapped), "strength": strength}


def sync_transactions(s: Session, lg: League, sleeper_id: str, by_roster: dict[int, FantasyTeam], ids: dict[str, int],
                      last_week: int, fetch=http_fetch) -> int:
    from ..sources.espn import EASTERN
    have = {x.external_id: x for x in s.scalars(select(LeagueTransaction).where(LeagueTransaction.league_id == lg.league_id))}
    d1 = date.fromisoformat(lg.external["day1"]) if (lg.external or {}).get("day1") else None
    n = 0
    for w in range(1, last_week + 1):
        for tx in fetch_transactions(sleeper_id, w, fetch):
            if tx.get("status") != "complete":
                continue
            team_of = lambda rid: by_roster[int(rid)].fantasy_team_id if rid is not None and int(rid) in by_roster else None  # noqa: E731
            kind = "trade" if tx.get("type") == "trade" else "waiver" if tx.get("type") == "waiver" else "add"
            items = []
            for sid, rid in (tx.get("adds") or {}).items():
                items.append({"player_id": ids.get(sid), "sleeper_player_id": sid, "to_team": team_of(rid),
                              "from_team": team_of((tx.get("drops") or {}).get(sid)) if kind == "trade" else None,
                              "type": "TRADE" if kind == "trade" else "ADD"})
            for sid, rid in (tx.get("drops") or {}).items():
                if kind == "trade" and sid in (tx.get("adds") or {}):
                    continue
                items.append({"player_id": ids.get(sid), "sleeper_player_id": sid, "from_team": team_of(rid), "to_team": None, "type": "DROP"})
            if kind == "add" and not tx.get("adds"):
                kind = "drop"
            at = datetime.fromtimestamp(tx["created"] / 1000, timezone.utc) if tx.get("created") else None
            ext_id = str(tx["transaction_id"])
            row = have.get(ext_id) or LeagueTransaction(league_id=lg.league_id, external_id=ext_id)
            row.kind, row.status, row.items, row.happened_at = kind, "completed", items, at
            row.scoring_day = (at.astimezone(EASTERN).date() - d1).days + 1 if at and d1 else 0
            row.team_ids = [t for t in (team_of(r) for r in tx.get("roster_ids") or []) if t]
            if row.id is None:
                s.add(row)
                have[ext_id] = row
            n += 1
    s.flush()
    return n


def sync_all_sleeper(s: Session) -> dict[str, Any]:
    """Re-sync every Sleeper league (rosters, records, results, this week's scores)."""
    out = {}
    for lg in s.scalars(select(League).where(League.external.is_not(None))):
        if (lg.external or {}).get("platform") == SOURCE:
            try:
                out[lg.league_id] = sync_sleeper(s, lg.external["league_id"], lg.external.get("username"), owner=lg.owner_visitor_id)["teams"]
            except Exception as err:  # noqa: BLE001 - one league failing shouldn't stop the others
                out[lg.league_id] = f"failed: {err}"
    return out
