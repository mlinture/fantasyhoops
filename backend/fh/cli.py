"""Command line: python -m fh.cli <command>

  bootstrap   first-time load: teams/rosters, schedule, prior-season history, box scores, injuries, recompute
  refresh     daily refresh: rosters, schedule, new box scores, injuries, recompute
  injuries    injury report only
  recompute   projections + values only
  coverage    print ID-mapping coverage
  sample-league  (re)create the 12-team sample league and score it
  backtest    project a past season from data before several cutoffs, compare with what happened, write BACKTEST.md
  backfill-season SEASON   one-time: a past season's schedule + box scores (e.g. 2025-26) and the season before's totals (backtests)
  serve       run the API on 127.0.0.1:8000, with the scheduled jobs (--no-scheduler to skip them)
  scheduler   run the scheduled jobs (brief §3) in the foreground
"""

from __future__ import annotations

import json
import sys

from .db import session_scope
from .ingest import jobs
from .ingest.recompute import nightly_recompute


def bootstrap() -> None:
    with session_scope() as s:
        print("rosters:", jobs.sync_players_rosters(s))
        print("schedule:", jobs.sync_schedule(s))
        print("bbref:", jobs.bbref_backfill(s))
        done = jobs.finalize_games(s)
        print("box scores:", len(done))
        print("injuries:", jobs.sync_injuries(s))
        print("recompute:", json.dumps(nightly_recompute(s, trigger="bootstrap"), default=str))
        ensure_sample_league(s)
        print("coverage:", jobs.mapping_coverage(s))


def ensure_sample_league(s, force: bool = False) -> None:
    from sqlalchemy import select
    from .db import League
    from .ingest.leagues import compute_team_strength, create_sample_league
    from .ingest.recompute import eastern_today
    if force or s.scalar(select(League.league_id).limit(1)) is None:
        lg = create_sample_league(s)
        print("sample league:", compute_team_strength(s, lg, eastern_today()))


def refresh() -> None:
    with session_scope() as s:
        print("rosters:", jobs.sync_players_rosters(s))
        print("schedule:", jobs.sync_schedule(s))
        print("box scores:", len(jobs.finalize_games(s)))
        print("injuries:", jobs.sync_injuries(s))
        print("recompute:", json.dumps(nightly_recompute(s, trigger="refresh"), default=str))


def main(argv: list[str]) -> None:
    cmd = argv[1] if len(argv) > 1 else "help"
    if cmd == "bootstrap":
        bootstrap()
    elif cmd == "refresh":
        refresh()
    elif cmd == "injuries":
        with session_scope() as s:
            print(jobs.sync_injuries(s))
    elif cmd == "recompute":
        with session_scope() as s:
            print(json.dumps(nightly_recompute(s, trigger="manual"), default=str))
    elif cmd == "backfill-season":
        season = argv[2]
        prior = f"{int(season[:4]) - 1}-{season[2:4]}"
        with session_scope() as s:
            print("schedule:", jobs.sync_schedule(s, season=season))
            print("prior-season totals:", jobs.bbref_backfill(s, season=prior))
            print("box scores:", len(jobs.finalize_games(s)))
    elif cmd == "backtest":
        from .ingest.backtest import backtest
        with session_scope() as s:
            print(json.dumps(backtest(s, argv[2] if len(argv) > 2 else "2025-26"), indent=2))
    elif cmd == "sample-league":
        with session_scope() as s:
            ensure_sample_league(s, force=True)
    elif cmd == "coverage":
        with session_scope() as s:
            print(json.dumps(jobs.mapping_coverage(s), indent=2))
    elif cmd == "serve":
        import logging
        import os
        import uvicorn
        from .config import load_config
        import socket
        # One server only: if the port is taken, stop here. (A second copy that can't bind used to linger with its
        # scheduler still running old code: duplicate polls, "database is locked", stale results.)
        with socket.socket() as probe:
            if probe.connect_ex(("127.0.0.1", 8000)) == 0:
                print("Port 8000 is already in use: an API server is already running. Stop it first.")
                return 1
        if load_config()["schedule"]["run_with_api"] and "--no-scheduler" not in argv:
            os.environ["FH_SCHEDULER"] = "1"
            logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
        uvicorn.run("fh.api.main:app", host="127.0.0.1", port=8000)
    elif cmd == "scheduler":
        from .ingest.scheduler import run_forever
        run_forever()
    else:
        print(__doc__)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
