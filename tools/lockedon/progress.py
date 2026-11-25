"""Show how far the Locked On ingest has got.   python3 tools/lockedon/progress.py

Reads status.json (written by ingest.py while it runs). For a run started before status.json existed, it
estimates from the log instead.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
from pathlib import Path

OUT = Path(__file__).resolve().parents[2] / "backend" / "data" / "expert" / "locked_on"
SPEED = 2.5   # minutes of audio transcribed per minute on this Mac (measured: 71 min in 28), used for ETAs
DIGEST_MIN = 1.0


def bar(frac: float, width: int = 30) -> str:
    n = round(max(0.0, min(1.0, frac)) * width)
    return "█" * n + "░" * (width - n) + f" {frac:5.1%}"


def alive(pid: int | None) -> bool:
    try:
        return bool(pid) and (os.kill(pid, 0) is None)
    except OSError:
        return False


def from_status(st: dict) -> None:
    q = st["queue"]
    done = set(st["finished"]) | set(st["failed"])
    total_min = sum(v["duration"] for v in q) / 60
    done_min = sum(v["duration"] for v in q if v["id"] in done) / 60
    cur = next((v for v in q if v["id"] == st.get("current")), None)
    cur_frac = 0.0
    if cur and st.get("stage") == "transcribing" and st.get("audio_sec"):
        cur_frac = st.get("position_sec", 0) / st["audio_sec"]
    elif cur and st.get("stage") == "digesting":
        cur_frac = 1.0
    done_min += cur_frac * (cur["duration"] / 60 if cur else 0)
    running = st["state"] == "running" and alive(st.get("pid"))
    print(f"Locked On ingest: {'running' if running else st['state'] if st['state'] == 'done' else 'stopped'}"
          f" · started {st['started'][11:16]} · updated {st['updated'][11:16]}")
    print(f"Episodes  {bar(len(done) / len(q) if q else 1)}  {len(done)}/{len(q)} done" + (f", {len(st['failed'])} failed" if st["failed"] else ""))
    print(f"Audio     {bar(done_min / total_min if total_min else 1)}  {done_min:.0f}/{total_min:.0f} min")
    if cur and running:
        print(f"Now: {st['stage']} \"{cur['title']}\" ({cur['duration'] // 60} min)" +
              (f" — {st.get('position_sec', 0) // 60}/{st.get('audio_sec', cur['duration']) // 60} min in" if st["stage"] == "transcribing" else ""))
        left = (total_min - done_min) / SPEED + DIGEST_MIN * (len(q) - len(done))
        print(f"ETA: ~{left / 60:.1f} h (around {(dt.datetime.now() + dt.timedelta(minutes=left)):%-I:%M %p})")


def from_log(log: Path) -> None:
    lines = [l for l in log.read_text(errors="replace").replace("\r", "\n").splitlines() if re.match(r"^20\d\d-", l)]
    total = next((int(m.group(1)) for l in lines if (m := re.search(r"; (\d+) to process", l))), None)
    trans = [l for l in lines if " transcribing " in l]
    finished = sum(1 for l in lines if " digesting " in l)  # digest is the last, ~1 min step
    print(f"Locked On backfill (estimated from {log.name})")
    if total is None:
        print("Still listing the channel's videos.")
        return
    print(f"Episodes  {bar(finished / total)}  ~{finished}/{total} done")
    if trans:
        last = trans[-1]
        start = dt.datetime.strptime(last[:19], "%Y-%m-%d %H:%M:%S")
        dur = int(re.search(r"\((\d+) min\)", last).group(1))
        el = (dt.datetime.now() - start).total_seconds() / 60
        title = last[20:].split(" ", 2)[2].rsplit(" (", 1)[0]
        print(f"Now: \"{title}\" ({dur} min audio) — {el:.0f} min in, ~{min(el * SPEED / dur, 0.99):.0%} transcribed (estimate)")


def main() -> None:
    sp = OUT / "status.json"
    if sp.exists():
        from_status(json.loads(sp.read_text()))
    elif (OUT / "backfill.log").exists():
        from_log(OUT / "backfill.log")
    else:
        print("No ingest has run yet.")
    if (OUT / "TAKES.md").exists():
        print(f"Takes so far: {OUT / 'TAKES.md'}")


if __name__ == "__main__":
    main()
