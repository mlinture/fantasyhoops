"""Trade workflow (brief §7.5): proposal → accept → review → atomic processing, with expiry, deadline, game locks,
an audit log and in-app notifications.

    PROPOSED ──accept──► ACCEPTED ──review ends / approved──► PROCESSED
       ├─reject──► REJECTED      ├─veto──► VETOED
       ├─cancel──► CANCELLED     └─invalidated──► INVALIDATED
       └─expire──► EXPIRED

Accounts don't exist yet, so the acting team is passed explicitly (actor_team_id). Add real auth before deploying.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable

from sqlalchemy import func, select, update, delete
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from ..config import load_config
from ..db import (
    FantasyTeam, League, NbaGame, Notification, Player, RosterEntry, Trade, TradeAuditLog, TradeItem, TradeVote,
)
from ..engine.trades import TradeItem as EngineItem, baseline, evaluate_trade, TradeEvaluation
from ..sources.espn import EASTERN
from .leagues import load_model, settings_of

OPEN = ("PROPOSED", "ACCEPTED")


class TradeError(ValueError):
    """A request the workflow refuses (wrong actor, wrong state, invalid rosters…). Maps to HTTP 409."""


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _aware(t: datetime | None) -> datetime | None:
    return t if t is None or t.tzinfo else t.replace(tzinfo=timezone.utc)


# ---------------------------------------------------------------- serialization

def evaluation_json(ev: TradeEvaluation, names: dict[int, str], team_names: dict[int, str]) -> dict[str, Any]:
    if not ev.valid:
        return {"valid": False, "errors": ev.errors}
    names = {**names, **ev.names}
    teams = {}
    for t, o in ev.teams.items():
        teams[str(t)] = {
            "team_id": t, "name": team_names[t],
            "strength_before": round(o.strength_before, 5), "strength_after": round(o.strength_after, 5),
            "delta": round(o.delta, 5),
            "playoff_before": o.playoff_before, "playoff_after": o.playoff_after,
            "categories": {k: {kk: round(vv, 4) for kk, vv in v.items()} for k, v in o.categories.items()},
            "punts": o.punts, "punts_detected": o.punts_detected,
            "sent": [{"player_id": str(p), "name": names.get(p, str(p))} for p in o.sent],
            "received": [{"player_id": str(p), "name": names.get(p, str(p))} for p in o.received],
            "forced_drops": [{"player_id": str(p), "name": names.get(p, str(p))} for p in o.forced_drops],
            "pickups": [{"player_id": str(p), "name": names.get(p, str(p))} for p in o.pickups],
        }
    return {"valid": True, "teams": teams, "flags": ev.flags, "summary": ev.summary, "market": ev.market}


def assume_ownership(m: Any, items: list[EngineItem]) -> tuple[Any, list[dict[str, Any]]]:
    """Trade-calculator 'what if': a player who isn't on the team sending him is treated as already on it
    (taken off his real team, or out of free agency) before the trade is judged. Both the before and after
    projections use that assumed roster, so the comparison is still like for like."""
    from ..engine.model import with_rosters
    rosters = {t: list(r) for t, r in m.rosters.items()}
    ir = {t: list(r) for t, r in m.ir.items()}
    assumed = []
    for it in items:
        if it.from_team not in rosters or it.player_id in rosters[it.from_team] or it.player_id in ir.get(it.from_team, []):
            continue
        owner = next((t for t, r in list(rosters.items()) + list(ir.items()) if it.player_id in r), None)
        for r in (rosters, ir):
            if owner in r and it.player_id in r[owner]:
                r[owner].remove(it.player_id)
        rosters[it.from_team].append(it.player_id)
        assumed.append({"player_id": str(it.player_id), "name": m.players[it.player_id].name if it.player_id in m.players else None,
                        "assumed_on": it.from_team, "really_on": owner})
    if not assumed:
        return m, []
    m2 = with_rosters(m, rosters)
    m2.ir = ir
    return m2, assumed


def evaluate(s: Session, league: League, items: list[EngineItem], drops: dict[int, list[int]] | None = None,
             today: date | None = None, sims: int | None = None, settings: Any = None, hypothetical: bool = False) -> dict[str, Any]:
    cfg = load_config()
    m = load_model(s, league, today or datetime.now(EASTERN).date(), finalize=False, settings=settings)
    sims = cfg["simulation"]["trade_sims"] if sims is None else sims
    assumed: list[dict[str, Any]] = []
    if hypothetical:
        m, assumed = assume_ownership(m, items)
    ev = evaluate_trade(m, items, sims, cfg["simulation"]["seed"], drops=drops)
    out = evaluation_json(ev, {p: pm.name for p, pm in m.players.items()}, m.team_names)
    out["hypothetical"] = assumed
    out["scoring_type"], out["matchup_format"] = m.settings.scoring_type, m.settings.matchup_format
    out["unit"] = "categories per week" if m.each_category else "win probability per week"
    out["scale"] = len(m.cats) if m.each_category else 100
    return out


def balance(s: Session, league: League, items: list[EngineItem], settings: Any = None, hypothetical: bool = False,
            today: date | None = None, limit: int = 4) -> dict[str, Any]:
    """Players the team coming out ahead could add to even the trade up, judged by the same engine (and the same
    per-team change in weekly win chances) as the verdict. Each candidate is a full re-evaluation of the bigger trade."""
    m = load_model(s, league, today or datetime.now(EASTERN).date(), finalize=False, settings=settings)
    if hypothetical:
        m, _ = assume_ownership(m, items)
    scale = len(m.cats) if m.each_category else 100
    base = baseline(m, 0, 0)
    out: dict[str, Any] = {"scale": scale, "suggestions": [], "gap": None, "mode": "balance"}
    # One side sends nothing yet: that's not a trade (D48). Suggest what that team could send to complete it, most
    # even first, by the same engine.
    teams = {it.from_team for it in items} | {it.to_team for it in items}
    empty = [t for t in teams if not any(it.from_team == t for it in items)]
    if len(teams) == 2 and len(empty) == 1:
        e = empty[0]
        other = next(t for t in teams if t != e)
        used = {it.player_id for it in items}
        cands = sorted((p for p in m.rosters[e] if p not in used and p in m.players and m.players[p].projected),
                       key=lambda p: -m.players[p].lineup_value)[:12]
        found = []
        for pid in cands:
            ev2 = evaluate_trade(m, items + [EngineItem(e, other, pid)], sims=0, seed=0, base=base)
            if ev2.valid and len(ev2.teams) == 2:
                (ta, oa2), (tb, ob2) = sorted(ev2.teams.items())
                found.append((oa2.delta - ob2.delta, pid, ev2))
        found.sort(key=lambda x: abs(x[0]))
        out["mode"] = "complete"
        out["suggestions"] = [{
            "player_id": str(pid), "name": m.players[pid].name, "from_team": e, "to_team": other,
            "deltas": {str(t): round(o.delta * scale, 3) for t, o in ev2.teams.items()}, "gap_after": round(g * scale, 3),
        } for g, pid, ev2 in found[:limit]]
        return out
    ev = evaluate_trade(m, items, sims=0, seed=0, base=base)
    if not ev.valid or len(ev.teams) != 2:
        return out
    (a, oa), (b, ob) = sorted(ev.teams.items())
    gap = oa.delta - ob.delta
    out["gap"] = round(gap * scale, 3)
    if abs(gap) * scale < 0.25:  # already close (under a quarter of a category / win-% point per week)
        return out
    winner, loser = (a, b) if gap > 0 else (b, a)
    used = {it.player_id for it in items}
    cands = sorted((p for p in m.rosters[winner] if p not in used and p in m.players and m.players[p].projected),
                   key=lambda p: -m.players[p].lineup_value)[:12]
    found = []
    for pid in cands:
        ev2 = evaluate_trade(m, items + [EngineItem(winner, loser, pid)], sims=0, seed=0, base=base)
        if not ev2.valid:
            continue
        g2 = ev2.teams[a].delta - ev2.teams[b].delta
        if abs(g2) < abs(gap):
            found.append((abs(g2), pid, ev2))
    found.sort(key=lambda x: x[0])
    out["suggestions"] = [{
        "player_id": str(pid), "name": m.players[pid].name, "from_team": winner, "to_team": loser,
        "deltas": {str(t): round(o.delta * scale, 3) for t, o in ev2.teams.items()}, "gap_after": round(g * scale, 3),
    } for g, pid, ev2 in found[:limit]]
    return out


# ---------------------------------------------------------------- helpers

def _audit(s: Session, trade: Trade, frm: str | None, to: str, actor: int | None, role: str, reason: str | None = None) -> None:
    s.add(TradeAuditLog(trade_id=trade.trade_id, actor_team_id=actor, actor_role=role, from_status=frm, to_status=to, reason=reason))


def _notify(s: Session, trade: Trade, kind: str, message: str, team_ids: list[int | None]) -> None:
    for t in team_ids:
        s.add(Notification(league_id=trade.league_id, team_id=t, kind=kind, message=message, trade_id=trade.trade_id))


def _items(s: Session, trade_id: int) -> list[TradeItem]:
    return list(s.scalars(select(TradeItem).where(TradeItem.trade_id == trade_id)))


def _team_names(s: Session, league_id: int) -> dict[int, str]:
    return {t.fantasy_team_id: t.name for t in s.scalars(select(FantasyTeam).where(FantasyTeam.league_id == league_id))}


def _describe(s: Session, trade: Trade) -> str:
    names = _team_names(s, trade.league_id)
    items = _items(s, trade.trade_id)
    pn = {p.player_id: p.full_name for p in s.scalars(select(Player).where(Player.player_id.in_([i.player_id for i in items])))}
    sides = []
    for t in (trade.proposer_team_id, trade.counterparty_team_id):
        sends = [pn[i.player_id] for i in items if i.from_team_id == t]
        sides.append(f"{names[t]} sends {', '.join(sends) or 'nothing'}")
    return "; ".join(sides)


def player_locked(s: Session, player_id: int, now: datetime) -> bool:
    """A player is locked once his NBA team's game has started today (US Eastern), until the day ends."""
    p = s.get(Player, player_id)
    if p is None or not p.nba_team_id:
        return False
    today = now.astimezone(EASTERN).date()
    for g in s.scalars(select(NbaGame).where(NbaGame.game_date == today,
                                             (NbaGame.home_team_id == p.nba_team_id) | (NbaGame.away_team_id == p.nba_team_id))):
        if g.start_time_utc and _aware(g.start_time_utc) <= now:
            return True
    return False


def _past_deadline(league: League, now: datetime) -> bool:
    dl = settings_of(league).trade_deadline
    return dl is not None and now >= _aware(dl)


def _check_rosters(s: Session, league: League, items: list[EngineItem] | list[TradeItem]) -> list[str]:
    errs = []
    for it in items:
        pid = it.player_id
        frm = it.from_team if isinstance(it, EngineItem) else it.from_team_id
        e = s.scalar(select(RosterEntry).where(RosterEntry.league_id == league.league_id, RosterEntry.player_id == pid))
        if e is None or e.fantasy_team_id != frm:
            p = s.get(Player, pid)
            errs.append(f"{p.full_name if p else pid} is no longer on the sending team")
    return errs


# ---------------------------------------------------------------- transitions

def propose(s: Session, league: League, proposer: int, items: list[EngineItem], drops: dict[int, list[int]] | None = None,
            message: str | None = None, now: datetime | None = None, settings: Any = None) -> Trade:
    now = now or now_utc()
    st = settings_of(league)
    if _past_deadline(league, now):
        raise TradeError("the trade deadline has passed")
    teams = {it.from_team for it in items} | {it.to_team for it in items}
    if proposer not in teams or len(teams) != 2:
        raise TradeError("a trade is between the proposing team and exactly one other team")
    errs = _check_rosters(s, league, items)
    if errs:
        raise TradeError("; ".join(errs))
    counterparty = next(t for t in teams if t != proposer)
    snapshot = evaluate(s, league, items, drops, settings=settings)
    if not snapshot["valid"]:
        raise TradeError("; ".join(snapshot["errors"]))
    trade = Trade(league_id=league.league_id, proposer_team_id=proposer, counterparty_team_id=counterparty, status="PROPOSED",
                  proposed_at=now, expires_at=now + timedelta(hours=st.trade_offer_hours),
                  drops={str(k): v for k, v in (drops or {}).items()}, message=message,
                  evaluation_snapshot=snapshot, flags=snapshot["flags"])
    s.add(trade)
    s.flush()
    for it in items:
        s.add(TradeItem(trade_id=trade.trade_id, from_team_id=it.from_team, to_team_id=it.to_team, player_id=it.player_id))
    s.flush()
    _audit(s, trade, None, "PROPOSED", proposer, "proposer", message)
    _notify(s, trade, "trade_proposed", f"Trade offer: {_describe(s, trade)}", [counterparty])
    return trade


def _get(s: Session, trade_id: int) -> tuple[Trade, League]:
    t = s.get(Trade, trade_id)
    if t is None:
        raise TradeError("trade not found")
    return t, s.get(League, t.league_id)


def _expire_if_due(s: Session, trade: Trade, now: datetime) -> bool:
    if trade.status == "PROPOSED" and trade.expires_at and _aware(trade.expires_at) <= now:
        trade.status = "EXPIRED"
        _audit(s, trade, "PROPOSED", "EXPIRED", None, "system", "offer not answered in time")
        _notify(s, trade, "trade_expired", f"Trade offer expired: {_describe(s, trade)}", [trade.proposer_team_id, trade.counterparty_team_id])
        return True
    return False


def accept(s: Session, trade_id: int, actor: int, now: datetime | None = None) -> Trade:
    now = now or now_utc()
    trade, league = _get(s, trade_id)
    if _expire_if_due(s, trade, now):
        raise TradeError("this offer has expired")
    if actor != trade.counterparty_team_id:
        raise TradeError("only the team receiving the offer can accept it")
    if trade.status != "PROPOSED":
        raise TradeError(f"can't accept a trade that is {trade.status}")
    if _past_deadline(league, now):
        raise TradeError("the trade deadline has passed")
    items = _items(s, trade_id)
    errs = _check_rosters(s, league, items)
    if errs:
        _invalidate(s, trade, "; ".join(errs))
        raise TradeError("; ".join(errs))
    # A player can be in at most one accepted-but-unprocessed trade.
    pids = [i.player_id for i in items]
    clash = s.scalar(select(Trade.trade_id).join(TradeItem, TradeItem.trade_id == Trade.trade_id)
                     .where(Trade.league_id == league.league_id, Trade.status == "ACCEPTED", Trade.trade_id != trade_id,
                            TradeItem.player_id.in_(pids)).limit(1))
    if clash:
        raise TradeError(f"a player in this trade is already in accepted trade #{clash}")
    st = settings_of(league)
    trade.status, trade.accepted_at = "ACCEPTED", now
    trade.review_ends_at = now if st.trade_review_mode == "none" else now + timedelta(hours=st.trade_review_hours)
    _audit(s, trade, "PROPOSED", "ACCEPTED", actor, "counterparty")
    everyone = [trade.proposer_team_id, trade.counterparty_team_id]
    _notify(s, trade, "trade_accepted", f"Trade accepted: {_describe(s, trade)}", everyone)
    if st.trade_review_mode == "commissioner" and st.commissioner_team_id:
        flagged = " (flagged: " + "; ".join(f["message"] for f in trade.flags) + ")" if trade.flags else ""
        _notify(s, trade, "trade_review", f"Trade awaiting commissioner review{flagged}", [st.commissioner_team_id])
    elif st.trade_review_mode == "league_vote":
        _notify(s, trade, "trade_vote", "A trade is open for league review: vote to veto before the review period ends", [None])
    s.flush()
    return trade


def reject(s: Session, trade_id: int, actor: int, reason: str | None = None, now: datetime | None = None) -> Trade:
    trade, _ = _get(s, trade_id)
    if _expire_if_due(s, trade, now or now_utc()):
        raise TradeError("this offer has expired")
    if actor != trade.counterparty_team_id or trade.status != "PROPOSED":
        raise TradeError("only the team receiving an open offer can reject it")
    trade.status = "REJECTED"
    _audit(s, trade, "PROPOSED", "REJECTED", actor, "counterparty", reason)
    _notify(s, trade, "trade_rejected", f"Trade rejected: {_describe(s, trade)}", [trade.proposer_team_id])
    return trade


def cancel(s: Session, trade_id: int, actor: int, reason: str | None = None) -> Trade:
    trade, _ = _get(s, trade_id)
    if actor != trade.proposer_team_id or trade.status != "PROPOSED":
        raise TradeError("only the proposer can cancel, and only before it's accepted")
    trade.status = "CANCELLED"
    _audit(s, trade, "PROPOSED", "CANCELLED", actor, "proposer", reason)
    _notify(s, trade, "trade_cancelled", f"Trade offer withdrawn: {_describe(s, trade)}", [trade.counterparty_team_id])
    return trade


def _commissioner(league: League) -> int | None:
    return settings_of(league).commissioner_team_id


def veto(s: Session, trade_id: int, actor: int, reason: str | None = None) -> Trade:
    trade, league = _get(s, trade_id)
    if trade.status != "ACCEPTED":
        raise TradeError("only an accepted trade under review can be vetoed")
    if settings_of(league).trade_review_mode != "commissioner" or actor != _commissioner(league):
        raise TradeError("only the commissioner can veto (league-vote leagues veto by voting)")
    return _veto(s, trade, actor, "commissioner", reason)


def _veto(s: Session, trade: Trade, actor: int | None, role: str, reason: str | None) -> Trade:
    trade.status = "VETOED"
    _audit(s, trade, "ACCEPTED", "VETOED", actor, role, reason)
    _notify(s, trade, "trade_vetoed", f"Trade vetoed: {_describe(s, trade)}", [None])
    return trade


def approve(session_factory: Callable[[], Any], trade_id: int, actor: int, now: datetime | None = None) -> str:
    with session_factory() as s:
        trade, league = _get(s, trade_id)
        if trade.status != "ACCEPTED":
            raise TradeError("only an accepted trade can be approved")
        if settings_of(league).trade_review_mode != "commissioner" or actor != _commissioner(league):
            raise TradeError("only the commissioner can approve")
        trade.approved_by_commissioner = True
        _audit(s, trade, "ACCEPTED", "ACCEPTED", actor, "commissioner", "approved")
    return process_trade(session_factory, trade_id, now)


def vote(s: Session, trade_id: int, actor: int, choice: str) -> Trade:
    trade, league = _get(s, trade_id)
    st = settings_of(league)
    if st.trade_review_mode != "league_vote" or trade.status != "ACCEPTED":
        raise TradeError("this trade isn't open for a league vote")
    if actor in (trade.proposer_team_id, trade.counterparty_team_id):
        raise TradeError("teams in the trade don't vote on it")
    if choice not in ("veto", "approve"):
        raise TradeError("vote must be veto or approve")
    existing = s.scalar(select(TradeVote).where(TradeVote.trade_id == trade_id, TradeVote.team_id == actor))
    if existing:
        existing.vote = choice
    else:
        s.add(TradeVote(trade_id=trade_id, team_id=actor, vote=choice))
    s.flush()
    uninvolved = st.num_teams - 2
    vetoes = s.scalar(select(func.count()).select_from(TradeVote).where(TradeVote.trade_id == trade_id, TradeVote.vote == "veto")) or 0
    if vetoes >= math.ceil(st.veto_share * uninvolved):
        _veto(s, trade, None, "league", f"{vetoes} of {uninvolved} teams voted to veto")
    return trade


def _invalidate(s: Session, trade: Trade, reason: str) -> None:
    frm = trade.status
    trade.status = "INVALIDATED"
    _audit(s, trade, frm, "INVALIDATED", None, "system", reason)
    _notify(s, trade, "trade_invalidated", f"Trade no longer valid ({reason}): {_describe(s, trade)}",
            [trade.proposer_team_id, trade.counterparty_team_id])


# ---------------------------------------------------------------- processing (atomic)

@dataclass
class _Abort(Exception):
    reason: str
    invalid: bool = True


def process_trade(session_factory: Callable[[], Any], trade_id: int, now: datetime | None = None, attempts: int = 5) -> str:
    """Process one accepted trade in a single transaction. Returns PROCESSED, INVALIDATED, VETOED, DEFERRED or the
    trade's current status if it isn't ACCEPTED.

    Concurrency: the status flips ACCEPTED→PROCESSED with a compare-and-set, every roster move is a conditional
    UPDATE that must hit exactly one row (the player must still be on the sending team), and other open trades with
    the same players are invalidated in the same transaction. Two trades sharing a player can therefore never both
    process: the second either finds its status changed or its player gone, and rolls back. SQLite lock contention
    (SQLITE_BUSY) is retried.
    """
    now = now or now_utc()
    for attempt in range(attempts):
        try:
            with session_factory() as s:
                return _process_once(s, trade_id, now)
        except OperationalError:
            if attempt == attempts - 1:
                raise
            time.sleep(0.05 * (attempt + 1))
    return "ERROR"


def _process_once(s: Session, trade_id: int, now: datetime) -> str:
    trade, league = _get(s, trade_id)
    if trade.status != "ACCEPTED":
        return trade.status
    st = settings_of(league)
    if st.trade_review_mode == "commissioner" and not trade.approved_by_commissioner and _aware(trade.review_ends_at) > now:
        return "ACCEPTED"  # waiting for the commissioner or the end of the review period
    if st.trade_review_mode == "league_vote" and _aware(trade.review_ends_at) > now:
        return "ACCEPTED"
    items = _items(s, trade_id)
    if st.trade_lock == "game_start":
        locked = [i.player_id for i in items if player_locked(s, i.player_id, now)]
        if locked:
            return "DEFERRED"  # retried by the scheduler once today's games are over
    try:
        # 1. Claim the trade (compare-and-set).
        claimed = s.execute(update(Trade).where(Trade.trade_id == trade_id, Trade.status == "ACCEPTED")
                            .values(status="PROCESSED", processed_at=now)).rowcount
        if claimed != 1:
            raise _Abort("already handled", invalid=False)
        # 2. Move players: each must still be on the sending team.
        for it in items:
            moved = s.execute(update(RosterEntry).where(RosterEntry.league_id == league.league_id, RosterEntry.player_id == it.player_id,
                                                        RosterEntry.fantasy_team_id == it.from_team_id)
                              .values(fantasy_team_id=it.to_team_id, slot="BENCH", acquired_at=now)).rowcount
            if moved != 1:
                p = s.get(Player, it.player_id)
                raise _Abort(f"{p.full_name if p else it.player_id} is no longer on the sending team")
        # 3. Agreed drops.
        for team_s, pids in (trade.drops or {}).items():
            for pid in pids:
                gone = s.execute(delete(RosterEntry).where(RosterEntry.fantasy_team_id == int(team_s), RosterEntry.player_id == pid)).rowcount
                if gone != 1:
                    raise _Abort(f"agreed drop {pid} is no longer on the roster")
        # 4. Roster limits.
        for t in {trade.proposer_team_id, trade.counterparty_team_id}:
            n = s.scalar(select(func.count()).select_from(RosterEntry).where(RosterEntry.fantasy_team_id == t, RosterEntry.slot != "IR")) or 0
            if n > st.roster_size:
                raise _Abort(f"{_team_names(s, league.league_id)[t]} would have {n} players (limit {st.roster_size}); choose drops")
        # 5. Other open trades involving any of these players are now invalid.
        moved_ids = [i.player_id for i in items] + [p for ps in (trade.drops or {}).values() for p in ps]
        others = s.scalars(select(Trade).join(TradeItem, TradeItem.trade_id == Trade.trade_id)
                           .where(Trade.league_id == league.league_id, Trade.status.in_(OPEN), Trade.trade_id != trade_id,
                                  TradeItem.player_id.in_(moved_ids)).distinct()).all()
        trade.status = "PROCESSED"
        _audit(s, trade, "ACCEPTED", "PROCESSED", None, "system")
        _notify(s, trade, "trade_processed", f"Trade completed: {_describe(s, trade)}", [None])
        for o in others:
            _invalidate(s, o, f"a player moved in trade #{trade_id}")
        s.flush()
        return "PROCESSED"
    except _Abort as a:
        s.rollback()
        if not a.invalid:
            return s.get(Trade, trade_id).status
        trade = s.get(Trade, trade_id)
        if trade.status == "ACCEPTED":
            _invalidate(s, trade, a.reason)
        return trade.status


# ---------------------------------------------------------------- scheduled housekeeping

def run_due(session_factory: Callable[[], Any], now: datetime | None = None) -> dict[str, int]:
    """Expire unanswered offers and process accepted trades whose review period has ended."""
    now = now or now_utc()
    out = {"expired": 0, "processed": 0, "deferred": 0, "invalidated": 0}
    with session_factory() as s:
        for t in s.scalars(select(Trade).where(Trade.status == "PROPOSED")):
            out["expired"] += _expire_if_due(s, t, now)
        due = [t.trade_id for t in s.scalars(select(Trade).where(Trade.status == "ACCEPTED").order_by(Trade.accepted_at))]
    for tid in due:
        r = process_trade(session_factory, tid, now)
        if r == "PROCESSED":
            out["processed"] += 1
        elif r == "DEFERRED":
            out["deferred"] += 1
        elif r == "INVALIDATED":
            out["invalidated"] += 1
    return out


# ---------------------------------------------------------------- past trades: who is winning now

def past_trade_verdicts(s: Session, league: League, rows: list[Any], today: date | None = None, settings: Any = None) -> dict[str, dict[str, Any]]:
    """For each completed trade: what undoing it today would do to each team, by the same engine as the trade
    calculator (rest-of-season weekly win chances, forced drops and streaming spots). The team that would lose the most
    by undoing it is winning it. Players who have since moved on are treated as if still on the team that got them
    (a what-if), so the verdict is about the trade itself. Points leagues also get the fantasy points each side's
    incoming players have scored since the trade (all games, lineup choices aside)."""
    from ..db import GameLog, NbaGame
    from .leagues import LOG_TO_STAT
    m = load_model(s, league, today or datetime.now(EASTERN).date(), finalize=False, settings=settings)
    scale = len(m.cats) if m.each_category else 100
    unit = "cats / week" if m.each_category else "pts of win % / week"
    base = baseline(m, 0, 0)
    weights = m.weights
    out: dict[str, dict[str, Any]] = {}
    for row in rows:
        moves = [i for i in row.items if i.get("player_id") and i.get("from_team") and i.get("to_team")]
        teams = sorted({i["to_team"] for i in moves} | {i["from_team"] for i in moves})
        if len(teams) != 2 or not moves:
            continue
        undo = [EngineItem(i["to_team"], i["from_team"], int(i["player_id"])) for i in moves]
        m2, _ = assume_ownership(m, undo)
        ev = evaluate_trade(m2, undo, sims=0, seed=0, base=base if m2 is m else None)
        if not ev.valid:
            continue
        gains = {t: -ev.teams[t].delta * scale for t in teams}  # what the trade is worth to each team today
        a, b = teams
        eps = 0.05 if m.each_category else 0.5
        if gains[a] > eps and gains[b] > eps:
            winner, label = None, "Both teams are better off"
        elif abs(gains[a] - gains[b]) < eps * 2:
            winner, label = None, "Even so far"
        else:
            winner = a if gains[a] > gains[b] else b
            label = f"{m.team_names[winner]} is winning"
        since: dict[str, float] | None = None
        if weights and row.happened_at:
            since = {}
            start = row.happened_at.astimezone(EASTERN).date()
            for t in teams:
                got = [int(i["player_id"]) for i in moves if i["to_team"] == t]
                q = (select(GameLog).join(NbaGame, NbaGame.game_id == GameLog.game_id)
                     .where(GameLog.player_id.in_(got), GameLog.is_final.is_(True), NbaGame.game_date > start))
                fp = 0.0
                for gl in s.scalars(q):
                    fp += sum(float(getattr(gl, k)) * weights.get({"fg3m": "tpm"}.get(LOG_TO_STAT[k], LOG_TO_STAT[k]), 0.0) for k in LOG_TO_STAT)
                since[str(t)] = round(fp, 2)
        out[row.external_id] = {"winner": winner, "label": label, "unit": unit,
                                "gains": {str(t): round(g, 2) for t, g in gains.items()}, "fp_since": since}
    return out
