# Decisions

Deviations from, and interpretations of, `fantasy-basketball-agent-brief.md`. Newest at the bottom of each section.

Standing instruction from the project owner (2026-11-22): **where the brief and already-implemented
statistics/logic disagree, keep what the app already does for now**; otherwise use judgment.

---

## Data sources

### D1. stats.nba.com and cdn.nba.com are unreachable from the dev machine → ESPN is the primary stats source
- **Tested 2026-11-22 from the development machine (macOS, residential network)**, not a deployment environment, because no deployment target exists yet (open question 4).
  - `stats.nba.com/stats/commonallplayers`: **timed out after 20 s** (the known IP blocking).
  - `cdn.nba.com/static/json/liveData/scoreboard/todaysScoreboard_00.json`: **HTTP 403**.
  - A retry with NBA.com-style browser headers was not attempted further (blocked by the local permission policy; we also don't want to impersonate a browser).
  - ESPN site API: 200 in ~0.2 s. Basketball Reference: 200.
- Following §2.2 ("if it's blocked, use the CDN plus ESPN, and flag it"): both NBA.com routes are blocked, so **ESPN is primary** for players, schedule, box scores and injuries (`config/engine.toml: sources.primary_stats = "espn"`).
- `NbaApiSource` is **not implemented yet**. We couldn't record real fixtures for it, and the brief requires adapter tests on recorded fixtures. Re-test from the deployment environment once one is chosen; if reachable, implement it behind the same `StatsSource` protocol and flip `primary_stats`.
- Consequence for the Phase 1 acceptance item "98% auto-mapped across NBA.com and ESPN": measured instead across **ESPN ↔ Basketball Reference** (the two sources we use). See D4.
- Flagged to the owner. **If NBA.com stays blocked in deployment, BALLDONTLIE (~$9.99/mo) is the cheapest stable fallback — needs owner approval (§2.2).**

### D2. Official NBA injury report PDFs: deferred; ESPN injuries used
- The parsers the brief names (`nbainjuries`, `nba-injury-report`) depend on PDF table extraction (tabula → a Java runtime). Not installed here; not worth adding before deployment is decided.
- `EspnInjurySource` covers injuries now; every snapshot is stored (`injury_reports`), and the manual override endpoint covers late scratches (§2.2).
- To do: `NbaInjuryReportSource` behind `InjurySource`, reconciling with ESPN.

### D3. Raw payloads are stored gzip-compressed
- §2.4 says store every response as-is. We store the exact bytes, gzipped (`raw_payloads.body_gz`). A daily team-schedule sync is ~27 MB uncompressed; gzip cuts it ~10×.

### D4. Player identity: ESPN creates players; Basketball Reference is matched by name + age (+ team)
- ESPN is the first source we ingest, so its rosters create `players` rows (ESPN id mapped at confidence 1.0).
- Basketball Reference season pages give **age as of Feb 1**, not a birthdate. We compute each ESPN player's age on Feb 1 from their birthdate and require an exact match — equivalent to a birthdate check at season granularity. Name + age + same team → 1.0; name + age, different team (traded) → 0.95 (auto-mapped); anything else → `id_map_review`. Never name alone (§4).
- Fantasy positions: ESPN only labels G/F/C. Players matched to Basketball Reference use its PG/SG/SF/PF/C; unmatched players (mostly rookies) get G→PG/SG, F→SF/PF, C→C. Real multi-position eligibility comes with league import (open question 5).
- Box-score players not on any current roster (e.g. waived) are created from their ESPN id alone. That's same-source, not a cross-source merge.

## Projections (§5.2)

### D5. Percentages shrink by attempts; makes are derived
- FGA/FTA are projected per minute like other counting stats; FG%/FT% are blended with K measured in **attempts** (`k_attempts`, FT% 1000 as the brief suggests); makes = attempts × projected %. This keeps makes, attempts and % consistent.

### D6. Players with no prior season
- Shrunk toward a pool baseline: per-minute rates of all prior-season players with ≥ 500 minutes, and 14 projected minutes (both in config). The brief suggests a position/draft-slot baseline; we don't have draft data yet.

### D7. "Out" uses ESPN's projected return date
- ESPN's injury feed carries a projected return date (`details.returnDate`) for every injured player (104 of 104 on 2026-11-23, Out and Day-To-Day alike). It's parsed, stored on `player_availability` and every `injury_reports` snapshot, and drives everything downstream:
  - **Projections:** an Out player misses every team game scheduled before his return date (counted from the real schedule), then is back at his healthy availability rate.
  - **Lineups and team strength:** he can't start on those days, in every projected week.
  - **Values:** the Out penalty scales with the share of remaining team games missed (Balanced/Durability; Per-Game still ignores injuries). Back in two games ≈ no penalty; out for the season ≈ zero in redraft (`out_redraft_season`), the source's dynasty penalty in dynasty.
  - **Events:** a changed return date (same status) is an INJURY_STATUS_CHANGED event, so projections refresh.
- Without a return date (another source, or a manual override): the original fallback, the next `out_default_games_missed` (5) games and the original flat penalty.
- Caveat: games still TBD on the NBA schedule (e.g. NBA Cup games in early December) can't be counted until they're scheduled; the daily schedule sync adds them.
- Questionable/Doubtful/Probable/Day-to-day still apply to the next game only. Value-history checkpoints assume everyone was healthy (no injury history before collection started).

## Valuation (§5.3–5.6)

### D8. Kept from the original app (owner's instruction)
- Category z-scores: volume-weighted FG%/FT% impact, TO negated — same as the brief.
- **Value sources** (Balanced / Per-Game / Durability) and their availability multipliers, the **12–100 display scale**, the **dynasty age curve + youth bonus**, and the **tier rule** (gap > 3.2 or 8 per tier). All moved to `config/engine.toml`.
- The per-game ranking sorts by the 12–100 display value, as before.
- Trade math (stud-weighted `100·(v/100)^1.7`) stays in the frontend **until Phase 4**, which replaces it with the brief's roster-delta evaluation (§7.1). It uses engine-produced values; it doesn't compute player value.

### D9. Added from the brief
- Inputs are rest-of-season **projections**, not raw season averages.
- Z-score means/SDs come from an **iterated top-N pool** (N = teams × roster spots = 156), not every player in the database. (The old app's "pool" was its 90-player sample list; with ~550 real players, averaging over everyone would make every rotation player look elite.)
- **Replacement level** = player #N+1; **VORP** per game and rest-of-season; rest-of-season ranking sorts by VORP total (redraft) and is shown via the new "Per game / Rest of season" toggle.

### D10. Bug fix: missing games could raise a player's value
- The original app multiplied the production score by an availability factor < 1. In category leagues a below-average player's score is negative, so missing games pushed it *toward zero*, i.e. **up**. Now scores are shifted so the worst ranked player is 0 before the availability factor (`valuation.py`, test `test_missing_games_never_raises_a_below_average_players_value`). Players above that floor are ranked exactly as before when availability is 1.

### D11. Value sources apply to per-game values only
- Rest-of-season totals already multiply by expected games (which carry injury and availability), so applying a source's availability multiplier again would double-count. The header switch says so in rest-of-season mode.

### D12. Value trends are real history, not generated
- The old app drew sample trend lines from a seeded random walk. Now `nightly_recompute` builds weekly "as of" projection runs (`kind = checkpoint`) from the game logs that existed on each date, and the API values them under the same settings. The trend sparkline and the 30-day change come from those. Early in the season there are only a few points.

## Platform

### D13. Python backend + existing React frontend
- Backend per §1: Python 3.11, FastAPI, SQLAlchemy, APScheduler, pytest. **SQLite for development** (no Postgres installed here); the schema avoids SQLite-only features so `DATABASE_URL=postgresql://…` works.
- Arrays/jsonb are JSON columns for SQLite compatibility.
- The existing Vite/React app is the frontend; it now reads everything from `/api/*` and no longer computes values (`src/lib/values.ts` holds only types and display helpers).
- Admin endpoints have **no authentication yet** and the API binds to 127.0.0.1. Add auth (via an established library, §8 `users`) before any deployment.

### D14. Sample league is still a sample
- `/api/sample-league` drafts a 4-team league from the default rankings so My Team and the trade Roster Impact work. Real leagues, rosters and import are Phase 3 / open question 5.

## Phase 3: leagues, rosters and team strength

### D15. Leagues are created in the app; platform import is a separate project
- Open question 5 isn't answered yet. The brief calls import "a separate integration project", so Phase 3 builds in-app leagues (`POST /api/leagues`, roster add/drop). ESPN import (the owner's main platform) comes next as its own piece and will create leagues through the same tables.
- With no accounts yet, "your team" is remembered per browser (localStorage), not stored on `fantasy_teams.owner_user_id`.

### D16. The sample league is drafted with hindsight and scored from real box scores
- `fh.cli sample-league`: 12 teams, a 13-round snake draft by the league's own values as of today, rosters treated as held since opening night. Completed weeks are then scored from real box scores. It's a demo league: real records, all-play and playoff odds, but the draft used today's knowledge. Labelled in the UI.
- No transactions are simulated, so injured teams stay short-handed (e.g. a team with six players Out projects far fewer starts).

### D17. Completed weeks use an auto-lineup
- There are no recorded daily lineups yet (no lineup-setting UI). A completed week is scored from the lineup an auto-manager would have set each day: the optimizer, choosing from players with a game that day by current projected value, **without** knowing who would sit. A started player who didn't play scores nothing.
- The current week combines real stats for days already played with projections for the rest.

### D18. Lineup optimizer
- Exact daily assignment (Hungarian algorithm, `scipy.optimize.linear_sum_assignment`) instead of the brief's acceptable greedy fallback. Filling a slot always beats leaving it empty; among full lineups, the highest expected value (value × P(plays)) wins.
- Weekly games limit is applied day by day in order: once the cap would be exceeded, the day's best starters are kept until it's reached. A forward-looking optimizer (saving starts for better days) is a later refinement.
- Questionable/doubtful players count as fractional expected starts.

### D19. Variance model for head-to-head odds
- Each player's game-to-game SD per stat comes from this season's logs, shrunk toward the pool's median coefficient of variation (`[variance]` in config). Players without a stored SD fall back to a CV of 0.6, so a projection is never treated as certain.
- FG%/FT% use binomial shooting noise: Σ attempts·p(1−p) / (Σ attempts)². A/TO uses the delta method.
- Categories are treated as independent (e.g. PTS and FGM aren't correlated). That's a simplification. A covariance model would need more data and is a Phase 6 candidate.

### D20. Season-long strength uncertainty in the playoff simulation (not in the brief)
- Sampling only week-to-week noise made odds near-certain by week 6 (five teams at 100%, two at 0% with 16 weeks left), because each team's projected strength was treated as exactly known. Each simulation now also draws one shock per team per category for the whole season (`strength_sd_*` in config, ~7% of the weekly mean; 0.8 pp for percentages). That correlates a team's weeks the way injuries, role changes and projection misses do. To be calibrated by backtest in Phase 6.

### D21. Matchup format and tiebreakers
- The brief's `categories_h2h` doesn't say how a week counts. Added `matchup_format`: `each_category` (every category is a W/L/T, ESPN's H2H Each Category) or `most_categories` (one W/L per week).
- Standings in the simulation: win %, then points-for (points leagues) or categories won (most-categories), then random. Real leagues' tiebreakers vary; add per-league tiebreak settings when importing leagues.

### D22. Power rankings
- Weights (record 0.25, all-play 0.35, projected 0.40) are in config and shown in the UI. Record and all-play weights ramp up linearly until mid-season (with no completed weeks, projection is 100% of the score); projected strength takes the remainder.
- Projected strength = average expected share of categories (or win probability) against every other team over all remaining weeks.

### D23. Roto support is basic
- Roto leagues get projected end-of-season roto points (real stats so far + projections) as their strength. No standings simulation yet.

## Phase 4: trades

### D24. The league model moved into the engine
- `engine/model.py` holds a league as pure data (rosters, players' projections, schedule, records) plus lineups, weekly projections, league strength and simulations. Team strength, power rankings and trade evaluation all run on it, so a trade is judged by exactly the same machinery as the standings (brief: one engine). `ingest/leagues.py` only builds it from the database and stores results.
- While doing this, a real bug surfaced and was fixed: an Out player's "misses the next 5 games" window was counted from the start of *every projected week*, so Out effectively meant out for the season in team projections. It now counts from the projection date (regression test added).

### D25. Trade evaluation details
- Over the roster limit after a trade: drop the lowest-value players, unless the trade names its own drops. Under the limit: add the best free agents, and a player another team drops in the same trade is eligible (he's on waivers).
- Before/after playoff odds use the same random seed (common random numbers), so the difference reflects the trade rather than simulation noise. 2,000 sims per side (`trade_sims`).
- A team's punted categories are its declared ones, or, if none are declared, categories it wins < 20% of the time against the league (`punt_detect_p_win`). They're excluded from that team's own gain, not from the standings.
- Value-gap flag: a side sending more players than it receives is credited one replacement-level player per freed roster spot, otherwise every 2-for-1 would be flagged. Flags only route a trade to review; they never veto it.

### D26. Trade suggestions: a linearized shortlist, then full evaluation
- Exhaustively evaluating every 1-for-1 / 2-for-1 / 1-for-2 / 2-for-2 with every team (~15,000 candidates) would take minutes. Stage 1 scores all candidates with a first-order version of the team model: each category's slope of weekly win share (from the same normal model) × the stats a player adds per week on that team (his schedule × availability × the team's start rate). Stage 2 runs the full evaluation on ~33 candidates spread across partners and keeps only trades where both teams gain (brief: both deltas positive), fairest first. ~2 s per team, cached per projection run and roster state.
- The stage-1 proxy is weak (it ignores positions and roster-slot effects), so the search may miss some good trades. Everything it shows is confirmed by the full evaluation. Improving the proxy is a refinement.

### D27. Workflow without accounts
- No users yet: actions take an `actor_team_id`, and the commissioner is a team (`commissioner_team_id` setting). **Add real authentication before deploying**; until then anyone who can reach the API can act for any team.
- Offers expire after `trade_offer_hours` (48). The deadline blocks proposing and accepting; a trade accepted before the deadline may still process during its review period.
- Commissioner mode: the commissioner approves (processes now) or vetoes; with no action, the trade processes when the review period ends. League vote: uninvolved teams vote; reaching `veto_share` of them vetoes immediately, otherwise it processes at the end of review.
- Locks: a player whose NBA game has started today can't move; the trade is deferred (stays ACCEPTED) and the scheduler retries it.
- Atomicity: processing is one transaction: compare-and-set on the trade's status, then conditional roster UPDATEs that must each hit exactly one row, then invalidation of other open trades with the same players. SQLite lock contention is retried. Tested with two threads processing trades that share a player: exactly one succeeds.

## Phase 5: freshness and live

### D28. Fallback source = ESPN's CDN host
- NBA.com is blocked (D1), so the live fallback is `cdn.espn.com` (same data family, different host and wrapper). It guards against an ESPN site-API outage, not against ESPN data being wrong. Its scoreboard ignores the date parameter and always serves the current day, which is all live polling needs.
- Reconciliation compares stored lines with the CDN's after games end and logs differences; the stored line stays authoritative. With NBA.com available, it would compare against the official line instead.

### D29. Event-driven recompute is a full re-projection
- GAME_FINAL and INJURY_STATUS_CHANGED events are debounced (quiet for 60 s, never more than 4 min) and then trigger one full recompute: projections → values → every league's strength. A full run takes a few seconds at this scale, so per-player partial recomputes aren't worth the complexity; it's idempotent. Trade evaluations and suggestions are cached per projection run, so a new run invalidates them.
- Live matchups show real totals (completed days + today's live/final box scores for the auto-lineup) alongside projected finals. The live fantasy score isn't stored; it's computed on request.

## Phase 6: backtesting

### D30. Tuned on 2025-26, validated on held-out dates
- `python -m fh.cli backtest` projects 2025-26 from data before each cutoff (prior = 2024-25 totals) and compares with what players averaged afterwards. Grid search on Dec 1 / Jan 1; validation on Feb 1 / Feb 20 (never used for tuning). Adopted: K constants ×0.5, recent window 10 games, and a separate minutes recency weight (α 0.4). Held-out normalized error 0.597 vs 0.647 (season-to-date) and 0.762 (last 10); the blend wins in every category on both held-out dates. Details in BACKTEST.md.
- Not tunable yet: injury availability probabilities (no historical injury snapshots) and the playoff simulation's strength uncertainty (no historical fantasy leagues).

## Phase 7: paid sources

### D31. Plumbing only; no vendor configured
- `sources/registry.py` makes the source for each job a config setting (`primary_stats`, `live_primary`, `live_fallback`, `injuries`). A paid vendor is one adapter class + one registry entry + an API key in the environment. None was signed up for: the brief requires the owner's approval, and an adapter can't be built against recorded fixtures without a key.

## After the phases

### D32. The sample league follows the viewer's scoring
- The sample league is a demo, so it uses whatever scoring you set on the League page (points or categories); leagues with their own settings keep them. Every league endpoint takes the viewer's `scoring` / `cats` / `weights`; they're applied only when `is_sample`.
- Completed weeks now store each team's raw weekly totals (`all_totals`), so records, all-play and points-for are re-scored under any settings. Power rankings in a scoring other than the stored one are computed on request (2,000 simulated seasons) and cached.

### D33. Showing how values are calculated
- Rankings rows carry each player's real season averages (and season z-scores, same pool method), next to the projection the value uses. `GET /api/players/{id}/value-breakdown` returns every intermediate number, and the player page's "How the value works" section shows them: inputs and blend weights → per-game score → availability or expected games → the 12–100 scale (and the dynasty age step).

### D34. Scheduled refresh runs inside the API
`fh.cli serve` starts the APScheduler jobs in a background thread (engine.toml `[schedule]`): full refresh at 23:00 ET, a catch-up refresh + recompute at 03:00 for West Coast games, and a 15-minute poll for finals and injury changes (their events drive the debounced incremental recompute). One process is simpler to keep running locally. With more than one API worker, set `run_with_api = false` and run `fh.cli scheduler` once, or jobs would run twice.

### D35. Trade calculator what-ifs
Either side can add any player. One who isn't on the team sending him is assumed onto that team (taken off his real team or out of free agency) before the trade is judged, and both the before and after projections use that roster, so the comparison stays like for like. Such trades are labelled what-if and can't be proposed. (Superseded in part by D36: the bar and balance suggestions now use the engine, not summed values.)

### D36. One trade verdict
The calculator's bar, headline and verdict all come from the engine's per-team change in projected weekly win chances; the earlier summed-value bar could disagree with it and was removed. "Balance" suggestions re-evaluate the trade with each of the winning team's top players added and keep those that shrink the gap.

### D37. ESPN league sync
`POST /api/leagues/import/espn` reads settings, teams, rosters, schedule and results from ESPN's fantasy API (views mSettings, mTeam, mRoster, mMatchupScore, mStatus). Private leagues need the owner's `espn_s2` and `SWID` cookies (ESPN has no OAuth for fantasy). They're stored server-side in `leagues.external.auth` for nightly re-sync and are never returned by the API. Weeks follow ESPN's matchup periods (scoring period = day, anchored on today's period). Results and records come from ESPN, not our box-score scoring; standings use ESPN's records and seeds. Unrecognised stats are reported, not guessed; players we can't match by ESPN id are skipped and counted. Trades for synced leagues are analysis only (no proposals here).

### D38. Waiver advice
Each candidate (top free agents, ESPN's most-added, and players behind injured rotation teammates) is tested by re-optimizing your week with him in place of each drop candidate: the bottom three by value plus anyone Out more than three weeks. Pickups are ranked by rest-of-season value over the drop plus bounded signal bonuses: minutes trend over the last 5 games, minutes freed by Out or Doubtful teammates at his positions, ESPN-wide % owned change (crowd sentiment), and a penalty for being Out. Streamers are ranked by this week's projected gain (fantasy points, or categories won against this week's opponent).

### D39. Expert sentiment (Locked On Fantasy Basketball takes) nudges rankings and, slightly, trades
The owner values the Locked On Fantasy Basketball YouTube channel and asked for its takes to affect rankings somewhat, without dominating them.
- **Ingest.** `tools/lockedon/ingest.py` runs every 3 hours (00:00, 03:00, … 21:00 local) from a launchd agent (`~/Library/LaunchAgents/com.fantasyhoops.lockedon-ingest.plist`), separate from the API scheduler. It downloads each new episode's audio and transcribes it with faster-whisper `small.en`, because YouTube captions return HTTP 429 from this machine. Then `claude -p` (Sonnet, no tools) extracts each player take as JSON: stance, conviction, horizon and reason. Output goes to the gitignored `backend/data/expert/locked_on/`. A night missed while the Mac was off is caught up the next time it runs, up to 14 days back. The job then runs `fh.cli recompute`.
- **Score.** `fh/ingest/sentiment.py` turns each take into a signed weight: stance direction × conviction × horizon × recency (half-life 3 days, window 14 days, because the owner cares most about the latest takes). A take whose player name may be misheard counts half. A take is matched to a player only on a unique exact normalized name. Each player's weights are summed and squashed by tanh into −1..+1, separately for redraft and dynasty, which weigh horizons differently. Takes dated after the as-of date are ignored, so backtests can't see the future.
- **Effect on rankings.** `value_players` adds score × `[sentiment].max_points` (4 points, about one tier at `tier_gap` 3.2) to the 12–100 display values after scaling. That moves rankings, tiers and the waiver pickup order, which ranks on display value. The player page's "How this value is calculated" has a step called "Sentiment" that shows the nudge and the takes behind it. The app never names the source.
- **Effect on trades (slight).** Trade evaluation runs on `sentiment_view(m)`. Each player's projected per-game production is tilted by `[sentiment].trade_production_pct` × his score (±3% at ±1), and before and after use the same tilt. So the tilt only matters for players who change teams, and the verdict, bar and suggestions still come from the one engine calculation (D36). When a traded player has sentiment, the trade summary adds a "Sentiment tilts projected production slightly" line. Standings, matchup and playoff odds, lineups and the My Team page use the untilted model. Turn everything off with `[sentiment].enabled = false`.
- **Cloud copy.** A cloud routine that writes the same takes to the "Locked On Takes" Claude Doc (prompt in `tools/lockedon/cloud_routine_prompt.md`) lets the owner read them with the Mac off. The engine reads only the local digests, because the cloud can't write to this machine.

### D40. ESPN sync, corrected and completed
- Weeks: ESPN's `matchupPeriods` maps matchup periods to calendar weeks, not days (a scoring period is a day). Matchup dates = calendar weeks (opening night through the first Sunday, then Monday–Sunday) merged as the league says, with day 1 = NBA opening night. Anchoring on "today" drifted because ESPN rolls its day over hours after midnight Eastern. Each sync checks the dates against the days ESPN actually scored.
- Every league setting is read at sync and shown on the League page: scoring, roster slots, pickup limits (`matchupAcquisitionLimit`; see D44 for how `matchupLimitPerScoringPeriod` is read), waiver type and hours, FAAB, trade deadline and veto votes, playoff seeding rule, lineup lock, divisions. Nothing league-specific is hardcoded.
- League history comes from ESPN's activity feed (`communication?view=kona_league_communication`): every team's trades (player by player, from/to) and adds/drops. The transaction log (`mTransactions2`) only details your own trades, so it isn't used.
- Live scores for synced leagues come from ESPN (`totalPointsLive`, real lineups), not our best-lineup estimate.
- Waivers count pickups used today (per-day limits) or this matchup from the synced data, and drop streamers when none are left.
- Fantasy points are shown as scored, never rounded to whole points (only float noise past 2 decimals).

### D41. Role signals in projections; availability by value source
Prompted by Coby White (back from a 7-game absence, minutes climbing 16 → 28, Charlotte's starting PG): the projection under-reacted to role.
- **Minutes ramp.** After 6+ straight missed team games, while his minutes climb (first 12 games back), project toward his pre-absence minutes (or last season's if he missed the start), keeping 60% of the gap from his last 3; if he's already past that level and still rising, follow his last 3.
- **Starting role.** Box scores now store each player's team and starter flag (backfilled from stored ESPN payloads). A new starter (4+ of his last 5, under half before) or a demoted one moves 30% of the way to his last-5 minutes.
- **Usage trend.** Usage rate (FGA + 0.44·FTA + TOV share of team possessions on the floor) over the last 5 vs. the season scales points/shot/turnover rates by up to ±12%, weight 0.15.
- **Positions.** ESPN fantasy eligibility (public player feed, nightly) replaces the roster feed's single position everywhere (lineups, rankings, valuation).
- **Availability.** Last season's games-played share counts half. Leaving out "healed" injury stretches was tested and made games-played predictions worse (past absences predict future ones), so it's off. Instead, valuation applies the value source: in rest-of-season mode Durability credits his track-record missed games in full, Balanced half, Per-Game none (only known injuries); in per-game mode Balanced's multiplier is softened to 0.75 + 0.25 × games-played share.
- **Not modelled:** expected/shot-quality stats (xFG% etc.) need NBA.com tracking data, which is unreachable from here (D1), or a paid source.
- Evidence: BACKTEST.md, "Role signals and availability" (2025-26, every cutoff): normalized error 0.5811 → 0.5783, minutes RMSE 4.66 → 4.57, points 2.80 → 2.76, games-played 0.264 → 0.262. Settings were picked on those numbers; the ramp threshold of 6 (vs. 8, within noise) also covers shorter injuries.

### D42. Uneven trades value the open roster spot as a streaming spot
In a 2-for-1 (or any uneven trade) every roster spot a team opens becomes a streaming spot instead of one static pickup: a stand-in with the average line of the best 8 healthy free agents that plays on the busiest game days the league's pickup limit covers (each pickup ≈ 1.5 games; several open spots share the limit; unsynced leagues assume 7 pickups a week). The lineup optimizer only starts it when it beats the bench. Shown as "Streaming spot (~N games a week)".

### D43. Past trades: who is winning now
Each completed league trade is judged by the trade engine: undo it on today's rosters (players who've moved on count as if still there, open spots as streaming spots) and measure each team's change in rest-of-season weekly win chances. The team that would lose the most by undoing it is winning. Points leagues also show the fantasy points each side's incoming players have scored since the trade. Values are today's, not at trade time.

### D44. ESPN pickup limits are one pool per matchup
The synced league stores `matchupAcquisitionLimit = 1.0` with `matchupLimitPerScoringPeriod = true`. This was first read as "1 per day", which was wrong. The league's own activity shows teams adding up to 4 players on one day. No team ever exceeded 7 in a 7-day matchup, or 6 in the 6-day opening week. So the flag means the limit is a per-scoring-day *rate*: the matchup's pool is that rate × the matchup's days, usable on any day. ESPN does not document this field publicly, so this reading comes from the data. At sync, `acquisition.matchup_limits` stores each matchup's limit. Waiver advice counts ESPN's own adds for the current matchup against it. Trade streaming spots use a full 7-day week.

### D45. Risers and fallers
`/api/movers` compares each player's value now with the weekly checkpoint 1–8 weeks earlier. Both are valued under the caller's settings (scoring, format, value source, per game / rest of season), so a move is the model changing its view of the player, not a change of scoring. Only players inside the top `movers.pool_rank` (200), then or now, are listed, which keeps deep-bench noise out. Each mover gets factual reasons:
- an injury status change
- projected minutes, plus the ramp, starting-role and usage signals (D41)
- the stats that moved the value (points: weight × change in the projected stat; categories: change in z-score)
- expected games (rest of season)
- what he actually did in the window vs. before

The Rankings page shows the top 3 each way; `/movers` has the full list with window and availability filters.

### D46. Career priors, aging, and gap years (every player)
**Before:** the projection prior was last season only. A player who missed last season (Kyrie Irving, torn ACL) fell back to a league-average baseline, so his projection lagged his real production by about 5 FP a game.

**Now:** the prior blends up to 3 past seasons (weights 1 / 0.8 / 0.6, also weighted by minutes). Each season is moved forward to this one with an age curve: per-minute production and minutes per game, fitted on 757 player-season pairs from 2021-22 to 2024-25. A season he didn't play is skipped, not counted as zero. After a gap year (last season missing or under 15 games), the old prior counts a tenth as much, so this season's games take over.

**Basketball Reference history:**
- Backfilled 2021-22, 2022-23 and 2023-24 (league-wide pages only, rate-limited and cached).
- Players whose birthdate we lack are now matched by unique name, unless they already have another BBRef id. That linked about 140 current players who had no prior at all, including for 2025-26. 136 of the 144 new links agree with our own 2025-26 game counts.

**Backtest:** normalized error 0.5800 → 0.5650 (BACKTEST.md). This is the largest projection gain so far.

**Playstyle:** tested and not used. Players 30+ with shooting/passing profiles and those with rebound/shot-block profiles aged the same within noise, which matches the published research (Vaci et al. 2019: position doesn't change the decline rate).

**ACL / long layoffs:**
- The research shows high return rates and a first-season dip that recovers, with younger players recovering better.
- Our own 14 layoff cases (almost all 26 or younger) showed no per-minute decline.
- So the treatment is the age curve over the years away plus the gap rule (trust current games). There is no separate injury-type penalty.
- Expert opinion still enters through the Locked On sentiment nudge (D39).

### D47. Injury discount curved, not linear; injured players aren't drops
**Per-game value:** for an Out player with a return date, the discount is now (share of remaining games missed)^`out_curve` (Balanced 2, Durability 1.5) instead of linear:
- Out a quarter of the season: about −6% (was −25%).
- Out half the season: −25%.
- Out the rest of the season: still −100% in redraft.
- The discount shrinks every day he gets closer to his return.

Out with no return date: ×0.85 (was 0.70; Durability 0.70, was 0.55). Rest-of-season mode still credits only the games he's expected to play.

**Waivers:**
- An Out player who returns before the season ends is no longer suggested as a drop because a streamer beats his 0 games this week. He can still be suggested if a pickup is worth more over the rest of the season.
- Only season-ending absences are automatic drop candidates.
- If the league has a free IR slot, the advice says to move the longest-absent Out player there.

### D48. Trades: both sides must send someone; streaming credited before and after
- **Both sides send someone:** every team in a trade must send and receive at least one player (2-for-1 is fine, 1-for-0 is rejected). The calculator suggests players that would complete a one-sided trade, most even first.
- **Fair before/after comparison:** the "before" projection now streams the same way as the "after": open spots first, then the team's weakest healthy player when a streamer is worth more. Spots share the league's weekly pickup capacity, so an extra open spot only adds the pickups the team couldn't already use. Previously only the "after" side got a free streamer, which made giving a player away for nothing look like a gain.
- **Thin nights:** streamers play on the team's thinnest nights (fewest of its own games, i.e. open lineup slots), as the Locked On streaming advice does. Before, they played on the busiest nights.
- **Value lowered slightly:** 90% of the top-8 free-agent average, and 1.25 games per pickup (was 1.5).
- **What was already right:** rostered players' schedule quality is captured by the day-by-day lineup optimizer. On crowded nights the lowest-value players are benched, so games on light nights count for more in every trade and waiver projection.

### D49. Unscheduled NBA games are estimated; the streamed spot is chosen by lineup impact
- **Unscheduled games:** the NBA publishes 80 of each team's 82 games before the NBA Cup group stage ends. The 2026-27 schedule showed **Dec 4–11 with no games at all**, so the weeks of Nov 30 and Dec 7 looked nearly empty (29 and 14 games instead of about 50). In a near-empty week, a small swing in points looks like a huge swing in win probability, and that alone could make a lopsided trade look fair. Each team's missing games (up to 4) are now estimated in the longest run of empty days that month, spread evenly (not on one-off days off like Christmas Eve). They affect games left, lineups and every weekly projection. They vanish once ESPN publishes the real games (nightly schedule sync).
- **Which spot gets streamed (fixes D48):** the spot a team streams over is now the player who adds least to its actual lineup (value × projected starts in a typical week), and the streamer is kept only if the lineup is worth more with it. Before, it was the player with the fewest scheduled games.
  - **What went wrong:** in Dimon's Dream Team's case (six injured players), "before" streamed over Cameron Johnson while Pelle Larsson, who never starts, stayed. A 2-for-1 then "freed" a spot that brought Johnson back, crediting the trade with about 56 FP a week the team could get anyway by dropping Larsson.
  - **Example:** Kyrie Irving + Lauri Markkanen for Mikal Bridges went from "both teams improve" to Dimon −3.0 and Derek +4.7 points of weekly win chance.

### D50. Trade verdicts count the fantasy playoffs
**Before:** the verdict averaged weekly win chances over the rest of the **regular season** only (for the synced league, through Feb 21). The fantasy playoff weeks (Feb 22 – Mar 14) weren't counted, so a player who's injured now but healthy for the playoffs was undervalued in trades.
- **Example:** Kyrie Irving + Lauri Markkanen (out until Jan 4) for Mikal Bridges + Kris Dunn read as roughly even. The team getting Kyrie and Markkanen loses roughly 25–85 FP in five of the next six weeks: two healthy every-game players are gone, Markkanen fills a roster spot while hurt (its IR slot is full), and Dallas plays one game in the NBA Cup week. Then it gains 30–70 a week, mostly after the regular season ends.

**Now:** the verdict also projects each remaining fantasy playoff week (same lineups, injuries and return dates), and each counts `trades.playoff_week_weight` = 2 regular weeks, because playoff weeks decide the title. That trade now reads +1.4 / −1.9 points of weekly win chance in favour of the Kyrie/Markkanen side (Kyrie + Markkanen for Bridges alone: +5.6 / −3.6). The summary line says which weeks are counted.

### D51. A roster is worth at least what's on waivers (trades)
**Problem:** a team's "before" picture could keep players far below the best free agents. Derek's Dangerous Team, for example, held Keon Ellis (15 FP a game) while Quentin Grimes (29) and De'Andre Hunter (29) sat on waivers. Any trade that pushed such a player off the roster was credited with an upgrade the team could make for free. That made Scottie Barnes for Miles Bridges + Wendell Carter Jr. look like a win for both sides.

**Now, before and after a trade, each team:**
1. swaps up to `trades.waiver_upgrades` (3) healthy players who are clearly worse than the best healthy free agents. "Clearly" means by more than 8% of the team's median player value.
2. fills any open roster spot by holding the best free agent. Its pickups are already used streaming its weakest spot, so a second streamed spot would get only about 2 games a week.
3. streams its weakest spot (D48/D49).

Held free agents who fill a trade's open spot are listed as pickups.

**Results** (points of weekly win chance):
- Barnes for Bridges + Carter: +4.4 for the team getting Barnes, −0.3 for the team giving him up.
- Kyrie + Markkanen for Bridges + Dunn: −5.1 for the team giving them up, +1.6 for Derek's.

### D52. Sentiment is one objective statement
**Before:** the value breakdown listed each Locked On take, which named the hosts and episodes.

**Now:** `tools/lockedon/summarize.py` runs after the nightly ingest. For each player with takes in the last 14 days, it asks Claude (Sonnet, no tools) for exactly one objective sentence about his situation and the consensus call, plus an overall lean, conviction and horizon.
- **Rules:** no hosts, shows, episodes or quotes. Summaries that mention any of those are rejected, and only the first sentence is kept.
- **Cost:** results are cached by a hash of the player's takes, so a player is only re-summarized when his takes change.
- **What the app shows:** "**Positive** (medium, this week): …" plus the number of takes and their date range. Players without a written summary get a computed one-line fallback.
- **Unchanged:** the sentiment score and its ±4-point cap.

### D53. Lineups and trades tone down the missed-games history too
**Problem:** D41 toned down a player's history of missed games in player **values** (Balanced counts half), but the lineup engine still used it in full. That engine drives trades, matchup odds, power rankings and waiver advice. Kyrie Irving (69% games-played history, including his ACL year) was projected for about 2.1 starts a week against Jarrett Allen's 2.75, so the engine valued them about the same per week. That made Kyrie + Dejounte Murray for Allen read as a win for both sides.

**Now:**
- In lineups, a healthy player's chance of playing is 1 − `lineup_track_record_weight` × (1 − his games-played rate), with the weight at 0.5, the same as Balanced. Kyrie is at 84%. Current injuries are still handled by status and return date.
- The waiver-upgrade cap (D51) is effectively removed (13), so before and after a trade use the same rule.
- Kyrie + Murray for Allen now reads −3.4 for the Kyrie side and +7.6 for the Allen side. Kris Dunn now adds nothing to a trade, because a player at waiver level can be picked up for free.

### D54. Dead roster spots, IR slots, stable streaming choice, suggestion units
**Problem:** a QA of the suggested trades turned up three more ways the "before" picture could give a trade free credit:
1. Injured players were never treated as cuttable, even ones not worth rostering when healthy. Kevin Porter Jr. projects 4 FP a game.
2. Free IR slots were left empty while injured players took active roster spots (Parlay Ray).
3. The spot to stream over was picked from one sample week, so Ivica Zubac (30 FP) was streamed over in one picture and kept in the other.

**Now:**
- **Injured players:** they count in the waiver rule at their healthy value. Injured stars stay.
- **IR slots:** a free IR slot holds an injured player in both pictures, including when a trade forces a drop (`roster_limit`).
- **Stable streaming choice:** the streamed spot is picked from average starts over the next 4 full weeks.

**Suggestions panel:**
- **Units:** gains are now in the verdict's units (points of weekly win %, playoff weeks counting double), not raw probabilities. The panel said "+0.02" where the verdict said "+2.0".
- **Minimum gain:** both teams must gain at least ¼ point (`suggestion_min_gain`), so "+0.0" trades aren't suggested.
- **Summary text:** it uses the verdict's number too.

**QA of the 15 most even suggestions** (by both teams' gains), checked against FP per game above waiver level (the best free agents' level) going each way:
- **10 are close to even:** within about 3 FP per game.
- **5 lean further, and each traces to a real effect:**
  - Memphis's 2-for-1s: the freed spot holds a waiver-level player, and Cameron Boozer is out until Dec 21.
  - LaMelo Ball for Yves Missi + Coby White: playoff-week schedules.
  - Zach LaVine for Kyle Kuzma + Jordan Goodwin: LaVine is barely above waiver level.

### D55. In-season development for rookies and second-year players
**Problem:** Cameron Boozer averaged 41.3 FP over 16 games but projected at 36.3.

The 2025-26 backtest, grouped by **projected** minutes (what's known at the cutoff), shows young players keep improving during the season and veterans don't:

| Group | What the projection missed |
|---|---|
| Rookies projected 24+ minutes | per-minute production beat projections by 5–9% |
| Rookies projected 15–24 minutes | minutes beat projections by 11–15% |
| Second-year players | per-minute production beat projections by 3–7% |
| Veterans | flat |

**What was tested first:** pulling rookies less toward the generic baseline made things **worse**, because most rookies are bench players. So the problem isn't over-shrinking; it's that rookies change over the season.

**Now** (`[projection.development]`):
- **Rookies:** +5% per-minute counting rates.
- **Bench rookies (15–24 projected minutes):** +10% minutes.
- **Second-year players:** +5% per-minute counting rates.
- Shooting percentages are unchanged.

**Results:**
- **Overall:** normalized error 0.5650 → 0.5617; on the cutoffs not used for tuning, 0.5737 → 0.5693.
- **Rookie fantasy-point bias:** −1.5 → +0.1 for rookies projected 24+ minutes, −3.0 → −0.2 for 15–24.
- **Caveat:** these values were fitted on the same season they're tested on. Re-check once 2026-27 has enough games.
- **Boozer:** now 38.1 FP, #59.

### D56. Each free agent can be held by only one team
**Problem:** the waiver rule (D51) gave every team the same top free agents at once, so all 12 "held" Quentin Grimes. That inflated every team's replacement level, so a good player's edge over waivers looked smaller. That edge is exactly what holding an injured player is worth: Boozer read as barely better than a waiver pickup.

**Now:**
- **Waiver order:** the baseline hands free agents out in waiver order (worst record first), and the claims carry over to the "after" picture. A team can only use its own claims or unclaimed players.
- **IR:** it no longer creates a season-long extra roster spot or dodges a forced drop on one side only. Both pictures use the 15-man active roster.

**Results:**
- **Holding Boozer** through his month out beats swapping him for a waiver player: Memphis −1.9, while the team picking him up gets +5.6. Trading him in Memphis's two-for-ones now costs Memphis.
- **Suggestions:** the panel's list of trades that help both teams dropped from 43 to 12 genuine ones. Three more, built from the app's "to even it out" suggestions, also check out as even.

### D57. Market check: whoever lands the best player pays for him
**Problem:** the production verdict can't tell whether a trade would actually get accepted. Paul George + Zach LaVine for Yaxel Lendeborg was roughly even on projected production (George and LaVine have long missed-games histories), but no manager gives up the best player in a deal *and* gets less back.

**Now** (`market_check`, `[trades.market]`), a separate check runs on every trade:
- **Market value:** each player's projected FP per game above waiver level (the best healthy free agents). Injured players count at their healthy level, as managers value them.
- **Depth discount:** within a package, the best player counts in full, then 60% / 35% / 20% for each extra one. Depth is easy to find; stars aren't.
- **Realistic:** the team receiving the best player in the deal gives at least as much as it gets (5% tolerance) and at most 30% more. That's a premium, not a fleecing.

The calculator shows the result next to the verdict, as "realistic" or "unlikely to be accepted", with the reason. George + LaVine for Lendeborg fails it: Dimon's Dream Team would land George but give back 8.2 against 12.6.

**Suggestions are now "Trades worth offering":**
- they help your team (engine verdict)
- they pass the market check, so the other manager would likely accept
- they cost the other team at most 2 points on paper
- they include at least one player above waiver level

**Why "help both teams" was dropped:** requiring both teams to gain on production *and* the star side to overpay leaves almost nothing (1 trade in the league). An overpay usually costs the star side some production. That's the price of consolidation, and managers pay it.

**QA of 15 (one or two per team):** every one has the side landing the best player paying −5% to +28%. Examples: Tyrese Maxey for Walker Kessler + Ausar Thompson, Cade Cunningham for Bam Adebayo + RJ Barrett, Jaylen Brown for Cedric Coward + Onyeka Okongwu.

### D58. Category leagues: punt-aware head-to-head totals, per-stat regression
**Category totals** (`[valuation.h2h]`). Per-category z-scores are unchanged; how they add up changes:
- **Tails compressed:** past ±2.0, a z-score counts 40%. Category distributions are heavy-tailed, as the CARUSO write-up shows (https://huzi610.github.io/), and in H2H a blowout in one category still wins one category. Wemby's blocks: +6.1 → +3.6.
- **A star's worst category is partly forgiven:** a star's owner builds around (punts) the category the star hurts most. Forgiveness is up to 50%, scaled by the player's value apart from that category: full for a top-25 player, none from #100 down.
- **Results:** Giannis (FT%) #28 → #13; Tatum (FG%, TO) #19 → #14.

**Per-stat regression** (`[projection.k]`, `k_attempts`). Each stat's prior strength was tuned on its own on 2025-26:

| Stat | Change |
|---|---|
| Steals, turnovers | ×3 |
| 3PM, assists | ×2 |
| Points, rebounds, blocks | ×1.5 |
| FG% | ×1.5 |
| FT% | ×0.5 (free-throw shooting stabilizes fast) |

- **Accuracy:** held-out normalized error 0.5693 → 0.5639. Steals, turnovers, 3PM and FT% all improved.
- **Effect:** hot or cold starts in steals, turnovers and threes now regress more, which matters most in category leagues.
- **Jamal Murray stays top-5 in 9-cat:** the projection keeps elite efficiency (49% FG, 89% FT), many threes and few turnovers. Only the block spike regresses.

### D59. Market check by tiers
**Rule:** tiers set the price of a trade.
- **Within a tier:** players are near-interchangeable, so a deal at about even value passes, up to 15% short.
- **Moving up tiers:** costs 8% per tier between the best player and the best one going back (max 40%), with 5% leeway.
- **Upper bound:** more than 30% above the typical price is a fleecing.

**Wording:** messages are one plain sentence. The "whoever lands the best player usually overpays" line is gone.

**Examples:**
- **Luka Doncic (tier 1) for LaMelo Ball + Jamal Murray (tier 3):** fails, 25.8 back for 34.8 against ~40.4 typical.
- **Luka for Cooper Flagg:** also fails.

### D60. Health tab, face-value waiver adds, pronouns
**Health tab:**
- **"database is locked" errors:** SQLite now runs in WAL mode with a 30 s busy timeout, so the API, scheduler and CLI share the file without those errors.
- **Raw-payload archiving** can no longer break a job (a failed write is rolled back and logged).
- **Jobs table:** shows every job's latest run (the 45-second live poll used to push the rest out of view).
- **Alerts:** an alert is marked resolved once the same job succeeds again.
- **Reviews:** "to review" counts only ID rows with a candidate match. Old-season names with no current player are shown separately.

**Face-value trades:** each empty roster spot takes the next free agent down (add #1 = best, add #2 = second best…), instead of an average.

**Copy:** user-facing text uses no personal pronouns. Sentiment summaries name the player, and the summarizer rejects pronouns (prompt version 2 re-summarizes everyone once).

### D61. Injury notes decide when a season or career is over
**Problem:** ESPN's injury feed often gives a placeholder return date even when its own note says the season or career is over. Kristaps Porzingis's note reads "announced on his social media that he's stepping away from basketball" (Nov 6), but the feed's return date was Jan 2. So he still ranked #44.

**Now:**
- **Classifier:** `fh/ingest/injury_notes.py` reads each Out player's note on every injury sync.
  - **career:** retiring, or stepping or walking away from basketball.
  - **season:** season-ending, out for the rest of the season, ruled out or shut down for the season.
  - **Ignored:** negated phrases ("not season-ending", "avoided a season-ending injury") and unrelated uses ("jersey retirement").
- **Effect:** both set the return date to after the season, so projections, lineups, trades and waivers all treat the player as gone this season.
  - **Career:** also removes dynasty value. The player sits at the bottom of the pool in every format.
  - **Season:** the bottom in redraft; normal treatment in dynasty.
  - **History unchanged:** values from before the news stay as they were.
- **Manual override:** for what the feeds miss, `POST /api/admin/players/{id}/availability-override` with `"season"` or `"retired"`.
- **Player page:** shows the source's injury note.
- **Current flags:** Porzingis (career), Ariel Hukporti (season).

**Fact check:** reporting says Porzingis's step-away is not an official retirement. The Warriors can still trade the salary. For fantasy purposes the season is over either way.

### D62. Status news from ESPN and Locked On, flagged for a quick confirm
**Problem:** some status news never reaches the injury feed (D61): a retirement announced on social media, a suspension, a release.

**Now** (`fh/ingest/status_news.py`), every 30 minutes the app scans two sources:
- **ESPN's public NBA news feed** (latest 50 articles). Articles tag players with ESPN ids, which map to ours.
  - **Who gets flagged:** a player only when a sentence naming them uses status language (career over, season over, suspended, waived/released, traded). Game recaps such as "Without Cade Cunningham, the Pistons…" don't count.
  - **Phrases that don't count:** "returns from suspension", "served a suspension" and "not season-ending".
- **Locked On digests:**
  - **New episodes:** the digest prompt now asks for `status_changes` (definite news only: retired, season_over, suspended, waived, traded; never rumors).
  - **Older episodes:** takes whose reasoning reads as career- or season-ending, or as a suspension, are flagged.

**Review:** flags wait on the Health page ("Player status"). Nothing changes automatically, because news text can be wrong.
- **Confirm:** applies the matching override (retired → no value in any format; out for the season → no redraft value; suspended → out) and queues a recompute.
- **Trades and waivers:** informational only; the roster sync already moves players.
- **Duplicates:** a flag is never raised twice, and never again once confirmed for that player and kind.

### D63. "Games left" is the schedule; one API server at a time
**Games left:** "Games left" on player cards and pages now means **team games left minus games already known to be missed** (return date, season-ending, retired, suspended).
- **Before:** it showed the projected games played, which also discounts the missed-games history: a 69% games-played player showed about 31% fewer games, for injuries that hadn't happened.
- **The projected number stays:** it's in the tooltip and the value breakdown ("Expected games played"), and the value math is unchanged.

**One server:** fifteen copies of the API server were running. Each restart left the old process alive, still running its scheduler on old code. Those stale schedulers re-ran injury syncs and recomputes with outdated logic: they undid fresh results (Porzingis's override, his return date) and caused the earlier "database is locked" errors.
- `fh.cli serve` now refuses to start if port 8000 is taken (exit code 1).
- The scheduler threads are daemon threads, so a scheduler can't outlive its process.
- All stale copies were stopped, and the data was re-synced and recomputed on current code.

### D64. Admin area; no data sources named on the site
**Admin access:**
- **Protected:** everything under `/api/admin` (data health, ID reviews, player status flags, availability overrides) returns 401 without an admin session.
- **Key:** the `FH_ADMIN_TOKEN` environment variable, or else `backend/data/admin_token`, created on first use, owner-only, git-ignored.
- **Signing in:** at `/admin`, which sets an HttpOnly cookie holding an HMAC of the key, never the key itself.
- **Public site:** the Health page moved to `/admin` (`/health` redirects there), and the "data health" footer link is gone.
- **Player page (admins only):** shows "Mark out for season", "Mark retired" and "Clear". Overrides now queue a recompute, so values update within a minute.

**No data sources on the site.** Credits to ESPN (projections, return dates, ownership), Locked On, Basketball Reference and reporters are removed from user-facing text. Injury notes shown on player pages have their attribution stripped ("…, per Shams Charania of ESPN").
- **Kept:** references to the user's own league platform (connecting an ESPN league, "your ESPN lineup"). Those describe the league, not a data source.

### D65. Synced league rosters stay current
Rosters were re-read only nightly or on "Sync now", so pickups made during the day still showed as free agents in waiver advice, trade suggestions and the Free agents filter.
- **Scheduled:** synced leagues now re-sync every 10 minutes (`[schedule] league_sync_minutes`). A full sync takes about 2 seconds.
- **On demand:** waiver advice, the league view and trade suggestions re-sync first when the last sync is over 5 minutes old.

### D66. Pickups ESPN hasn't put on rosters yet; rest of season in trade pricing
**Pending moves:** ESPN's roster view is today's roster. A pickup made after today's lineup lock appears only tomorrow, though the activity feed already lists it as completed. Quentin Grimes, added by another team at 00:17 UTC, still showed as the best available pickup.
- **Now:** after every sync, each player's latest completed move from the last 3 days is applied. A pickup not yet on a roster goes onto the claiming team, and a dropped player still listed leaves it.
- **Covers:** waiver advice, trade suggestions and every free-agent list.

**Rest of season in trade pricing:** the market check (D57/D59) priced players on per-game value only. Now:
- **Worth:** per-game value above waiver level, scaled halfway toward the share of the remaining season the player is expected to play (credited games ÷ team games left).
- **Tiers:** use 50/50 per-game and rest-of-season value.
- **"Best player in the deal":** picked on the same blend.
- **Face-value mode:** applies the same blend when the rankings are on Per game. Rest-of-season rankings already include it.
- **Unchanged:** the production verdict already simulates the rest of the season.

## Open items for the owner (brief §11)
1. Personal/friends project or commercial? Basketball Reference data and the free unofficial APIs aren't licensed for commercial redistribution.
2. Deployment target — decides whether NBA.com is reachable (D1).
3. Budget for paid data (BALLDONTLIE as a cheap NBA.com fallback; RotoWire for injuries/news). Phase 7's plumbing is ready; it needs a choice and a key.
4. Authentication: required before anyone else can reach the API (D27).
