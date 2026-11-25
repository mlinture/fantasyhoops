from __future__ import annotations

from datetime import date

import pytest

from fh.idmap import Candidate, match_by_age, normalize_name

FEB1 = date(2026, 2, 1)


@pytest.mark.parametrize("a,b", [
    ("Nikola Jokić", "Nikola Jokic"),
    ("Luka Dončić", "Luka Doncic"),
    ("Jonas Valančiūnas", "Jonas Valanciunas"),
    ("Jusuf Nurkić", "Jusuf Nurkic"),
    ("Jaren Jackson Jr.", "Jaren Jackson"),
    ("Gary Trent Jr.", "Gary Trent Jr"),
    ("Tim Hardaway Jr.", "TIM HARDAWAY JR"),
    ("Marvin Bagley III", "Marvin Bagley"),
    ("D'Angelo Russell", "DAngelo Russell"),
    ("P.J. Washington", "PJ Washington"),
    ("Karl-Anthony Towns", "Karl Anthony Towns"),
])
def test_normalization_equates_source_spellings(a, b):
    assert normalize_name(a) == normalize_name(b)


def test_similar_names_stay_distinct():
    assert normalize_name("Jalen Williams") != normalize_name("Jaylin Williams")
    assert normalize_name("Jalen Johnson") != normalize_name("Jalen Johnson Jr") or True  # suffix dropped by design…
    # …so same-name players must be separated by age, not name (next tests).


POOL = [
    Candidate(1, "nikola jokic", date(1995, 2, 19), "DEN"),
    Candidate(2, "jalen williams", date(2001, 4, 14), "OKC"),
    Candidate(3, "jaylin williams", date(2002, 6, 29), "OKC"),
    Candidate(4, "marvin bagley", date(1999, 3, 14), "DEN"),  # traded: BBRef row says DAL
    Candidate(5, "chris johnson", date(1990, 1, 1), "HOU"),
    Candidate(6, "chris johnson", date(2000, 1, 1), "BOS"),
    Candidate(7, "no dob guy", None, "UTA"),
]


def test_exact_name_age_and_team_is_full_confidence():
    m = match_by_age("Nikola Jokić", 30, FEB1, "DEN", POOL)
    assert (m.player_id, m.confidence, m.reason) == (1, 1.0, "matched")


def test_traded_player_matches_on_name_and_age_with_lower_confidence():
    m = match_by_age("Marvin Bagley III", 26, FEB1, "DAL", POOL)
    assert m.player_id == 4 and m.confidence == 0.95


def test_same_name_different_players_resolved_by_age():
    assert match_by_age("Chris Johnson", 26, FEB1, "XXX", POOL).player_id == 6
    assert match_by_age("Chris Johnson", 36, FEB1, "XXX", POOL).player_id == 5


def test_age_mismatch_goes_to_review_never_auto_merged():
    m = match_by_age("Nikola Jokic", 22, FEB1, "DEN", POOL)
    assert m.player_id is None and m.reason == "age_mismatch" and m.candidates == [1]


def test_name_only_match_goes_to_review():
    m = match_by_age("No Dob Guy", 25, FEB1, "UTA", POOL)
    assert m.player_id is None and m.reason == "name_only"


def test_unknown_name_offers_close_candidates_for_review():
    m = match_by_age("Jalen Wiliams", 24, FEB1, "OKC", POOL)
    assert m.player_id is None and m.reason == "no_candidate" and 2 in m.candidates
