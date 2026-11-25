"""Freshness and live (brief §3, Phase 5): live polling, GAME_FINAL / INJURY_STATUS_CHANGED events, debounced
downstream recompute, failover with alerts, and primary-vs-fallback reconciliation."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from ..config import load_config
from ..db import (
    STAT_COLUMNS, Event, GameIdMap, GameLog, IngestionRun, LiveGame, LiveStatLine, NbaGame, ReconciliationDiff, utcnow,
)
from ..sources.espn import EASTERN, EspnCdnSource, EspnSource
from ..sources.failover import FailoverLive
from .jobs import EmptyResult, job_run, make_fetch, player_for, write_box_lines


def _aware(t: datetime | None) -> datetime | None:
    return t if t is None or t.tzinfo else t.replace(tzinfo=timezone.utc)


def emit(s: Session, type_: str, payload: dict[str, Any], at: datetime | None = None) -> None:
    s.add(Event(type=type_, payload=payload, created_at=at or utcnow()))


def alerting_failover(s: Session):
    """Failover callback: every switch is an 'alert' row in ingestion_runs, visible on the health dashboard."""
    def on_failover(method: str, primary: str, fallback: str, err: Exception) -> None:
        s.add(IngestionRun(job=f"failover:{method}", source=fallback, status="alert", finished_at=utcnow(),
                           message=f"{primary} failed ({type(err).__name__}: {err}); used {fallback}"))
        s.flush()
    return on_failover


def live_source(s: Session) -> FailoverLive:
    from ..sources.registry import build
    sc = load_config()["sources"]
    interval = sc["espn_min_interval_seconds"]
    primary = build(sc["live_primary"], make_fetch(sc["live_primary"], s, interval))
    fallback = build(sc["live_fallback"], make_fetch(sc["live_fallback"], s, interval)) if sc.get("live_fallback") else None
    return FailoverLive(primary, fallback, alerting_failover(s))


def _game_for(s: Session, source: str, source_game_id: str) -> NbaGame | None:
    gid = s.scalar(select(GameIdMap.game_id).where(GameIdMap.source == source, GameIdMap.source_game_id == source_game_id))
    return s.get(NbaGame, gid) if gid else None


# ---------------------------------------------------------------- live polling

def games_window(s: Session, now: datetime) -> list[NbaGame]:
    """Today's games that have started or start within the pre-game window, and aren't final yet."""
    lead = timedelta(minutes=load_config()["live"]["pregame_minutes"])
    today = now.astimezone(EASTERN).date()
    return [g for g in s.scalars(select(NbaGame).where(NbaGame.game_date.in_([today, today - timedelta(days=1)])))
            if g.status != "final" and g.start_time_utc and _aware(g.start_time_utc) - lead <= now]


def poll_live(s: Session, src: Any | None = None, now: datetime | None = None) -> dict[str, int]:
    """One polling tick. Does nothing (and fetches nothing) unless a game is on or about to start."""
    now = now or datetime.now(timezone.utc)
    active = games_window(s, now)
    if not active:
        return {"polled": 0, "finalized": 0}
    src = src or live_source(s)
    out = {"polled": 0, "finalized": 0}
    with job_run(s, "poll_live_games", "espn") as run:
        days = sorted({g.game_date for g in active})
        board = [st for d in days for st in src.scoreboard(d)]
        if not board:
            raise EmptyResult(f"scoreboard empty while {len(active)} game(s) are scheduled")
        for st in board:
            game = _game_for(s, "espn", st.source_game_id)
            if game is None:
                continue
            lg = s.get(LiveGame, game.game_id) or LiveGame(game_id=game.game_id, status=st.status, source=src.name)
            lg.status, lg.home_score, lg.away_score, lg.detail = st.status, st.home_score, st.away_score, st.detail
            lg.source = "espn_cdn" if getattr(src, "used_fallback", False) else src.name
            s.merge(lg)
            if st.status == "in_progress":
                game.status = "in_progress"
                box = src.live_boxscore(st.source_game_id)
                for ln in box.lines:
                    pid = player_for(s, "espn", ln.source_player_id)
                    if pid is None or ln.did_not_play:
                        continue
                    row = s.get(LiveStatLine, (pid, game.game_id)) or LiveStatLine(player_id=pid, game_id=game.game_id, source=src.name)
                    row.minutes, row.stats, row.updated_at = ln.minutes, {k: int(ln.stats.get(k, 0)) for k in STAT_COLUMNS}, now
                    s.merge(row)
                out["polled"] += 1
            elif st.status == "final" and game.status != "final":
                finalize_game(s, src, game, now)
                out["finalized"] += 1
        run.rows = out["polled"] + out["finalized"]
    return out


def finalize_game(s: Session, src: Any, game: NbaGame, now: datetime | None = None) -> None:
    """Official final box score → game_logs, clear the live lines, emit GAME_FINAL (brief §3)."""
    box = src.live_boxscore(game.source_ids["espn"])
    if box.status != "final":
        return
    played = [ln for ln in box.lines if not ln.did_not_play]
    if not played:
        raise EmptyResult(f"final box score for game {game.game_id} has no player lines")
    write_box_lines(s, game, box.lines, True, "espn")
    game.status = "final"
    s.execute(delete(LiveStatLine).where(LiveStatLine.game_id == game.game_id))
    player_ids = sorted({pid for ln in played if (pid := player_for(s, "espn", ln.source_player_id))})
    emit(s, "GAME_FINAL", {"game_id": game.game_id, "player_ids": player_ids}, now)
    s.flush()


# ---------------------------------------------------------------- events → debounced recompute

def pending_events(s: Session) -> list[Event]:
    return list(s.scalars(select(Event).where(Event.processed_at.is_(None)).order_by(Event.id)))


def process_events(s: Session, now: datetime | None = None) -> dict[str, Any]:
    """Debounced, idempotent downstream recompute (brief §3). Waits until events have been quiet for
    `debounce_seconds`, but never longer than `max_event_wait_seconds` after the first one, then recomputes
    projections → values → rankings → team strength once for the whole batch. Trade evaluations and suggestions
    are cached per projection run, so the new run invalidates them automatically."""
    from .recompute import incremental_recompute
    now = now or datetime.now(timezone.utc)
    lc = load_config()["live"]
    events = pending_events(s)
    if not events:
        return {"processed": 0}
    newest = max(_aware(e.created_at) for e in events)
    oldest = min(_aware(e.created_at) for e in events)
    quiet = (now - newest).total_seconds() >= lc["debounce_seconds"]
    overdue = (now - oldest).total_seconds() >= lc["max_event_wait_seconds"]
    if not (quiet or overdue):
        return {"processed": 0, "waiting": len(events)}
    result = incremental_recompute(s, trigger=f"events:{len(events)}", today=now.astimezone(EASTERN).date())
    for e in events:
        e.processed_at = now
    s.flush()
    return {"processed": len(events), "types": sorted({e.type for e in events}), **result}


# ---------------------------------------------------------------- reconciliation (brief §2.4)

def reconcile_sources(s: Session, fallback: Any | None = None, day: date | None = None) -> dict[str, int]:
    """Compare stored final lines (primary) with the fallback source for one day's games; log differences.
    The stored line stays authoritative (it would be NBA.com's once that source is reachable)."""
    day = day or (datetime.now(EASTERN).date() - timedelta(days=1))
    fallback = fallback or EspnCdnSource(make_fetch("espn_cdn", s, load_config()["sources"]["espn_min_interval_seconds"]))
    tol = load_config()["live"]["reconcile_tolerance"]
    out = {"games": 0, "diffs": 0}
    with job_run(s, "reconcile_sources", fallback.name) as run:
        for game in s.scalars(select(NbaGame).where(NbaGame.game_date == day, NbaGame.status == "final")):
            box = fallback.live_boxscore(game.source_ids["espn"])
            stored = {gl.player_id: gl for gl in s.scalars(select(GameLog).where(GameLog.game_id == game.game_id))}
            for ln in box.lines:
                pid = player_for(s, "espn", ln.source_player_id)
                gl = stored.get(pid) if pid else None
                for k in STAT_COLUMNS:
                    a = getattr(gl, k) if gl else None
                    b = ln.stats.get(k) if not ln.did_not_play else 0
                    if a is None and not b:
                        continue
                    if a is None or b is None or abs(a - b) > tol:
                        s.add(ReconciliationDiff(game_id=game.game_id, player_id=pid, stat=k, primary_source="espn",
                                                 primary_value=a, fallback_source=fallback.name, fallback_value=b))
                        out["diffs"] += 1
            out["games"] += 1
        run.rows = out["games"]
        if out["diffs"]:
            run.status, run.message = "alert", f"{out['diffs']} stat differences between espn and {fallback.name} (espn kept)"
    return out


def live_as_of(s: Session) -> datetime | None:
    t = s.scalar(select(func.max(LiveGame.updated_at)))
    return _aware(t)
