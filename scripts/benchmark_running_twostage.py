"""Compare two-stage running forecasts on the 400 m split and causal four-fold LOPO."""

import argparse
from dataclasses import replace
import json
from pathlib import Path
from statistics import mean

import numpy as np
import pandas as pd

from beatdance.personal_rhythm import RecentResidual, utc_time
from beatdance.rhythm_baseline import available_history
from beatdance.rhythm_capture import write_json
from beatdance.rhythm_fpca import fit_running_fpca
from beatdance.rhythm_online import RunningEWMA, fit_running_gru
from . import evaluate_running_400m_controls as old
from .train_running_fpca_gru import chronological_split, load_running_rounds


OUTPUT = old.OUTPUT.parent / "running_twostage_benchmark"
MODEL_DIR = old.MODEL_DIR.parent / "running_twostage_gru"
PRIMARY = "two-stage FPCA + residual-over-EWMA GRU"
EWMA = "two-stage FPCA + EWMA-decay"
RECENT = "two-stage FPCA + recent-3"
FIXED = "two-stage FPCA"
METHODS = (PRIMARY, EWMA, RECENT, FIXED)
OLD_METHODS = (old.PRIMARY, old.EWMA, old.RECENT)


def fit_snapshot(records, fit_before, frozen_at, *, epochs):
    fitting, validation, _ = chronological_split(records, fit_before, frozen_at)
    if not fitting or not validation:
        return fit_running_fpca(records, frozen_at), None
    causal = {r.plan.round_id: fit_running_fpca(fitting, r.plan.started_at).predict(r.plan, fitting) for r in fitting}
    reference = fit_running_fpca(fitting, fit_before, frozen_at)
    validation_reference = replace(reference, frozen_at=reference.fit_before)
    validation_baselines = {r.plan.round_id: validation_reference.predict(r.plan, fitting) for r in validation}
    ewma = old.tune_ewma(validation, validation_baselines)
    model = fit_running_gru(fitting + validation, {**causal, **validation_baselines}, fit_before, frozen_at,
                            feedback=records[0].plan.feedback, synthetic=records[0].plan.synthetic,
                            alpha=ewma.alpha, gamma=ewma.gamma, epochs=epochs)
    return reference, model


def score(record, reference, model, history):
    plan = record.plan
    baseline = reference.predict(plan, history)
    issue_set = old.common_issues(record)
    if len(issue_set) != len(old.ISSUE_POSITIONS_S):
        raise ValueError(f"{plan.round_id} lacks the common 400 m benchmark issues")
    ewma = RunningEWMA(model.alpha, model.gamma) if model is not None else RunningEWMA()
    methods = {PRIMARY: model if model is not None else ewma, EWMA: ewma, RECENT: RecentResidual()}
    errors = {name: [] for name in METHODS}
    for issue in issue_set:
        inputs = (plan, baseline, issue.prefix, issue.targets, issue.published_s)
        predictions = {name: method.predict(*inputs) for name, method in methods.items()}
        predictions[FIXED] = old.fixed_values(baseline, issue.targets, plan.stride)
        for name, values in predictions.items():
            errors[name].append(tuple(abs(actual - prediction) for actual, prediction in zip(issue.truth, values, strict=True)))
    return [{"model": name, "participant_id": plan.participant_id, "round_id": plan.round_id,
             "prior_personal_rounds": baseline.personal_round_count,
             "gru_available": model is not None, "basis_fit_ids": " ".join(
                 row.round_id for group in reference.groups for row in group.population),
             "gru_fit_ids": " ".join(model.artifact["training_round_ids"]) if model else "",
             "validation_ids": " ".join(model.artifact["validation_round_ids"]) if model else "",
             "cutoff": baseline.cutoff_at,
             "regime": ("0_personal", "1_personal", "2plus_personal")[min(2, baseline.personal_round_count)],
             **old.trial_metrics(errors[name])} for name in METHODS]


def lopo(records, test_from, epochs):
    rows = []
    for person in old.PARTICIPANTS:
        cohort = [r for r in records if r.plan.participant_id != person]
        final = None
        for record in (r for r in records if r.plan.participant_id == person):
            origin = utc_time(record.plan.started_at)
            freeze = min(origin, test_from)
            if final is None or origin < test_from:
                days = sorted({utc_time(r.plan.started_at).replace(hour=0, minute=0, second=0, microsecond=0)
                               for r in cohort if utc_time(r.ended_at) <= freeze})
                snapshot = (fit_snapshot(cohort, days[-2] if len(days) >= 3 else days[-1], freeze, epochs=epochs)
                            if len(days) >= 2 else (fit_running_fpca(cohort, freeze), None))
                if origin >= test_from:
                    final = snapshot
            else:
                snapshot = final
            visible, _ = available_history(records, record.plan)
            # Held-out runner contributes only as personal history at prediction time.
            rows.extend(score(record, *snapshot, visible))
    return pd.DataFrame(rows)


def cross_duration(records, reference, gru, history, test_from):
    target = records[0]
    plan = target.plan
    results = []
    for known, lengths in ((True, [60, 90, 120, 180, 600, 1800, 3600]), (False, [90, 3600])):
        for length in lengths:
            variant = replace(plan, plan_length=length if known else None, plan_known=known,
                              observation_length=max(length + 30, 90))
            baseline = reference.predict(variant, history)
            issue = old.common_issues(target)[-1]
            predictions = gru.predict(variant, baseline, issue.prefix, issue.targets, issue.published_s)
            control = RunningEWMA(gru.alpha, gru.gamma).predict(
                variant, baseline, issue.prefix, issue.targets, issue.published_s)
            terminal = baseline.values[-7:]
            if len(set(terminal)) != 1 or not np.isfinite(predictions).all():
                raise ValueError("running forecast failed its terminal hold or finite-value check")
            open_mae = None
            if not known:
                errors = []
                for record in records:
                    open_plan = replace(variant, round_id=record.plan.round_id, started_at=record.plan.started_at,
                                        participant_id=record.plan.participant_id)
                    open_base = reference.predict(open_plan, history)
                    for replay in old.common_issues(record):
                        values = gru.predict(open_plan, open_base, replay.prefix, replay.targets, replay.published_s)
                        errors.extend(abs(x - y) for x, y in zip(values, replay.truth, strict=True))
                open_mae = mean(errors)
            results.append({"check": "400m-support-probe", "plan_known": known, "length": length if known else None,
                            "observation_length": variant.observation_length, "support": baseline.duration_support,
                            "reliability": gru.reliability(variant, baseline),
                            "start": baseline.values[:5], "terminal": terminal[-1],
                            "gru_minus_ewma_max": max(abs(x - y) for x, y in zip(predictions, control, strict=True)),
                            "open_replay_mae": open_mae})
    if any(results[-1][key] != results[-2][key] for key in ("start", "terminal", "open_replay_mae")):
        raise ValueError("open prediction depends on the observation horizon")

    # Known-truth cadence curves give the duration interpolation test a second training duration.
    fixture = []
    template = records[0]
    for length, level in ((60, 150.0), (180, 170.0)):
        altered = replace(template.plan, round_id=f"synthetic-{length}", participant_id=f"fixture-{length}",
                          plan_length=length, started_at="2026-11-01T00:00:00+00:00", synthetic=True)
        points = tuple(replace(template.points[0], x=x, value=level - max(0, 25 - x) / 2)
                       for x in altered.coordinates)
        fixture.append(replace(template, plan=altered, points=points, elapsed_s=length,
                               ended_at="2026-11-01T00:03:00+00:00", actions=(), decisions=()))
    synthetic = fit_running_fpca(fixture, test_from)
    estimates = []
    for length in (60, 90, 120, 180):
        prediction = synthetic.predict(replace(plan, plan_length=length, synthetic=True))
        estimates.append(float(prediction.values[-1]))
    if not all(a < b for a, b in zip(estimates, estimates[1:])):
        raise ValueError("cross-duration fit failed interpolation of the known-truth curves")
    results.extend({"check": "synthetic-interpolation", "plan_known": True, "length": length, "terminal": estimate}
                   for length, estimate in zip((60, 90, 120, 180), estimates, strict=True))
    return results


def run(output, artifacts, epochs, reuse_v1_lopo):
    import torch

    torch.set_num_threads(1)
    config = json.loads((old.MODEL_DIR / "training_config.json").read_text(encoding="utf-8"))
    fit_before, test_from = (utc_time(config[key]) for key in ("fit_before", "test_from"))
    records = load_running_rounds(old.DATASET, config["horizon_s"])
    fitting, validation, test = chronological_split(records, fit_before, test_from)
    if (len(fitting), len(validation), len(test)) != (16, 8, 8):
        raise ValueError("expected the published 16/8/8 chronological split")
    reference, model = fit_snapshot(records, fit_before, test_from, epochs=epochs)
    _, _, old_holdout = old.evaluate_holdout(old.MODEL_DIR, fitting, validation, test, fit_before, test_from)
    old_holdout = old_holdout[old_holdout.model.isin(OLD_METHODS)]
    holdout = pd.concat([old_holdout, pd.DataFrame([row for r in test for row in score(
        r, reference, model, fitting + validation)])], ignore_index=True)
    new_lopo = lopo(records, test_from, epochs)
    if reuse_v1_lopo:
        old_lopo = pd.read_csv(old.OUTPUT / "lopo_cold_start_by_trial.csv")
    else:
        _, old_lopo = old.evaluate_lopo(records, config, test_from)
    old_lopo = old_lopo[old_lopo.model.isin(OLD_METHODS)]
    all_lopo = pd.concat([old_lopo, new_lopo], ignore_index=True)
    shared_ids = old_lopo[(old_lopo.model == old.PRIMARY) & old_lopo.next_mae.notna()].round_id
    all_lopo["shared_v1_gru"] = all_lopo.round_id.isin(shared_ids)

    def person_average(rows):
        by_person = rows.groupby(["regime", "model", "participant_id"])[old.METRICS].mean()
        return by_person.groupby(level=["regime", "model"]).mean()

    summary = person_average(all_lopo)
    summary["scored_rounds"] = all_lopo.groupby(["regime", "model"]).next_mae.count()
    matched = person_average(all_lopo[all_lopo.shared_v1_gru])
    summary = summary.join(matched.add_prefix("shared_"))
    holdout_summary = holdout.groupby("model")[old.METRICS].mean()
    checks = cross_duration(test, reference, model, fitting + validation, test_from)
    output.mkdir(parents=True, exist_ok=True)
    holdout.to_csv(output / "holdout_by_round.csv", index=False)
    holdout_summary.to_csv(output / "holdout_summary.csv")
    all_lopo.to_csv(output / "lopo_by_round.csv", index=False)
    summary.to_csv(output / "lopo_summary.csv")
    write_json(output / "cross_duration_open.json", checks)
    write_json(output / "benchmark_config.json", {**config, "twostage_epochs": epochs, "reused_v1_lopo": reuse_v1_lopo,
                                                  "v1_model_dir": old.MODEL_DIR.name})
    if artifacts:
        artifacts.mkdir(parents=True, exist_ok=True)
        write_json(artifacts / "fpca.json", reference.to_dict())
        write_json(artifacts / "gru.json", model.artifact)
    print(holdout_summary.round(3).to_string(), flush=True)
    print(summary.loc["1_personal"].round(3).to_string(), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    parser.add_argument("--artifacts", type=Path, default=MODEL_DIR)
    parser.add_argument("--epochs", type=int, default=30)
    parser.add_argument("--reuse-v1-lopo", action="store_true", help="reuse the published per-round v1 results")
    args = parser.parse_args()
    run(args.output, args.artifacts, args.epochs, args.reuse_v1_lopo)
