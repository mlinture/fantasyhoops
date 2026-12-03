"""Per-visitor saved scoring configurations, restored by cookie.

No accounts: the first request here issues a random visitor id in a long-lived HttpOnly cookie. The cookie
holds nothing else, and nothing personal is stored; whoever has the browser has the configurations.
"""

from __future__ import annotations

import math
import secrets
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import SavedScoringConfig, VisitorPrefs
from ..engine.valuation import ALL_CATS, PTS_STATS
from .main import db, iso
from .security import public, valid_visitor

router = APIRouter(prefix="/api/me", tags=["me"])

COOKIE = "fh_vid"
MAX_AGE = 400 * 24 * 3600  # browsers cap cookie lifetimes at ~400 days
MAX_CONFIGS = 25


def visitor_id(request: Request, response: Response) -> str:
    vid = valid_visitor(request.cookies.get(COOKIE)) or secrets.token_urlsafe(24)
    # Re-set on every call so the cookie's lifetime rolls forward while it's being used.
    response.set_cookie(COOKIE, vid, max_age=MAX_AGE, httponly=True, samesite="lax", path="/",
                        secure=public() or request.url.scheme == "https")
    return vid


class ScoringConfig(BaseModel):
    scoring: Literal["cats", "points"]
    cats: list[str] = Field(default_factory=list, max_length=30)
    weights: dict[str, float] = Field(default_factory=dict, max_length=40)


class SaveBody(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    config: ScoringConfig


def clean(cfg: ScoringConfig) -> dict[str, Any]:
    cats = [c for c in ALL_CATS if c in set(cfg.cats)]  # canonical order, unknown names dropped
    weights = {k: float(cfg.weights.get(k, 0.0)) for k in PTS_STATS}
    if any(not math.isfinite(v) or abs(v) > 1000 for v in weights.values()):
        raise HTTPException(422, "point values must be numbers between -1000 and 1000")
    if cfg.scoring == "cats" and not cats:
        raise HTTPException(422, "pick at least one category")
    if cfg.scoring == "points" and not any(weights.values()):
        raise HTTPException(422, "give at least one stat a point value")
    return {"scoring": cfg.scoring, "cats": cats, "weights": weights}


def item(c: SavedScoringConfig) -> dict[str, Any]:
    return {"id": c.id, "name": c.name, "config": c.config, "updated_at": iso(c.updated_at)}


def _set_active(s: Session, vid: str, config_id: int | None) -> None:
    prefs = s.get(VisitorPrefs, vid) or VisitorPrefs(visitor_id=vid)
    prefs.active_config_id = config_id
    s.merge(prefs)


@router.get("/scoring-configs")
def list_configs(vid: str = Depends(visitor_id), s: Session = Depends(db)) -> dict[str, Any]:
    rows = s.scalars(select(SavedScoringConfig).where(SavedScoringConfig.visitor_id == vid).order_by(SavedScoringConfig.name))
    prefs = s.get(VisitorPrefs, vid)
    return {"configs": [item(c) for c in rows], "active_id": prefs.active_config_id if prefs else None}


@router.post("/scoring-configs", status_code=201)
def save_config(body: SaveBody, vid: str = Depends(visitor_id), s: Session = Depends(db)) -> dict[str, Any]:
    name = body.name.strip()
    if not name:
        raise HTTPException(422, "give the configuration a name")
    cfg = clean(body.config)
    existing = s.scalar(select(SavedScoringConfig).where(SavedScoringConfig.visitor_id == vid, SavedScoringConfig.name == name))
    if existing:  # saving under an existing name updates it
        existing.config = cfg
        row = existing
    else:
        count = len(list(s.scalars(select(SavedScoringConfig.id).where(SavedScoringConfig.visitor_id == vid))))
        if count >= MAX_CONFIGS:
            raise HTTPException(409, f"you can save up to {MAX_CONFIGS} configurations; delete one first")
        row = SavedScoringConfig(visitor_id=vid, name=name, config=cfg)
        s.add(row)
    s.flush()
    _set_active(s, vid, row.id)
    return item(row)


def _own(s: Session, vid: str, config_id: int) -> SavedScoringConfig:
    row = s.get(SavedScoringConfig, config_id)
    if row is None or row.visitor_id != vid:  # someone else's id looks exactly like a missing one
        raise HTTPException(404, "configuration not found")
    return row


@router.post("/scoring-configs/{config_id}/activate")
def activate(config_id: int, vid: str = Depends(visitor_id), s: Session = Depends(db)) -> dict[str, Any]:
    row = _own(s, vid, config_id)
    _set_active(s, vid, row.id)
    return item(row)


@router.delete("/scoring-configs/{config_id}")
def delete_config(config_id: int, vid: str = Depends(visitor_id), s: Session = Depends(db)) -> dict[str, Any]:
    row = _own(s, vid, config_id)
    prefs = s.get(VisitorPrefs, vid)
    if prefs and prefs.active_config_id == row.id:
        prefs.active_config_id = None
    s.delete(row)
    return {"deleted": config_id}


class PrefsBody(BaseModel):
    league_id: int | None = None
    my_teams: dict[str, int] | None = Field(None, max_length=50)


def _prefs(p: VisitorPrefs | None) -> dict[str, Any]:
    return {"league_id": p.active_league_id if p else None, "my_teams": (p.my_teams or {}) if p else {}}


@router.get("/prefs")
def get_prefs(vid: str = Depends(visitor_id), s: Session = Depends(db)) -> dict[str, Any]:
    """The league and teams this browser last picked, so a cleared browser (same cookie) comes back to them."""
    return _prefs(s.get(VisitorPrefs, vid))


@router.put("/prefs")
def put_prefs(body: PrefsBody, vid: str = Depends(visitor_id), s: Session = Depends(db)) -> dict[str, Any]:
    prefs = s.get(VisitorPrefs, vid) or VisitorPrefs(visitor_id=vid)
    if body.league_id is not None:
        prefs.active_league_id = body.league_id
    if body.my_teams is not None:
        prefs.my_teams = {str(k)[:12]: int(v) for k, v in list(body.my_teams.items())[:50]}
    s.merge(prefs)
    return _prefs(prefs)
