"""One objective sentiment summary per player from his recent takes (DECISIONS D52).

    python summarize.py            # after ingest.py; only players whose takes changed are re-summarized

Reads the digests from the last WINDOW_DAYS days, groups takes by player and asks `claude -p` (Sonnet, no tools) for a
single objective sentence per player, plus his overall lean, conviction and horizon. The sentence describes the
player's situation and the consensus call. It never names a host, show or episode, and isn't a list of quotes.
Output: backend/data/expert/locked_on/summaries.json, keyed by player name, each with a hash of the takes it was built
from (so unchanged players are never sent again). Stdlib only: runs from any Python.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "backend" / "data" / "expert" / "locked_on"
CLAUDE = os.environ.get("CLAUDE_BIN", "/opt/homebrew/bin/claude")
WINDOW_DAYS = 14  # matches [sentiment].window_days
BATCH = 30

PROMPT = """You summarize recent fantasy basketball analysis about NBA players for a rankings app.

For EACH player below you get his recent takes (date, stance, conviction, horizon, reasoning), newest first. Write:
- "summary": EXACTLY ONE objective sentence (at most 35 words, a single period at the end) on his current fantasy outlook: the concrete facts behind it
  (role, minutes, usage, shooting luck, injuries, teammates, schedule) and the consensus call. Third person, neutral,
  present tense. Weigh newer takes more. If takes disagree, say what the disagreement is about.
  NEVER mention a host, analyst, podcast, show, episode, "experts", "Locked On", or anyone's name other than NBA
  players and coaches. Don't quote. Don't list takes. No hedging filler.
  NO pronouns for people (he, him, his, she, her): refer to the player by last name. Keep it short and plain.
- "lean": "positive", "negative" or "mixed" (his fantasy value from here vs. his current standing).
- "conviction": "high", "medium" or "low" (how strong and consistent the calls are overall).
- "horizon": "today", "this_week", "rest_of_season" or "dynasty" (what the calls are mostly about).

Return ONLY a JSON object: {{"<player name exactly as given>": {{"summary": "...", "lean": "...", "conviction": "...", "horizon": "..."}}, ...}}

PLAYERS:
{players}
"""


def recent_takes() -> dict[str, list[dict]]:
    cutoff = (dt.date.today() - dt.timedelta(days=WINDOW_DAYS)).strftime("%Y%m%d")
    by: dict[str, list[dict]] = {}
    for f in sorted((OUT / "digests").glob("*.json"), reverse=True):
        if f.name[:8] < cutoff:
            continue
        d = json.loads(f.read_text())
        for t in d.get("takes") or []:
            if t.get("player"):
                by.setdefault(t["player"], []).append({"date": f.name[:8], **{k: t.get(k) for k in ("stance", "conviction", "horizon", "why")}})
    return by


PROMPT_VERSION = 2  # bump when the prompt changes: every player is re-summarized once


def takes_hash(takes: list[dict]) -> str:
    return hashlib.sha1((str(PROMPT_VERSION) + json.dumps(takes, sort_keys=True)).encode()).hexdigest()[:16]


def ask(batch: dict[str, list[dict]]) -> dict[str, dict]:
    lines = []
    for name, takes in batch.items():
        lines.append(f"## {name}")
        lines += [f"- {t['date'][4:6]}/{t['date'][6:]} {t['stance']} ({t['conviction']}, {t['horizon']}): {t['why']}" for t in takes]
    r = subprocess.run([CLAUDE, "-p", "--output-format", "json", "--model", "sonnet", "--tools", "", "--no-session-persistence"],
                       input=PROMPT.format(players="\n".join(lines)), capture_output=True, text=True, timeout=900)
    if r.returncode != 0:
        raise RuntimeError(f"claude -p failed: {r.stderr[:500] or r.stdout[:500]}")
    text = json.loads(r.stdout)["result"]
    m = re.search(r"\{.*\}", text, re.S)
    return json.loads(m.group(0)) if m else {}


REWRITE = """Rewrite each sentence below so it uses NO pronouns for people (he, him, his, she, her): use the player's last
name instead, or restructure. Keep every fact, keep it one sentence. Return ONLY a JSON object {{"<name>": "<sentence>", ...}}.

{items}
"""

PRONOUN = re.compile(r"\b(he's|she's|he|him|his|she|her)\b", re.I)


def last_name(name: str) -> str:
    parts = [x for x in name.replace("(?)", "").split() if x.rstrip(".") not in ("Jr", "Sr", "II", "III", "IV")]
    return parts[-1] if parts else name


def depronoun(name: str, text: str) -> str:
    """Last resort: swap any pronoun left for the player's last name."""
    ln = last_name(name)

    def sub(m: re.Match) -> str:
        w = m.group(0).lower()
        out = f"{ln}'s" if w in ("his", "her") else f"{ln} is" if w in ("he's", "she's") else ln
        return out
    return PRONOUN.sub(sub, text)


def rewrite(batch: dict[str, str]) -> dict[str, str]:
    r = subprocess.run([CLAUDE, "-p", "--output-format", "json", "--model", "sonnet", "--tools", "", "--no-session-persistence"],
                       input=REWRITE.format(items="\n".join(f"{n}: {t}" for n, t in batch.items())),
                       capture_output=True, text=True, timeout=900)
    if r.returncode != 0:
        return {}
    m = re.search(r"\{.*\}", json.loads(r.stdout)["result"], re.S)
    return json.loads(m.group(0)) if m else {}


BANNED = re.compile(r"\b(host|hosts|podcast|episode|show|locked on|analyst|experts?|josh|dan|he says|they say|he|him|his|she|her|he's|she's)\b", re.I)


def main() -> int:
    path = OUT / "summaries.json"
    old = json.loads(path.read_text()) if path.exists() else {}
    by = recent_takes()
    out, todo = {}, {}
    for name, takes in by.items():
        h = takes_hash(takes)
        if old.get(name, {}).get("hash") == h:
            out[name] = old[name]
        else:
            todo[name] = takes
    names = list(todo)
    failed = 0
    for i in range(0, len(names), BATCH):
        batch = {n: todo[n] for n in names[i:i + BATCH]}
        try:
            res = ask(batch)
        except Exception as ex:  # noqa: BLE001 - keep going; the app falls back to a computed summary
            failed += len(batch)
            print("summary batch failed:", type(ex).__name__, str(ex)[:300], file=sys.stderr)
            continue
        # Pronouns: one rewrite round, then a plain substitution. Anything else banned (hosts, shows) is dropped.
        fix = {n: r["summary"] for n, r in res.items() if n in batch and isinstance(r, dict) and r.get("summary") and PRONOUN.search(r["summary"])}
        if fix:
            try:
                for n, t in rewrite(fix).items():
                    if n in fix and isinstance(t, str) and t.strip():
                        res[n]["summary"] = t
            except Exception as ex:  # noqa: BLE001
                print("rewrite failed:", type(ex).__name__, str(ex)[:200], file=sys.stderr)
            for n in fix:
                res[n]["summary"] = depronoun(n, res[n]["summary"])
        for n, takes in batch.items():
            r = res.get(n)
            if not r or not r.get("summary") or BANNED.search(r["summary"]):
                failed += 1
                continue
            text = r["summary"].strip()
            first = re.split(r"(?<=[.!?])\s+(?=[A-Z])", text)[0]  # one statement, even if the model wrote two
            out[n] = {"summary": first, "lean": r.get("lean"), "conviction": r.get("conviction"),
                      "horizon": r.get("horizon"), "hash": takes_hash(takes), "takes": len(takes),
                      "from": min(t["date"] for t in takes), "to": max(t["date"] for t in takes),
                      "updated": dt.datetime.now().isoformat(timespec="seconds")}
    path.write_text(json.dumps(out, indent=2))
    print(f"summaries: {len(out)} players ({len(todo) - failed} new/updated, {failed} failed)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
