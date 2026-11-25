"""Ingest new Locked On Fantasy Basketball videos: transcript + digest of player takes.

    python ingest.py --days 1      # nightly: videos uploaded since yesterday (plus anything missed)
    python ingest.py --days 7      # backfill a week

Runs in its own venv (~/.local/share/fh-expert/venv: yt-dlp, faster-whisper), not the backend's.
Output (gitignored) in backend/data/expert/locked_on/:
    transcripts/<date>_<id>.txt   raw Whisper transcript with a metadata header
    digests/<date>_<id>.json      structured takes extracted by `claude -p`
    digests/<date>_<id>.md        the same, readable
    TAKES.md                      last 14 days of takes grouped by player
    index.json                    processed videos (so reruns never redo work)
backend/fh/ingest/sentiment.py turns the takes into a small, capped nudge on ranking values (DECISIONS D39).
"""

from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

CHANNEL = "https://www.youtube.com/@LockedOnFantasyBasketball/videos"
ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "backend" / "data" / "expert" / "locked_on"
MODEL = os.environ.get("LOCKEDON_WHISPER_MODEL", "small.en")
CLAUDE = os.environ.get("CLAUDE_BIN", "/opt/homebrew/bin/claude")
SCAN_LIMIT = 40  # newest uploads to look at; the channel posts ~2 a day

# Public model download; an expired saved Hugging Face token would otherwise break it.
os.environ["HF_HUB_DISABLE_IMPLICIT_TOKEN"] = "1"
for k in ("HF_TOKEN", "HUGGING_FACE_HUB_TOKEN"):
    os.environ.pop(k, None)

import yt_dlp  # noqa: E402


def log(*a) -> None:
    print(dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), *a, flush=True)


YDL_BASE = {"quiet": True, "no_warnings": True, "js_runtimes": {"node": {}}}


def recent_videos(since: dt.date) -> list[dict]:
    """Newest-first uploads on or after `since` that have finished airing."""
    with yt_dlp.YoutubeDL({**YDL_BASE, "extract_flat": True, "playlistend": SCAN_LIMIT}) as y:
        entries = y.extract_info(CHANNEL, download=False).get("entries") or []
    found, older_streak = [], 0
    with yt_dlp.YoutubeDL({**YDL_BASE, "skip_download": True}) as y:
        for e in entries:
            try:
                info = y.extract_info(f"https://www.youtube.com/watch?v={e['id']}", download=False)
            except Exception as ex:  # members-only, removed, premiere not started
                log("skip", e.get("id"), type(ex).__name__, str(ex)[:120])
                continue
            day = dt.datetime.strptime(info["upload_date"], "%Y%m%d").date()
            if day < since:
                older_streak += 1
                if older_streak >= 3:  # list is newest-first; a few stragglers are allowed
                    break
                continue
            older_streak = 0
            if info.get("live_status") in ("is_upcoming", "is_live", "post_live"):
                log("not ready yet:", info["id"], info.get("live_status"))
                continue
            found.append({k: info.get(k) for k in ("id", "title", "upload_date", "timestamp", "duration", "webpage_url", "description")})
    return found


def download_audio(vid: str, work: Path) -> Path:
    opts = {**YDL_BASE, "format": "bestaudio[ext=m4a]/bestaudio", "outtmpl": str(work / "%(id)s.%(ext)s")}
    with yt_dlp.YoutubeDL(opts) as y:
        y.download([f"https://www.youtube.com/watch?v={vid}"])
    return next(work.glob(f"{vid}.*"))


_model = None
STATUS: dict = {}


def status(**kw) -> None:
    """status.json, read by tools/lockedon/progress.py."""
    STATUS.update(kw, updated=dt.datetime.now().isoformat(timespec="seconds"))
    (OUT / "status.json").write_text(json.dumps(STATUS, indent=2))


def transcribe(audio: Path) -> str:
    global _model
    from faster_whisper import WhisperModel
    if _model is None:
        _model = WhisperModel(MODEL, device="cpu", compute_type="int8", cpu_threads=os.cpu_count() or 4)
    segs, info = _model.transcribe(str(audio), language="en", vad_filter=True, beam_size=1)
    out, last = [], 0.0
    for sg in segs:
        out.append(sg.text.strip())
        if sg.end - last >= 30:
            last = sg.end
            status(position_sec=round(sg.end), audio_sec=round(info.duration))
    return "\n".join(out)


DIGEST_PROMPT = """You are reading an auto-generated (Whisper) transcript of a "Locked On Fantasy Basketball" episode.
Episode: "{title}" (uploaded {date}). The episode description is below the transcript.

Extract the hosts' actionable fantasy-basketball opinions. Return ONLY a JSON object, no prose, shaped:
{{
  "summary": "2-3 sentences on the episode's main points",
  "takes": [
    {{"player": "Full Name (fix obvious Whisper mishearings using your NBA knowledge)",
      "team": "3-letter abbreviation or null",
      "stance": "one of: add, drop, hold, buy_low, sell_high, stream, start, sit, avoid, injury_note, note",
      "conviction": "high | medium | low",
      "horizon": "today | this_week | rest_of_season | dynasty",
      "why": "one sentence in your own words, with the key numbers or reasons they gave",
      "name_uncertain": true/false}}
  ],
  "schedule_notes": ["team/schedule observations, e.g. 4-game weeks, light nights"],
  "status_changes": [
    {{"player": "Full Name", "kind": "one of: retired, season_over, suspended, waived, traded",
      "detail": "one sentence: what happened, as reported in the episode"}}
  ]
}}
Only include players the hosts actually give a view on (not ones merely named in a box-score readout). Paraphrase; don't quote at length.
status_changes: only definite news the hosts report (a retirement or stepping away, a season-ending injury, a suspension,
a release/waiver, a completed trade). Not rumors, not "could be traded", not short-term injuries. Empty list if none.

TRANSCRIPT:
{transcript}

DESCRIPTION:
{description}
"""


def digest(meta: dict, transcript: str) -> dict:
    prompt = DIGEST_PROMPT.format(title=meta["title"], date=meta["upload_date"], transcript=transcript,
                                  description=(meta.get("description") or "")[:3000])
    r = subprocess.run([CLAUDE, "-p", "--output-format", "json", "--model", "sonnet", "--tools", "",
                        "--no-session-persistence"],
                       input=prompt, capture_output=True, text=True, timeout=900)
    if r.returncode != 0:
        raise RuntimeError(f"claude -p failed: {r.stderr[:500] or r.stdout[:500]}")
    text = json.loads(r.stdout)["result"]
    m = re.search(r"\{.*\}", text, re.S)
    return json.loads(m.group(0))


def render_md(meta: dict, d: dict) -> str:
    day = dt.datetime.strptime(meta["upload_date"], "%Y%m%d").date()
    lines = [f"# {meta['title']}", "", f"{day:%a %b %-d, %Y} · {meta['webpage_url']}", "", d.get("summary", ""), "",
             "| Player | Stance | Conviction | Horizon | Why |", "|---|---|---|---|---|"]
    for t in d.get("takes", []):
        name = t["player"] + (" (?)" if t.get("name_uncertain") else "")
        lines.append(f"| {name} | {t['stance']} | {t.get('conviction','')} | {t.get('horizon','')} | {t.get('why','')} |")
    if d.get("schedule_notes"):
        lines += ["", "**Schedule notes**", *[f"- {n}" for n in d["schedule_notes"]]]
    return "\n".join(lines) + "\n"


def rebuild_takes(days: int = 14) -> None:
    cutoff = (dt.date.today() - dt.timedelta(days=days)).strftime("%Y%m%d")
    by_player: dict[str, list] = {}
    for f in sorted((OUT / "digests").glob("*.json"), reverse=True):
        day = f.name[:8]
        if day < cutoff:
            continue
        d = json.loads(f.read_text())
        for t in d.get("takes", []):
            by_player.setdefault(t["player"], []).append((day, t, d.get("_title", "")))
    out = [f"# Locked On Fantasy Basketball: takes by player (last {days} days)", "",
           f"Rebuilt {dt.datetime.now():%Y-%m-%d %H:%M}. Newest first. (?) = name may be misheard.", ""]
    for p in sorted(by_player, key=lambda p: (-len(by_player[p]), p)):
        out.append(f"## {p}")
        for day, t, title in by_player[p]:
            q = " (?)" if t.get("name_uncertain") else ""
            out.append(f"- {day[4:6]}/{day[6:]} **{t['stance']}**{q} ({t.get('conviction','')}, {t.get('horizon','')}): {t.get('why','')} — _{title}_")
        out.append("")
    (OUT / "TAKES.md").write_text("\n".join(out))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=1, help="look back this many days (nightly: 1)")
    args = ap.parse_args()
    for sub in ("transcripts", "digests"):
        (OUT / sub).mkdir(parents=True, exist_ok=True)

    lock = open(OUT / ".lock", "w")
    fcntl.flock(lock, fcntl.LOCK_EX)  # a nightly run waits for a running backfill, then mops up

    idx_path = OUT / "index.json"
    index = json.loads(idx_path.read_text()) if idx_path.exists() else {}
    # Nightly looks back one extra day so a late-night upload or a failed run is never lost, and further back to
    # the newest episode already processed (up to 14 days) if the Mac was off for a few nights.
    today = dt.date.today()
    since = today - dt.timedelta(days=args.days + (1 if args.days == 1 else 0))
    done = [v["upload_date"] for v in index.values() if v.get("status") == "done"]
    if args.days == 1 and done:
        newest = dt.datetime.strptime(max(done), "%Y%m%d").date()
        since = max(min(since, newest), today - dt.timedelta(days=14))
    vids = recent_videos(since)
    todo = [v for v in vids if index.get(v["id"], {}).get("status") != "done"]
    log(f"{len(vids)} uploads since {since}; {len(todo)} to process")
    STATUS.clear()
    status(state="running", started=dt.datetime.now().isoformat(timespec="seconds"), pid=os.getpid(),
           queue=[{"id": v["id"], "title": v["title"], "duration": v.get("duration") or 0} for v in reversed(todo)],
           finished=[], failed=[])

    failures = 0
    for v in reversed(todo):  # oldest first
        stem = f"{v['upload_date']}_{v['id']}"
        tpath, jpath = OUT / "transcripts" / f"{stem}.txt", OUT / "digests" / f"{stem}.json"
        try:
            if not tpath.exists():
                log("transcribing", v["id"], v["title"], f"({(v.get('duration') or 0) // 60} min)")
                status(current=v["id"], stage="transcribing", stage_started=dt.datetime.now().isoformat(timespec="seconds"), position_sec=0)
                with tempfile.TemporaryDirectory() as work:
                    text = transcribe(download_audio(v["id"], Path(work)))
                tpath.write_text(f"# {v['title']}\n# {v['webpage_url']}\n# uploaded {v['upload_date']}\n\n{text}\n")
            if not jpath.exists():
                log("digesting", v["id"])
                status(current=v["id"], stage="digesting", stage_started=dt.datetime.now().isoformat(timespec="seconds"))
                d = digest(v, tpath.read_text())
                d["_title"], d["_url"], d["_upload_date"] = v["title"], v["webpage_url"], v["upload_date"]
                jpath.write_text(json.dumps(d, indent=2))
                (OUT / "digests" / f"{stem}.md").write_text(render_md(v, d))
            index[v["id"]] = {"status": "done", "title": v["title"], "upload_date": v["upload_date"],
                              "processed_at": dt.datetime.now().isoformat(timespec="seconds")}
        except Exception as ex:
            failures += 1
            log("FAILED", v["id"], type(ex).__name__, str(ex)[:300])
            index[v["id"]] = {"status": "failed", "title": v["title"], "upload_date": v["upload_date"], "error": str(ex)[:300]}
        idx_path.write_text(json.dumps(index, indent=2))
        status(**{"finished" if index[v["id"]]["status"] == "done" else "failed": STATUS["failed" if index[v["id"]]["status"] != "done" else "finished"] + [v["id"]]})

    rebuild_takes()
    status(state="done", current=None, stage=None)
    log(f"done: {len(todo) - failures} processed, {failures} failed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
