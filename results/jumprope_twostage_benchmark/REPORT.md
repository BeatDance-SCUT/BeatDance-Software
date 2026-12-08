# Jump-rope forecast benchmark

Reproduce with `python -m scripts.benchmark_jumprope_twostage --feedback off --epochs 30`.

Scored 13 of 27 stopped real recordings in the `off` protocol group. 0 had a documented jump target. Errors are against detector-derived cadence from five-jump blocks, in jumps/min. Each issue uses the material available by its recorded confirmation time. Invalid target windows are excluded for every method. Each round contributes equally to the table.

Training ends before 2026-12-04T12:10:51.318880+00:00. The validation block ends before 2026-12-04T12:53:09.675599+00:00. The GRU selected epoch 0 of the training run. The training/validation round IDs are in `gru.json`.

Causal leave-one-round-out fits on earlier completed rounds only. Its latest earlier round supplies validation when possible. The cold subset covers 0–1 eligible personal rounds. The trip subset uses the first two valid windows after a recorded or cadence-detected interruption. The open replay passes no end count and uses a steady cruise prior after jump 15.

| Evaluation | Scored rounds | FPCA + GRU | EWMA-decay | recent-3 | current-frequency | two-stage FPCA only |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| chronological test | 1 | 19.460 | 19.460 | 24.320 | 22.581 | 22.548 |
| causal-LOO | 13 | 17.776 | 17.776 | 16.882 | 15.629 | 29.282 |
| causal-LOO cold (0–1 personal) | 10 | 18.112 | 18.112 | 16.255 | 14.928 | 30.530 |
| causal-LOO trip restart | 9 | 23.733 | 23.733 | 24.735 | 19.799 | 28.188 |
| open replay | 1 | 19.460 | 19.460 | 24.320 | 22.581 | 22.548 |

The GRU gate was eligible on 3 causal-LOO rounds. Zero-gate cases share the EWMA prediction. Recent-3 uses the median of the latest three valid residuals within the current span. Current frequency holds the last observed five-jump cadence.

The legacy participant field is used as a grouping key, including the generic 访客 label. Unlabeled recordings are treated as separate participants. The generic label may combine different people. The small chronological holdout and detector-derived labels limit claims about generalization. Cross-target probes in `cross_target.json` replay one real prefix with hypothetical targets. They check shared startup offsets, finite predictions and terminal hold. Documented planned rounds are needed to measure planned-body forecast accuracy.

The chronological validation selected the initial zero-correction GRU. The held-out GRU and EWMA scores are therefore identical.

Legacy captures without a feedback field are grouped as `off`. These artifacts support research replay. The live model loader requires a paired artifact from the matching `studio-motion` or `studio-guide` protocol. With the available recordings, live jump rope uses its personal FPCA plus EWMA fallback. For a Studio protocol dataset, `--feedback` selects the protocol and `--artifacts` can write the pair to `models/jumprope_twostage_gru/<protocol>/`.

## Motion boundary audit

The recording `169f66e7a51b4adea183aabc64ae2693` previously retained 35 of 225 confirmations with an effective start at 53.368 s. Before that point the median confirmed spacing was 0.265 s, and 145 of 190 intervals fell below the old 0.280 s startup filter. The production replay already accepts waveform crossings down to 90% of that period. Using its 0.252 s tolerance for startup moves the effective start to 1.968 s and retains 225 of 225 confirmations. The four-action, waveform-evidence and regularity checks still apply. See `recordings.json` for the replay inventory.
