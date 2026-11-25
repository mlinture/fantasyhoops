"""Expert sentiment from Locked On Fantasy Basketball takes (DECISIONS D39).

tools/lockedon/ingest.py writes one JSON digest per episode. Each take is one stance on one player. A take
scores direction × conviction × horizon × recency. A player's takes are summed and squashed by tanh into
-1..+1, one score for redraft and one for dynasty (they weigh horizons differently). Valuation turns the score
into at most ±[sentiment].max_points on the 12–100 display value, so it can move a player about a tier, never more.
"""

from __future__ import annotations

import json
import math
from datetime import date, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import load_config
from ..db import Player
from ..idmap import normalize_name

BACKEND = Path(__file__).resolve().parents[2]

_cache: dict[str, Any] = {"key": None, "takes": []}


def _digest_dir(cfg: dict[str, Any]) -> Path:
    d = Path(cfg["sentiment"]["digest_dir"])
    return d if d.is_absolute() else BACKEND / d


def load_takes(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """Every take from every digest, with its episode date. Cached until a digest file changes."""
    d = _digest_dir(cfg)
    files = sorted(d.glob("*.json")) if d.is_dir() else []
    key = tuple((f.name, f.stat().st_mtime_ns) for f in files)
    if key == _cache["key"]:
        return _cache["takes"]
    takes = []
    for f in files:
        try:
            doc = json.loads(f.read_text())
            day = datetime.strptime(doc.get("_upload_date") or f.name[:8], "%Y%m%d").date()
        except (ValueError, OSError):
            continue
        for t in doc.get("takes") or []:
            if t.get("player"):
                takes.append({**t, "date": day, "episode": doc.get("_title", ""), "url": doc.get("_url", "")})
    _cache.update(key=key, takes=takes)
    return takes


_sum_cache: dict[str, Any] = {"key": None, "data": {}}


def load_summaries(cfg: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """tools/lockedon/summarize.py output: one objective summary per player name (D52)."""
    f = _digest_dir(cfg).parent / "summaries.json"
    if not f.exists():
        return {}
    key = f.stat().st_mtime_ns
    if key != _sum_cache["key"]:
        try:
            _sum_cache.update(key=key, data=json.loads(f.read_text()))
        except (ValueError, OSError):
            return {}
    return _sum_cache["data"]


def summarize(e: dict[str, Any], written: dict[str, Any] | None) -> dict[str, Any]:
    """The one-line sentiment shown in the app: the written summary when there is one, otherwise a computed one.
    Never a list of takes, never a host (D52)."""
    takes = e["takes"]
    score = e["redraft"]
    lean = "positive" if score > 0.15 else "negative" if score < -0.15 else "mixed"

    def mode(k: str) -> str | None:
        vals = [t.get(k) for t in takes if t.get(k)]
        return max(set(vals), key=vals.count) if vals else None
    dates = sorted(t["date"] for t in takes)
    base = {"lean": lean, "conviction": mode("conviction"), "horizon": mode("horizon"), "takes": len(takes),
            "from": dates[0], "to": dates[-1]}
    if written and written.get("summary"):
        return {**base, **{k: written[k] for k in ("lean", "conviction", "horizon") if written.get(k)},
                "text": written["summary"], "written": True}
    stances = [t.get("stance", "").replace("_", " ") for t in takes if t.get("stance")]
    top = max(set(stances), key=stances.count) if stances else "note"
    word = {"positive": "favorable", "negative": "unfavorable", "mixed": "mixed"}[lean]
    return {**base, "text": f"Recent fantasy coverage is {word}: {len(takes)} call{'s' if len(takes) != 1 else ''} in the last two weeks, "
                            f"most often \u201c{top}\u201d.", "written": False}


def take_weight(t: dict[str, Any], fmt: str, on: date, sc: dict[str, Any]) -> float:
    age = (on - t["date"]).days
    if age < 0 or age > sc["window_days"]:
        return 0.0
    w = sc["stance"].get(t.get("stance", ""), 0.0)
    w *= sc["conviction"].get(t.get("conviction", ""), sc["conviction"]["medium"])
    w *= sc["horizon_" + fmt].get(t.get("horizon", ""), 0.5)
    w *= 0.5 ** (age / sc["half_life_days"])
    if t.get("name_uncertain"):
        w *= sc["uncertain_name_weight"]
    return w


def player_sentiment(s: Session, on: date, cfg: dict[str, Any] | None = None) -> dict[int, dict[str, Any]]:
    """player_id -> {"redraft": -1..1, "dynasty": -1..1, "takes": [...newest first]}. Only takes dated on or
    before `on` count, so past-dated runs and backtests never see the future."""
    cfg = cfg or load_config()
    sc = cfg.get("sentiment") or {}
    if not sc.get("enabled"):
        return {}
    takes = [t for t in load_takes(cfg) if t["date"] <= on and (on - t["date"]).days <= sc["window_days"]]
    if not takes:
        return {}
    # Exact normalized-name match only, and only when it's unique: a wrong player is worse than a skipped take.
    names = {normalize_name(t["player"].replace("(?)", "")) for t in takes}
    ids: dict[str, list[int]] = {}
    for pid, nn in s.execute(select(Player.player_id, Player.normalized_name).where(Player.normalized_name.in_(names))):
        ids.setdefault(nn, []).append(pid)
    out: dict[int, dict[str, Any]] = {}
    for t in sorted(takes, key=lambda t: t["date"], reverse=True):
        match = ids.get(normalize_name(t["player"].replace("(?)", "")), [])
        if len(match) != 1:
            continue
        e = out.setdefault(match[0], {"raw_redraft": 0.0, "raw_dynasty": 0.0, "takes": []})
        e["raw_redraft"] += take_weight(t, "redraft", on, sc)
        e["raw_dynasty"] += take_weight(t, "dynasty", on, sc)
        e["takes"].append({k: t.get(k) for k in ("stance", "conviction", "horizon", "why", "episode", "url")} | {"date": t["date"].isoformat()})
    written = {normalize_name(k.replace("(?)", "")): v for k, v in load_summaries(cfg).items()}
    names_by_id = dict(s.execute(select(Player.player_id, Player.normalized_name).where(Player.player_id.in_(list(out)))).all())
    for pid, e in out.items():
        e["redraft"] = math.tanh(e.pop("raw_redraft") / sc["scale"])
        e["dynasty"] = math.tanh(e.pop("raw_dynasty") / sc["scale"])
        e["summary"] = summarize(e, written.get(names_by_id.get(pid, "")))
    return out
