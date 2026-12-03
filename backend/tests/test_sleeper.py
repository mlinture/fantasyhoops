"""Sleeper leagues and lock-in weeks (D75): the lock-in math, bonus events, parsing Sleeper's payloads, and a full
sync from a synthetic league into the model."""

from datetime import date

import pytest
from sqlalchemy import select

from fh.db import FantasyTeam, League, LeagueTransaction, Matchup, Player, RosterEntry, session_scope
from fh.engine.bonuses import bonus_rates, game_events, model_rates
from fh.engine.lockin import Game, plan_player, week_factor
from fh.sources.sleeper import parse_league

from .test_phase3 import small_league_setup

TODAY = date(2026, 11, 25)  # a Wednesday: week 6 (Nov 23–29) is under way


# ---------------------------------------------------------------- lock-in math

def test_last_game_counts_as_is():
    pl = plan_player([Game(0, 0.8, 30.0, 10.0)], 0.65)
    assert pl.value == pytest.approx(24.0) and pl.thresholds == [None]


def test_more_games_more_chances_and_thresholds_fall():
    one = plan_player([Game(i, 1.0, 30.0, 10.0) for i in range(1)], 0.65).value
    four = plan_player([Game(i, 1.0, 30.0, 10.0) for i in range(4)], 0.65)
    assert four.value > one
    # Early on, only a big game is worth locking; the bar drops as fewer chances remain.
    t = [x for x in four.thresholds if x is not None]
    assert t == sorted(t, reverse=True) and t[0] > 30


def test_score_on_the_board():
    games = [Game(1, 1.0, 30.0, 10.0)]
    assert plan_player(games, 0.65, current=45.0).lock_now is True       # better than waiting
    keep = plan_player(games, 0.65, current=12.0)
    assert keep.lock_now is False and keep.value == pytest.approx(30.0)   # pass: the last game counts instead
    locked = plan_player(games, 0.65, current=12.0, locked=True)
    assert locked.value == 12.0 and locked.var == 0.0
    assert plan_player([], 0.65, current=18.5).value == 18.5              # week over for him: his latest game counts


def test_own_spread_sets_variance_not_value():
    """D76: a player's own past spread didn't change what the lock rule banked, so with the league-typical spread
    (cv) a steady and a volatile player with the same average are worth the same; only the variance differs."""
    steady = plan_player([Game(i, 1.0, 30.0, 6.0) for i in range(4)], 0.5, cv=0.35)
    wild = plan_player([Game(i, 1.0, 30.0, 15.0) for i in range(4)], 0.5, cv=0.35)
    assert steady.value == pytest.approx(wild.value) and steady.thresholds == wild.thresholds
    assert wild.var > steady.var


def test_valuation_cache_key_separates_leagues():
    from fh.api.main import settings_key
    from fh.engine.valuation import ValuationSettings
    w = {"pts": 1.0}
    a = ValuationSettings(scoring="points", weights=w)
    assert settings_key(a) != settings_key(ValuationSettings(scoring="points", weights=w, lock_in=True))
    assert settings_key(a) != settings_key(ValuationSettings(scoring="points", weights=w, num_teams=10))


def test_week_factor():
    assert week_factor(1, 1.0, 0.35, 0.65) == pytest.approx(1.0)
    assert week_factor(4, 1.0, 0.35, 0.65) > week_factor(3, 1.0, 0.35, 0.65) > 1.0
    # A missed game costs much less than in an every-game-counts league.
    assert week_factor(3.5, 0.75, 0.35, 0.65) / week_factor(3.5, 1.0, 0.35, 0.65) > 0.9


# ---------------------------------------------------------------- bonus events

def test_bonus_events_and_rates():
    assert game_events({"pts": 50, "reb": 19, "ast": 1, "stl": 4, "blk": 5}) == \
        {"dd": 1.0, "td": 0.0, "pts40": 1.0, "pts50": 1.0, "reb20": 0.0, "ast15": 0.0}
    assert game_events({"pts": 12, "reb": 10, "ast": 11})["td"] == 1.0
    big = {"pts": 26, "reb": 12, "ast": 9, "stl": 1, "blk": 1}
    assert model_rates(big)["dd"] > 0.6 > model_rates({"pts": 12, "reb": 4, "ast": 2})["dd"] + 0.5
    # His own record pulls the rate: double-doubles in all 30 games.
    r = bonus_rates([{"pts": 20, "reb": 11}] * 30, {"pts": 18, "reb": 8, "ast": 2})
    assert r["dd"] > 0.7 and r["td"] < 0.05


# ---------------------------------------------------------------- Sleeper payloads

def league_json(lock_in: bool = True) -> dict:
    return {
        "league_id": "555", "name": "Lock Club", "season": "2026", "sport": "nba", "status": "in_season", "total_rosters": 2,
        "roster_positions": ["G", "F", "C", "UTIL", "BN"],
        "scoring_settings": {"pts": 0.5, "reb": 1, "ast": 1, "stl": 2, "blk": 2, "to": -1, "tpm": 0.5, "dd": 1, "td": 2,
                             "bonus_pt_40p": 2, "bonus_pt_50p": 2, "ff": 0, "tf": -2},
        "settings": {"game_mode": 1 if lock_in else 0, "playoff_week_start": 11, "playoff_teams": 1, "reserve_slots": 1,
                     "trade_deadline": 8, "waiver_type": 2, "waiver_budget": 100, "waiver_clear_days": 2},
    }


def test_parse_league():
    e = parse_league(league_json(), [], [], {"week": 6, "season_type": "regular"})
    assert e.lock_in and e.regular_season_weeks == 10 and e.current_week == 6
    assert e.points_weights == {"pts": 0.5, "reb": 1.0, "ast": 1.0, "stl": 2.0, "blk": 2.0, "tov": -1.0, "tpm": 0.5, "dd": 1.0,
                                "td": 2.0, "pts40": 2.0, "pts50": 2.0}
    assert e.unsupported == ["technical fouls (-2)"]  # zero-weight rules are ignored
    assert e.roster_slots == {"G": 1, "F": 1, "C": 1, "UTIL": 1, "BENCH": 1, "IR": 1}
    assert e.acquisition["type"] == "FAAB" and e.acquisition["budget"] == 100
    assert not parse_league(league_json(lock_in=False), [], [], None).lock_in


# ---------------------------------------------------------------- full sync

def fake_sleeper(players: list[Player]):
    """A two-team Sleeper league built on fixture players. Week 5 is final; week 6 is under way."""
    sid = {p.player_id: f"s{p.player_id}" for p in players}
    a, b = [sid[p.player_id] for p in players[:4]], [sid[p.player_id] for p in players[4:8]]
    catalog = {sid[p.player_id]: {"full_name": p.full_name, "birth_date": p.birthdate.isoformat() if p.birthdate else None,
                                  "team": p.nba_team_id, "fantasy_positions": ["C"] if i == 0 else ["PG", "SG"]}
               for i, p in enumerate(players)}
    rosters = [{"roster_id": 1, "owner_id": "u1", "players": a, "starters": a[:4], "reserve": [], "settings": {"wins": 5, "fpts": 1050}},
               {"roster_id": 2, "owner_id": "u2", "players": b, "starters": b[:4], "reserve": [b[3]], "settings": {"losses": 5, "fpts": 990}}]
    users = [{"user_id": "u1", "display_name": "ann", "metadata": {"team_name": "Lockers"}}, {"user_id": "u2", "display_name": "bo"}]

    def matchups(week):
        if week > 6:
            return [{"roster_id": 1, "matchup_id": 1, "points": 0}, {"roster_id": 2, "matchup_id": 1, "points": 0}]
        pts = {a[0]: 41.5, a[1]: 12.0} if week == 6 else {}
        return [{"roster_id": 1, "matchup_id": 1, "points": 210.0 if week < 6 else 53.5, "players_points": {**pts, a[3]: 30.0},
                 "starters": a[:3], "starters_points": [pts.get(x, 0.0) for x in a[:3]]},
                {"roster_id": 2, "matchup_id": 1, "points": 190.0 if week < 6 else 20.0, "players_points": {b[0]: 20.0},
                 "starters": b[:3], "starters_points": [20.0, 0.0, 0.0]}]
    tx = [{"transaction_id": "t1", "type": "free_agent", "status": "complete", "created": 1795911825946, "adds": {a[3]: 1},
           "drops": None, "roster_ids": [1]},
          {"transaction_id": "t2", "type": "waiver", "status": "failed", "created": 1795911825946, "adds": {b[0]: 2}, "roster_ids": [2]}]

    def fetch(url):
        path = url.split("/v1", 1)[1]
        if path == "/league/555":
            return 200, league_json()
        if path == "/league/555/rosters":
            return 200, rosters
        if path == "/league/555/users":
            return 200, users
        if path == "/state/nba":
            return 200, {"week": 6, "season_type": "regular"}
        if path == "/players/nba":
            return 200, catalog
        if path == "/user/ann":
            return 200, {"user_id": "u1"}
        if path.startswith("/league/555/matchups/"):
            return 200, matchups(int(path.rsplit("/", 1)[1]))
        if path.startswith("/league/555/transactions/"):
            return 200, tx if path.endswith("/6") else []
        return 404, None
    return fetch, sid


def test_sync_lock_in_league(db_url, tmp_path):
    from fh.engine.model import project_week
    from fh.ingest.leagues import load_model, settings_of
    from fh.ingest.sleeper_league import sync_sleeper
    with session_scope(db_url) as s:
        small_league_setup(s)
        from fh.ingest.recompute import incremental_recompute
        incremental_recompute(s, "test", today=TODAY)  # projections as of Wednesday: part of week 6 is played
        from fh.db import PlayerProjection
        from fh.ingest.leagues import latest_run
        run = latest_run(s)
        proj = {pp.player_id for pp in s.scalars(select(PlayerProjection).where(PlayerProjection.run_id == run.run_id))}
        players = [p for p in s.scalars(select(Player).order_by(Player.player_id)) if p.player_id in proj][:8]
        fetch, sid = fake_sleeper(players)
        out = sync_sleeper(s, "555", "ann", fetch=fetch, today=TODAY, cache_dir=tmp_path)
        assert out["created"] and out["teams"] == 2 and out["lock_in"] and out["unmapped_players"] == 0
        lg = s.get(League, out["league_id"])
        st = settings_of(lg)
        assert st.lock_in and st.scoring_type == "points" and st.points_weights["pts40"] == 2.0 and st.regular_season_weeks == 10
        teams = {t.name: t for t in s.scalars(select(FantasyTeam).where(FantasyTeam.league_id == lg.league_id))}
        assert set(teams) == {"Lockers", "bo"} and out["my_team_id"] == teams["Lockers"].fantasy_team_id
        ir = [e for e in s.scalars(select(RosterEntry).where(RosterEntry.league_id == lg.league_id)) if e.slot == "IR"]
        assert [e.player_id for e in ir] == [players[7].player_id]  # Sleeper's reserve slot
        done = [x for x in s.scalars(select(Matchup).where(Matchup.league_id == lg.league_id)) if x.result]
        assert len(done) == 5 and done[0].result["a"] == {"fpts": 210.0} and done[0].result["source"] == "sleeper"
        txs = list(s.scalars(select(LeagueTransaction).where(LeagueTransaction.league_id == lg.league_id)))
        assert [(x.kind, [i["type"] for i in x.items]) for x in txs] == [("add", ["ADD"])]  # failed claims left out

        m = load_model(s, lg, TODAY)
        a = teams["Lockers"].fantasy_team_id
        # Positions are Sleeper's, for this league only (our own eligibility is untouched).
        assert m.players[players[0].player_id].positions == ["C"] and m.players[players[1].player_id].positions == ["PG", "SG"]
        from fh.ingest.leagues import league_positions
        assert league_positions(lg)[players[0].player_id] == ["C"]
        assert m.records[a]["w"] == 5 and m.board[players[0].player_id] == 41.5 and m.board_teams[a] == 53.5
        assert players[3].player_id not in m.board  # his 30 came from the bench: it doesn't count and can't be locked
        assert any(p.fp_sd for p in m.players.values())  # from players' games so far (fixture: a handful)
        tw = project_week(m, m.rosters[a], m.current_week)
        plans = tw.detail["lockin"]
        assert tw.mean["fpts"] == pytest.approx(sum(d["value"] for d in plans.values() if d["slot"]), abs=0.05)
        assert all(d["value"] >= (d["current"] or 0) - 1e-9 for d in plans.values())  # a score on the board is a floor
        # Every-game-counts would add up all his games; lock-in counts one per starter.
        assert tw.mean["fpts"] < sum(1 for _ in m.rosters[a]) * 80
        again = sync_sleeper(s, "555", None, fetch=fetch, today=TODAY, cache_dir=tmp_path)
        assert not again["created"] and again["my_team_id"] == a  # remembered
        assert len(list(s.scalars(select(LeagueTransaction).where(LeagueTransaction.league_id == lg.league_id)))) == 1


def test_lock_in_values_need_fewer_games():
    """Rest-of-season values in a lock-in league: games matter far less than in an every-game-counts league."""
    from fh.engine.valuation import PlayerInput, ValuationSettings, value_players
    from fh.config import load_config
    cfg = load_config()
    line = {"pts": 20.0, "reb": 6.0, "ast": 4.0, "stl": 1.0, "blk": 0.5, "fg3m": 2.0, "tov": 2.0, "fgm": 7.0, "fga": 15.0,
            "ftm": 4.0, "fta": 5.0, "fg3a": 5.0, "min": 32.0, "fg_pct": 7 / 15, "ft_pct": 0.8}
    many = PlayerInput(player_id=1, age=25, positions=["SG"], per_game=line, expected_games=60, availability_rate=1.0, injury_status="healthy")
    few = PlayerInput(player_id=2, age=25, positions=["SG"], per_game=line, expected_games=45, availability_rate=0.75, injury_status="healthy")
    pool = [many, few] + [PlayerInput(player_id=10 + i, age=25, positions=["C"], per_game={**line, "pts": 8.0 + i * 0.1},
                                      expected_games=60, availability_rate=1.0, injury_status="healthy") for i in range(30)]
    w = {"pts": 0.5, "reb": 1, "ast": 1, "stl": 2, "blk": 2, "tov": -1, "tpm": 0.5}
    every, _ = value_players(pool, ValuationSettings(scoring="points", weights=w), cfg)
    lock, _ = value_players(pool, ValuationSettings(scoring="points", weights=w, lock_in=True), cfg)
    e, l = ({v.player_id: v.value_total for v in r} for r in (every, lock))
    assert e[2] / e[1] < 0.9  # every game counts: fewer games, much less value
    assert l[2] / l[1] > 0.95 and l[2] / l[1] > e[2] / e[1]
