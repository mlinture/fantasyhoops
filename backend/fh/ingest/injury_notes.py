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
from datetime import date, timedelta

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


# ---------------------------------------------------------------- game-day status from the note (D73)
# ESPN files most short injuries as "Day-To-Day" and keeps "Out" until a player is cleared, but the note usually says
# what happens in a named game: "is questionable for Sunday's game", "has been ruled out for Friday's game". Checked
# against games played Nov 23–28, 2026 (status at tip-off): Out 0 of 152 played (3 of 3 played when the note said
# probable for that game); day-to-day with a note for that game: probable 7/8, questionable 5/7, ruled out 0/2.

WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_GAME_OUT = re.compile(r"\b(?:ruled out|(?:is|are|will be|remains?) out|won't play|will not play|won't be available|"
                       r"will not be available|will miss|out for|sit(?:s|ting)? out|won't suit up|will not suit up)\b", re.I)
_DOUBTFUL = re.compile(r"\bdoubtful\b", re.I)
_QUESTIONABLE = re.compile(r"\bquestionable\b|\bgame-time decision\b", re.I)
_PROBABLE = re.compile(r"\bprobable\b|\b(?:expected|cleared|set|slated) to (?:play|return|suit up)\b|\bwill (?:play|return)\b|"
                       r"\bavailable\b", re.I)


def game_status(note: str | None, noted_on: date) -> tuple[date, str] | None:
    """The game the note talks about (the next date on/after `noted_on` with the weekday it names) and its status:
    out | doubtful | questionable | probable. None when the note names no game day or no status for it."""
    if not note:
        return None
    text = note.lower()
    m = re.search(r"\b(" + "|".join(WEEKDAYS) + r")(?:'s|’s)? (?:game|contest|matchup|tilt|road game|home game)", text)
    if not m:
        return None
    ahead = (WEEKDAYS.index(m.group(1)) - noted_on.weekday()) % 7
    if ahead > 3:  # "Friday's game" in a note from Saturday is last night's game, not next week's
        return None
    when = noted_on + timedelta(days=ahead)
    if _GAME_OUT.search(text):
        st = "out"
    elif _DOUBTFUL.search(text):
        st = "doubtful"
    elif _QUESTIONABLE.search(text):
        st = "questionable"
    elif _PROBABLE.search(text):
        st = "probable"
    else:
        return None
    return when, st
