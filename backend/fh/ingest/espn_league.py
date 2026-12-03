"""Import / re-sync an ESPN fantasy basketball league into our league tables (settings, teams, rosters, schedule,
completed results). Re-syncing replaces rosters and matchups; team rows are kept so trades and notes survive."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ..config import load_config
from ..db import FantasyTeam, League, LeagueTransaction, Matchup, RosterEntry
from ..engine.league import LeagueSettings
from ..sources.espn_fantasy import (
    EspnLeague, fetch_activity, fetch_league, http_fetch, matchup_dates, matchup_limit, normalize_swid, parse_activity, parse_league,
)
from .jobs import player_for
from .leagues import add_player, calendar, compute_team_strength
from .recompute import eastern_today


def find_espn_league(s: Session, espn_id: str, owner: str | None = None) -> League | None:
    """This owner's copy of an ESPN league (each browser imports its own, D79: never another browser's cookies)."""
    for lg in s.scalars(select(League).where(League.external.is_not(None), League.owner_visitor_id.is_(owner) if owner is None
                                             else League.owner_visitor_id == owner)):
        if (lg.external or {}).get("platform") == "espn" and str(lg.external.get("league_id")) == str(espn_id):
            return lg
    return None


def to_settings(e: EspnLeague) -> LeagueSettings:
    deadline = datetime.fromisoformat(e.trade["deadline"]) if e.trade.get("deadline") else None
    return LeagueSettings(
        trade_deadline=deadline,
        num_teams=len(e.teams), roster_slots=e.roster_slots or LeagueSettings().roster_slots,
        scoring_type=e.scoring_type, matchup_format=e.matchup_format,  # type: ignore[arg-type]
        categories=e.categories or list(LeagueSettings().categories), points_weights=e.points_weights,
        playoff_teams=min(e.playoff_teams, len(e.teams)), regular_season_weeks=e.regular_season_weeks,
        trade_review_mode="none",  # trades happen on ESPN; the calculator here is for analysis
    )


def week_result(e: EspnLeague, mt) -> dict[str, Any] | None:
    if mt.winner == "UNDECIDED":
        return None
    if e.scoring_type == "points" or e.matchup_format == "most_categories":
        a, b, t = int(mt.winner == "HOME"), int(mt.winner == "AWAY"), int(mt.winner == "TIE")
    else:
        a, b, t = mt.home_wins, mt.away_wins, mt.ties
    return {"a": mt.home_score, "b": mt.away_score, "a_wins": a, "b_wins": b, "ties": t, "source": "espn"}


def sync_espn(s: Session, espn_id: str, espn_s2: str | None = None, swid: str | None = None, year: int | None = None,
              fetch=http_fetch, today: date | None = None, owner: str | None = None) -> dict[str, Any]:
    year = year or load_config()["season"]["espn_year"]
    existing = find_espn_league(s, espn_id, owner)
    if existing and not (espn_s2 and swid):
        auth = (existing.external or {}).get("auth") or {}
        espn_s2, swid = auth.get("espn_s2"), auth.get("swid")
    e = parse_league(espn_id, year, fetch_league(espn_id, year, espn_s2, swid, fetch))
    settings = to_settings(e)
    errs = settings.validate()
    if errs:
        raise ValueError("This league's settings can't be modelled yet: " + "; ".join(errs))
    today = today or eastern_today()

    # ESPN counts days as "scoring periods". Matchup periods are
    # calendar weeks (week 1 = opening night through Sunday) merged as the league's matchupPeriods say.
    weeks, _ = calendar(s, load_config()["season"]["current"])
    # Day 1 is opening night. Anchoring on "today" would drift: ESPN rolls its day over hours after midnight Eastern.
    day1 = weeks[0].start if weeks else (today - timedelta(days=int(e.current_day) - 1) if e.current_day else today)
    final_day = int(e.final_day or ((weeks[-1].end - day1).days + 1 if weeks else 170))
    dates = matchup_dates(day1, final_day, e.period_weeks or {n: [n] for n in range(1, e.regular_season_weeks + 1)})
    notes_extra = []
    for n, (a, b) in e.observed_days.items():  # sanity check against the days ESPN actually scored
        if n in dates and not (dates[n][0] <= day1 + timedelta(days=a - 1) and day1 + timedelta(days=b - 1) <= dates[n][1]):
            notes_extra.append(f"Matchup {n}: ESPN scored days outside the computed week; check the schedule.")

    lg = existing
    if lg is None:
        lg = League(name=e.name, settings=settings.to_json(), season=load_config()["season"]["current"], is_sample=False,
                    owner_visitor_id=owner)
        s.add(lg)
        s.flush()
    lg.name, lg.settings = e.name, settings.to_json()

    teams = {(t.external or {}).get("espn_id"): t for t in s.scalars(select(FantasyTeam).where(FantasyTeam.league_id == lg.league_id))}
    by_espn: dict[int, FantasyTeam] = {}
    for et in e.teams:
        t = teams.get(et.espn_id)
        if t is None:
            t = FantasyTeam(league_id=lg.league_id, name=et.name[:64])
            s.add(t)
        t.name = et.name[:64]
        t.external = {"espn_id": et.espn_id, "abbrev": et.abbrev, "record": et.record, "seed": et.seed, "logo": et.logo,
                      "owners": et.owner_names, "counts": et.counts, "adds_by_period": {str(k): v for k, v in et.adds_by_period.items()},
                      "lineup": {}}
        by_espn[et.espn_id] = t
    s.flush()

    s.execute(delete(RosterEntry).where(RosterEntry.league_id == lg.league_id))
    s.execute(delete(Matchup).where(Matchup.league_id == lg.league_id))
    s.flush()
    unmapped, problems = [], []
    for et in e.teams:
        for espn_pid, slot in et.roster:
            pid = player_for(s, "espn", str(espn_pid))
            if pid is None:
                unmapped.append(espn_pid)
                continue
            try:
                add_player(s, lg, by_espn[et.espn_id], pid, slot)
            except ValueError as err:
                problems.append(f"{et.name}: {err}")
            by_espn[et.espn_id].external["lineup"][str(pid)] = et.lineup.get(espn_pid, "BENCH")
    for mt in e.matchups:
        if mt.period > e.regular_season_weeks or mt.home not in by_espn or mt.away not in by_espn:
            continue
        s.add(Matchup(league_id=lg.league_id, week=mt.period, team_a=by_espn[mt.home].fantasy_team_id,
                      team_b=by_espn[mt.away].fantasy_team_id, result=week_result(e, mt)))
    s.flush()
    # Every team's score that week, for all-play records (only when every team has one).
    by_week: dict[int, list[Matchup]] = {}
    for x in s.scalars(select(Matchup).where(Matchup.league_id == lg.league_id)):
        by_week.setdefault(x.week, []).append(x)
    for xs in by_week.values():
        if all(x.result for x in xs):
            scores = {str(x.team_a): x.result["a"] for x in xs} | {str(x.team_b): x.result["b"] for x in xs}
            need = ["fpts"] if e.scoring_type == "points" else e.categories
            if len(scores) == len(e.teams) and all(all(k in v for k in need) for v in scores.values()):
                for x in xs:
                    x.result = {**x.result, "all_scores": scores}

    mine = None
    if swid:
        sw = normalize_swid(swid)
        mine = next((by_espn[t.espn_id].fantasy_team_id for t in e.teams if sw in t.owners), None)
    lg.external = {
        "platform": "espn", "league_id": str(espn_id), "year": year,
        "week_dates": {str(k): [a.isoformat(), b.isoformat()] for k, (a, b) in dates.items()}, "day1": day1.isoformat(),
        "current_day": e.current_day, "current_period": e.current_period, "final_day": final_day,
        "acquisition": {**e.acquisition, "matchup_limits": {str(k): matchup_limit(e.acquisition, (b - a).days + 1) for k, (a, b) in dates.items()}},
        "trade": e.trade, "rules": e.rules,
        "synced_at": datetime.now(timezone.utc).isoformat(), "private": bool(espn_s2 and swid),
        "auth": {"espn_s2": espn_s2, "swid": swid} if espn_s2 and swid else None,
        "unsupported": e.unsupported, "notes": e.notes + notes_extra, "unmapped_players": len(unmapped), "my_team_id": mine,
    }
    for t in by_espn.values():  # JSON columns need reassignment to be saved
        t.external = dict(t.external)
    s.flush()
    try:
        tx_count = sync_transactions(s, lg, e, by_espn, espn_s2, swid, fetch)
        apply_pending_moves(s, lg)
    except Exception as err:  # noqa: BLE001 - history is a bonus; the league itself synced
        tx_count = 0
        notes_extra.append(f"Couldn't read league activity ({err}).")
    strength = compute_team_strength(s, lg, today)
    return {"league_id": lg.league_id, "name": lg.name, "created": existing is None, "teams": len(e.teams), "transactions": tx_count,
            "my_team_id": mine, "unsupported": e.unsupported, "notes": e.notes + notes_extra + problems,
            "unmapped_players": len(unmapped), "strength": strength}


def apply_pending_moves(s: Session, lg: League, days: int = 3) -> int:
    """ESPN's roster view is today's roster: a pickup made after today's lineup lock only appears tomorrow, though the
    activity feed already lists it as completed (D66). Apply each player's latest completed move from the last few days
    so free-agent lists never include someone already picked up, and a just-dropped player leaves the team."""
    from datetime import timedelta
    since = datetime.now(timezone.utc) - timedelta(days=days)
    latest: dict[int, tuple[datetime, str, int | None]] = {}
    for tx in s.scalars(select(LeagueTransaction).where(LeagueTransaction.league_id == lg.league_id,
                                                        LeagueTransaction.happened_at >= since.replace(tzinfo=None))):
        if (tx.status or "").lower() not in ("completed", "executed", ""):
            continue
        at = tx.happened_at if tx.happened_at.tzinfo else tx.happened_at.replace(tzinfo=timezone.utc)
        for it in tx.items or []:
            pid = it.get("player_id")
            if not pid or it.get("type") not in ("ADD", "DROP"):
                continue
            if pid not in latest or at >= latest[pid][0]:
                latest[pid] = (at, it["type"], it.get("to_team"))
    on = {e.player_id: e for e in s.scalars(select(RosterEntry).where(RosterEntry.league_id == lg.league_id))}
    n = 0
    for pid, (_, kind, team) in latest.items():
        if kind == "ADD" and team and pid not in on:
            s.add(RosterEntry(fantasy_team_id=team, player_id=pid, league_id=lg.league_id, slot="BENCH"))
            n += 1
        elif kind == "DROP" and pid in on:
            s.delete(on[pid])
            n += 1
    s.flush()
    return n


def sync_transactions(s: Session, lg: League, e: EspnLeague, by_espn: dict[int, FantasyTeam], espn_s2: str | None, swid: str | None,
                      fetch=http_fetch) -> int:
    """Every team's trades and adds/drops, from ESPN's league activity feed (upserted, so re-syncs don't duplicate)."""
    from ..sources.espn import EASTERN
    topics = fetch_activity(e.league_id, e.year, espn_s2, swid, None if fetch is http_fetch else fetch)
    have = {x.external_id: x for x in s.scalars(select(LeagueTransaction).where(LeagueTransaction.league_id == lg.league_id))}
    d1 = date.fromisoformat(lg.external["day1"]) if (lg.external or {}).get("day1") else None
    n = 0
    for tx in parse_activity(topics):
        items = [{**i, "player_id": player_for(s, "espn", str(i["espn_player_id"])),
                  "from_team": by_espn[i["from_team"]].fantasy_team_id if i.get("from_team") in by_espn else None,
                  "to_team": by_espn[i["to_team"]].fantasy_team_id if i.get("to_team") in by_espn else None} for i in tx.items]
        row = have.get(tx.external_id) or LeagueTransaction(league_id=lg.league_id, external_id=tx.external_id)
        row.kind, row.status, row.items, row.happened_at = tx.kind, tx.status, items, tx.at
        # The fantasy day it happened on (Eastern), so per-day pickup limits can be counted.
        row.scoring_day = (tx.at.astimezone(EASTERN).date() - d1).days + 1 if tx.at and d1 else 0
        row.team_ids = [by_espn[t].fantasy_team_id for t in tx.teams if t in by_espn]
        if row.id is None:
            s.add(row)
            have[tx.external_id] = row
        n += 1
    s.flush()
    return n


def sync_all_espn(s: Session) -> dict[str, Any]:
    """Nightly: re-sync every ESPN league (rosters, records, results)."""
    out = {}
    for lg in s.scalars(select(League).where(League.external.is_not(None))):
        if (lg.external or {}).get("platform") == "espn":
            try:
                out[lg.league_id] = sync_espn(s, lg.external["league_id"], owner=lg.owner_visitor_id)["teams"]
            except Exception as err:  # noqa: BLE001 - one league failing shouldn't stop the others
                out[lg.league_id] = f"failed: {err}"
    return out
