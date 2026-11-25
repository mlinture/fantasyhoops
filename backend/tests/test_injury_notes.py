"""D61: injury notes decide when a season or career is over, whatever placeholder return date the feed gives."""

import pytest

from fh.ingest.injury_notes import classify


@pytest.mark.parametrize("note,want", [
    ("Porzingis announced on his social media that he's stepping away from basketball.", "career"),
    ("Paul announced his retirement.", "career"),
    ("Hukporti has sustained a season-ending ruptured right Achilles tendon.", "season"),
    ("Embiid will miss the rest of the season after knee surgery.", "season"),
    ("Harris has been ruled out for the season.", "season"),
    ("The injury isn't expected to be season-ending.", None),
    ("Williams avoided a season-ending injury and is day-to-day.", None),
    ("Curry attended his jersey retirement ceremony.", None),
    ("Edwards will be re-evaluated in two weeks.", None),
    (None, None),
])
def test_injury_note_classifier(note, want):
    assert classify(note) == want
