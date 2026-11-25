# FantasyHoops

A fantasy basketball companion app built mobile-first: dynasty and redraft rankings, a trade calculator, player pages, and a league category grid.

## Run

Two processes: the Python backend (data + valuation engine + API) and the React frontend.

```bash
# Backend (Python 3.11+)
cd backend
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/python -m fh.cli bootstrap   # first time: rosters, schedule, last season, box scores, injuries, sample league (~3 min)
.venv/bin/python -m fh.cli serve       # API on http://127.0.0.1:8000
.venv/bin/python -m pytest             # tests run on recorded fixtures, never live APIs

# Frontend (another terminal)
npm install
npm run dev      # http://localhost:5173, proxies /api to the backend
npm run build
```

`python -m fh.cli serve` also runs the scheduled jobs (turn off with `--no-scheduler`, or set `run_with_api = false` in `config/engine.toml` and run `python -m fh.cli scheduler` separately). Times live in `[schedule]`: a full refresh at 11 PM ET, a catch-up at 3 AM for late games, and a poll every 15 minutes for new box scores and injury news. The scheduler also does daily syncs, live polling during games, injury checks every 15 minutes, event-driven recomputes, trade processing and nightly recomputes. `python -m fh.cli refresh` does a one-off refresh. `python -m fh.cli backtest` re-runs the projection backtest (needs `backfill-season 2025-26` once).

## What's here

| Screen | Route | What it does |
| --- | --- | --- |
| Rankings | `/` | Tiered rankings; Dynasty/Redraft × 9-Cat/Points toggles; position filter, search, risers and fallers (top 3; full list with reasons at `/movers`) |
| Risers & Fallers | `/movers` | Biggest value changes over 1/2/4/8 weeks under your scoring, with the reasons (minutes, role, usage, injury, the stats that moved, games in the window); All / Free agents / My team / Rostered |
| Player | `/player/:id` | Value, tier, positional rank, category z-score profile, value trend, per-game stats, similar-value players |
| Trade | `/trade` | Pick players with a league team; the engine re-projects both teams' seasons (forced drops, pickups, playoff odds, category changes). Mutually beneficial suggestions, propose/accept/review workflow, inbox |
| League | `/league` | Scoring settings (categories or points per stat), platform import tabs, and **saved configurations**: name and save a setup, load or delete it later. Saved server-side under an anonymous HttpOnly cookie (`fh_vid`), so they come back when you return in the same browser |
| Data health | `/health` | Every ingestion job's last run, alerts, event backlog, ID-mapping coverage, source mismatches |
| My Team | `/team` | Your league: this week's matchup odds by category, power rankings (record · all-play · projected) with playoff odds from 10,000 simulated seasons, projected league grid, roster with the optimizer's lineup |

Stack: Vite + React 19 + TypeScript + Tailwind v4 + React Router.

### Shared UI conventions

- **Colors** (`src/lib/colors.ts`): each position has one fixed color (PG sky, SG violet, SF pink, PF teal, C yellow). Stat cells use a single five-step heat scale (green → amber → red). Orange is the only accent and marks selection and actions, never data.
- **Value source** (header switch, `VALUE_SOURCES` in `values.ts`): Balanced, Per-Game or Durability. Every page reads values through `useRankings()`, so they all follow it.
- **Player tabs** (`src/lib/playerTabs.tsx`): up to 6 open players stay as tabs on the player page, and the section bar highlights where you are.
- **Trade Roster Impact**: your sample-league team's category totals and league ranks before and after the trade.
- **League import**: platform tabs for ESPN, Yahoo, Sleeper and Fantrax. Inputs are validated, but syncing waits on the sync server.

## How values work (`backend/fh/engine/`)

One engine computes every value in the app (`valuation.py`); the frontend only displays them.

- **Projections** (`projections.py`): per-minute rates × projected minutes. Each rate blends this season with last season (or a pool baseline for rookies), weighted by minutes played, then nudged toward the last 12 games. Expected games come from the remaining schedule and injury status.
- **9-Cat:** z-scores against the top 156 players (12 teams × 13), found by iterating until the pool settles. FG% and FT% are volume-weighted (`(pct − pool) × attempts`), and turnovers are inverted.
- **Points:** your league's points per stat (ESPN default preset).
- **VORP:** value over replacement (player #157) per game and for the rest of the season.
- **Display value:** scaled for availability by the chosen value source, then normalized to 12–100. **Dynasty** applies an age curve plus a youth bonus.
- **Trends:** real weekly history: the engine re-runs "as of" each past week from the box scores that existed then.
- **Trades** (`trades.py`): never summed values. Each team's roster is rebuilt and the rest of the season re-projected through the same lineup optimizer and team model as the standings; the trade is judged by the change in expected category wins (or win probability), per category, and in playoff odds.

All tunable constants are in `backend/config/engine.toml`. Deviations from the build brief are in [`DECISIONS.md`](DECISIONS.md).

## Data

Real, current NBA stats: ESPN (players, schedule, box scores, injuries) and Basketball Reference (last season, rate-limited to one request every 4 s and cached permanently). NBA.com is blocked from the development machine; see `DECISIONS.md` D1. Leagues are created in the app (Phase 3); the bundled **sample league** is a 12-team snake draft from today's rankings, scored week by week from real box scores (`python -m fh.cli sample-league` recreates it). Importing ESPN/Yahoo leagues is next.

## Team strength (`backend/fh/engine/`)

- **Lineups** (`lineup.py`): each day's starters are an exact assignment of rostered players with a game to the league's slots (PG/SG/G/SF/PF/F/C/UTIL), respecting eligibility, injuries and an optional weekly games cap.
- **Weekly projections** (`team_strength.py`): expected starts × per-game projections; variance from each player's game-to-game spread. Head-to-head odds per category use a normal approximation; expected category wins and P(win the week) follow.
- **Power rankings**: record, all-play record and projected strength, blended (weights in config and shown in the UI).
- **Playoff odds** (`simulation.py`): 10,000 Monte Carlo seasons over the remaining schedule, with a fixed seed.
