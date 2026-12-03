"""News agent (DECISIONS D68): reads real-life NBA news and turns it into projection changes.

Every `interval_minutes` it collects what's new since its last run:
- ESPN's public NBA news feed (trades, signings, injuries, suspensions, retirements), and
- every new injury-report note (they carry timelines the status field doesn't: "will be re-evaluated in two weeks",
  "on a minutes restriction", "did not return").

New items go to Claude (`claude -p`, no tools) with the app's current view of each player named. Claude returns only
the changes that matter for fantasy value, as structured updates, which are applied:

- injury / return: status and expected return date (a timeline in the news fills in what the feed lacks)
- minutes_limit: a cap on projected minutes until it expires
- trade / signing / waived: the player's NBA team, at once (the roster feed can lag by hours)
- suspension / season_over / retired: out until the given date, the end of the season, or for good
- role (starting / bench): noted; the projection's own role signal reacts after a game or two

Every change is stored as a NewsAdjustment with its headline, so it can be seen and reverted on the admin page. A
drastic change (trade, waived, season over, retired) the model isn't highly confident in waits there as 'pending'.
The injury feed stays authoritative: once it reports anything newer for that player, the adjustment is superseded.
Applied changes queue an event, so projections, values and every league recompute within minutes; the teammate model
(D67) then moves minutes around the change.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import load_config
from ..db import Event, InjuryReport, NewsAdjustment, NewsItem, NbaTeam, Player, PlayerAvailability, PlayerProjection
from ..idmap import normalize_name
from .injury_notes import season_over_date
from .status_news import NEWS_URL, parse_news

KINDS = {"injury", "return", "minutes_limit", "trade", "signing", "waived", "suspension", "season_over", "retired", "role"}
DRASTIC = {"trade", "signing", "waived", "season_over", "retired"}
STATUSES = {"out", "doubtful", "questionable", "day_to_day", "probable", "healthy"}

PROMPT = """You maintain NBA player projections for a fantasy basketball app. Today is {today}.

Below are new news items, then the app's current view of each player they mention. Return ONLY the changes that
affect a player's fantasy outlook from here: injuries and their timelines, returns, minutes restrictions, trades,
signings, waivers, suspensions, season-ending news, retirements, and starting-lineup changes. Ignore game recaps,
stat lines, rumors and opinion ("could be traded" is not a trade). Skip anything the app already has right.

For each change, one object:
- "item": the item id it comes from
- "player": the player's name exactly as given under PLAYERS
- "kind": one of injury | return | minutes_limit | trade | signing | waived | suspension | season_over | retired | role
- "status": out | doubtful | questionable | day_to_day | probable | healthy, or null
- "expected_return": "YYYY-MM-DD" first game back, or null. Turn timelines into dates from the item's date
  ("out 2-4 weeks" = the midpoint; "re-evaluated in two weeks" = that date; a 5-game suspension = after the team's
  5th game, about 10 days). Null when nothing is said.
- "minutes_cap": a number for a stated minutes restriction, else null
- "new_team": the 3-letter team abbreviation for trades and signings (one of {teams}), else null
- "role": "starter" or "bench" for lineup changes, else null
- "confidence": "high" when the item states it as fact, "medium" when it's reported but unconfirmed, "low" otherwise
- "summary": ONE plain sentence (at most 25 words) with the fact. No pronouns (he, him, his, she, her): use the
  last name. Don't name a reporter or outlet.

Return ONLY JSON: {{"updates": [ ... ]}} (an empty list when nothing changes).

ITEMS:
{items}

PLAYERS (app's current view):
{players}
"""


def _aware(t: datetime | None) -> datetime | None:
    return t if t is None or t.tzinfo else t.replace(tzinfo=timezone.utc)


def claude_ask(prompt: str, cfg: dict[str, Any]) -> str:
    """Run the prompt through the Claude CLI (the same one the Locked On digests use)."""
    nc = cfg.get("news_agent") or {}
    bin_ = os.environ.get("CLAUDE_BIN") or nc.get("claude_bin") or "/opt/homebrew/bin/claude"
    r = subprocess.run([bin_, "-p", "--output-format", "json", "--model", nc.get("model", "sonnet"), "--tools", "",
                        "--no-session-persistence"], input=prompt, capture_output=True, text=True,
                       timeout=int(nc.get("timeout_seconds", 600)))
    if r.returncode != 0:
        raise RuntimeError(f"claude -p failed: {(r.stderr or r.stdout)[:400]}")
    return json.loads(r.stdout)["result"]


# ---------------------------------------------------------------- collecting

def collect(s: Session, fetch_text: Callable[..., str] | None, since: datetime, max_items: int) -> list[dict[str, Any]]:
    """New items not read before: ESPN news articles that tag players, and injury notes newer than `since`."""
    from .jobs import player_for
    seen = set(s.scalars(select(NewsItem.external_id)))
    items: list[dict[str, Any]] = []
    if fetch_text is not None:
        try:
            body = json.loads(fetch_text(NEWS_URL, {"limit": 50}))
        except Exception:  # noqa: BLE001 - the feed being down shouldn't stop the injury notes
            body = {}
        for art in parse_news(body):
            ext = f"espn:{art['id']}"
            if ext in seen:
                continue
            pids = [p for p in (player_for(s, "espn", aid) for aid, _ in art["athletes"]) if p is not None]
            if not pids:
                continue
            items.append({"ext": ext, "source": "espn_news", "headline": art["headline"], "text": art["description"],
                          "published": art.get("published"), "url": art.get("url"), "players": pids})
    for r in s.scalars(select(InjuryReport).where(InjuryReport.report_time >= since).order_by(InjuryReport.report_time)):
        ext = f"injury:{r.id}"
        if ext in seen or not r.description:
            continue
        items.append({"ext": ext, "source": "injury_note", "headline": r.description[:160], "text": r.description,
                      "published": _aware(r.report_time).isoformat(), "url": None, "players": [r.player_id]})
    # Newest first; one note per player is enough when a player has several.
    items.sort(key=lambda x: x["published"] or "", reverse=True)
    out, notes_for = [], set()
    for it in items:
        if it["source"] == "injury_note":
            if it["players"][0] in notes_for:
                s.add(NewsItem(external_id=it["ext"], source=it["source"], headline=it["headline"][:500]))
                continue
            notes_for.add(it["players"][0])
        out.append(it)
    return out[:max_items]


def player_view(s: Session, pids: set[int]) -> dict[int, dict[str, Any]]:
    from ..db import ProjectionRun
    run_id = s.scalar(select(ProjectionRun.run_id).where(ProjectionRun.kind == "current").order_by(ProjectionRun.run_id.desc()).limit(1))
    proj = {p.player_id: p for p in s.scalars(select(PlayerProjection).where(PlayerProjection.run_id == run_id,
                                                                            PlayerProjection.player_id.in_(pids)))} if run_id else {}
    av = {a.player_id: a for a in s.scalars(select(PlayerAvailability).where(PlayerAvailability.player_id.in_(pids)))}
    out = {}
    for p in s.scalars(select(Player).where(Player.player_id.in_(pids))):
        a, pp = av.get(p.player_id), proj.get(p.player_id)
        out[p.player_id] = {
            "name": p.full_name, "team": p.nba_team_id, "roster_status": p.status,
            "injury_status": (a.manual_override or a.current_status) if a else "healthy",
            "expected_return": a.expected_return.isoformat() if a and a.expected_return else None,
            "minutes": round(pp.per_game.get("min", 0.0), 1) if pp else None,
        }
    return out


# ---------------------------------------------------------------- applying

def _date(v: Any) -> date | None:
    try:
        return date.fromisoformat(str(v)[:10]) if v else None
    except ValueError:
        return None


def build_adjustment(u: dict[str, Any], item: dict[str, Any], pid: int, teams: set[str], season: str,
                     now: datetime, nc: dict[str, Any]) -> NewsAdjustment | None:
    kind = str(u.get("kind") or "").lower()
    if kind not in KINDS:
        return None
    status = str(u.get("status") or "").lower() or None
    status = status if status in STATUSES else None
    ret = _date(u.get("expected_return"))
    cap = u.get("minutes_cap")
    try:
        cap = float(cap) if cap not in (None, "") else None
    except (TypeError, ValueError):
        cap = None
    team = str(u.get("new_team") or "").upper() or None
    team = team if team in teams else None
    conf = str(u.get("confidence") or "medium").lower()
    conf = conf if conf in ("high", "medium", "low") else "medium"
    summary = re.sub(r"\s+", " ", str(u.get("summary") or "")).strip()[:300] or item["headline"][:200]

    if kind == "retired":
        status, ret = "out", None
    elif kind == "season_over":
        status, ret = "out", season_over_date(season)
    elif kind == "suspension":
        status = "out"
    elif kind == "waived":
        team = None
    elif kind in ("trade", "signing") and not team:
        return None  # no destination: nothing to apply
    elif kind == "minutes_limit" and not cap:
        return None
    elif kind == "injury" and status is None:
        status = "out" if ret else None
        if status is None:
            return None
    elif kind == "return":
        status = status or "healthy"
        ret = None

    days = nc.get("expire_days", {})
    if ret and kind in ("injury", "suspension"):
        expires = datetime.combine(ret, datetime.min.time(), tzinfo=timezone.utc) + timedelta(days=2)
    elif kind in ("retired", "season_over"):
        expires = None
    else:
        expires = now + timedelta(days=float(days.get(kind, days.get("default", 10))))
    state = "active"
    if kind == "role":
        state = "noted"
    elif kind in DRASTIC and conf != "high":
        state = "pending"
    elif conf == "low":
        state = "pending"
    pub = None
    if item.get("published"):
        try:
            pub = datetime.fromisoformat(item["published"].replace("Z", "+00:00"))
        except ValueError:
            pub = None
    return NewsAdjustment(player_id=pid, kind=kind, status=status, expected_return=ret, minutes_cap=cap, new_team=team,
                          confidence=conf, summary=summary, headline=item["headline"][:500], url=item.get("url"),
                          source=item["source"], published_at=pub or now, state=state, expires_at=expires)


def activate(s: Session, adj: NewsAdjustment) -> None:
    """Side effects of an active adjustment that live outside the projection inputs: the player's team."""
    p = s.get(Player, adj.player_id)
    if p is None:
        return
    if adj.kind in ("trade", "signing") and adj.new_team and p.nba_team_id != adj.new_team:
        p.nba_team_id, p.status = adj.new_team, "active"
    elif adj.kind == "waived":
        p.status = "inactive"


def housekeeping(s: Session, now: datetime) -> int:
    """Expire old adjustments; supersede ones the injury feed has since overtaken; re-assert trades the roster feed
    hasn't caught up with yet."""
    n = 0
    for a in s.scalars(select(NewsAdjustment).where(NewsAdjustment.state == "active")):
        if a.expires_at and _aware(a.expires_at) <= now:
            a.state, a.resolved_at = "expired", now
            n += 1
            continue
        if a.kind in ("injury", "return", "suspension"):
            # The feed overtakes the news when it reports a different status or its own return date (a repeat of the
            # same status without a date doesn't erase a timeline the news gave).
            newer = s.scalar(select(InjuryReport.id).where(
                InjuryReport.player_id == a.player_id, InjuryReport.report_time > a.published_at,
                (InjuryReport.status != (a.status or "healthy")) | InjuryReport.expected_return.is_not(None)).limit(1))
            if newer and a.kind != "suspension":
                a.state, a.resolved_at = "superseded", now
                n += 1
                continue
        activate(s, a)
    return n


def run_agent(s: Session, ask: Callable[[str], str] | None = None, fetch_text: Callable[..., str] | None = None,
              now: datetime | None = None, cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    cfg = cfg or load_config()
    nc = cfg.get("news_agent") or {}
    now = now or datetime.now(timezone.utc)
    season = cfg["season"]["current"]
    ask = ask or (lambda prompt: claude_ask(prompt, cfg))
    changed = housekeeping(s, now)
    last = s.scalar(select(NewsItem.seen_at).order_by(NewsItem.seen_at.desc()).limit(1))
    since = _aware(last) - timedelta(hours=1) if last else now - timedelta(hours=float(nc.get("first_lookback_hours", 24)))
    items = collect(s, fetch_text, since, int(nc.get("max_items", 40)))
    if not items:
        if changed:
            s.add(Event(type="NEWS_ADJUSTMENT", payload={"housekeeping": changed}))
        return {"items": 0, "applied": 0, "pending": 0, "housekeeping": changed}

    pids = {p for it in items for p in it["players"]}
    view = player_view(s, pids)
    teams = {t for t in s.scalars(select(NbaTeam.nba_team_id))}
    text_items = "\n".join(f"[{i}] ({it['published'][:16] if it['published'] else '?'}, {it['source']}) {it['headline']}"
                           + (f" — {it['text']}" if it["text"] and it["text"] != it["headline"] else "")
                           for i, it in enumerate(items))
    text_players = "\n".join(f"- {v['name']} ({v['team'] or 'no team'}, {v['roster_status']}): {v['injury_status']}"
                             + (f" until {v['expected_return']}" if v["expected_return"] else "")
                             + (f", {v['minutes']} min/g" if v["minutes"] is not None else "")
                             for v in view.values())
    raw = ask(PROMPT.format(today=now.date().isoformat(), teams=", ".join(sorted(teams)), items=text_items,
                            players=text_players))
    m = re.search(r"\{.*\}", raw, re.S)
    updates = (json.loads(m.group(0)).get("updates") or []) if m else []

    by_name = {normalize_name(v["name"]): pid for pid, v in view.items()}
    applied = pending = 0
    produced: dict[int, int] = {}
    for u in updates:
        if not isinstance(u, dict):
            continue
        try:
            item = items[int(u.get("item"))]
        except (TypeError, ValueError, IndexError):
            continue
        pid = by_name.get(normalize_name(str(u.get("player") or "")))
        if pid is None:
            continue
        adj = build_adjustment(u, item, pid, teams, season, now, nc)
        if adj is None:
            continue
        # One active adjustment per player and kind: the newer one replaces the older.
        for old in s.scalars(select(NewsAdjustment).where(NewsAdjustment.player_id == pid, NewsAdjustment.kind == adj.kind,
                                                          NewsAdjustment.state.in_(("active", "pending")))):
            old.state, old.resolved_at = "superseded", now
        s.add(adj)
        if adj.state == "active":
            activate(s, adj)
            applied += 1
        elif adj.state == "pending":
            pending += 1
        produced[id(item)] = produced.get(id(item), 0) + 1
    for it in items:
        pub = None
        if it.get("published"):
            try:
                pub = datetime.fromisoformat(it["published"].replace("Z", "+00:00"))
            except ValueError:
                pub = None
        s.add(NewsItem(external_id=it["ext"][:128], source=it["source"], headline=it["headline"][:500], published_at=pub,
                       seen_at=now, updates=produced.get(id(it), 0)))
    if applied or changed:
        s.add(Event(type="NEWS_ADJUSTMENT", payload={"applied": applied, "housekeeping": changed}))
    s.flush()
    return {"items": len(items), "updates": len(updates), "applied": applied, "pending": pending, "housekeeping": changed}


def news_agent_job(s: Session) -> dict[str, Any]:
    from .jobs import job_run, make_fetch
    cfg = load_config()
    if not (cfg.get("news_agent") or {}).get("enabled"):
        return {}
    with job_run(s, "news_agent", "espn") as run:
        out = run_agent(s, fetch_text=make_fetch("espn", s, cfg["sources"]["espn_min_interval_seconds"]), cfg=cfg)
        run.rows = out.get("items", 0)
        return out


# ---------------------------------------------------------------- reading adjustments into the projection inputs

def active_adjustments(s: Session) -> dict[int, list[NewsAdjustment]]:
    out: dict[int, list[NewsAdjustment]] = {}
    for a in s.scalars(select(NewsAdjustment).where(NewsAdjustment.state == "active").order_by(NewsAdjustment.published_at)):
        out.setdefault(a.player_id, []).append(a)
    return out
