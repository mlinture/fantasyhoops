"""Primary → fallback failover for a source (brief §2.4). Every switch is reported so it shows up as an alert."""

from __future__ import annotations

from datetime import date
from typing import Any, Callable

from .base import RawBoxscore, RawGameStatus

OnFailover = Callable[[str, str, str, Exception], None]  # (method, primary name, fallback name, error)


class FailoverLive:
    """Live scoreboard + box scores from the primary, falling back per call when the primary fails."""

    def __init__(self, primary: Any, fallback: Any | None, on_failover: OnFailover | None = None):
        self.primary, self.fallback, self.on_failover = primary, fallback, on_failover
        self.name = primary.name
        self.used_fallback = False

    def _call(self, method: str, *args: Any) -> Any:
        try:
            return getattr(self.primary, method)(*args)
        except Exception as e:  # noqa: BLE001 - any primary failure fails over; the error is reported
            if self.fallback is None:
                raise
            if self.on_failover:
                self.on_failover(method, self.primary.name, self.fallback.name, e)
            self.used_fallback = True
            return getattr(self.fallback, method)(*args)

    def scoreboard(self, day: date) -> list[RawGameStatus]:
        return self._call("scoreboard", day)

    def live_boxscore(self, source_game_id: str) -> RawBoxscore:
        return self._call("live_boxscore", source_game_id)
