"""Reading injury-report notes, not just dates (DECISIONS D61).

ESPN's injury feed often gives a placeholder return date ("Jan 2") even when its own note says the season or career is
over: e.g. "Porzingis announced on his social media that he's stepping away from basketball." The note decides:

- "career": retiring, stepping away from basketball. Out for good: no redraft or dynasty value.
- "season": season-ending, out for the rest of the season. Out until next season.

Negated phrases ("not season-ending", "avoided a season-ending injury") and unrelated uses ("jersey retirement") don't
count. Anything the notes miss can be set by hand (availability override "season" / "retired").
"""

from __future__ import annotations

import re
from datetime import date

CAREER = [
    r"\bretir(?:e|es|ed|ing|ement)\b",
    r"\bstep(?:s|ping|ped)? away from (?:basketball|the nba|the game|playing)",
    r"\bwalk(?:s|ing|ed)? away from (?:basketball|the nba|the game)",
    r"\bend(?:s|ed)? (?:his|her) (?:nba )?career\b",
]
SEASON = [
    r"\bseason[- ]ending\b",
    r"\bout for the (?:rest of the |remainder of the )?season\b",
    r"\bmiss(?:es)? the (?:rest|remainder) of the (?:\d{4}-\d{2} )?season\b",
    r"\b(?:won't|will not) (?:return|play) (?:again )?this season\b",
    r"\bruled out for the (?:rest of the |remainder of the )?season\b",
    r"\bshut down for the (?:rest of the |remainder of the )?season\b",
]
NEGATION = re.compile(r"(?:\bnot\b|n't\b|\bno\b|\bavoid(?:s|ed)?\b|\bwithout\b|\brather than\b|\binstead of\b|\bruled out a\b)[^.]{0,30}$", re.I)
EXCLUDE = re.compile(r"\b(?:jersey|number) retirement|retired (?:jersey|number)|retirement ceremony", re.I)


def _hit(patterns: list[str], text: str) -> bool:
    for p in patterns:
        for m in re.finditer(p, text, re.I):
            if not NEGATION.search(text[max(0, m.start() - 40):m.start()]):
                return True
    return False


def classify(note: str | None) -> str | None:
    """'career', 'season' or None from an injury note."""
    if not note:
        return None
    text = EXCLUDE.sub(" ", note)
    if _hit(CAREER, text):
        return "career"
    if _hit(SEASON, text):
        return "season"
    return None


SUSPENDED = [r"\bsuspend(?:ed|s)\b", r"\bsuspension\b(?! (?:lifted|ends|is over))"]
WAIVED = [r"\bwaive(?:d|s)\b", r"\b(?:has been |was |were )?released\b(?! (?:a|an|the) (?:statement|video|song|album))"]
TRADED = [r"\btraded\b", r"\bacquire(?:d|s)\b", r"\bdeal (?:sends|sending)\b"]


def status_kind(text: str | None) -> str | None:
    """Kind of status news in a sentence: career | season | suspended | waived | traded | None (D62)."""
    if not text:
        return None
    k = classify(text)
    if k:
        return k
    t = EXCLUDE.sub(" ", text)
    # The end of a suspension isn't a suspension: "returns from suspension", "served", "lifted", "reinstated".
    t = re.sub(r"\b(?:return(?:s|ed|ing)?|back) from (?:a |his |her |the )?(?:\S+[- ]game )?suspension\b|\bserved (?:a |his |her |the )?(?:\S+[- ]game )?suspension\b"
               r"|\bsuspension (?:ended|ends|is over|was lifted|lifted)\b|\breinstated\b", " ", t, flags=re.I)
    for kind, pats in (("suspended", SUSPENDED), ("waived", WAIVED), ("traded", TRADED)):
        if _hit(pats, t):
            return kind
    return None


def season_over_date(season: str) -> date:
    """A return date that means "not this season" (July 1 after it ends; the app already shows July returns as
    'season')."""
    return date(int(season[:4]) + 1, 7, 1)
