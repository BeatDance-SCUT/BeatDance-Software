"""Replay real jump-rope captures with causal, common six-window forecast targets."""

import argparse
from collections import defaultdict
from dataclasses import replace
from datetime import timedelta
import csv
import json
from pathlib import Path
from statistics import mean

import numpy as np

from beatdance.motion_bounds import MotionBoundsTracker
from beatdance.paths import DEFAULT_RECORDINGS, RESULTS_ROOT
from beatdance.personal_rhythm import JUMP_HORIZON, RecentResidual, jump_baseline_at, utc_time
from beatdance.recordings import load_raw_csv
from beatdance.rhythm_capture import ROUND_FILE, read_round, write_json
from beatdance.rhythm_fpca import fit_jump_fpca, jump_plan
from beatdance.rhythm_online import JumpEWMA, fit_jump_gru, issues
from beatdance.studio.records import recorded_jump_round, source_events
from beatdance.studio.sport import legacy_sport


OUTPUT = RESULTS_ROOT / "jumprope_twostage_benchmark"
PROBE = "169f66e7a51b4adea183aabc64ae2693"
METHODS = ("FPCA + GRU", "EWMA-decay", "recent-3", "current-frequency", "two-stage FPCA only")


def load_data(root, feedback):
    records, audit = [], []
    for path in sorted(root.rglob("session.json")):
        meta = json.loads(path.read_text(encoding="utf-8-sig"))
        labels = meta.get("labels") or {}
        if (legacy_sport(meta) != "jump-rope" or meta.get("status") != "stopped" or meta.get("synthetic")
                or str(labels.get("activity", "")).lower().startswith(("synthetic", "合成"))):
            continue
        raw = path.with_name("imu_raw.csv")
        if not raw.is_file():
            continue
        archive = path.with_name(ROUND_FILE)
        saved = read_round(archive) if archive.is_file() else None
        protocol = saved.plan.feedback if saved else meta.get("feedback", "off")
        if protocol != feedback or saved and saved.plan.synthetic:
            continue
        tracker = MotionBoundsTracker("jump-rope")
        confirmations = []
        events, duration, _ = source_events(load_raw_csv(raw), "jump-rope", bounds=tracker,
                                            jump_confirmations=confirmations)
        bounds = tracker.finish(duration)
        participant = (saved.plan.participant_id if saved else
                       meta.get("participant_id") or labels.get("participant") or f"unknown-{path.parent.name}")
        target = saved.plan.plan_length if saved and saved.plan.plan_known else None
        if not saved and meta.get("plan_known"):
            target = meta.get("plan_jump_count")
        plan = jump_plan(path.parent.name, str(participant), target, meta["started_at_utc"], feedback=protocol)
        if saved and saved.plan.windowed_jumps:
            record = saved if bounds["baseline_eligible"] else None
        else:
            record = recorded_jump_round(plan, confirmations, bounds, duration, replay=True)
        usable = record is not None and any(issues(record, record.baseline))
        audit.append({"capture": path.parent.relative_to(root).as_posix(), "detected": len(events),
                      "active": bounds["active_event_count"], "eligible": bounds["baseline_eligible"],
                      "scored": usable, "target_jumps": target, "start_s": bounds["effective_start_s"],
                      "end_s": bounds["effective_end_s"], "active_s": bounds["active_duration_s"],
                      "rejections": bounds["rejection_reasons"]})
        if usable:
            records.append(record)
    return sorted(records, key=lambda r: r.plan.started_at), audit


def fit_snapshot(records, fit_before, frozen_at, epochs):
    fitting = [r for r in records if utc_time(r.plan.started_at) < fit_before and utc_time(r.ended_at) <= fit_before]
    validation = [r for r in records if fit_before <= utc_time(r.plan.started_at) < frozen_at
                  and utc_time(r.ended_at) <= frozen_at]
    reference = fit_jump_fpca(fitting, fit_before, frozen_at)
    if not fitting or not validation:
        return reference, None
    causal = {r.plan.round_id: fit_jump_fpca(fitting, r.plan.started_at).predict(r.plan, fitting) for r in fitting}
    validation_reference = replace(reference, frozen_at=reference.fit_before)
    causal.update({r.plan.round_id: validation_reference.predict(r.plan, fitting + validation) for r in validation})
    model = fit_jump_gru(fitting + validation, causal, fit_before, frozen_at,
                         feedback=records[0].plan.feedback, epochs=epochs)
    return reference, model


def score(record, reference, model, history, split):
    baseline = reference.predict(record.plan, history)
    ewma = JumpEWMA(model.alpha, model.gamma) if model else JumpEWMA()
    recent = RecentResidual()
    plan = record.plan
    gate = model.reliability(plan, baseline) if model and model.supports(plan, baseline) else 0.
    for issue in issues(record, baseline):
        inputs = plan, baseline, issue.prefix, issue.targets, issue.published_s
        point = issue.prefix[-1]
        fixed = tuple(jump_baseline_at(baseline, x) for x in issue.targets)
        all_values = ((model or ewma).predict(*inputs), ewma.predict(*inputs),
                      recent.predict(*inputs), (point.value,) * len(fixed), fixed)
        for method, values in zip(METHODS, all_values, strict=True):
            for target, truth, prediction in zip(issue.targets, issue.truth, values, strict=True):
                yield {"split": split, "round": plan.round_id, "method": method,
                       "personal_rounds": baseline.personal_round_count, "gate_support": gate,
                       "trip_restart": point.pause_count > 0 and point.since_restart <= 2,
                       "position": issue.position, "published_s": issue.published_s,
                       "horizon": (target - issue.position) // plan.stride, "truth": truth,
                       "prediction": prediction, "absolute_error": abs(truth - prediction)}


def checks(record, reference, model, history):
    rows = []
    for target in (None, 30, 57, 100, 200, 300, 500, 1000, 2000):
        plan = jump_plan(record.plan.round_id, record.plan.participant_id, target, record.plan.started_at,
                         feedback=record.plan.feedback)
        baseline = reference.predict(plan, history)
        issue = next(issues(replace(record, plan=plan), baseline))
        pred = (model or JumpEWMA()).predict(plan, baseline, issue.prefix, issue.targets, issue.published_s)
        hold = JUMP_HORIZON + int(target is not None)
        assert np.isfinite(pred).all() and len(set(baseline.values[-hold:])) == 1
        rows.append({"target_jumps": target, "cruise": baseline.cruise_level, "startup": baseline.values[:3],
                     "terminal": baseline.values[-1], "body_support": baseline.duration_support,
                     "gru_support": model.reliability(plan, baseline) if model else 0., "finite": True})
    offsets = [np.asarray(row["startup"]) - row["cruise"] for row in rows]
    assert np.allclose(offsets, offsets[0])
    return rows


def write_report(output, records, audit, scores, model, fit_before, freeze, command, feedback):
    grouped = defaultdict(list)
    for row in scores:
        key = row["split"]
        tags = [key]
        if key == "causal-LOO" and row["personal_rounds"] <= 1:
            tags.append("causal-LOO cold (0–1 personal)")
        if key == "causal-LOO" and row["trip_restart"]:
            tags.append("causal-LOO trip restart")
        for tag in tags:
            grouped[tag, row["method"], row["round"]].append(row["absolute_error"])
    metrics = defaultdict(list)
    for (subset, method, _), errors in grouped.items():
        metrics[subset, method].append(mean(errors))
    with (output / "scores.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(scores[0]))
        writer.writeheader()
        writer.writerows(scores)
    lines = ["# Jump-rope forecast benchmark", "", f"Reproduce with `{command}`.", "",
             f"Scored {len(records)} of {len(audit)} stopped real recordings in the `{feedback}` protocol group. "
             f"{sum(r.plan.plan_known for r in records)} had a documented jump target. "
             "Errors are against detector-derived cadence from five-jump blocks, in jumps/min. "
             "Each issue uses the material available by its recorded confirmation time. "
             "Invalid target windows are excluded for every method. Each round contributes equally to the table.", "",
             f"Training ends before {fit_before.isoformat()}. The validation block ends before {freeze.isoformat()}. "
             f"The GRU selected epoch {model.artifact['best_epoch']} of the training run. "
             f"The training/validation round IDs are in `gru.json`.", "",
             "Causal leave-one-round-out fits on earlier completed rounds only. "
             "Its latest earlier round supplies validation when possible. "
             "The cold subset covers 0–1 eligible personal rounds. The trip subset uses the first two valid "
             "windows after a recorded or cadence-detected interruption. "
             "The open replay passes no end count and uses a steady cruise prior after jump 15.", "",
             "| Evaluation | Scored rounds | " + " | ".join(METHODS) + " |",
             "| --- | ---: | " + " | ".join(["---:"] * len(METHODS)) + " |"]
    for subset in dict.fromkeys(tag for tag, _, _ in grouped):
        count = len(metrics[subset, METHODS[0]])
        errors = " | ".join(f"{mean(metrics[subset, method]):.3f}" for method in METHODS)
        lines.append(f"| {subset} | {count} | {errors} |")
    active = {row["round"] for row in scores if row["split"] == "causal-LOO" and row["gate_support"] > 0}
    lines.extend(["", f"The GRU gate was eligible on {len(active)} causal-LOO rounds. "
                  "Zero-gate cases share the EWMA prediction. "
                  "Recent-3 uses the median of the latest three valid residuals within the current span. "
                  "Current frequency holds the last observed five-jump cadence.", "",
                  "The legacy participant field is used as a grouping key, including the generic 访客 label. "
                  "Unlabeled recordings are treated as separate participants. The generic label may combine different people. "
                  "The small chronological holdout and detector-derived labels limit claims about generalization. "
                  "Cross-target probes in `cross_target.json` replay one real prefix with hypothetical targets. "
                  "They check shared startup offsets, finite predictions and terminal hold. "
                  "Documented planned rounds are needed to measure planned-body forecast accuracy.", ""])
    if model.artifact["best_epoch"] == 0:
        lines += ["The chronological validation selected the initial zero-correction GRU. "
                  "The held-out GRU and EWMA scores are therefore identical.", ""]
    if feedback == "off":
        lines += ["Legacy captures without a feedback field are grouped as `off`. "
                  "These artifacts support research replay. The live model loader requires a paired artifact "
                  "from the matching `studio-motion` or `studio-guide` protocol. "
                  "With the available recordings, live jump rope uses its personal FPCA plus EWMA fallback. "
                  "For a Studio protocol dataset, `--feedback` selects the protocol and `--artifacts` can "
                  "write the pair to `models/jumprope_twostage_gru/<protocol>/`.", ""]
    if any(row["capture"].endswith(PROBE) for row in audit):
        probe = next(row for row in audit if row["capture"].endswith(PROBE))
        lines += ["## Motion boundary audit", "",
                  f"The recording `{PROBE}` previously retained 35 of 225 confirmations "
                  "with an effective start at 53.368 s. Before that point the median confirmed spacing "
                  "was 0.265 s, and 145 of 190 intervals fell below the old 0.280 s startup filter. "
                  "The production replay already accepts waveform crossings down to 90% of that period. "
                  f"Using its 0.252 s tolerance for startup moves the effective start to {probe['start_s']:.3f} s "
                  f"and retains {probe['active']} of {probe['detected']} confirmations. "
                  "The four-action, waveform-evidence and regularity checks still apply. "
                  "See `recordings.json` for the replay inventory.", ""]
    (output / "REPORT.md").write_text("\n".join(lines), encoding="utf-8")


def run(root, output, feedback, epochs, artifacts=None):
    import torch

    torch.set_num_threads(1)
    records, audit = load_data(root, feedback)
    if len(records) < 3:
        raise ValueError("need at least three eligible jump-rope recordings to split chronologically")
    fit_before = utc_time(records[-2].plan.started_at)
    freeze = utc_time(records[-1].plan.started_at)
    reference, model = fit_snapshot(records, fit_before, freeze, epochs)
    if model is None:
        raise ValueError("training and validation need separate completed rounds")
    test = [r for r in records if utc_time(r.plan.started_at) >= freeze]
    scores = [row for record in test for row in score(record, reference, model, records, "chronological test")]
    for record in records:
        origin = utc_time(record.plan.started_at)
        prior = [r for r in records if utc_time(r.plan.started_at) < origin and utc_time(r.ended_at) <= origin]
        boundary = utc_time(prior[-1].plan.started_at) if len(prior) >= 2 else origin - timedelta(seconds=1)
        loo_ref, loo_model = fit_snapshot(prior, boundary, origin, epochs)
        scores.extend(score(record, loo_ref, loo_model, prior, "causal-LOO"))
    for record in test:
        open_plan = jump_plan(record.plan.round_id, record.plan.participant_id, None, record.plan.started_at,
                              feedback=record.plan.feedback)
        scores.extend(score(replace(record, plan=open_plan), reference, model, records, "open replay"))
    output.mkdir(parents=True, exist_ok=True)
    write_json(output / "recordings.json", audit)
    write_json(output / "cross_target.json", checks(test[0], reference, model, records))
    write_json(output / "fpca.json", reference.to_dict())
    write_json(output / "gru.json", model.artifact)
    if artifacts is not None and artifacts.resolve() != output.resolve():
        artifacts.mkdir(parents=True, exist_ok=True)
        write_json(artifacts / "fpca.json", reference.to_dict())
        write_json(artifacts / "gru.json", model.artifact)
    command = f"python -m scripts.benchmark_jumprope_twostage --feedback {feedback} --epochs {epochs}"
    write_report(output, records, audit, scores, model, fit_before, freeze, command, feedback)
    print((output / "REPORT.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--recordings", type=Path, default=DEFAULT_RECORDINGS)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    parser.add_argument("--artifacts", type=Path, help="also export the paired model artifacts to this directory")
    parser.add_argument("--feedback", default="off")
    parser.add_argument("--epochs", type=int, default=30)
    args = parser.parse_args()
    run(args.recordings, args.output, args.feedback, args.epochs, args.artifacts)
