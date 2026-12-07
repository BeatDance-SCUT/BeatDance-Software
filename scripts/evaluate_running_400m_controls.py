"""Evaluate the frozen 400 m model and controls on the date holdout and causal LOPO."""

import argparse
from dataclasses import dataclass, replace
import json
from math import isfinite
from pathlib import Path
from statistics import mean

import pandas as pd

from beatdance.paths import PROJECT_ROOT
from beatdance.personal_rhythm import RecentResidual, utc_time
from beatdance.rhythm_baseline import available_history, predict_baseline, select_node_parameters
from beatdance.rhythm_capture import load_rounds
from beatdance.rhythm_fpca import FunctionalBaseline, fit_fpca_reference
from beatdance.rhythm_online import GRUForecast, issues
from .replay_running_fpca_gru import DATASET, MODEL_DIR
from .train_running_fpca_gru import (
    chronological_split,
    fit_residual_grus,
    load_running_rounds,
    reference_candidates,
)


OUTPUT = PROJECT_ROOT / "results" / "running_400m_baseline_study"
PARTICIPANTS = ("P01", "P02", "P03", "P04")
HORIZONS_S = (5, 10, 15, 20, 25, 30)
ISSUE_POSITIONS_S = HORIZONS_S
ALPHAS = (0.2, 0.4, 0.6, 0.8, 1.0)
GAMMAS = (0.0, 0.25, 0.5, 0.75, 0.9, 1.0)
PRIMARY = "FPCA + GRU"
FIXED_FPCA = "fixed-FPCA"
CURRENT = "current-frequency"
RECENT = "FPCA + recent-3"
EWMA = "FPCA + EWMA-decay"
BASELINES = ("mean", "median", "nodes", "point-median")
RANKS = (1, 2, 3)
HOLDOUT_BASELINES = (*BASELINES, *(f"{FIXED_FPCA} ({k})" for k in RANKS))
HOLDOUT_MODELS = (PRIMARY, *HOLDOUT_BASELINES, CURRENT, RECENT, EWMA)
LOPO_MODELS = (PRIMARY, FIXED_FPCA, "nodes", CURRENT, RECENT, EWMA)
METRICS = ["next_mae", "horizon_mae"]


def role(model):
    if model == PRIMARY:
        return "primary"
    return "online-control" if model in (CURRENT, RECENT, EWMA) else "baseline-control"


def round_ids(records):
    return tuple(record.plan.round_id for record in records)


def common_issues(record):
    # The decision mask comes from the archive and never depends on a model's forecasts.
    probe = replace(record.baseline, values=(0.0,) * len(record.plan.coordinates))
    first = {}
    for issue in issues(record, probe):
        leads = tuple(target - issue.position for target in issue.targets)
        if issue.position in ISSUE_POSITIONS_S and leads == HORIZONS_S and issue.published_s < issue.targets[0]:
            first.setdefault(issue.position, issue)
    return tuple(first[position] for position in ISSUE_POSITIONS_S if position in first)


def fixed_values(baseline, coordinates, stride):
    return tuple(baseline.values[x // stride - 1] for x in coordinates)


@dataclass(frozen=True)
class EWMAParameters:
    alpha: float
    gamma: float
    validation_mae: float
    validation_round_ids: tuple


def ewma_forecast(plan, baseline, issue, alpha, gamma):
    # Reset at a gap or a change of segment. The input is the as-published prefix.
    residual = None
    for point in issue.prefix:
        base = baseline.values[point.x // plan.stride - 1]
        if point.value is None or base is None or point.span != issue.prefix[-1].span:
            residual = None
            continue
        observed = point.value - base
        residual = observed if residual is None else alpha * observed + (1 - alpha) * residual
    levels = fixed_values(baseline, issue.targets, plan.stride)
    return tuple(max(0.0, base + gamma ** ((target - issue.position) // plan.stride) * residual)
                 for target, base in zip(issue.targets, levels, strict=True))


def tune_ewma(validation, baselines):
    trials = [(r, common_issues(r)) for r in validation]
    if not trials or any(not issue_set for _, issue_set in trials):
        raise ValueError("EWMA validation requires common causal issues in every validation round")

    def score(alpha, gamma):
        errors = []
        for record, issue_set in trials:
            baseline = baselines[record.plan.round_id]
            trial_errors = [abs(y - p) for issue in issue_set for y, p in zip(
                issue.truth, ewma_forecast(record.plan, baseline, issue, alpha, gamma), strict=True)]
            errors.append((record.plan.participant_id, mean(trial_errors)))
        return float(pd.DataFrame(errors, columns=["person", "mae"]).groupby("person").mae.mean().mean())

    error, alpha, gamma = min((score(a, g), a, g) for a in ALPHAS for g in GAMMAS)
    return EWMAParameters(alpha, gamma, error, round_ids(validation))


def score_trial(record, baselines, fpca, gru, ewma):
    plan = record.plan
    issue_set = common_issues(record)
    if len(issue_set) != len(ISSUE_POSITIONS_S):
        raise ValueError(f"{plan.round_id} does not cover the study's common issue positions and leads")
    usable = {name: baseline for name, baseline in baselines.items()
              if baseline is not None and all(value is not None for value in baseline.values)}
    scores = {}
    recent = RecentResidual()
    for issue in issue_set:
        forecasts = {name: fixed_values(baseline, issue.targets, plan.stride) for name, baseline in usable.items()}
        forecasts[CURRENT] = (issue.prefix[-1].value,) * len(issue.targets)
        if fpca is not None:
            inputs = (plan, fpca, issue.prefix, issue.targets, issue.published_s)
            forecasts[RECENT] = recent.predict(*inputs)
            if gru is not None:
                forecasts[PRIMARY] = gru.predict(*inputs)
            if ewma is not None:
                forecasts[EWMA] = ewma_forecast(plan, fpca, issue, ewma.alpha, ewma.gamma)
        for name, predicted in forecasts.items():
            scores.setdefault(name, []).append(tuple(abs(y - p) for y, p in zip(
                issue.truth, predicted, strict=True)))
    return scores


def trial_metrics(errors):
    if errors is None:
        return {"next_mae": None, "horizon_mae": None}
    return {"next_mae": mean(row[0] for row in errors),
            "horizon_mae": mean(value for row in errors for value in row)}


def full_round_mae(record, baseline):
    truth = [(point.x, point.value) for point in record.points if point.value is not None]
    prediction = fixed_values(baseline, (x for x, _ in truth), record.plan.stride)
    return mean(abs(value - forecast) for (_, value), forecast in zip(truth, prediction, strict=True))


def evaluate_holdout(model_dir, fitting, validation, test, fit_before, test_from):
    history = load_rounds(model_dir / "history")
    snapshot = [(r.plan, r.ended_at, r.points) for r in history]
    if snapshot != [(r.plan, r.ended_at, r.points) for r in fitting + validation]:
        raise ValueError("the frozen artifact's history does not match the date split")
    fpca = FunctionalBaseline.load(model_dir / "fpca.json")
    gru = GRUForecast.load(model_dir / "gru.json")
    if (utc_time(fpca.fit_before) != fit_before or utc_time(gru.artifact["fit_before"]) != fit_before
            or utc_time(fpca.frozen_at) != test_from or utc_time(gru.artifact["frozen_at"]) != test_from
            or not set(fpca.groups[0].fitted_round_ids) <= set(round_ids(fitting))
            or not set(gru.artifact["training_round_ids"]) <= set(round_ids(fitting))
            or set(gru.artifact["validation_round_ids"]) != set(round_ids(validation))):
        raise ValueError("the primary artifacts do not match the date split")

    fixed = {k: fit_fpca_reference(fitting, fit_before, components=k) for k in RANKS}
    if any(len(ref.groups[0].components) != k for k, ref in fixed.items()):
        raise ValueError("the fitting split cannot support the requested FPCA ranks")
    # The rank already selected by the primary model is shared by all residual controls.
    validation_ref = fixed[len(fpca.groups[0].components)]
    validation_baselines = {r.plan.round_id: validation_ref.predict(r.plan, fitting) for r in validation}
    ewma = tune_ewma(validation, validation_baselines)
    node_parameters = select_node_parameters(test[0].plan, fitting)

    rows, leads = [], []
    for record in test:
        plan = record.plan
        baseline = fpca.predict(plan, history)
        baselines = {name: predict_baseline(plan, history, model=name, node_parameters=node_parameters)
                     for name in BASELINES}
        baselines.update({f"{FIXED_FPCA} ({k})": ref.predict(plan, history) for k, ref in fixed.items()})
        scores = score_trial(record, baselines, baseline, gru, ewma)
        for model in HOLDOUT_MODELS:
            key = {"model": model, "role": role(model)}
            rows.append({**key, "participant_id": plan.participant_id, "round_id": plan.round_id,
                         **trial_metrics(scores[model]),
                         "full_round_mae": full_round_mae(record, baselines[model]) if model in baselines else None})
            for horizon, errors in zip(HORIZONS_S, zip(*scores[model], strict=True), strict=True):
                leads.extend({**key, "horizon_s": horizon, "mae": value} for value in errors)
    by_round = pd.DataFrame(rows)
    overall = by_round.groupby(["model", "role"], sort=False, as_index=False)[
        [*METRICS, "full_round_mae"]].mean()
    mask = overall.model == EWMA
    overall.loc[mask, ["ewma_alpha", "ewma_gamma", "ewma_validation_mae"]] = [
        ewma.alpha, ewma.gamma, ewma.validation_mae]
    by_horizon = pd.DataFrame(leads).groupby(["model", "role", "horizon_s"], sort=False,
                                           as_index=False).mae.agg(mae="mean", count="size")
    return overall, by_horizon, by_round


@dataclass(frozen=True)
class Snapshot:
    fpca: FunctionalBaseline | None = None
    gru: GRUForecast | None = None
    ewma: EWMAParameters | None = None


def fit_lopo_snapshot(cohort, frozen_at, config):
    # Prefer two validation dates, with one date when the early fitting history is too small.
    dates = sorted({utc_time(r.plan.started_at).replace(hour=0, minute=0, second=0, microsecond=0)
                    for r in cohort if utc_time(r.plan.started_at) < frozen_at and utc_time(r.ended_at) <= frozen_at})
    for fit_before in dates[-2:]:
        fitting, validation, _ = chronological_split(cohort, fit_before, frozen_at)
        if not fitting or not validation:
            continue
        shapes = reference_candidates(fitting, validation, fit_before)
        if not shapes:
            continue
        _, _, reference, validation_baselines = shapes[0]
        ranked, _ = fit_residual_grus(fitting, validation, fit_before, frozen_at, shapes[0],
                                     set(config["cold_start_rounds"]), seeds=config["seeds"], epochs=config["epochs"])
        ewma = tune_ewma(validation, validation_baselines)
        return Snapshot(replace(reference, frozen_at=frozen_at.isoformat()), ranked[0], ewma)
    reference = fit_fpca_reference(cohort, frozen_at, components=1)
    return Snapshot(reference if reference.groups else None)


def evaluate_lopo(records, config, test_from):
    trials = []
    for person in PARTICIPANTS:
        print(f"LOPO {person}", flush=True)
        targets = [r for r in records if r.plan.participant_id == person]
        cohort = [r for r in records if r.plan.participant_id != person]
        final = None
        for record in targets:
            plan = record.plan
            at = utc_time(plan.started_at)
            if at >= test_from:
                if final is None:
                    final = fit_lopo_snapshot(cohort, test_from, config)
                snapshot = final
            else:
                snapshot = fit_lopo_snapshot(cohort, at, config)
            history, _ = available_history(records, plan)
            prior_count = sum(r.plan.participant_id == person for r in history)
            regime = ("0_personal", "1_personal", "2plus_personal")[min(prior_count, 2)]
            cohort_history = [r for r in history if r.plan.participant_id != person]
            node_parameters = select_node_parameters(plan, cohort_history)
            nodes = predict_baseline(plan, history, model="nodes", node_parameters=node_parameters)
            reference = snapshot.fpca
            baseline = reference.predict(plan, history) if reference is not None else None
            fpca_ids = reference.groups[0].fitted_round_ids if reference is not None else ()
            trained = snapshot.gru.artifact["training_round_ids"] if snapshot.gru is not None else ()
            validated = snapshot.gru.artifact["validation_round_ids"] if snapshot.gru is not None else ()
            ewma = snapshot.ewma
            frozen_history = available_history(cohort_history, plan, reference.frozen_at)[0] if reference else ()
            eligible_model_ids = set(round_ids(frozen_history))
            if (not set((*fpca_ids, *trained, *validated)) <= eligible_model_ids
                    or (ewma is not None and set(ewma.validation_round_ids) != set(validated))):
                raise ValueError(f"{plan.round_id} contains an ineligible model fitting or validation round")
            scores = score_trial(record, {"nodes": nodes, FIXED_FPCA: baseline}, baseline, snapshot.gru, ewma)
            shared = all(model in scores for model in LOPO_MODELS)
            for model in LOPO_MODELS:
                uses_fpca = model in (PRIMARY, FIXED_FPCA, RECENT, EWMA)
                model_ref = reference if uses_fpca and model in scores else None
                trials.append({
                    "model": model, "role": role(model), "participant_id": person, "round_id": plan.round_id,
                    "started_at": plan.started_at, "prior_personal_rounds": prior_count, "regime": regime,
                    "status": "scored" if model in scores else "insufficient_causal_history",
                    "all_models_scored": shared, **trial_metrics(scores.get(model)),
                    "available_history_ids": " ".join(round_ids(history)),
                    "fit_before": model_ref.fit_before if model_ref else None,
                    "frozen_at": model_ref.frozen_at if model_ref else None,
                    "fpca_components": len(model_ref.groups[0].components) if model_ref else None,
                    "fpca_fit_ids": " ".join(fpca_ids) if model_ref else None,
                    "gru_fit_ids": " ".join(trained) if model == PRIMARY else None,
                    "validation_ids": " ".join(validated) if model in (PRIMARY, EWMA) else None,
                    "ewma_alpha": ewma.alpha if model == EWMA and ewma is not None else None,
                    "ewma_gamma": ewma.gamma if model == EWMA and ewma is not None else None,
                })
    by_trial = pd.DataFrame(trials)
    summaries = []
    for (regime, model, model_role), group in by_trial.groupby(["regime", "model", "role"], sort=False):
        shared = group[group.all_models_scored]
        summaries.append({
            "regime": regime, "model": model, "role": model_role, "total_rounds": len(group),
            "scored_rounds": int(group.next_mae.count()), "shared_rounds": len(shared),
            **group.groupby("participant_id")[METRICS].mean().mean().to_dict(),
            **{f"shared_{k}": v for k, v in shared.groupby("participant_id")[METRICS].mean().mean().items()},
        })
    return pd.DataFrame(summaries), by_trial


def evaluate(archive, model_dir, output):
    import torch

    torch.set_num_threads(1)
    config = json.loads((model_dir / "training_config.json").read_text(encoding="utf-8"))
    fit_before, test_from = (utc_time(config[key]) for key in ("fit_before", "test_from"))
    records = load_running_rounds(archive, config["horizon_s"])
    fitting, validation, test = chronological_split(records, fit_before, test_from)
    expected = {f"400m-{person}-{trial:02d}" for person in PARTICIPANTS for trial in range(1, 9)}
    expected_test = {f"400m-{person}-{trial:02d}" for person in PARTICIPANTS for trial in (7, 8)}
    if (fit_before.isoformat() != "2026-12-05T00:00:00+00:00" or test_from.isoformat() != "2026-12-07T00:00:00+00:00"
            or config["horizon_s"] != 90 or len(records) != 32 or set(round_ids(records)) != expected
            or (len(fitting), len(validation), len(test)) != (16, 8, 8) or set(round_ids(test)) != expected_test
            or {r.plan.started_at[:10] for r in fitting} != {f"2026-12-0{day}" for day in range(1, 5)}
            or {r.plan.started_at[:10] for r in validation} != {"2026-12-05", "2026-12-06"}
            or {r.plan.started_at[:10] for r in test} != {"2026-12-07", "2026-12-08"}):
        raise ValueError("the corrected 32-round December split is required for this study")
    overall, by_horizon, by_round = evaluate_holdout(model_dir, fitting, validation, test, fit_before, test_from)
    if (not by_horizon["count"].eq(len(test) * len(ISSUE_POSITIONS_S)).all()
            or not all(isfinite(v) for metric in METRICS for v in overall[metric])):
        raise ValueError("the holdout models do not share the expected scoreable targets")
    summary, by_trial = evaluate_lopo(records, config, test_from)
    output.mkdir(parents=True, exist_ok=True)
    for name, frame in (
        ("holdout_overall_comparison", overall), ("holdout_by_horizon", by_horizon),
        ("holdout_by_round", by_round), ("lopo_cold_start_summary", summary), ("lopo_cold_start_by_trial", by_trial),
    ):
        frame.to_csv(output / f"{name}.csv", index=False)
    print(overall.round(3).to_string(index=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, default=DATASET)
    parser.add_argument("--model-dir", type=Path, default=MODEL_DIR)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    args = parser.parse_args()
    evaluate(args.archive, args.model_dir, args.output)
