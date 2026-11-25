"""Basketball Reference adapter (brief §2.2): prior-season and advanced stats only.

Hard rules, enforced here and in config:
- At most one request every 4 s (≤ 15/min, under Sports Reference's 20/min limit).
- Every page is cached permanently; a cached page is never fetched again.
- Only league-wide season pages (/leagues/NBA_YYYY_*.html, allowed by robots.txt). Never per-player pages.
- Never on a frequent in-season schedule (the job is manual / preseason; see ingest/jobs.py).
- Commercial use needs a Sports Reference data license (see DECISIONS.md).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from bs4 import BeautifulSoup, Comment

from .base import RawAdvancedLine, RawSeasonLine

BASE = "https://www.basketball-reference.com/leagues"
Fetch = Callable[[str, dict[str, Any]], str]

# Totals-table data-stat → our stat names
TOTALS = {
    "fg": "fgm", "fga": "fga", "fg3": "fg3m", "fg3a": "fg3a", "ft": "ftm", "fta": "fta",
    "orb": "oreb", "drb": "dreb", "trb": "reb", "ast": "ast", "stl": "stl", "blk": "blk",
    "tov": "tov", "pf": "pf", "pts": "pts",
}
ADVANCED_KEEP = ("per", "ts_pct", "usg_pct", "ast_pct", "trb_pct", "stl_pct", "blk_pct", "tov_pct", "ws", "bpm", "vorp")


def season_to_year(season: str) -> int:
    """'2025-26' -> 2026 (Basketball Reference names a season by the year it ends)."""
    return int(season[:4]) + 1


def find_table(html: str, table_id: str):
    """Find a table by id, including tables hidden inside HTML comments."""
    soup = BeautifulSoup(html, "html.parser")
    t = soup.find("table", id=table_id)
    if t:
        return t
    for c in soup.find_all(string=lambda x: isinstance(x, Comment)):
        if f'id="{table_id}"' in c:
            t = BeautifulSoup(c, "html.parser").find("table", id=table_id)
            if t:
                return t
    return None


def _num(s: str) -> float:
    try:
        return float(s)
    except (TypeError, ValueError):
        return 0.0


def _rows(table) -> list[dict[str, Any]]:
    out = []
    for tr in table.tbody.find_all("tr"):
        if "thead" in (tr.get("class") or []):
            continue
        cells = {c.get("data-stat"): c for c in tr.find_all(["th", "td"])}
        name = cells.get("name_display") or cells.get("player")
        slug = name.get("data-append-csv") if name else None
        if not slug:  # "League Average" and header repeats
            continue
        out.append({"slug": slug, "name": name.get_text(strip=True), **{k: v.get_text(strip=True) for k, v in cells.items()}})
    return out


def _combine_traded(rows: list[dict[str, Any]]) -> list[tuple[dict[str, Any], str | None]]:
    """Traded players have a combined row ('2TM', '3TM', …) and then one row per team: keep the combined
    row and remember the last team they played for."""
    by_slug: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        by_slug.setdefault(r["slug"], []).append(r)
    out = []
    for group in by_slug.values():
        first = group[0]
        team = first.get("team_name_abbr") or first.get("team_id")
        if team and team.endswith("TM") and len(group) > 1:
            team = group[-1].get("team_name_abbr") or group[-1].get("team_id")
        out.append((first, team))
    return out


class BBRefHistorical:
    name = "bbref"

    def __init__(self, fetch: Fetch, cache_dir: Path):
        self.fetch = fetch
        self.cache_dir = cache_dir
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    def page(self, filename: str) -> str:
        cached = self.cache_dir / filename
        if cached.exists():
            return cached.read_text(encoding="utf-8")
        html = self.fetch(f"{BASE}/{filename}", {})
        cached.write_text(html, encoding="utf-8")
        return html

    def season_totals(self, season: str) -> list[RawSeasonLine]:
        table = find_table(self.page(f"NBA_{season_to_year(season)}_totals.html"), "totals_stats")
        if table is None:
            raise ValueError(f"totals table not found for {season}")
        out = []
        for r, team in _combine_traded(_rows(table)):
            out.append(RawSeasonLine(
                source_player_id=r["slug"],
                full_name=r["name"],
                season=season,
                team_abbr=team,
                position=(r.get("pos") or "").split("-")[0] or None,
                age=int(_num(r.get("age"))) or None,
                games=int(_num(r.get("games") or r.get("g"))),
                minutes=_num(r.get("mp")),
                totals={ours: _num(r.get(theirs)) for theirs, ours in TOTALS.items()},
            ))
        return out

    def advanced(self, season: str) -> list[RawAdvancedLine]:
        table = find_table(self.page(f"NBA_{season_to_year(season)}_advanced.html"), "advanced")
        if table is None:
            raise ValueError(f"advanced table not found for {season}")
        return [
            RawAdvancedLine(r["slug"], season, {k: _num(r.get(k)) for k in ADVANCED_KEEP if r.get(k) not in (None, "")})
            for r, _ in _combine_traded(_rows(table))
        ]
