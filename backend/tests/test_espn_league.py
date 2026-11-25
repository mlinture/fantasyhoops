"""ESPN league import: settings, teams, rosters, matchup periods and results from a (synthetic) ESPN payload."""

from datetime import date

import pytest
from sqlalchemy import select

from fh.db import FantasyTeam, Matchup, PlayerIdMap, RosterEntry, session_scope
from fh.ingest.espn_league import sync_espn
from fh.ingest.leagues import load_model, settings_of
from fh.sources.espn_fantasy import EspnLeagueError, parse_league

from .test_phase3 import small_league_setup

TODAY = date(2026, 11, 23)
SWID = "{ABCDEF12-3456-7890-ABCD-EF1234567890}"


def payload(espn_ids: list[str], kind: str = "H2H_POINTS") -> dict:
    items = ([{"statId": 0, "points": 1}, {"statId": 6, "points": 1.2}, {"statId": 3, "points": 1.5}, {"statId": 2, "points": 3},
              {"statId": 1, "points": 3}, {"statId": 11, "points": -1}, {"statId": 37, "points": 5}]
             if kind == "H2H_POINTS" else
             [{"statId": s} for s in (0, 6, 3, 2, 1, 17, 19, 20)] + [{"statId": 11, "isReverseItem": True}, {"statId": 37}])
    # Matchup period → calendar weeks. Period 1 spans weeks 1–2 (opening night through the second Sunday).
    days = {"1": [1, 2], **{str(n): [n + 1] for n in range(2, 11)}}
    roster = lambda ids: {"entries": [{"playerId": int(i), "lineupSlotId": 12} for i in ids]}  # noqa: E731
    cats = lambda w, l: {"wins": w, "losses": l, "ties": 0, "scoreByStat": {"0": {"score": 500}}}  # noqa: E731
    return {
        "id": 777, "scoringPeriodId": 35, "status": {"currentMatchupPeriod": 6, "finalScoringPeriod": 160},
        "settings": {
            "name": "Hoops Club",
            "scoringSettings": {"scoringType": kind, "scoringItems": items},
            "rosterSettings": {"lineupSlotCounts": {"0": 1, "4": 1, "9": 1, "11": 0, "12": 0, "13": 1}},
            "scheduleSettings": {"matchupPeriodCount": 10, "playoffTeamCount": 1, "matchupPeriods": days},
            "acquisitionSettings": {"matchupAcquisitionLimit": 1, "matchupLimitPerScoringPeriod": True, "acquisitionLimit": -1,
                                    "acquisitionType": "WAIVERS_TRADITIONAL", "waiverHours": 24},
            "tradeSettings": {"deadlineDate": 1803056400000, "vetoVotesRequired": 5},
        },
        "teams": [
            {"id": 1, "name": "Alpha", "abbrev": "ALP", "owners": [SWID], "playoffSeed": 1,
             "record": {"overall": {"wins": 1, "losses": 0, "ties": 0, "pointsFor": 1200.5}}, "roster": roster(espn_ids[:3])},
            {"id": 2, "location": "Beta", "nickname": "Bees", "owners": ["{OTHER}"], "playoffSeed": 2,
             "record": {"overall": {"wins": 0, "losses": 1, "ties": 0, "pointsFor": 1100}}, "roster": roster(espn_ids[3:6] + ["999999999"])},
        ],
        "schedule": [
            {"matchupPeriodId": 1, "playoffTierType": "NONE", "winner": "HOME",
             "home": {"teamId": 1, "totalPoints": 1200.5, "cumulativeScore": cats(6, 3), "pointsByScoringPeriod": {"1": 100, "11": 90}},
             "away": {"teamId": 2, "totalPoints": 1100, "cumulativeScore": cats(3, 6)}},
            {"matchupPeriodId": 2, "playoffTierType": "NONE", "winner": "UNDECIDED",
             "home": {"teamId": 2, "totalPoints": 300}, "away": {"teamId": 1, "totalPoints": 280}},
            {"matchupPeriodId": 11, "playoffTierType": "WINNERS_BRACKET", "winner": "UNDECIDED", "home": {"teamId": 1}, "away": {"teamId": 2}},
        ],
    }


def activity(ids: list[str]) -> list[dict]:
    """ESPN's league activity feed: a trade between the two teams and an add/drop (newest first)."""
    return [
        {"id": "t-add", "date": 1793400000000, "messages": [
            {"messageTypeId": 178, "targetId": int(ids[4]), "to": 1}, {"messageTypeId": 179, "targetId": int(ids[1]), "to": 1}]},
        {"id": "t-trade", "date": 1793342306032, "messages": [
            {"messageTypeId": 244, "targetId": int(ids[0]), "from": 1, "to": 2},
            {"messageTypeId": 244, "targetId": int(ids[3]), "from": 2, "to": 1}]},
    ]


def fake(body, status=200, tx=None):
    seen = {"calls": 0}

    def fetch(url, params, cookies):
        if ("view", "kona_league_communication") in params:
            seen["calls"] += 1
            return 200, {"topics": tx or []}
        seen.update(url=url, params=params, cookies=cookies)
        return status, body
    fetch.seen = seen
    return fetch


def espn_ids(s) -> list[str]:
    return [sid for (sid,) in s.execute(select(PlayerIdMap.source_player_id).where(PlayerIdMap.source == "espn").limit(6))]


def test_import_points_league(db_url):
    with session_scope(db_url) as s:
        small_league_setup(s)
        ids = espn_ids(s)
        f = fake(payload(ids), tx=activity(ids))
        out = sync_espn(s, "777", "s2cookie", SWID.lower().strip("{}"), year=2027, fetch=f, today=TODAY)
        assert f.seen["cookies"] == {"espn_s2": "s2cookie", "SWID": SWID}
        assert ("view", "mRoster") in f.seen["params"]
        assert out["created"] and out["teams"] == 2 and out["unmapped_players"] == 1
        assert out["unsupported"] == ["DD (+5)"]
        from fh.db import League
        lg = s.get(League, out["league_id"])
        st = settings_of(lg)
        assert st.scoring_type == "points" and st.points_weights["tov"] == -1 and st.roster_slots["PF/C"] == 1
        assert st.regular_season_weeks == 10 and st.playoff_teams == 1
        teams = {t.name: t for t in s.scalars(select(FantasyTeam).where(FantasyTeam.league_id == lg.league_id))}
        assert set(teams) == {"Alpha", "Beta Bees"}
        assert out["my_team_id"] == teams["Alpha"].fantasy_team_id  # found from the SWID
        assert len(list(s.scalars(select(RosterEntry).where(RosterEntry.league_id == lg.league_id)))) == 6
        mts = list(s.scalars(select(Matchup).where(Matchup.league_id == lg.league_id).order_by(Matchup.week)))
        assert [x.week for x in mts] == [1, 2]  # playoffs left out
        assert mts[0].result["a_wins"] == 1 and mts[0].result["a"] == {"fpts": 1200.5} and mts[1].result is None
        # Day 1 is opening night (the fixture schedule's first game). Period 1 = weeks 1–2: through Sunday Nov 1.
        from sqlalchemy import func
        from fh.db import NbaGame
        opening = s.scalar(select(func.min(NbaGame.game_date)))
        m = load_model(s, lg, TODAY, finalize=True)
        assert (m.weeks[0].start, m.weeks[0].end) == (opening, date(2026, 11, 1))
        assert lg.external["day1"] == opening.isoformat()
        assert (m.weeks[1].start, m.weeks[1].end) == (date(2026, 11, 2), date(2026, 11, 8))  # then Monday–Sunday
        nxt = m.remaining_weeks[0]  # period 5 = calendar week 6, which starts today (Monday)
        assert (nxt.number, nxt.start, nxt.end) == (5, date(2026, 11, 23), date(2026, 11, 29))
        ext = lg.external
        assert ext["acquisition"]["limit"] == 1 and ext["acquisition"]["scales_with_days"] and ext["acquisition"]["matchup_limits"]["2"] == 7 and ext["acquisition"]["season_limit"] is None
        assert ext["trade"]["veto_votes"] == 5 and st.trade_deadline is not None
        # League history: the completed trade (both players, both teams) and the add/drop; no declines or lineup moves.
        from fh.db import LeagueTransaction
        txs = {x.kind: x for x in s.scalars(select(LeagueTransaction).where(LeagueTransaction.league_id == lg.league_id))}
        assert out["notes"] == [], out["notes"]  # activity read, and ESPN's scored days fit the computed weeks
        assert set(txs) == {"trade", "add"} and out["transactions"] == 2 and f.seen["calls"] == 1
        add = txs["add"]
        assert add.team_ids == [teams["Alpha"].fantasy_team_id] and [i["type"] for i in add.items] == ["ADD", "DROP"]
        trade = txs["trade"]
        assert trade.status == "completed" and sorted(trade.team_ids) == sorted(t.fantasy_team_id for t in teams.values())
        assert {i["to_team"] for i in trade.items} == {teams["Alpha"].fantasy_team_id, teams["Beta Bees"].fantasy_team_id}
        assert all(i["player_id"] for i in trade.items)
        a = teams["Alpha"].fantasy_team_id
        assert m.records[a] == {"w": 1, "l": 0, "t": 0} and m.points_for[a] == 1200.5
        assert mts[0].result["source"] == "espn"  # finalize didn't overwrite ESPN's result

        # Re-sync updates in place (same league, same team rows) and reuses the stored cookies.
        f2 = fake(payload(ids), tx=activity(ids))
        again = sync_espn(s, "777", year=2027, fetch=f2, today=TODAY)
        assert not again["created"] and again["league_id"] == lg.league_id
        assert f2.seen["cookies"]["espn_s2"] == "s2cookie"
        assert len(list(s.scalars(select(LeagueTransaction).where(LeagueTransaction.league_id == lg.league_id)))) == 2  # no duplicates


def test_categories_and_errors(db_url):
    with session_scope(db_url) as s:
        small_league_setup(s)
        e = parse_league("777", 2027, payload(espn_ids(s), "H2H_CATEGORY"))
        assert e.scoring_type == "categories_h2h" and e.matchup_format == "each_category"
        assert e.categories == ["pts", "reb", "ast", "stl", "blk", "tpm", "fgp", "ftp", "tov"] and e.unsupported == ["DD"]
        assert e.matchups[0].home_wins == 6 and e.matchups[0].away_wins == 3
        with pytest.raises(EspnLeagueError, match="private") as err:
            sync_espn(s, "777", year=2027, fetch=fake({"messages": ["not authorized"]}, 401), today=TODAY)
        assert err.value.kind == "private"
        with pytest.raises(EspnLeagueError) as err:
            sync_espn(s, "1234", year=2027, fetch=fake(None, 404), today=TODAY)
        assert err.value.kind == "not_found"
