"""Cache warm-up (D69): after a recompute or a roster sync, build the views people open first, in the background, so
the first visit after new data doesn't pay for it.

For every league: the league page, power rankings, activity, rankings under the league's scoring (redraft and
dynasty), and, for the synced team that's yours on the platform, team strength, waivers and trade suggestions. Each
endpoint keys its own cache on the projection run and the rosters, so a warm entry is exactly what a request gets.
"""

from __future__ import annotations

import logging
import threading
from typing import Any

from sqlalchemy import select

log = logging.getLogger(__name__)
_lock = threading.Lock()
_pending: set[int | None] = set()


def _warm(league_id: int | None) -> dict[str, Any]:
    from ..db import League, session_scope
    from . import main as M  # first: it wires up the routers the others import from
    from . import leagues as L
    from . import trades as T
    done: dict[str, Any] = {}
    with session_scope() as s:
        ids = [league_id] if league_id is not None else list(s.scalars(select(League.league_id)))
        for lid in ids:
            lg = s.get(League, lid)
            if lg is None:
                continue
            for name, fn in (
                ("detail", lambda: L.league_detail(lid, None, None, None, s=s)),
                ("power", lambda: L.power_rankings(lid, None, None, None, s=s)),
                ("activity", lambda: L.activity(lid, "all", None, 200, s=s)),
                *[(f"rankings_{f}", (lambda f=f: M.rankings(format=f, source="model", scoring="cats", cats=None, weights=None,
                                                             punt=None, mode="per_game", league_id=lid, s=s)))
                  for f in ("redraft", "dynasty")],
            ):
                try:
                    fn()
                    done[f"{lid}:{name}"] = "ok"
                except Exception as e:  # noqa: BLE001 - warming is best effort
                    done[f"{lid}:{name}"] = type(e).__name__
            me = ((lg.external or {}).get("my_team_id")) if lg.external else None
            if me is None:
                continue
            for name, fn in (
                ("strength", lambda: L.team_strength(lid, me, None, None, None, s=s)),
                ("waivers", lambda: L.waivers(lid, me, None, None, None, s=s)),
                ("suggestions", lambda: T.trade_suggestions(lid, me, None, None, None, s=s)),
            ):
                try:
                    fn()
                    done[f"{lid}:{name}"] = "ok"
                except Exception as e:  # noqa: BLE001
                    done[f"{lid}:{name}"] = type(e).__name__
            s.rollback()  # warming never writes
    return done


def warm_league(league_id: int | None = None, background: bool = False) -> None:
    """Warm one league (or all). In the background, concurrent requests for the same league collapse into one."""
    if not background:
        try:
            log.info("cache warm: %s", _warm(league_id))
        except Exception:  # noqa: BLE001
            log.exception("cache warm failed")
        return
    with _lock:
        if league_id in _pending:
            return
        _pending.add(league_id)

    def work() -> None:
        try:
            warm_league(league_id)
        finally:
            with _lock:
                _pending.discard(league_id)
    threading.Thread(target=work, daemon=True, name=f"warm-{league_id}").start()
