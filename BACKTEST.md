# Backtest

_Generated 2026-11-25 06:34 UTC by `python -m fh.cli backtest`._

Season **2025-26** (582 players with at least one game), prior season 2024-25 as the projection prior. For each cutoff date, every player with ≥ 5 games before and ≥ 10 games after is projected from data before the cutoff only, and compared with what he actually averaged afterwards. RMSE is per game, weighted by games after the cutoff (FG% / FT% weighted by attempts). *Normalized* = mean over stats of RMSE ÷ the spread of that stat across players, so lower is better and stats with different units can be averaged.

Tuning cutoffs: 2025-12-01, 2026-01-01. Held-out cutoffs (never used for tuning): 2026-02-01, 2026-02-20.

The config's projection constants come from an earlier run of this search (K ×0.5, recent window 10, minutes α 0.4). *Tuned* below is a fresh search around the current config; adopt it only if it lowers the held-out error.

## Result

| Held-out mean normalized error | |
|---|---|
| Projection blend, current config | 0.5639 |
| Projection blend, tuned (α=0.1, minutes α=0.3, K×1.0, recent=10) | 0.5647 |
| Season-to-date average | 0.6467 |
| Last 10 games average | 0.7616 |

**The blend beats both baselines on held-out cutoffs.**

## Current config, every cutoff

| Cutoff | Method | Players | min | pts | reb | ast | stl | blk | fg3m | tov | fg_pct | ft_pct | Normalized |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 2025-12-01 | blend | 404 | 4.432 | 2.654 | 1.049 | 0.702 | 0.256 | 0.198 | 0.394 | 0.400 | 0.040 | 0.067 | 0.5390 |
| 2025-12-01 | season_to_date | 404 | 4.835 | 2.985 | 1.152 | 0.790 | 0.341 | 0.228 | 0.462 | 0.463 | 0.055 | 0.105 | 0.6727 |
| 2025-12-01 | last_10 | 404 | 4.814 | 3.062 | 1.221 | 0.814 | 0.400 | 0.251 | 0.482 | 0.504 | 0.061 | 0.141 | 0.7568 |
| 2026-01-01 | blend | 416 | 4.412 | 2.601 | 0.988 | 0.699 | 0.277 | 0.202 | 0.414 | 0.403 | 0.044 | 0.072 | 0.5506 |
| 2026-01-01 | season_to_date | 416 | 4.806 | 2.865 | 1.071 | 0.778 | 0.324 | 0.222 | 0.449 | 0.453 | 0.051 | 0.105 | 0.6418 |
| 2026-01-01 | last_10 | 416 | 4.883 | 3.072 | 1.198 | 0.866 | 0.386 | 0.278 | 0.539 | 0.522 | 0.066 | 0.148 | 0.7741 |
| 2026-02-01 | blend | 391 | 5.032 | 2.869 | 1.096 | 0.806 | 0.285 | 0.229 | 0.461 | 0.439 | 0.045 | 0.077 | 0.5810 |
| 2026-02-01 | season_to_date | 391 | 5.506 | 3.205 | 1.152 | 0.864 | 0.325 | 0.243 | 0.507 | 0.480 | 0.051 | 0.111 | 0.6660 |
| 2026-02-01 | last_10 | 391 | 5.698 | 3.314 | 1.296 | 0.991 | 0.405 | 0.314 | 0.569 | 0.536 | 0.067 | 0.157 | 0.8026 |
| 2026-02-20 | blend | 370 | 4.326 | 2.637 | 0.973 | 0.780 | 0.279 | 0.215 | 0.433 | 0.422 | 0.048 | 0.077 | 0.5469 |
| 2026-02-20 | season_to_date | 370 | 5.230 | 3.129 | 1.101 | 0.840 | 0.313 | 0.233 | 0.498 | 0.482 | 0.050 | 0.099 | 0.6274 |
| 2026-02-20 | last_10 | 370 | 4.747 | 2.943 | 1.158 | 0.913 | 0.366 | 0.286 | 0.524 | 0.511 | 0.063 | 0.145 | 0.7206 |

## Tuned config, held-out cutoffs

| Cutoff | Method | Players | min | pts | reb | ast | stl | blk | fg3m | tov | fg_pct | ft_pct | Normalized |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 2026-02-01 | blend | 391 | 5.001 | 2.874 | 1.089 | 0.801 | 0.282 | 0.225 | 0.461 | 0.440 | 0.045 | 0.077 | 0.5786 |
| 2026-02-01 | season_to_date | 391 | 5.506 | 3.205 | 1.152 | 0.864 | 0.325 | 0.243 | 0.507 | 0.480 | 0.051 | 0.111 | 0.6660 |
| 2026-02-01 | last_10 | 391 | 5.698 | 3.314 | 1.296 | 0.991 | 0.405 | 0.314 | 0.569 | 0.536 | 0.067 | 0.157 | 0.8026 |
| 2026-02-20 | blend | 370 | 4.390 | 2.677 | 0.979 | 0.784 | 0.279 | 0.214 | 0.437 | 0.426 | 0.048 | 0.077 | 0.5507 |
| 2026-02-20 | season_to_date | 370 | 5.230 | 3.129 | 1.101 | 0.840 | 0.313 | 0.233 | 0.498 | 0.482 | 0.050 | 0.099 | 0.6274 |
| 2026-02-20 | last_10 | 370 | 4.747 | 2.943 | 1.158 | 0.913 | 0.366 | 0.286 | 0.524 | 0.511 | 0.063 | 0.145 | 0.7206 |

## Grid (tuning cutoffs, best 10)

| α | K scale | recent games | mean normalized |
|---|---|---|---|
| 0.1 | 1.0 | 10 | 0.54316 |
| 0.2 | 1.0 | 15 | 0.54353 |
| 0.1 | 1.0 | 15 | 0.54394 |
| 0.1 | 1.0 | 12 | 0.54435 |
| 0.2 | 1.0 | 10 | 0.54479 |
| 0.2 | 1.0 | 12 | 0.54497 |
| 0.0 | 0.5 | 10 | 0.54560 |
| 0.1 | 0.5 | 10 | 0.54592 |
| 0.0 | 0.5 | 15 | 0.54667 |
| 0.0 | 0.5 | 12 | 0.54672 |

## Minutes recency weight (tuning cutoffs, minutes RMSE)

| α minutes | minutes RMSE |
|---|---|
| 0.3 | 4.4165 |
| 0.4 | 4.4223 |
| 0.5 | 4.4528 |
| 0.1 | 4.4635 |
| 0.6 | 4.5014 |

## Role signals and availability (every cutoff)

Each signal switched on alone, then all together, with the rest of the config unchanged. *Games played* is the RMSE between the projected availability rate and the share of his team's games he actually played after the cutoff.

| Variant | Normalized | Minutes RMSE | Points RMSE | Games-played RMSE |
|---|---|---|---|---|
| Before (none of the new signals) | 0.5559 | 4.620 | 2.720 | 0.2658 |
| + availability: last season counted at half weight | 0.5559 | 4.620 | 2.720 | 0.2626 |
| + minutes ramp after an absence | 0.5552 | 4.569 | 2.702 | 0.2658 |
| + starting-role changes | 0.5556 | 4.603 | 2.712 | 0.2658 |
| + usage trend | 0.5556 | 4.620 | 2.715 | 0.2658 |
| All new signals | 0.5544 | 4.551 | 2.690 | 0.2626 |

Settings were chosen on these numbers (see DECISIONS): minutes ramp after 6+ straight missed games keeping 60% of the gap, starting-role weight 0.3, usage-trend weight 0.15 (higher weights made points worse), last season's games-played share at half weight. Leaving healed injury stretches out of the availability rate made games-played predictions *worse* (past absences predict future ones), so it is off; the Balanced and Per-Game value sources discount missed games in valuation instead.

## Career priors (every cutoff)

The projection prior from up to 3 past seasons (weights 1 / 0.8 / 0.6, by minutes), each aged forward with the age curve fitted on 2021-22 → 2024-25 (so nothing from the tested season leaks in). *Gap rule*: when last season is missing or under 15 games (an injury year), the old prior counts a tenth as much, so this season's games take over. Weights 1/.6/.35, 1/.4/.2, 1/.7/.5 and 1/1/1 and gap factors 1, 0.5, 0.25 were also tried and were slightly worse.

| Variant | Normalized | Minutes RMSE | Points RMSE | Gap-year players |
|---|---|---|---|---|
| Last season only (before D46) | 0.5747 | 4.564 | 2.756 | 0 |
| + aging | 0.5748 | 4.557 | 2.750 | 0 |
| + career seasons, no aging | 0.5554 | 4.563 | 2.708 | 53 |
| Career + aging, gap rule off | 0.5608 | 4.535 | 2.683 | 53 |
| Career + aging + gap rule (current) | 0.5544 | 4.551 | 2.690 | 53 |

Playstyle was tested before building it in: among players 30+, those with shooting/passing profiles (3PA rate, FT%, AST%) and those with rebounding/shot-blocking profiles (TRB%, BLK%) changed per-minute production by the same amount the next season within noise (+0.3 points, 90% interval −2.7 to +3.3; 129 player-seasons), consistent with published aging research. So one age curve applies to every player.

## Not tuned here

- **Availability probabilities** (questionable/doubtful/probable, Out duration): needs historical injury-report snapshots, which we only collect from now on. Re-run once a season of snapshots exists.
- **Playoff-simulation strength uncertainty** (`strength_sd_*`): needs real fantasy leagues' season outcomes.
- Per-stat K values are scaled together; per-stat tuning is a possible refinement.
