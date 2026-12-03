"""Scheduled jobs (brief §3). Times are US Eastern; when they run is set in engine.toml [schedule]."""

from __future__ import annotations

import logging
from typing import Any

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.schedulers.base import BaseScheduler
from apscheduler.schedulers.blocking import BlockingScheduler

from ..config import load_config
from ..db import session_scope
from . import jobs
from .live import poll_live, process_events, reconcile_sources
from .espn_league import sync_all_espn
from .sleeper_league import sync_all_sleeper


def sync_platform_leagues(s) -> dict[str, Any]:
    """Every synced league: ESPN, then Sleeper (D75)."""
    return {**sync_all_espn(s), **sync_all_sleeper(s)}
from .recompute import nightly_recompute
from .trades import run_due

log = logging.getLogger("fh.scheduler")
TZ = "America/New_York"


# Jobs after which the views people open first are rebuilt in the background (D69): new projections or rosters.
WARM_AFTER = {"nightly_refresh", "catchup_recompute", "sync_espn_leagues"}


def _run(name: str, fn) -> None:
    try:
        with session_scope() as s:
            out = fn(s)
            if out:
                log.info("%s: %s", name, out)
    except Exception:  # noqa: BLE001 - the failure is already in ingestion_runs; keep the scheduler alive
        log.exception("%s failed", name)
        return
    if name in WARM_AFTER or (name == "process_events" and isinstance(out, dict) and out.get("processed")):
        try:
            from ..api.warm import warm_league
            warm_league(None, background=True)
        except Exception:  # noqa: BLE001
            log.exception("cache warm failed")


def nightly_refresh(s) -> dict[str, Any]:
    """Everything `fh.cli refresh` does: rosters, schedule, new box scores, injuries, then a full recompute."""
    return {
        "rosters": jobs.sync_players_rosters(s),
        "schedule": jobs.sync_schedule(s),
        "box_scores": len(jobs.finalize_games(s)),
        "injuries": jobs.sync_injuries(s),
        "fantasy_positions": jobs.sync_fantasy_positions(s),
        "recompute": nightly_recompute(s, trigger="nightly"),
        "platform_leagues": sync_platform_leagues(s),  # records, results and rosters from ESPN / Sleeper, after the recompute
    }


def poll(s) -> dict[str, Any]:
    """Regular poll between games: new finals and injury changes. Both emit events, which process_events turns
    into a debounced incremental recompute, so values move without waiting for the night."""
    return {"box_scores": len(jobs.finalize_games(s)), "injuries": jobs.sync_injuries(s)}


def catchup(s) -> dict[str, Any]:
    """After late West Coast games: their box scores, then the full recompute again."""
    return {"box_scores": len(jobs.finalize_games(s)), "recompute": nightly_recompute(s, trigger="nightly")}


def _hm(v: str) -> tuple[int, int]:
    h, m = v.split(":")
    return int(h), int(m)


def add_jobs(sch: BaseScheduler, cfg: dict[str, Any] | None = None) -> None:
    cfg = cfg or load_config()
    live, sched = cfg["live"], cfg["schedule"]
    h, m = _hm(sched["nightly_refresh"])
    sch.add_job(lambda: _run("nightly_refresh", nightly_refresh), "cron", hour=h, minute=m, id="nightly_refresh",
                max_instances=1, coalesce=True, misfire_grace_time=3600)
    h, m = _hm(sched["catchup_recompute"])
    sch.add_job(lambda: _run("catchup_recompute", catchup), "cron", hour=h, minute=m, id="catchup_recompute",
                max_instances=1, coalesce=True, misfire_grace_time=3600)
    sch.add_job(lambda: _run("poll", poll), "interval", minutes=sched["poll_minutes"], id="poll",
                max_instances=1, coalesce=True)
    # Live: polls only while a game is on (poll_live is a no-op otherwise); finals are finalized as they happen.
    sch.add_job(lambda: _run("poll_live_games", poll_live), "interval", seconds=live["poll_seconds"], id="poll_live",
                max_instances=1, coalesce=True)
    # Events → debounced recompute; trade expiry/processing; source reconciliation.
    sch.add_job(lambda: _run("process_events", process_events), "interval", seconds=30, id="process_events",
                max_instances=1, coalesce=True)
    sch.add_job(lambda: run_due(session_scope), "interval", seconds=60, id="trades_due", max_instances=1, coalesce=True)
    sch.add_job(lambda: _run("reconcile_sources", reconcile_sources), "cron", hour=4, minute=30, id="reconcile_sources")
    # Synced leagues' rosters, records and transactions (D65): pickups show up within minutes, not the next night.
    sch.add_job(lambda: _run("sync_espn_leagues", sync_platform_leagues), "interval", minutes=int(sched.get("league_sync_minutes", 10)),
                id="league_sync", max_instances=1, coalesce=True)
    # Status news (D62): retirements, season-ending injuries, suspensions flagged for a quick confirm.
    from .status_news import scan_status_news
    from .news_agent import news_agent_job  # D68: real-life news -> projection changes
    na = cfg.get("news_agent") or {}
    if na.get("enabled"):
        sch.add_job(lambda: _run("news_agent", news_agent_job), "interval", minutes=int(na.get("interval_minutes", 20)),
                    id="news_agent", max_instances=1, coalesce=True)
    sch.add_job(lambda: _run("scan_status_news", scan_status_news), "interval", minutes=30, id="status_news",
                max_instances=1, coalesce=True)


_background: BackgroundScheduler | None = None


def start_background() -> BackgroundScheduler:
    """Run the jobs inside the API process (fh.cli serve)."""
    global _background
    if _background is None:
        _background = BackgroundScheduler(timezone=TZ, daemon=True)  # dies with the process, never outlives a failed start
        add_jobs(_background)
        _background.start()
        _background.add_job(lambda: _run("sync_schedule", jobs.sync_schedule), id="startup_schedule")  # brief: "plus on startup"
        log.info("scheduler started inside the API")
    return _background


def stop_background() -> None:
    global _background
    if _background is not None:
        _background.shutdown(wait=False)
        _background = None


def job_status() -> list[dict[str, Any]]:
    if _background is None:
        return []
    return [{"id": j.id, "next_run": j.next_run_time.isoformat() if j.next_run_time else None} for j in _background.get_jobs()]


def run_forever() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    sch = BlockingScheduler(timezone=TZ)
    add_jobs(sch)
    _run("sync_schedule", jobs.sync_schedule)  # brief: "plus on startup"
    sch.start()
