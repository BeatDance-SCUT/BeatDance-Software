# Two-stage running forecast benchmark

Reproduce the benchmark from the repository root with the project’s Python environment.

```powershell
.\.venv\Scripts\python.exe -m scripts.benchmark_running_twostage
```

The 400 m benchmark uses the published 16 fitting, 8 validation, and 8 held-out rounds, with cadence labels cropped to 90 seconds. Online MAE uses the same causal issues at 5, 10, 15, 20, 25, and 30 seconds, with six forecast leads from 5 to 30 seconds. Each LOPO fold excludes the target runner from fitting and validation. The model can use that runner’s preceding completed rounds as personal history. LOPO summaries average rounds within each runner and then give each runner equal weight.

| Method | Holdout next window MAE | Holdout 5–30 s MAE | Matched one-round LOPO 5–30 s MAE |
| --- | ---: | ---: | ---: |
| Frozen v1 FPCA + GRU | 1.831 | 2.000 | 3.808 |
| v1 FPCA + EWMA decay | 1.799 | 2.044 | 1.644 |
| v1 FPCA + recent-3 | 1.942 | 2.154 | 1.422 |
| Two-stage FPCA | 2.612 | 2.513 | 2.035 |
| Two-stage FPCA + EWMA decay | 1.768 | 2.004 | 1.557 |
| Two-stage FPCA + recent-3 | 1.854 | 2.142 | 1.552 |
| Two-stage FPCA + Residual-over-EWMA GRU | **1.761** | **1.993** | **1.453** |

MAE is in steps/min. The matched one-round column uses the two rounds the v1 GRU could score. The new online model scored all four one-round trials at 1.787 MAE over 5–30 seconds. Its MAE over the four zero-history trials was 2.096 with the GRU correction gated off. The holdout gap between the new GRU and its EWMA control was 0.011 steps/min.

The synthetic duration fixture trained at 60 and 180 seconds. Its estimated cruise increased from 152.389 to 167.611 steps/min, with 157.443 and 162.557 at 90 and 120 seconds. The duration probes checked finite forecasts and terminal hold through 3,600 seconds. Replaying the eight 400 m holdout rounds as open runs gave 2.714 MAE over 5–30 seconds. Both observation limits produced identical open forecasts. The longer-duration probes and open-mode replay use synthetic or reinterpreted data. The measured comparison covers the 400 m study protocol.

See [per-round holdout scores](holdout_by_round.csv), [per-round LOPO scores](lopo_by_round.csv), [LOPO summary](lopo_summary.csv), and [duration and open-mode checks](cross_duration_open.json).

## Studio use

The [frozen benchmark models](../../models/running_twostage_gru/) are for the `400m-development` group. Studio uses a two-stage prior and EWMA until it has a matched FPCA and GRU pair for `studio-motion` or `studio-guide`. The training command writes the pair into the selected feedback group’s model directory. Completed Studio archives supply the round points and causal issue times.

```powershell
.\.venv\Scripts\python.exe -m scripts.train_running_twostage PATH_TO_ROUND_ARCHIVE --feedback studio-motion --fit-before FIT_BOUNDARY_UTC --frozen-at VALIDATION_END_UTC
```

The two boundaries are timezone-aware timestamps. Studio loads the pair on restart. The online correction is down-weighted by personal history and duration support. Studies without open training rounds use EWMA for open forecasts.

For the live API, `rhythm_target: "free"` stores a null plan duration. `rhythm_target: "planned"` accepts `plan_duration_s` between 60 and 3,600 or an optional `distance_m` preset of 400, 800, or 1,000. The backend estimates duration from the median eligible pace over up to ten completed runs, with a fallback of 6 min/km. Sending both fields sets the duration override. Forecast windows use seconds since the detected motion start, and interruptions reset the online residual.
