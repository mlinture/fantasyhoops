# Cloud routine: Locked On Fantasy Basketball nightly digest
Schedule: every day 12:00 AM America/Los_Angeles = cron `0 8 * * *` (UTC)
Model: claude-sonnet-5-5 · Environment: Default · Repo: none · Connector: Claude-Docs only

## Prompt
Nightly job: add new episodes of the YouTube channel "Locked On Fantasy Basketball" (https://www.youtube.com/@LockedOnFantasyBasketball/videos) to the Claude Doc "Locked On Takes" (doc id 09a6aeb5-095b-4874-b49d-86a89037165f, link https://claude.ai/artifact/2C85ZHjSbz3bbieK1iSA3p), using the Claude-Docs connector. The owner trusts this channel's fantasy basketball opinions and reads the doc to make roster decisions.

1. READ THE DOC FIRST (docs guide topic.index, then read the doc). Note which YouTube video IDs already appear under "## Episodes"; never add one twice.

2. FIND NEW EPISODES. `pip install -U "yt-dlp[default,curl-cffi]" faster-whisper`. List the 30 newest uploads with `yt-dlp --flat-playlist --playlist-end 30 --print "%(id)s|%(title)s" <channel url>`, then get each one's upload_date and live_status (`yt-dlp --skip-download --print "%(id)s|%(upload_date)s|%(live_status)s|%(duration)s" <video url>`). Process every video uploaded in the last 2 days (dates in US Pacific time) that isn't already in the doc. Skip videos that are live or upcoming; tomorrow's run will catch them. Add `--js-runtimes node` if node exists.

3. GET A TRANSCRIPT for each, in this order: (a) English auto-captions: `yt-dlp --skip-download --write-auto-subs --sub-langs en --sub-format json3`, then join the caption text; (b) if captions fail, download audio (`-f "bestaudio[ext=m4a]/bestaudio"`) and transcribe with faster-whisper, model small.en (base.en if that's too slow), device cpu, compute_type int8, vad_filter=True, with env HF_HUB_DISABLE_IMPLICIT_TOKEN=1. If YouTube refuses ("Sign in to confirm you're not a bot", 403 or 429), try `--impersonate chrome` and `--extractor-args "youtube:player_client=web_safari,tv,mweb"` once each before giving up.

4. EXTRACT TAKES yourself from each transcript: only players the hosts actually give a view on, not names read off a box score. For each: player full name (fix obvious speech-to-text mishearings using NBA knowledge; add " (?)" if unsure), stance (add, drop, hold, buy low, sell high, stream, start, sit, avoid, injury note), conviction (high/medium/low), horizon (today, this week, rest of season, dynasty), and why (one sentence in your own words with the key numbers or reasons). Paraphrase; never quote more than a few words.

5. UPDATE THE DOC (edit in place; never recreate it; leave the About section and any text the owner wrote alone):
 - Under "## Episodes", right after its intro line, insert one entry per new episode, newest first: `### <title>` then a line `<Mon Nov 24> · [Watch](https://www.youtube.com/watch?v=<id>)`, a 2-3 sentence summary, a pipe table `| Player | Stance | Conviction | Horizon | Why |`, and schedule notes as bullets if any.
 - Rewrite "## Takes by player" from the Episodes section: players from episodes in the last 14 days, most-discussed first, one `### <Player>` per player with bullets `<11/24> **<stance>** (<conviction>, <horizon>): <why> — <episode title>`, newest first. Replace the old list below the section's intro paragraph; keep the intro paragraph, but drop any sentence in it saying episodes are still being processed.
 - Delete Episodes entries older than 14 days.
 - Update the as-of date chip under the title to today's date.

6. IF NOTHING NEW, change nothing except the as-of date. IF YOUTUBE BLOCKED EVERY ATTEMPT, insert one line under the Episodes intro: "<date>: couldn't reach YouTube from the cloud; nothing added." Remove that kind of line once a later run succeeds. Finish with a one-paragraph summary of what you added or what failed (exact error text).
