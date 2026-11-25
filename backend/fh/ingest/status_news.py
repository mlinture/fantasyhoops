"""Player status news (DECISIONS D62): retirements, season-ending injuries, suspensions, waivers and trades the injury
feed may not carry, flagged for a quick confirm.

Two sources:
- ESPN's public NBA news feed. Articles tag players with ESPN ids (mapped to ours). A player is flagged only when a
  sentence that names him uses status language, so game recaps ("Without Cade Cunningham, the Pistons…") don't count.
- Locked On digests (tools/lockedon): episodes digested from now on list `status_changes` directly; for older ones,
  takes whose reasoning reads as season- or career-ending or a suspension are flagged.

Nothing changes on its own: confirming a flag applies the matching availability override (retired / out for the
season / out while suspended) and triggers a recompute; trades and waivers are informational (the roster sync moves
players).
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import load_config
from ..db import Player, StatusFlag
from ..idmap import normalize_name
from .injury_notes import status_kind

NEWS_URL = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/news"
OVERRIDE = {"career": "retired", "season": "season", "suspended": "out"}  # confirmed kind -> availability override
SENTENCE = re.compile(r"(?<=[.!?])\s+|\s+[—–-]\s+")


def parse_news(body: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for a in body.get("articles") or []:
        athletes = [(str(c["athleteId"]), c.get("description") or "") for c in a.get("categories") or []
                    if c.get("type") == "athlete" and c.get("athleteId")]
        if not athletes:
            continue
        link = ((a.get("links") or {}).get("web") or {}).get("href")
        out.append({"id": str(a.get("id")), "headline": a.get("headline") or "", "description": a.get("description") or "",
                    "published": a.get("published"), "url": link, "athletes": athletes})
    return out


def flags_from_article(art: dict[str, Any]) -> list[tuple[str, str, str]]:
    """(espn athlete id, kind, sentence) for each player a status sentence is about."""
    found = []
    for sent in SENTENCE.split(f"{art['headline']}. {art['description']}"):
        kind = status_kind(sent)
        if not kind:
            continue
        low = sent.lower()
        for aid, name in art["athletes"]:
            last = name.split()[-1].lower() if name else ""
            if last and re.search(rf"\b{re.escape(last)}\b", low):
                found.append((aid, kind, sent.strip()))
    return found


def _add(s: Session, ext: str, pid: int, source: str, kind: str, headline: str, detail: str | None, url: str | None,
         published: datetime | None) -> bool:
    if s.scalar(select(StatusFlag.id).where(StatusFlag.external_id == ext)):
        return False
    # Already confirmed for this player and kind: nothing new to confirm.
    if s.scalar(select(StatusFlag.id).where(StatusFlag.player_id == pid, StatusFlag.kind == kind, StatusFlag.status == "confirmed")):
        return False
    s.add(StatusFlag(external_id=ext[:128], player_id=pid, source=source, kind=kind, headline=headline[:500],
                     detail=(detail or None) and detail[:1000], url=url, published_at=published))
    return True


def scan_espn_news(s: Session, fetch_text) -> int:
    from .jobs import player_for
    body = json.loads(fetch_text(NEWS_URL, {"limit": 50}))
    n = 0
    for art in parse_news(body):
        pub = datetime.fromisoformat(art["published"].replace("Z", "+00:00")) if art.get("published") else None
        for aid, kind, sent in flags_from_article(art):
            pid = player_for(s, "espn", aid)
            if pid is None:
                continue
            n += _add(s, f"espn:{art['id']}:{pid}:{kind}", pid, "espn_news", kind, art["headline"], sent, art["url"], pub)
    return n


def scan_locked_on(s: Session, days: int = 14, cfg: dict[str, Any] | None = None) -> int:
    from .sentiment import _digest_dir
    cfg = cfg or load_config()
    d = _digest_dir(cfg)
    if not d.is_dir():
        return 0
    cutoff = (date.today() - timedelta(days=days)).strftime("%Y%m%d")
    names: dict[str, list[int]] = {}
    for pid, nn in s.execute(select(Player.player_id, Player.normalized_name)):
        names.setdefault(nn, []).append(pid)

    def pid_for(name: str) -> int | None:
        m = names.get(normalize_name((name or "").replace("(?)", "")), [])
        return m[0] if len(m) == 1 else None
    kinds = {"retired": "career", "career": "career", "season_over": "season", "season": "season",
             "suspended": "suspended", "waived": "waived", "traded": "traded"}
    n = 0
    for f in sorted(Path(d).glob("*.json")):
        if f.name[:8] < cutoff:
            continue
        try:
            doc = json.loads(f.read_text())
        except (ValueError, OSError):
            continue
        when = datetime.strptime(doc.get("_upload_date") or f.name[:8], "%Y%m%d").replace(tzinfo=timezone.utc)
        title, url = doc.get("_title") or "Locked On episode", doc.get("_url")
        items = [(x.get("player"), kinds.get(str(x.get("kind", "")).lower()), x.get("detail")) for x in doc.get("status_changes") or []]
        # Older digests: takes whose reasoning reads as season- or career-ending, or a suspension.
        for t in doc.get("takes") or []:
            k = status_kind(t.get("why"))
            if k in ("career", "season", "suspended"):
                items.append((t.get("player"), k, t.get("why")))
        for name, kind, detail in items:
            pid = pid_for(name) if kind else None
            if pid is None:
                continue
            n += _add(s, f"lockedon:{f.stem}:{pid}:{kind}", pid, "locked_on", kind, f"{name}: {title}", detail, url, when)
    return n


def scan_status_news(s: Session) -> dict[str, int]:
    from .jobs import job_run, make_fetch
    cfg = load_config()
    with job_run(s, "scan_status_news", "espn") as run:
        news = scan_espn_news(s, make_fetch("espn", s, cfg["sources"]["espn_min_interval_seconds"]))
        lo = scan_locked_on(s, cfg=cfg)
        run.rows = news + lo
        return {"espn_news": news, "locked_on": lo}
