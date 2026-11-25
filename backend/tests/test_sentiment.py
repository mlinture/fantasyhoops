"""Expert sentiment (DECISIONS D39): bounded, dated, matched only on a unique name."""

from __future__ import annotations

import copy
import json

import pytest
from datetime import date

from fh.config import load_config
from fh.db import Player
from fh.engine.valuation import ValuationSettings, value_players
from fh.ingest import sentiment as sent_mod
from fh.ingest.sentiment import player_sentiment

from .test_engine import league


def cfg_with(tmp_path, **over):
    cfg = copy.deepcopy(load_config())
    cfg["sentiment"] = {**cfg["sentiment"], "digest_dir": str(tmp_path), **over}
    sent_mod._cache["key"] = None
    return cfg


def write_digest(tmp_path, day: str, takes: list[dict]) -> None:
    (tmp_path / f"{day}_vid{day}.json").write_text(json.dumps({"_upload_date": day, "_title": f"ep {day}", "_url": "u", "takes": takes}))


def test_nudge_is_bounded_and_moves_rank():
    cfg = copy.deepcopy(load_config())
    players = league()
    base, _ = value_players(players, ValuationSettings(), cfg)
    mid = sorted(base, key=lambda v: v.rank_per_game)[20]
    for p in players:
        if p.player_id == mid.player_id:
            p.sentiment = {"redraft": 1.0, "dynasty": 1.0, "takes": []}
    after, _ = value_players(players, ValuationSettings(), cfg)
    a = next(v for v in after if v.player_id == mid.player_id)
    assert a.value - mid.value <= cfg["sentiment"]["max_points"] + 1e-9
    assert a.value > mid.value and a.rank_per_game < mid.rank_per_game
    others = {v.player_id: v.value for v in base if v.player_id != mid.player_id}
    assert all(abs(v.value - others[v.player_id]) < 1e-9 for v in after if v.player_id != mid.player_id)


def test_disabled_sentiment_changes_nothing():
    cfg = copy.deepcopy(load_config())
    cfg["sentiment"] = {**cfg["sentiment"], "enabled": False}
    players = league()
    base, _ = value_players(players, ValuationSettings(), cfg)
    players[5].sentiment = {"redraft": -1.0, "dynasty": -1.0, "takes": []}
    after, _ = value_players(players, ValuationSettings(), cfg)
    assert [v.value for v in base] == [v.value for v in after]


def test_scores_direction_recency_and_no_lookahead(session, tmp_path):
    session.add_all([Player(full_name="Brice Sensabaugh", normalized_name="brice sensabaugh"),
                     Player(full_name="Trae Young", normalized_name="trae young"),
                     Player(full_name="John Smith", normalized_name="john smith"),
                     Player(full_name="John Smith", normalized_name="john smith")])
    session.flush()
    write_digest(tmp_path, "20261120", [
        {"player": "Brice Sensabaugh", "stance": "add", "conviction": "high", "horizon": "rest_of_season"},
        {"player": "Trae Young", "stance": "sell_high", "conviction": "medium", "horizon": "rest_of_season"},
        {"player": "John Smith", "stance": "add", "conviction": "high", "horizon": "rest_of_season"},  # ambiguous: skipped
    ])
    write_digest(tmp_path, "20261125", [{"player": "Trae Young", "stance": "drop", "conviction": "high", "horizon": "rest_of_season"}])
    cfg = cfg_with(tmp_path)
    out = player_sentiment(session, date(2026, 11, 23), cfg)
    by_name = {session.get(Player, pid).full_name: e for pid, e in out.items()}
    assert set(by_name) == {"Brice Sensabaugh", "Trae Young"}
    assert 0 < by_name["Brice Sensabaugh"]["redraft"] < 1
    assert -1 < by_name["Trae Young"]["redraft"] < 0
    assert len(by_name["Trae Young"]["takes"]) == 1  # the Nov 25 take is in the future on Nov 23
    later = player_sentiment(session, date(2026, 12, 20), cfg)  # 25+ days on: outside the window
    assert later == {} or all(abs(e["redraft"]) < 0.2 for e in later.values())


def test_trade_verdict_tilts_slightly_toward_the_side_getting_the_liked_player():
    from .test_phase4 import league as trade_league_model
    from fh.engine.trades import TradeItem, evaluate_trade
    trade = [TradeItem(1, 2, 2), TradeItem(2, 1, 6)]  # team 1 sends player 2 (1.0) for player 6 (1.3)
    plain = evaluate_trade(trade_league_model(), trade, sims=0, seed=0)
    m = trade_league_model()
    m.players[6].sentiment = 1.0  # experts love the player team 1 receives
    liked = evaluate_trade(m, trade, sims=0, seed=0)
    assert liked.teams[1].delta > plain.teams[1].delta
    assert liked.teams[2].delta < plain.teams[2].delta
    # slight: the tilt is a few percent of one player's production, far smaller than the trade itself
    assert abs(liked.teams[1].delta - plain.teams[1].delta) < 0.25 * abs(plain.teams[1].delta)
    assert any(line.startswith("Sentiment tilts") for line in liked.summary)
    assert not any(line.startswith("Sentiment tilts") for line in plain.summary)
    assert m.players[6].per_game["pts"] == pytest.approx(12 * 1.3)  # the league model itself is untouched
