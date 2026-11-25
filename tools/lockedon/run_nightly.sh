#!/bin/zsh
# Launched by ~/Library/LaunchAgents/com.fantasyhoops.lockedon-ingest.plist every 3 hours (00:00, 03:00, … 21:00).
export PATH=/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin
ROOT="${0:A:h:h:h}"
LOG="$ROOT/backend/data/expert/locked_on/nightly.log"
mkdir -p "${LOG:h}"
[[ -f "$LOG" && $(stat -f%z "$LOG") -gt 2000000 ]] && mv "$LOG" "$LOG.1"
VENV="$HOME/.local/share/fh-expert/venv"
{ echo "=== $(date)"; "$VENV/bin/pip" install -q -U yt-dlp 2>&1 | tail -1   # YouTube breaks old yt-dlp often
  "$VENV/bin/python" -I "$ROOT/tools/lockedon/ingest.py" --days 1
  # One objective sentiment summary per player (only players whose takes changed are re-summarized).
  "$VENV/bin/python" -I "$ROOT/tools/lockedon/summarize.py"
  # Rankings served by the API pick up new takes on the next request; this refreshes the stored values too.
  (cd "$ROOT/backend" && .venv/bin/python -m fh.cli recompute | tail -c 300); } >> "$LOG" 2>&1
