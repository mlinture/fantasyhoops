"""Ingestion jobs (brief §3). The only code that talks to external sources; the API reads our database only."""

from __future__ import annotations

import gzip
import logging
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import ROOT, load_config
from ..db import (
    STAT_COLUMNS, Event, GameIdMap, GameLog, HistoricalSeasonLine, IdMapReview, IngestionRun, InjuryReport, NbaGame, NbaTeam,
    Player, PlayerAvailability, PlayerIdMap, RawPayload, utcnow,
)
from ..idmap import AUTO_MAP_CONFIDENCE, Candidate, match_by_age, normalize_name
from ..sources.base import HistoricalSource, InjurySource, RawGameLog, RawPlayer
from ..sources.espn import EspnInjurySource, EspnSource
from ..sources.http import HttpFetcher, RateLimiter

log = logging.getLogger(__name__)

BBREF_CACHE = ROOT / "data" / "bbref_cache"

# ESPN only labels G / F / C. Used for players without a Basketball Reference position.
GROUP_POSITIONS = {"G": ["PG", "SG"], "F": ["SF", "PF"], "C": ["C"], "PG": ["PG"], "SG": ["SG"], "SF": ["SF"], "PF": ["PF"]}


class EmptyResult(RuntimeError):
    """A job returned nothing when something was expected. Unofficial APIs fail silently, so this is an alert."""


# ---------------------------------------------------------------- plumbing

def payload_recorder(s: Session):
    def record(source: str, endpoint: str, params: dict[str, Any], status: int, body: str) -> None:
        try:
            s.add(RawPayload(source=source, endpoint=endpoint, params=params, status_code=status,
                             body_gz=gzip.compress(body.encode("utf-8")), parse_status="pending"))
            s.commit()  # store raw first: it survives even if parsing below fails (brief §2.4)
        except Exception as e:  # noqa: BLE001 - archiving the raw response must never break the job using it
            s.rollback()
            log.warning("raw payload not stored (%s): %s", type(e).__name__, str(e)[:200])
    return record


def make_fetch(source: str, s: Session, min_interval: float):
    cfg = load_config()["sources"]
    f = HttpFetcher(source=source, limiter=RateLimiter(min_interval), timeout=cfg["http_timeout_seconds"],
                    retries=cfg["http_retries"], recorder=payload_recorder(s))
    return f.get_text


def espn_source(s: Session) -> EspnSource:
    """The configured primary stats source (named for history; any registry adapter can be configured)."""
    from ..sources.registry import build
    name = load_config()["sources"]["primary_stats"]
    return build(name, make_fetch(name, s, load_config()["sources"]["espn_min_interval_seconds"]))


@contextmanager
def job_run(s: Session, job: str, source: str | None) -> Iterator[IngestionRun]:
    run = IngestionRun(job=job, source=source)
    s.add(run)
    s.commit()
    try:
        yield run
        if run.status == "running":
            run.status = "ok"
    except EmptyResult as e:
        s.rollback()  # don't keep a partial write from a run we're alerting on
        run.status, run.message = "alert", str(e)
        raise
    except Exception as e:  # noqa: BLE001 - recorded, then re-raised
        s.rollback()
        run.status, run.message = "error", f"{type(e).__name__}: {e}"
        raise
    finally:
        run.finished_at = utcnow()
        s.merge(run)
        s.commit()


def season_label(cfg: dict[str, Any] | None = None) -> str:
    return (cfg or load_config())["season"]["current"]


# ---------------------------------------------------------------- id map helpers

def player_for(s: Session, source: str, source_player_id: str) -> int | None:
    return s.scalar(select(PlayerIdMap.player_id).where(PlayerIdMap.source == source, PlayerIdMap.source_player_id == source_player_id))


def map_player(s: Session, player_id: int, source: str, source_player_id: str, confidence: float, human: bool = False) -> None:
    existing = s.scalar(select(PlayerIdMap).where(PlayerIdMap.source == source, PlayerIdMap.source_player_id == source_player_id))
    if existing:
        if not existing.verified_by_human:
            existing.player_id, existing.confidence = player_id, confidence
        return
    s.add(PlayerIdMap(player_id=player_id, source=source, source_player_id=source_player_id, confidence=confidence, verified_by_human=human))


def queue_review(s: Session, source: str, source_player_id: str, payload: dict[str, Any], candidates: list[int], reason: str) -> None:
    open_item = s.scalar(select(IdMapReview).where(
        IdMapReview.source == source, IdMapReview.source_player_id == source_player_id, IdMapReview.resolved_at.is_(None)))
    if open_item:
        open_item.candidate_player_ids, open_item.reason, open_item.source_payload = candidates, reason, payload
    else:
        s.add(IdMapReview(source=source, source_player_id=source_player_id, source_payload=payload,
                          candidate_player_ids=candidates, reason=reason))


def upsert_espn_player(s: Session, rp: RawPlayer) -> Player:
    """ESPN is the source of record for who exists in the league: its ids create our players."""
    pid = player_for(s, "espn", rp.source_player_id)
    p = s.get(Player, pid) if pid else None
    if p is None:
        p = Player(full_name=rp.full_name, normalized_name=normalize_name(rp.full_name), birthdate=rp.birthdate,
                   positions=GROUP_POSITIONS.get(rp.position_group or "", []), nba_team_id=rp.team_abbr, status=rp.status)
        s.add(p)
        s.flush()
        map_player(s, p.player_id, "espn", rp.source_player_id, 1.0)
    else:
        p.full_name, p.normalized_name = rp.full_name, normalize_name(rp.full_name)
        p.birthdate = rp.birthdate or p.birthdate
        p.nba_team_id, p.status = rp.team_abbr, rp.status
        if not p.positions:
            p.positions = GROUP_POSITIONS.get(rp.position_group or "", [])
    return p


# ---------------------------------------------------------------- jobs

def sync_players_rosters(s: Session, espn: EspnSource | None = None) -> int:
    espn = espn or espn_source(s)
    with job_run(s, "sync_players_rosters", "espn") as run:
        teams = espn.teams()
        if not teams:
            raise EmptyResult("ESPN returned no teams")
        for t in teams:
            team = s.get(NbaTeam, t.abbreviation) or NbaTeam(nba_team_id=t.abbreviation, abbreviation=t.abbreviation, name=t.name)
            team.name, team.color = t.name, t.color
            team.source_ids = {**(team.source_ids or {}), "espn": t.source_team_id}
            s.merge(team)
        s.flush()

        seen: set[int] = set()
        for t in teams:
            for rp in espn.roster(t):
                seen.add(upsert_espn_player(s, rp).player_id)
        if len(seen) < 300:
            raise EmptyResult(f"only {len(seen)} rostered players across {len(teams)} teams")
        # Anyone we know who is on no roster now: free agent (keeps their history).
        for p in s.scalars(select(Player).where(Player.status == "active")):
            if p.player_id not in seen:
                p.status, p.nba_team_id = "free_agent", None
        run.rows = len(seen)
        return len(seen)


def sync_schedule(s: Session, espn: EspnSource | None = None, season: str | None = None) -> int:
    espn = espn or espn_source(s)
    season = season or season_label()
    with job_run(s, "sync_schedule", "espn") as run:
        games = [g for g in espn.schedule(season) if g.season_type == 2]
        if not games:
            raise EmptyResult(f"ESPN returned no regular-season games for {season}")
        for g in games:
            gid = s.scalar(select(GameIdMap.game_id).where(GameIdMap.source == "espn", GameIdMap.source_game_id == g.source_game_id))
            game = s.get(NbaGame, gid) if gid else None
            if game is None:
                game = NbaGame(season=season, game_date=g.game_date, start_time_utc=g.start_time_utc,
                               home_team_id=g.home_abbr, away_team_id=g.away_abbr, status=g.status, source_ids={"espn": g.source_game_id})
                s.add(game)
                s.flush()
                s.add(GameIdMap(game_id=game.game_id, source="espn", source_game_id=g.source_game_id))
            else:
                game.game_date, game.start_time_utc, game.status = g.game_date, g.start_time_utc, g.status
                game.home_team_id, game.away_team_id = g.home_abbr, g.away_abbr
        run.rows = len(games)
        return len(games)


def write_box_lines(s: Session, game: NbaGame, lines: list[RawGameLog], final: bool, source: str) -> int:
    n = 0
    for ln in lines:
        pid = player_for(s, source, ln.source_player_id)
        if pid is None:
            # Not on any current roster (e.g. waived since). Same-source id, so this is not a cross-source guess.
            p = Player(full_name=ln.full_name, normalized_name=normalize_name(ln.full_name), birthdate=None,
                       positions=[], nba_team_id=None, status="free_agent")
            s.add(p)
            s.flush()
            map_player(s, p.player_id, source, ln.source_player_id, 1.0)
            pid = p.player_id
        row = s.get(GameLog, (pid, game.game_id)) or GameLog(player_id=pid, game_id=game.game_id)
        row.minutes, row.did_not_play, row.is_final, row.source = ln.minutes, ln.did_not_play, final, source
        row.team_id, row.starter = ln.team_abbr or None, ln.starter
        for k in STAT_COLUMNS:
            setattr(row, k, int(ln.stats.get(k, 0)))
        s.merge(row)
        n += 1
    return n


def finalize_games(s: Session, espn: EspnSource | None = None, limit: int | None = None) -> list[int]:
    """Pull official final box scores for every final game we don't have yet. Returns the game ids written
    (the GAME_FINAL events of brief §3; Phase 5 wires them to downstream recomputation)."""
    espn = espn or espn_source(s)
    with job_run(s, "finalize_game", "espn") as run:
        have = set(s.scalars(select(GameLog.game_id).where(GameLog.is_final.is_(True)).distinct()))
        todo = [g for g in s.scalars(select(NbaGame).where(NbaGame.status == "final").order_by(NbaGame.game_date)) if g.game_id not in have]
        if limit:
            todo = todo[:limit]
        done: list[int] = []
        for g in todo:
            box = espn.live_boxscore(g.source_ids["espn"])
            if box.status != "final":
                continue
            played = [ln for ln in box.lines if not ln.did_not_play]
            if not played:
                raise EmptyResult(f"final box score for game {g.game_id} (espn {g.source_ids['espn']}) has no player lines")
            run.rows += write_box_lines(s, g, box.lines, True, "espn")
            s.add(Event(type="GAME_FINAL", payload={"game_id": g.game_id}))
            done.append(g.game_id)
            s.commit()
        return done


def sync_injuries(s: Session, source: InjurySource | None = None, now: datetime | None = None) -> int:
    now = now or datetime.now(timezone.utc)
    if source is None:
        from ..sources.registry import build, injury_name
        name = load_config()["sources"]["injuries"][0]
        source = build(injury_name(name), make_fetch(name, s, load_config()["sources"]["espn_min_interval_seconds"]))
    with job_run(s, "sync_injuries", source.name) as run:
        items = source.injuries(now)
        if not items:
            raise EmptyResult("injury feed returned no entries (an empty league-wide report is very unlikely)")
        from .injury_notes import classify, season_over_date
        over = season_over_date(load_config()["season"]["current"])
        current: dict[int, str] = {}
        returns: dict[int, date | None] = {}
        notes: dict[int, str | None] = {}
        for it in items:
            pid = player_for(s, source.name, it.source_player_id)
            if pid is None:
                queue_review(s, source.name, it.source_player_id, {"name": it.full_name}, [], "injury_unknown_player")
                continue
            exists = s.scalar(select(InjuryReport.id).where(
                InjuryReport.player_id == pid, InjuryReport.source == source.name,
                InjuryReport.report_time == it.report_time, InjuryReport.status == it.status))
            if not exists:  # every snapshot is kept (brief §2.2)
                s.add(InjuryReport(player_id=pid, status=it.status, raw_status=it.raw_status, description=it.description,
                                   report_time=it.report_time, source=source.name, expected_return=it.expected_return))
            current[pid] = it.status
            returns[pid] = it.expected_return
            notes[pid] = it.description
            # The note can say more than the date: "stepping away", "season-ending" means not this season (D61).
            if it.status == "out" and classify(it.description):
                returns[pid] = over
        changed: list[dict[str, Any]] = []
        for pid, status in current.items():
            av = s.get(PlayerAvailability, pid) or PlayerAvailability(player_id=pid, current_status="healthy")
            if av.current_status != status:
                changed.append({"player_id": pid, "from": av.current_status, "to": status})
            elif av.expected_return != returns.get(pid):  # same status, new timeline: still changes projections
                changed.append({"player_id": pid, "from": status, "to": status,
                                "expected_return": returns[pid].isoformat() if returns.get(pid) else None})
            av.current_status = status
            av.expected_return = returns.get(pid)
            av.note = (notes.get(pid) or "")[:500] or None
            av.long_term = classify(notes.get(pid)) if status == "out" else None
            s.merge(av)
        # Players no longer listed are healthy again (manual overrides are separate and win in the engine).
        for av in s.scalars(select(PlayerAvailability).where(PlayerAvailability.current_status != "healthy")):
            if av.player_id not in current:
                changed.append({"player_id": av.player_id, "from": av.current_status, "to": "healthy"})
                av.current_status = "healthy"
                av.expected_return = None
                av.long_term = None
        for c in changed:  # brief §3: INJURY_STATUS_CHANGED drives a debounced recompute
            s.add(Event(type="INJURY_STATUS_CHANGED", payload=c))
        run.rows = len(current)
        return len(current)


def bbref_backfill(s: Session, source: HistoricalSource | None = None, season: str | None = None) -> dict[str, int]:
    """Prior-season totals + advanced stats into historical_season_lines. Manual / preseason only (brief §2.2)."""
    cfg = load_config()
    season = season or cfg["season"]["prior"]
    if source is None:
        from ..sources.bbref import BBRefHistorical
        source = BBRefHistorical(make_fetch("bbref", s, cfg["sources"]["bbref_min_interval_seconds"]), BBREF_CACHE)
    with job_run(s, "bbref_backfill", "bbref") as run:
        lines = source.season_totals(season)
        if not lines:
            raise EmptyResult(f"no Basketball Reference totals for {season}")
        advanced = {a.source_player_id: a.advanced for a in source.advanced(season)}
        age_ref = date(int(season[:4]) + 1, 2, 1)  # BBRef lists age as of Feb 1 of the season
        pool = [Candidate(p.player_id, p.normalized_name, p.birthdate, p.nba_team_id) for p in s.scalars(select(Player))]
        stats = {"mapped": 0, "review": 0, "lines": len(lines)}
        for ln in lines:
            pid = player_for(s, "bbref", ln.source_player_id)
            if pid is None:
                m = match_by_age(ln.full_name, ln.age, age_ref, ln.team_abbr, pool)
                # Same name as exactly one current player whose birthdate we don't have (so age can't be checked):
                # accept, unless that player already has a different Basketball Reference id. The id is stable across
                # seasons, so this links his whole history (DECISIONS D46).
                taken = s.scalar(select(PlayerIdMap.source_player_id).where(PlayerIdMap.source == "bbref",
                                                                           PlayerIdMap.player_id == m.candidates[0])) if (
                    m.reason == "name_only" and len(m.candidates) == 1) else "n/a"
                if m.player_id is not None and m.confidence >= AUTO_MAP_CONFIDENCE:
                    map_player(s, m.player_id, "bbref", ln.source_player_id, m.confidence)
                    pid = m.player_id
                elif taken is None:
                    map_player(s, m.candidates[0], "bbref", ln.source_player_id, 0.9)
                    pid = m.candidates[0]
                else:
                    queue_review(s, "bbref", ln.source_player_id,
                                 {"name": ln.full_name, "team": ln.team_abbr, "age": ln.age, "season": season},
                                 m.candidates, m.reason)
                    stats["review"] += 1
                    continue
            stats["mapped"] += 1
            row = s.scalar(select(HistoricalSeasonLine).where(
                HistoricalSeasonLine.player_id == pid, HistoricalSeasonLine.season == season, HistoricalSeasonLine.source == "bbref"))
            row = row or HistoricalSeasonLine(player_id=pid, season=season, source="bbref")
            row.team, row.position, row.age, row.games, row.minutes = ln.team_abbr, ln.position, ln.age, ln.games, ln.minutes
            row.totals, row.advanced = ln.totals, advanced.get(ln.source_player_id, {})
            s.merge(row)
            # Fantasy position: Basketball Reference's specific position beats ESPN's G/F/C group.
            p = s.get(Player, pid)
            if p and ln.position in ("PG", "SG", "SF", "PF", "C"):
                p.positions = [ln.position]
        run.rows = stats["mapped"]
        return stats


def mapping_coverage(s: Session) -> dict[str, Any]:
    """Phase 1 acceptance metric: share of active players with prior-season history who are auto-mapped."""
    active = list(s.scalars(select(Player.player_id).where(Player.status == "active")))
    mapped = set(s.scalars(select(PlayerIdMap.player_id).where(PlayerIdMap.source == "bbref")))
    open_reviews = s.scalars(select(IdMapReview).where(IdMapReview.source == "bbref", IdMapReview.resolved_at.is_(None))).all()
    # An active player is "expected" in BBRef if a review item names them as a candidate, or they're mapped.
    expected = {pid for pid in active if pid in mapped} | {c for r in open_reviews for c in r.candidate_player_ids if c in set(active)}
    return {
        "active_players": len(active),
        "active_with_prior_season": len(expected),
        "auto_mapped": len(expected & mapped),
        "coverage": round(len(expected & mapped) / len(expected), 4) if expected else None,
        # Only rows a person could resolve: ones with a candidate. Rows with no current player of that name are
        # retired / out-of-league players from older seasons: nothing to map.
        "open_reviews": sum(1 for r in open_reviews if r.candidate_player_ids),
        "unmatched_history": sum(1 for r in open_reviews if not r.candidate_player_ids),
    }


def data_dir() -> Path:
    d = ROOT / "data"
    d.mkdir(exist_ok=True)
    return d


def backfill_roles(s: Session) -> dict[str, int]:
    """One-off: fill game_logs.team_id / starter from the raw ESPN box scores we already stored (no network)."""
    import json as _json
    from ..sources.espn import std_abbr
    by_espn_game = {g.source_ids.get("espn"): g.game_id for g in s.scalars(select(NbaGame)) if (g.source_ids or {}).get("espn")}
    espn_ids = dict(s.execute(select(PlayerIdMap.source_player_id, PlayerIdMap.player_id).where(PlayerIdMap.source == "espn")).all())
    games = updated = 0
    for rp in s.scalars(select(RawPayload).where(RawPayload.endpoint.like("%/summary"), RawPayload.status_code == 200)):
        gid = by_espn_game.get(str((rp.params or {}).get("event")))
        if gid is None:
            continue
        try:
            d = _json.loads(gzip.decompress(rp.body_gz))
        except (OSError, ValueError):
            continue
        games += 1
        for team in (d.get("boxscore") or {}).get("players", []):
            abbr = std_abbr(team["team"]["abbreviation"])
            for block in team.get("statistics", []):
                for a in block.get("athletes", []):
                    pid = espn_ids.get(str((a.get("athlete") or {}).get("id")))
                    row = s.get(GameLog, (pid, gid)) if pid else None
                    if row is not None:
                        row.team_id = abbr
                        if "starter" in a:
                            row.starter = bool(a["starter"])
                        updated += 1
        s.flush()
    return {"games": games, "lines": updated}


def sync_fantasy_positions(s: Session) -> int:
    """ESPN fantasy position eligibility for every player ESPN lists (public; no league needed)."""
    from ..sources.espn_fantasy import fetch_ownership
    data = fetch_ownership(load_config()["season"]["espn_year"])
    ids = dict(s.execute(select(PlayerIdMap.source_player_id, PlayerIdMap.player_id).where(PlayerIdMap.source == "espn")).all())
    n = 0
    for espn_id, row in data.items():
        pid = ids.get(espn_id)
        if pid and row.get("positions"):
            p = s.get(Player, pid)
            if p is not None and p.fantasy_positions != row["positions"]:
                p.fantasy_positions = row["positions"]
                n += 1
    s.flush()
    return n
