"""Player identity mapping across sources (brief §4).

Never auto-merge on name alone: a match needs the normalized name plus birthdate/age agreement,
with team as a tiebreaker. Anything less goes to the id_map_review queue.
"""

from __future__ import annotations

import difflib
import re
import unicodedata
from dataclasses import dataclass
from datetime import date

SUFFIXES = {"jr", "sr", "ii", "iii", "iv", "v"}


def normalize_name(name: str) -> str:
    s = unicodedata.normalize("NFKD", name)
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = s.lower().replace("’", "'")
    s = re.sub(r"[.'`]", "", s)       # "D'Angelo" -> "dangelo", "P.J." -> "pj"
    s = re.sub(r"[^a-z0-9]+", " ", s)  # hyphens and other punctuation -> spaces
    tokens = [t for t in s.split() if t not in SUFFIXES]
    return " ".join(tokens)


def age_on(birthdate: date, on: date) -> int:
    return on.year - birthdate.year - ((on.month, on.day) < (birthdate.month, birthdate.day))


@dataclass
class Candidate:
    player_id: int
    normalized_name: str
    birthdate: date | None
    team: str | None


@dataclass
class MatchResult:
    player_id: int | None
    confidence: float
    reason: str  # matched | name_and_age | name_only | ambiguous | age_mismatch | no_candidate
    candidates: list[int]


def match_by_age(
    name: str, age: int | None, age_ref_date: date, team: str | None, pool: list[Candidate],
) -> MatchResult:
    """Match a source row that gives a name, an age (as of age_ref_date) and a team.

    Used for Basketball Reference, whose season pages list age as of Feb 1 of the season.
    """
    norm = normalize_name(name)
    same_name = [c for c in pool if c.normalized_name == norm]
    if not same_name:
        near = difflib.get_close_matches(norm, [c.normalized_name for c in pool], n=3, cutoff=0.85)
        return MatchResult(None, 0.0, "no_candidate", [c.player_id for c in pool if c.normalized_name in near])

    def age_ok(c: Candidate) -> bool | None:
        if age is None or c.birthdate is None:
            return None
        return abs(age_on(c.birthdate, age_ref_date) - age) <= 0  # exact; Feb 1 reference is unambiguous

    agreeing = [c for c in same_name if age_ok(c)]
    if len(agreeing) == 1:
        c = agreeing[0]
        conf = 1.0 if team and c.team == team else 0.95
        return MatchResult(c.player_id, conf, "matched" if conf == 1.0 else "name_and_age", [c.player_id])
    if len(agreeing) > 1:
        by_team = [c for c in agreeing if team and c.team == team]
        if len(by_team) == 1:
            return MatchResult(by_team[0].player_id, 0.95, "name_age_team", [c.player_id for c in agreeing])
        return MatchResult(None, 0.0, "ambiguous", [c.player_id for c in agreeing])

    unknown_age = [c for c in same_name if age_ok(c) is None]
    if unknown_age:
        return MatchResult(None, 0.5, "name_only", [c.player_id for c in unknown_age])
    return MatchResult(None, 0.0, "age_mismatch", [c.player_id for c in same_name])


AUTO_MAP_CONFIDENCE = 0.95
