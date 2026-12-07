"""Train and validate FPCA plus a causal GRU residual model for running."""

import argparse
from dataclasses import asdict, replace
from pathlib import Path

import pandas as pd

from beatdance.personal_rhythm import utc_time
from beatdance.rhythm_baseline import predict_baseline
from beatdance.rhythm_capture import load_rounds, write_json, write_round
from beatdance.rhythm_fpca import fit_fpca_reference
from beatdance.rhythm_online import fit_gru, issues, online_comparison
from .replay_running_fpca_gru import replay_record


FPCA_VERSION = "fpca-mean-v1"
INITIALIZATIONS = ("torch-default", "xavier-orthogonal")
GRU_SELECTION_FIELDS = ("initialization", "seed", "batch_seed", "best_epoch", "validation_mae")


def _crop(record, horizon):
    plan = replace(record.plan, plan_length=horizon, plan_known=True)
    points = tuple(p for p in record.points if p.x <= horizon)
    if plan.coordinates != tuple(p.x for p in points):
        raise ValueError(f"{plan.round_id} does not cover the declared evaluation horizon")
    return replace(record, plan=plan, baseline=predict_baseline(plan), elapsed_s=horizon, points=points,
                   actions=tuple(e for e in record.actions if e.event_s <= horizon),
                   gaps=tuple((left, min(right, horizon)) for left, right in record.gaps if left < horizon),
                   decisions=tuple(d for d in record.decisions if d.published_s <= horizon),
                   predictions=(), tail_coverage_s=0.0)


def _real_ids(provenance):
    rows = pd.read_csv(provenance)
    return {f"400m-{row.participant_id}-{row.trial:02d}"
            for row in rows.itertuples() if row.source_kind == "observed"}


def _baseline_mae(records, baselines):
    data = []
    for record in records:
        baseline = baselines[record.plan.round_id]
        values = dict(zip(baseline.coordinates, baseline.values, strict=True))
        errors = [abs(p.value - values[p.x]) for p in record.points
                  if p.value is not None and values[p.x] is not None]
        if errors:
            data.append((record.plan.participant_id, sum(errors) / len(errors)))
    return float(pd.DataFrame(data, columns=["participant_id", "mae"]).groupby("participant_id").mae.mean().mean())


def _cold_start_baseline(record):
    baseline = record.baseline
    probe = replace(baseline, values=(0.0,) * len(baseline.coordinates))
    first = next(issues(record, probe, common_targets=False), None)
    if first is None:
        return baseline, None
    measured = first.prefix[-1].value
    # Only the already released first valid window seeds this training round.
    return replace(baseline, values=(measured,) * len(baseline.coordinates),
                   source="first-valid-window", model_version="first-window-level-v1"), first.published_s


def _training_baselines(records, components, cold_start_ids):
    baselines, release_times = {}, {}
    for record in records:
        plan = record.plan
        reference = fit_fpca_reference(records, plan.started_at, components=components)
        if reference.groups:
            baseline = reference.predict(plan, records)
        elif plan.round_id in cold_start_ids:
            baseline, release = _cold_start_baseline(record)
            if release is not None:
                release_times[plan.round_id] = release
        else:
            baseline = record.baseline
        baselines[plan.round_id] = baseline
    return baselines, release_times


def _online_report(test, baselines, model, output):
    frame = pd.DataFrame([row for r in test for row in online_comparison(r, baselines[r.plan.round_id], model)])
    frame.to_csv(output / "holdout_online_errors.csv", index=False)
    keys = ["model", "participant_id", "round_id"]
    per_issue = frame.groupby([*keys, "published_s"]).absolute_error.mean()
    horizon = per_issue.groupby(level=keys).mean().rename("horizon_mae")
    nxt = frame[frame.horizon == 1].groupby(keys).absolute_error.mean().rename("next_mae")
    by_round = pd.concat([horizon, nxt], axis=1)
    by_round.to_csv(output / "holdout_online_by_round.csv")
    return by_round.groupby(level=keys[:2]).mean().groupby(level="model").mean().reset_index().to_dict("records")


def load_running_rounds(archive, horizon):
    records = sorted((_crop(r, horizon) for r in load_rounds(archive)), key=lambda r: r.plan.started_at)
    if not records:
        raise ValueError("input archive does not contain any rounds")
    group, = {r.plan.group for r in records}
    if group[0] != "running" or horizon < 10 or horizon % 5:
        raise ValueError("running horizon must be at least 10 seconds and divisible by five")
    return records


def chronological_split(records, fit_before, test_from):
    fit_before, test_from = utc_time(fit_before), utc_time(test_from)
    if fit_before >= test_from:
        raise ValueError("fit and test boundaries must be chronological")
    fitting = [r for r in records if utc_time(r.plan.started_at) < fit_before and utc_time(r.ended_at) <= fit_before]
    validation = [r for r in records if fit_before <= utc_time(r.plan.started_at) < test_from
                  and utc_time(r.ended_at) <= test_from]
    test = [r for r in records if utc_time(r.plan.started_at) >= test_from]
    return fitting, validation, test


def reference_candidates(fitting, validation, fit_before):
    # Select the shape rank using validation only. The training reference stays fixed there.
    shapes = []
    for components in (1, 2, 3):
        reference = fit_fpca_reference(fitting, fit_before, components=components)
        if not reference.groups or len(reference.groups[0].components) != components:
            continue
        forecasts = {r.plan.round_id: reference.predict(r.plan, fitting) for r in validation}
        shapes.append((components, _baseline_mae(validation, forecasts), reference, forecasts))
    return sorted(shapes, key=lambda item: (item[1], item[0]))


def fit_residual_grus(fitting, validation, fit_before, frozen_at, shape, cold_start_ids, *,
                      seeds, epochs, verbose=False):
    components, _, _, validation_baselines = shape
    sport, _, _, group_tag, feedback = fitting[0].plan.group
    fitting_baselines, release_times = _training_baselines(fitting, components, cold_start_ids)
    candidates = []
    for method in INITIALIZATIONS:
        for seed in seeds:
            model = fit_gru(fitting + validation, {**fitting_baselines, **validation_baselines},
                            fit_before, frozen_at, sport=sport, synthetic=group_tag, feedback=feedback,
                            epochs=epochs, seed=seed, batch_seed=410, initialization=method,
                            baseline_versions=(FPCA_VERSION,), use_baseline_coefficients=False,
                            training_release_times=release_times)
            candidates.append(model)
            if verbose:
                print(f"{method:<18} seed {seed:>3}: validation MAE {model.artifact['validation_mae']:.4f}", flush=True)
    return sorted(candidates, key=lambda model: model.artifact["validation_mae"]), release_times


def train(archive, provenance, output, fit_before, test_from, *, horizon=90, seeds=(7, 11, 23), epochs=40,
          cold_start_rounds=()):
    import torch

    torch.set_num_threads(1)
    fit_before, test_from = utc_time(fit_before), utc_time(test_from)
    real_ids = _real_ids(provenance) if provenance is not None else set()
    cold_start_ids = real_ids | set(cold_start_rounds)
    records = load_running_rounds(archive, horizon)
    fitting, validation, test = chronological_split(records, fit_before, test_from)
    if not fitting or not validation or not test:
        raise ValueError("fit, validation and test periods must each contain complete rounds")
    if not cold_start_ids <= {r.plan.round_id for r in fitting}:
        raise ValueError("cold-start rounds must belong to the fitting period")

    shapes = reference_candidates(fitting, validation, fit_before)
    if not shapes:
        raise ValueError("insufficient fitted FPCA reference curves")
    components, fpca_validation_mae, reference, _ = shapes[0]
    ranked, release_times = fit_residual_grus(fitting, validation, fit_before, test_from, shapes[0],
                                            cold_start_ids, seeds=seeds, epochs=epochs, verbose=True)
    chosen = ranked[0]
    output.mkdir(parents=True, exist_ok=True)
    pd.DataFrame([{"components": k, "validation_mae": error} for k, error, _, _ in sorted(shapes)]).to_csv(
        output / "fpca_selection.csv", index=False)
    fields = GRU_SELECTION_FIELDS
    pd.DataFrame([{field: m.artifact[field] for field in fields} for m in ranked]).to_csv(
        output / "gru_initialization.csv", index=False)

    # The final test rounds enter neither model selection nor the history used for evaluation.
    frozen = replace(reference, frozen_at=test_from.isoformat())
    history = fitting + validation
    test_baselines = {r.plan.round_id: frozen.predict(r.plan, history) for r in test}
    results = _online_report(test, test_baselines, chosen, output)
    config = {
        "archive": archive.as_posix(), "fit_before": fit_before.isoformat(), "test_from": test_from.isoformat(),
        "horizon_s": horizon, "epochs": epochs, "seeds": list(seeds), "cold_start_rounds": list(cold_start_rounds),
    }
    if provenance is not None:
        config["provenance"] = provenance.as_posix()
    write_json(output / "training_config.json", config)
    write_json(output / "fpca.json", asdict(frozen))
    artifact = dict(chosen.artifact)
    if not artifact["synthetic"]:
        artifact.pop("synthetic")
    write_json(output / "gru.json", artifact)
    example = replay_record(test[0], frozen, chosen, history, min(30, horizon - 5))
    if example is None:
        for record in test:
            example = replay_record(record, frozen, chosen, history, None)
            if example is not None:
                break
    write_json(output / "inference_example.json", example)
    for index, record in enumerate(history, 1):
        folder = output / "history" / f"{index:03d}"
        folder.mkdir(parents=True, exist_ok=True)
        historical = replace(record, actions=(), decisions=(), predictions=(), gaps=())
        write_round(folder / "rhythm_round.json", historical, omit_default_source=True)
    pd.DataFrame([{"round_id": r.plan.round_id, "participant_id": r.plan.participant_id, "split": purpose}
                  for purpose, rows in (("fit", fitting), ("validation", validation), ("held-out", test))
                  for r in rows]).to_csv(output / "split.csv", index=False)
    training_ids = chosen.artifact["training_round_ids"]
    metrics = {
        "horizon_s": horizon, "step_window_s": 5, "max_forecast_s": 30,
        "counts": {"fit": len(fitting), "validation": len(validation), "held_out": len(test)},
        "gru_fit_rounds": len(training_ids),
        "cold_start_release_s": {key: val for key, val in release_times.items() if key in training_ids},
        "fpca_components": components, "fpca_validation_mae": fpca_validation_mae,
        "held_out_fpca_mae": _baseline_mae(test, test_baselines),
        "selected_gru": {field: chosen.artifact[field] for field in fields},
        "holdout_online": results,
    }
    if provenance is not None:
        metrics["fit_observed_ids"] = [r.plan.round_id for r in fitting if r.plan.round_id in real_ids]
        metrics["gru_observed_ids"] = [round_id for round_id in training_ids if round_id in real_ids]
    write_json(output / "summary.json", metrics)
    print(pd.DataFrame(results).round(3).to_string(index=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("provenance", type=Path, nargs="?", help="optional source manifest for historical runs")
    parser.add_argument("output", type=Path)
    parser.add_argument("--fit-before", required=True, help="UTC timestamp ending the fitting period")
    parser.add_argument("--test-from", required=True, help="UTC timestamp starting the held-out period")
    parser.add_argument("--horizon", type=int, default=90)
    parser.add_argument("--seeds", nargs="+", type=int, default=(7, 11, 23))
    parser.add_argument("--epochs", type=int, default=40)
    parser.add_argument("--cold-start-rounds", nargs="+", default=())
    args = parser.parse_args()
    train(args.archive, args.provenance, args.output, args.fit_before, args.test_from,
          horizon=args.horizon, seeds=args.seeds, epochs=args.epochs, cold_start_rounds=args.cold_start_rounds)
