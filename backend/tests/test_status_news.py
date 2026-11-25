"""D62: status news from ESPN articles and Locked On digests, flagged for a quick confirm."""

import json

from fh.ingest.status_news import flags_from_article, parse_news, scan_locked_on


def article(aid, headline, desc, athletes):
    return {"id": aid, "headline": headline, "description": desc, "published": "2026-11-06T22:00:00Z",
            "links": {"web": {"href": f"https://espn.com/a/{aid}"}},
            "categories": [{"type": "athlete", "athleteId": i, "description": n} for i, n in athletes]}


def test_news_flags_only_the_player_the_status_sentence_is_about():
    body = {"articles": [
        article("1", "Kristaps Porzingis stepping away from basketball", "Porzingis announced the decision on social media.", [(3102531, "Kristaps Porzingis")]),
        article("2", "Without Cade Cunningham, Pistons get 21 from Isaiah Joe", "Detroit beat Orlando.", [(1, "Cade Cunningham"), (2, "Isaiah Joe")]),
        article("3", "Heat waive guard; Smart suspended two games", "Marcus Smart was suspended two games. Miami waived Joe Smith.", [(5, "Marcus Smart"), (6, "Joe Smith")]),
    ]}
    found = {(aid, kind) for art in parse_news(body) for aid, kind, _ in flags_from_article(art)}
    assert ("3102531", "career") in found
    assert not any(aid in ("1", "2") for aid, _ in found)  # a recap mentioning a missing player isn't status news
    assert ("5", "suspended") in found and ("6", "waived") in found
    assert ("6", "suspended") not in found  # Smith isn't named in the suspension sentence


def test_locked_on_status_changes_and_takes(session, tmp_path, monkeypatch):
    from fh.db import Player, StatusFlag
    from sqlalchemy import select
    session.add(Player(player_id=1, full_name="Kristaps Porzingis", normalized_name="kristaps porzingis", status="active"))
    session.add(Player(player_id=2, full_name="Ariel Hukporti", normalized_name="ariel hukporti", status="active"))
    session.flush()
    d = tmp_path / "digests"
    d.mkdir()
    from datetime import date
    stem = date.today().strftime("%Y%m%d") + "_abc"
    (d / f"{stem}.json").write_text(json.dumps({
        "_title": "Ep", "_url": "https://youtu.be/x", "_upload_date": date.today().strftime("%Y%m%d"),
        "status_changes": [{"player": "Kristaps Porzingis", "kind": "retired", "detail": "Stepped away from basketball."}],
        "takes": [{"player": "Ariel Hukporti", "stance": "drop", "why": "A season-ending Achilles tear ends the stash."}]}))
    cfg = {"sentiment": {"digest_dir": str(d)}}
    assert scan_locked_on(session, cfg=cfg) == 2
    kinds = {(f.player_id, f.kind) for f in session.scalars(select(StatusFlag))}
    assert kinds == {(1, "career"), (2, "season")}
    assert scan_locked_on(session, cfg=cfg) == 0  # never flagged twice
