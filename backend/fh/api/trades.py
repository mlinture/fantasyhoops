"""Trade endpoints (brief §9, Phase 4): evaluate, balance and suggestions. Proposals and the accept/veto workflow were for the sample league and are no longer served (D79):
synced leagues trade on their own platform."""

from __future__ import annotations

from collections import OrderedDict
from typing import Any, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import RosterEntry
from ..engine.trades import TradeItem as EngineItem, baseline, suggest_trades
from ..ingest import trades as wf
from ..ingest.leagues import load_model
from ..ingest.recompute import eastern_today
from .leagues import effective_settings, get_league, get_team, scoring_key
from .main import current_run, db, iso

router = APIRouter(prefix="/api", tags=["trades"])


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
    items: list[Item] = Field(min_length=1, max_length=24)
    drops: dict[int, list[int]] | None = Field(None, max_length=4)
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
    from .leagues import single_flight

    def compute() -> dict[str, Any]:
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
        return out
    return single_flight(_suggest_cache, key, compute, limit=64)
