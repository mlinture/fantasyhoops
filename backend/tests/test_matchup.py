"""Opponent adjustment (D72): pace and defense tables, and the per-stat factors they give."""

from fh.engine.matchup import Line, build_table, factors, group_of

CFG = {"enabled": True, "pace_weight": 1.0, "defense_weight": 1.0, "defense_k": 0, "position_share": 0.5,
       "min_games": 2, "max_change": 0.5}


def _game(gid, a, b, a_pts, b_pts, a_poss, b_poss):
    """Two five-man teams; each player 48 minutes. Possessions come from FGA (no FTA, OREB or TO)."""
    out = []
    for team, pts, poss in ((a, a_pts, a_poss), (b, b_pts, b_poss)):
        for i in range(5):
            out.append(Line(gid, team, 48.0, {"pts": pts / 5, "reb": 8, "ast": 5, "stl": 1, "blk": 1, "fg3m": 2, "tov": 0,
                                              "fga": poss / 5, "fta": 0, "oreb": 0}, "G" if i < 2 else "F"))
    return out


def _table():
    lines = []
    gid = 0
    # FAST plays fast and gives up a lot; SLOW plays slow and defends well; MID is in between.
    for opp, (f_pts, o_pts, f_poss, o_poss) in {"SLOW": (100, 90, 100, 100), "MID": (115, 120, 105, 105)}.items():
        for _ in range(3):
            gid += 1
            lines += _game(gid, "FAST", opp, f_pts, o_pts, f_poss, o_poss)
    for _ in range(3):
        gid += 1
        lines += _game(gid, "SLOW", "MID", 95, 100, 95, 95)
    return build_table(lines)


def test_fast_bad_defense_raises_and_slow_good_defense_lowers():
    t = _table()
    assert t.pace["FAST"] > t.league_pace > t.pace["SLOW"]
    vs_fast = factors(t, "MID", "FAST", "G", CFG)
    vs_slow = factors(t, "MID", "SLOW", "G", CFG)
    assert vs_fast["pts"] > 1.0 > vs_slow["pts"]
    # makes and attempts follow points, so shooting percentages don't move
    assert vs_fast["fga"] == vs_fast["fgm"] == vs_fast["pts"]


def test_no_adjustment_without_enough_games_or_when_off():
    t = _table()
    assert factors(t, "MID", "FAST", "G", {**CFG, "min_games": 50}) == {}
    assert factors(t, "MID", "FAST", "G", {**CFG, "enabled": False}) == {}
    assert factors(t, "MID", "NOBODY", "G", CFG) == {}
    assert factors(None, "MID", "FAST", "G", CFG) == {}


def test_cap_and_shrink():
    t = _table()
    capped = factors(t, "MID", "FAST", "G", {**CFG, "max_change": 0.01})
    assert all(0.99 <= v <= 1.01 for v in capped.values())
    full = factors(t, "MID", "SLOW", "G", {**CFG, "pace_weight": 0.0})
    shrunk = factors(t, "MID", "SLOW", "G", {**CFG, "pace_weight": 0.0, "defense_k": 100})
    assert abs(shrunk["pts"] - 1) < abs(full["pts"] - 1)


def test_group_of():
    assert group_of(["PG", "SG"]) == "G" and group_of(["C"]) == "C" and group_of(["UTIL", "SF"]) == "F" and group_of([]) == "F"


def test_note_game_status():
    """Injury notes name a game and its status (D73); notes about last night's game don't move the next one."""
    from datetime import date
    from fh.ingest.injury_notes import game_status
    sat = date(2026, 11, 28)
    assert game_status("Edey is doubtful for Sunday's game against the Lakers.", sat) == (date(2026, 11, 29), "doubtful")
    assert game_status("Gobert (foot) is questionable for Sunday's game against the Kings.", sat) == (date(2026, 11, 29), "questionable")
    assert game_status("Bona (back) is listed as probable for Monday's game.", sat) == (date(2026, 11, 30), "probable")
    assert game_status("Lillard (calf) is out for Sunday's game against the Pelicans.", sat) == (date(2026, 11, 29), "out")
    assert game_status("Anunoby (calf) has been ruled out for Friday's game against the Heat.", sat) is None  # last night
    assert game_status("Diabate (illness) did not play in Saturday's 118-116 loss.", sat) is None
    assert game_status("Banchero is expected to be sidelined for the next four-to-six weeks.", sat) is None
