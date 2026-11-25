"""Source adapters, on recorded fixtures only (brief §1: tests never hit live APIs)."""

from __future__ import annotations

from datetime import date, datetime, timezone

import httpx
import pytest

from fh.sources.base import normalize_injury_status
from fh.sources.bbref import BBRefHistorical, find_table
from fh.sources.espn import EspnInjurySource, EspnSource
from fh.sources.http import HttpFetcher, RateLimiter, SourceError

from .conftest import FIX, espn_fixture_fetch, no_network


# ---------------------------------------------------------------- ESPN

def test_espn_teams_use_standard_abbreviations():
    teams = EspnSource(espn_fixture_fetch()).teams()
    abbrs = {t.abbreviation for t in teams}
    assert len(teams) == 30
    assert {"GSW", "NYK", "NOP", "SAS", "UTA", "WAS"} <= abbrs
    assert not {"GS", "NY", "NO", "SA", "UTAH", "WSH"} & abbrs


def test_espn_roster_has_birthdates_and_position_groups():
    espn = EspnSource(espn_fixture_fetch())
    den = next(t for t in espn.teams() if t.abbreviation == "DEN")
    roster = espn.roster(den)
    jokic = next(p for p in roster if p.full_name == "Nikola Jokic")
    assert jokic.birthdate == date(1995, 2, 19)
    assert jokic.position_group == "C"
    assert jokic.team_abbr == "DEN"
    assert all(p.birthdate for p in roster)


def test_espn_team_schedule_parses_status_and_eastern_dates():
    espn = EspnSource(espn_fixture_fetch())
    den = next(t for t in espn.teams() if t.abbreviation == "DEN")
    games = espn.team_schedule(den, 2027)
    assert len(games) == 80
    first = games[0]
    # 2026-10-23T01:30Z is the evening of Oct 22 in New York
    assert first.start_time_utc == datetime(2026, 10, 23, 1, 30, tzinfo=timezone.utc)
    assert first.game_date == date(2026, 10, 22)
    assert {first.home_abbr, first.away_abbr} == {"OKC", "DEN"}
    assert sum(g.status == "final" for g in games) == 15
    assert all(g.status in ("final", "scheduled", "in_progress", "postponed") for g in games)


def test_espn_boxscore_parses_made_attempted_and_dnp():
    box = EspnSource(espn_fixture_fetch()).live_boxscore("401909305")
    assert box.status == "final"
    diabate = next(ln for ln in box.lines if ln.full_name == "Moussa Diabate")
    # recorded line: MIN 30, PTS 21, FG 9-12, 3PT 0-0, FT 3-5, REB 15, AST 2, TO 4, STL 1, BLK 0, OREB 8, DREB 7, PF 1
    assert diabate.minutes == 30
    assert diabate.stats == {"pts": 21, "fgm": 9, "fga": 12, "fg3m": 0, "fg3a": 0, "ftm": 3, "fta": 5, "reb": 15, "ast": 2,
                             "tov": 4, "stl": 1, "blk": 0, "oreb": 8, "dreb": 7, "pf": 1}
    assert not diabate.did_not_play
    schroder = next(ln for ln in box.lines if ln.full_name == "Dennis Schroder")
    assert schroder.did_not_play and schroder.minutes == 0
    assert {ln.team_abbr for ln in box.lines} == {"ATL", "CHA"}


def test_espn_injuries_take_athlete_id_from_player_link_not_injury_id():
    items = EspnInjurySource(espn_fixture_fetch()).injuries(datetime.now(timezone.utc))
    landale = next(i for i in items if i.full_name == "Jock Landale")
    assert landale.source_player_id == "3146557"  # the injury's own id is 540374
    assert landale.status == "out"
    nelson = next(i for i in items if i.full_name == "Grant Nelson")
    assert nelson.raw_status == "Day-To-Day" and nelson.status == "day_to_day"


@pytest.mark.parametrize("raw,expected", [
    ("Out", "out"), ("Out For Season", "out"), ("Doubtful", "doubtful"), ("Questionable", "questionable"),
    ("Day-To-Day", "day_to_day"), ("Probable", "probable"), ("Suspension", "out"), ("Something New", "questionable"),
])
def test_injury_status_normalization(raw, expected):
    assert normalize_injury_status(raw) == expected


# ---------------------------------------------------------------- Basketball Reference

def bbref() -> BBRefHistorical:
    # cache_dir = the fixture dir, so pages come from disk and no_network proves nothing is fetched
    return BBRefHistorical(no_network, FIX / "bbref")


def test_bbref_totals_parse_one_line_per_player_with_accents_kept():
    lines = bbref().season_totals("2025-26")
    slugs = [ln.source_player_id for ln in lines]
    assert len(slugs) == len(set(slugs))
    luka = next(ln for ln in lines if ln.source_player_id == "doncilu01")
    assert luka.full_name == "Luka Dončić"
    assert (luka.games, luka.minutes, luka.position, luka.age, luka.team_abbr) == (64, 2289, "PG", 26, "LAL")
    assert luka.totals["pts"] == 2143 and luka.totals["fgm"] == 693 and luka.totals["fga"] == 1457 and luka.totals["tov"] == 255


def test_bbref_traded_player_keeps_combined_row_and_last_team():
    lines = bbref().season_totals("2025-26")
    traded = [ln for ln in lines if ln.team_abbr and ln.team_abbr.endswith("TM")]
    assert traded == []  # combined rows are resolved to the last team
    # Marvin Bagley III played for more than one team in 2025-26; one line, last team DAL
    bagley = [ln for ln in lines if ln.full_name == "Marvin Bagley III"]
    assert len(bagley) == 1 and bagley[0].team_abbr == "DAL"


def test_bbref_finds_tables_hidden_in_html_comments():
    html = '<html><body><div><!-- <table id="advanced"><tbody><tr><td data-stat="name_display" data-append-csv="x01">X</td>' \
           '<td data-stat="usg_pct">25.5</td></tr></tbody></table> --></div></body></html>'
    table = find_table(html, "advanced")
    assert table is not None and table.find("td", {"data-stat": "usg_pct"}).get_text() == "25.5"


def test_bbref_advanced_parse():
    adv = {a.source_player_id: a.advanced for a in bbref().advanced("2025-26")}
    assert adv["duranke01"]["usg_pct"] == pytest.approx(27.1)


def test_bbref_uses_cache_and_never_refetches(tmp_path):
    calls: list[str] = []

    def fetch(url, params):
        calls.append(url)
        return (FIX / "bbref" / "NBA_2026_totals.html").read_text()

    src = BBRefHistorical(fetch, tmp_path)
    src.season_totals("2025-26")
    src.season_totals("2025-26")
    assert calls == ["https://www.basketball-reference.com/leagues/NBA_2026_totals.html"]


# ---------------------------------------------------------------- rate limiting & HTTP

class FakeClock:
    def __init__(self):
        self.t = 0.0

    def now(self) -> float:
        return self.t

    def sleep(self, dt: float) -> None:
        self.t += dt


def test_bbref_rate_limit_never_exceeds_15_per_minute():
    clock = FakeClock()
    limiter = RateLimiter(4.0, clock=clock.now, sleep=clock.sleep)
    times = []
    for _ in range(60):
        limiter.wait()
        times.append(clock.t)
        clock.t += 0.05  # requests themselves are fast
    for i, t in enumerate(times):
        in_window = [x for x in times[i:] if x < t + 60]
        assert len(in_window) <= 15


def test_http_fetcher_records_raw_payload_retries_5xx_and_backs_off():
    responses = iter([httpx.Response(503, text="busy"), httpx.Response(200, text='{"ok": true}')])
    client = httpx.Client(transport=httpx.MockTransport(lambda req: next(responses)))
    recorded, sleeps = [], []
    f = HttpFetcher("espn", RateLimiter(0), recorder=lambda *a: recorded.append(a), client=client, sleep=sleeps.append)
    assert f.get_text("https://example.test/x", {"a": 1}) == '{"ok": true}'
    assert [r[3] for r in recorded] == [503, 200]  # both raw responses stored, including the failure
    assert sleeps == [1]  # exponential backoff: 1s before the 2nd try


def test_http_fetcher_does_not_retry_4xx():
    calls = []
    client = httpx.Client(transport=httpx.MockTransport(lambda req: calls.append(1) or httpx.Response(404, text="nope")))
    f = HttpFetcher("espn", RateLimiter(0), client=client, sleep=lambda _: None)
    with pytest.raises(SourceError):
        f.get_text("https://example.test/missing")
    assert len(calls) == 1


def test_dark_team_colors_fall_back_to_alternate():
    colors = {t.abbreviation: t.color for t in EspnSource(espn_fixture_fetch()).teams()}
    assert colors["SAS"] != "000000" and colors["BKN"] != "000000"
    assert colors["LAL"] == "552583"  # visible primary kept
