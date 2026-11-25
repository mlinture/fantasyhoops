"""Trade endpoints (brief §9, Phase 4): evaluate, suggestions, propose and the workflow actions, trade list,
notifications. No accounts yet: the acting team is passed as actor_team_id (add auth before deployment)."""

from __future__ import annotations

from collections import OrderedDict
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from ..config import load_config
from ..db import Notification, Player, RosterEntry, Trade, TradeAuditLog, TradeItem, TradeVote, session_scope
from ..engine.trades import TradeItem as EngineItem, baseline, suggest_trades
from ..ingest import trades as wf
from ..ingest.leagues import load_model
from ..ingest.recompute import eastern_today
from .leagues import effective_settings, get_league, get_team, scoring_key
from .main import current_run, db, iso

router = APIRouter(prefix="/api", tags=["trades"])


def session_factory():
    return session_scope()


class Item(BaseModel):
    from_team: int
    to_team: int
    player_id: int


class Scoring(BaseModel):
    """The viewer's scoring (League page). Applies to the sample league only; real leagues use their own."""
    scoring: Literal["cats", "points"] | None = None
    cats: list[str] | None = None
    weights: dict[str, float] | None = None

    def settings_for(self, lg):
        import json
        return effective_settings(lg, self.scoring, ",".join(self.cats) if self.cats else None,
                                  json.dumps(self.weights) if self.weights is not None else None)


class EvaluateBody(BaseModel):
    league_id: int
    items: list[Item] = Field(min_length=1)
    drops: dict[int, list[int]] | None = None
    scoring: Scoring | None = None
    # Trade calculator: players not on the sending team are assumed to be on it (a what-if; can't be proposed).
    hypothetical: bool = False


def engine_items(items: list[Item]) -> list[EngineItem]:
    return [EngineItem(i.from_team, i.to_team, i.player_id) for i in items]


@router.post("/trades/evaluate")
def evaluate_endpoint(body: EvaluateBody, s: Session = Depends(db)) -> dict[str, Any]:
    lg = get_league(s, body.league_id)
    out = wf.evaluate(s, lg, engine_items(body.items), body.drops, settings=(body.scoring or Scoring()).settings_for(lg),
                      hypothetical=body.hypothetical)
    out["data_as_of"] = iso(current_run(s).data_as_of)
    return out


@router.post("/trades/balance")
def balance_endpoint(body: EvaluateBody, s: Session = Depends(db)) -> dict[str, Any]:
    """Players that would even the trade up, by the same engine measure as the verdict."""
    lg = get_league(s, body.league_id)
    return wf.balance(s, lg, engine_items(body.items), settings=(body.scoring or Scoring()).settings_for(lg),
                      hypothetical=body.hypothetical)


# Suggestions take ~2 s; cache per (projection run, league roster state, team). Any roster change alters the key.
_suggest_cache: "OrderedDict[tuple, dict[str, Any]]" = OrderedDict()


@router.get("/leagues/{league_id}/teams/{team_id}/trade-suggestions")
def trade_suggestions(league_id: int, team_id: int, scoring: str | None = None, cats: str | None = None, weights: str | None = None,
                      s: Session = Depends(db)) -> dict[str, Any]:
    lg = get_league(s, league_id)
    from .leagues import refresh_rosters
    refresh_rosters(s, lg)  # never suggest a player someone already picked up
    get_team(s, lg, team_id)
    st = effective_settings(lg, scoring, cats, weights)
    run = current_run(s)
    roster_sig = tuple(sorted((e.fantasy_team_id, e.player_id) for e in s.scalars(select(RosterEntry).where(RosterEntry.league_id == league_id))))
    key = (run.run_id, league_id, team_id, hash(roster_sig), scoring_key(st))
    if key in _suggest_cache:
        return _suggest_cache[key]
    m = load_model(s, lg, eastern_today(), finalize=False, settings=st)
    base = baseline(m, 0, 0)
    res = suggest_trades(m, team_id, base)
    names = {p: pm.name for p, pm in m.players.items()}
    scale = len(m.cats) if m.each_category else 100.0  # same units as the verdict: points of win % per week
    out = {
        "data_as_of": iso(run.data_as_of),
        "unit": "categories per week" if m.each_category else "points of win % per week (playoffs count double)",
        "suggestions": [{
            "partner_id": r["partner"], "partner": m.team_names[r["partner"]],
            "give": [{"player_id": str(p), "name": names[p]} for p in r["give"]],
            "get": [{"player_id": str(p), "name": names[p]} for p in r["get"]],
            "gain_me": round(r["delta_me"] * scale, 3), "gain_them": round(r["delta_them"] * scale, 3),
            "summary": r["evaluation"].summary,
            "market": r.get("market"),
        } for r in res],
    }
    _suggest_cache[key] = out
    if len(_suggest_cache) > 64:
        _suggest_cache.popitem(last=False)
    return out


# ---------------------------------------------------------------- workflow

class ProposeBody(BaseModel):
    league_id: int
    proposer_team_id: int
    items: list[Item] = Field(min_length=1)
    drops: dict[int, list[int]] | None = None
    message: str | None = Field(None, max_length=500)
    scoring: Scoring | None = None


class ActionBody(BaseModel):
    actor_team_id: int
    reason: str | None = Field(None, max_length=500)
    vote: Literal["veto", "approve"] | None = None


def trade_json(s: Session, t: Trade) -> dict[str, Any]:
    items = list(s.scalars(select(TradeItem).where(TradeItem.trade_id == t.trade_id)))
    names = {p.player_id: p.full_name for p in s.scalars(select(Player).where(Player.player_id.in_([i.player_id for i in items])))}
    audit = s.scalars(select(TradeAuditLog).where(TradeAuditLog.trade_id == t.trade_id).order_by(TradeAuditLog.id))
    votes = list(s.scalars(select(TradeVote).where(TradeVote.trade_id == t.trade_id)))
    when = lambda d: iso(d) if d else None  # noqa: E731
    return {
        "trade_id": t.trade_id, "league_id": t.league_id, "status": t.status,
        "proposer_team_id": t.proposer_team_id, "counterparty_team_id": t.counterparty_team_id,
        "items": [{"from_team": i.from_team_id, "to_team": i.to_team_id, "player_id": str(i.player_id), "name": names.get(i.player_id)} for i in items],
        "drops": t.drops, "message": t.message, "flags": t.flags,
        "summary": (t.evaluation_snapshot or {}).get("summary", []),
        "evaluation": t.evaluation_snapshot,
        "proposed_at": when(t.proposed_at), "expires_at": when(t.expires_at), "accepted_at": when(t.accepted_at),
        "review_ends_at": when(t.review_ends_at), "processed_at": when(t.processed_at),
        "votes": {"veto": sum(v.vote == "veto" for v in votes), "approve": sum(v.vote == "approve" for v in votes)},
        "audit": [{"from": a.from_status, "to": a.to_status, "actor_team_id": a.actor_team_id, "role": a.actor_role,
                   "reason": a.reason, "at": iso(a.at)} for a in audit],
    }


def _fail(e: Exception) -> HTTPException:
    return HTTPException(409, str(e))


@router.post("/trades", status_code=201)
def propose(body: ProposeBody) -> dict[str, Any]:
    with session_factory() as s:
        lg = get_league(s, body.league_id)
        get_team(s, lg, body.proposer_team_id)
        try:
            t = wf.propose(s, lg, body.proposer_team_id, engine_items(body.items), body.drops, body.message,
                           settings=(body.scoring or Scoring()).settings_for(lg))
        except wf.TradeError as e:
            raise _fail(e) from e
        return trade_json(s, t)


@router.post("/trades/{trade_id}/{action}")
def act(trade_id: int, action: Literal["accept", "reject", "cancel", "veto", "approve", "vote"], body: ActionBody) -> dict[str, Any]:
    try:
        if action == "approve":
            wf.approve(session_factory, trade_id, body.actor_team_id)
        else:
            with session_factory() as s:
                if action == "accept":
                    wf.accept(s, trade_id, body.actor_team_id)
                elif action == "reject":
                    wf.reject(s, trade_id, body.actor_team_id, body.reason)
                elif action == "cancel":
                    wf.cancel(s, trade_id, body.actor_team_id, body.reason)
                elif action == "veto":
                    wf.veto(s, trade_id, body.actor_team_id, body.reason)
                elif action == "vote":
                    if not body.vote:
                        raise wf.TradeError("vote must be veto or approve")
                    wf.vote(s, trade_id, body.actor_team_id, body.vote)
            if action == "accept":
                wf.process_trade(session_factory, trade_id)  # no-review leagues process right away (unless locked)
    except wf.TradeError as e:
        raise _fail(e) from e
    with session_factory() as s:
        t = s.get(Trade, trade_id)
        if t is None:
            raise HTTPException(404, "trade not found")
        return trade_json(s, t)


@router.get("/leagues/{league_id}/trades")
def list_trades(league_id: int, team_id: int | None = None, s: Session = Depends(db)) -> list[dict[str, Any]]:
    get_league(s, league_id)
    q = select(Trade).where(Trade.league_id == league_id).order_by(desc(Trade.trade_id))
    if team_id is not None:
        q = q.where((Trade.proposer_team_id == team_id) | (Trade.counterparty_team_id == team_id))
    return [trade_json(s, t) for t in s.scalars(q.limit(50))]


@router.get("/leagues/{league_id}/notifications")
def notifications(league_id: int, team_id: int, s: Session = Depends(db)) -> list[dict[str, Any]]:
    rows = s.scalars(select(Notification).where(Notification.league_id == league_id,
                                                (Notification.team_id == team_id) | (Notification.team_id.is_(None)))
                     .order_by(desc(Notification.id)).limit(50))
    return [{"id": n.id, "kind": n.kind, "message": n.message, "trade_id": n.trade_id, "created_at": iso(n.created_at),
             "read": n.read_at is not None} for n in rows]


@router.post("/leagues/{league_id}/notifications/read")
def mark_read(league_id: int, team_id: int, s: Session = Depends(db)) -> dict[str, Any]:
    now = datetime.now().astimezone()
    n = 0
    for row in s.scalars(select(Notification).where(Notification.league_id == league_id, Notification.team_id == team_id,
                                                    Notification.read_at.is_(None))):
        row.read_at = now
        n += 1
    return {"marked": n}
