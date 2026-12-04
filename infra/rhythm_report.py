"""Rolling, date-held-out evaluation and reproducible report files."""

from collections import defaultdict
from dataclasses import asdict, replace
from pathlib import Path
from statistics import mean, median

import numpy as np
import pandas as pd

from beatdance.personal_rhythm import LABEL_VERSION, UNITS, utc_time
from beatdance.rhythm_baseline import MODELS, predict_baseline
from beatdance.rhythm_capture import write_json
from beatdance.rhythm_fpca import fit_fpca
from beatdance.rhythm_online import fit_gru, online_comparison, rolling_node_baselines


STAGES = ("early", "middle", "late")


def _stage(x, length):
    return STAGES[min(2, int((x - 1) * 3 / length))]


def _round_info(record):
    plan = record.plan
    points = {p.x: p for p in record.points}
    fields = {"round_id": plan.round_id, "participant_id": plan.participant_id,
              "date": plan.started_at[:10], "sport": plan.sport, "plan_length": plan.plan_length,
              "plan_known": plan.plan_known, "unit": UNITS[plan.sport]}
    fields.update(completion=record.completion, end_reason=record.end_reason,
                  observed_positions=len(points), valid_positions=sum(p.value is not None for p in points.values()),
                  planned_positions=len(plan.coordinates))
    for stage in STAGES:
        planned = [x for x in plan.coordinates if _stage(x, plan.plan_length) == stage]
        count = sum(x in points and points[x].value is not None for x in planned)
        fields[f"{stage}_coverage"] = count / len(planned) if planned else None
    return fields


def _baseline_rows(record, models):
    plan = record.plan
    info = _round_info(record)
    truth = {p.x: p.value for p in record.points if p.value is not None}
    # The primary comparison uses the four M2 models' common observed support.
    main = {x for i, x in enumerate(plan.coordinates) if x in truth
            and all(models[name].values[i] is not None for name in MODELS)}
    for name, baseline in models.items():
        matched = [(x, truth[x], value) for x, value in zip(plan.coordinates, baseline.values, strict=True)
                   if x in main and value is not None
                   and (name != "fpca-unconditioned" or baseline.unsupported_from is None
                        or x < baseline.unsupported_from)]
        if not matched:
            yield {**info, "model": name, "model_version": baseline.model_version,
                   "history_round_ids": "|".join(baseline.history_round_ids),
                   "tuning_round_ids": "|".join(baseline.tuning_round_ids),
                   "baseline_source": baseline.source, "paired_positions": 0, "mae": None,
                   "centered_mae": None, **{f"{stage}_mae": None for stage in STAGES}}
            continue
        x, actual, prediction = zip(*matched)
        actual, prediction = np.asarray(actual), np.asarray(prediction)
        errors = abs(actual - prediction)
        fields = {**info, "model": name, "model_version": baseline.model_version,
                  "history_round_ids": "|".join(baseline.history_round_ids),
                  "tuning_round_ids": "|".join(baseline.tuning_round_ids),
                  "baseline_source": baseline.source, "paired_positions": len(x),
                  "mae": float(errors.mean()),
                  "centered_mae": float(abs((actual - actual.mean()) - (prediction - prediction.mean())).mean())}
        for stage in STAGES:
            selected = [error for coord, error in zip(x, errors, strict=True)
                        if _stage(coord, plan.plan_length) == stage]
            fields[f"{stage}_mae"] = float(mean(selected)) if selected else None
        yield fields


def _overlay(output, record, models, online):
    from matplotlib.figure import Figure

    plan = record.plan
    fig = Figure(figsize=(10, 4.3), layout="constrained")
    ax = fig.subplots()
    truth = {p.x: p.value for p in record.points}
    ax.plot(plan.coordinates, [truth.get(x) for x in plan.coordinates], color="#172533", lw=2, label="Observed")
    for name, color, line in (("mean", "#777777", ":"), ("median", "#B25B21", ":"),
                              ("point-median", "#267F6B", "--"), ("nodes", "#0072B2", "-"),
                              ("fpca", "#8D54A0", "-.")):
        if name in models:
            values = np.asarray(models[name].values, dtype=float)
            if np.isfinite(values).any():
                ax.plot(plan.coordinates, values, color=color, ls=line, label=name)
    eligible = [row for row in online if row["model"] in ("recent-3", "gru-full-v1")]
    if eligible:
        times = sorted({row["published_s"] for row in eligible})
        chosen = times[len(times) // 2]
        for model, label, color in (("recent-3", "recent-3", "#D15962"),
                                    ("gru-full-v1", "full GRU", "#1A8F9A")):
            curve = [row for row in eligible if row["published_s"] == chosen and row["model"] == model]
            if curve:
                by_x = {r["target"]: r["prediction"] for r in curve}
                x = range(min(by_x), max(by_x) + 1, plan.stride)
                ax.plot(x, [by_x.get(pos) for pos in x], marker=".", color=color, lw=2,
                        label=f"{label} at {curve[0]['position']}")
    prefix = "Synthetic holdout" if plan.synthetic else "Capture holdout"
    ax.set(title=f"{prefix} | {plan.sport} | {plan.started_at[:10]}",
           xlabel="Jump index" if plan.sport == "jump-rope" else "Seconds from start",
           ylabel=UNITS[plan.sport])
    ax.legend(ncols=3, loc="best")
    ax.grid(alpha=0.22)
    fig.savefig(output / f"{plan.sport}-holdout.png", dpi=160)


def _shape_report(output, model, records):
    from matplotlib.figure import Figure

    projections = []
    for i, group in enumerate(model.groups, start=1):
        sport, length, *_ = group.key
        fig = Figure(figsize=(9, 5.2), layout="constrained")
        top, bottom = fig.subplots(2, sharex=True)
        top.plot(group.coordinates, group.reference, color="#164976", lw=2)
        top.set(title=f"{sport} | plan {length or 'pooled'} | {len(group.fitted_round_ids)} fit curves",
                ylabel=UNITS[sport])
        for index, component in enumerate(group.components, 1):
            bottom.plot(group.coordinates, component, label=f"PC {index}")
        bottom.set(xlabel="Jump index" if sport == "jump-rope" else "Seconds from start", ylabel="Loading")
        bottom.legend()
        bottom.axhline(0, color="#71808C", lw=0.7)
        fig.savefig(output / f"fpca-{i}-{sport}-{length or 'pooled'}.png", dpi=150)
        for record in records:
            plan = record.plan
            if (sport, length, *group.key[2:]) != (plan.sport, plan.plan_length, plan.plan_known,
                                                   plan.synthetic, plan.feedback):
                continue
            coefficients = group.project(record)
            if coefficients is not None:
                projections.append({"participant_id": plan.participant_id, "round_id": plan.round_id,
                                    "started_at": plan.started_at, "sport": sport, "plan_length": length,
                                    **{f"pc_{j}": value for j, value in enumerate(coefficients, 1)}})
    if projections:
        pd.DataFrame(projections).to_csv(output / "fpca-coefficients.csv", index=False)


def _write_online(output, rows):
    if not rows:
        return []
    frame = pd.DataFrame(rows)
    frame.to_csv(output / "online-errors.csv", index=False)
    keys = ["participant_id", "sport", "plan_length", "unit", "model", "round_id"]
    # Each issue contributes one mean, regardless of how many future labels exist.
    per_issue = frame.groupby([*keys, "published_s"], as_index=False)["absolute_error"].mean()
    per_round = per_issue.groupby(keys, as_index=False)["absolute_error"].mean()
    per_round = per_round.rename(columns={"absolute_error": "horizon_mae"})
    one = frame[frame.horizon == 1].groupby(keys, as_index=False)["absolute_error"].mean()
    per_round = per_round.merge(one.rename(columns={"absolute_error": "next_mae"}), on=keys, how="left")
    per_round.to_csv(output / "online-rounds.csv", index=False)
    metrics = ["horizon_mae", "next_mae"]
    person = per_round.groupby(keys[:-1], as_index=False)[metrics].mean()
    person.to_csv(output / "online-by-person.csv", index=False)
    return person.groupby(keys[1:-1], as_index=False)[metrics].mean().to_dict("records")


def evaluate(records, output, *, fit_before, test_from, synthetic=False, feedback="off",
             fpca=False, gru=False, epochs=40):
    from matplotlib import use as mpl_backend

    mpl_backend("Agg")
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    fitting, testing = utc_time(fit_before), utc_time(test_from)
    if fitting >= testing or any(value.hour or value.minute or value.second or value.microsecond
                                 for value in (fitting, testing)):
        raise ValueError("fit and test boundaries must be UTC midnights on different dates")
    records = sorted((r for r in records if r.plan.synthetic == synthetic and r.plan.feedback == feedback
                      and r.plan.plan_known and r.label_version == LABEL_VERSION),
                     key=lambda r: (r.plan.started_at, r.plan.round_id))
    held_out = [r for r in records if utc_time(r.plan.started_at) >= testing]
    if not held_out:
        raise ValueError("no complete archive entries on or after the selected test date")
    baselines = rolling_node_baselines(records, fitting)
    regional = None
    if fpca:
        regional = fit_fpca(records, fitting, testing)
        pooled = fit_fpca(records, fitting, testing, conditioned=False)
        write_json(output / "fpca-model.json", asdict(regional))
        write_json(output / "fpca-unconditioned-model.json", asdict(pooled))
        _shape_report(output, regional, records)
    trained = defaultdict(dict)
    training_errors = {}
    if gru:
        import torch

        # CPU batches are small. Large thread pools add overhead on laptop-scale datasets.
        torch.set_num_threads(1)
        for sport in sorted({r.plan.sport for r in held_out}):
            try:
                for label, limit in (("full", None), ("3", 3)):
                    model = fit_gru(records, baselines, fitting, testing, sport=sport, synthetic=synthetic,
                                    feedback=feedback, prefix_limit=limit, epochs=epochs)
                    trained[sport][label] = model
                    write_json(output / f"gru-{sport}-{label}.json", model.artifact)
            except ValueError as exc:
                training_errors[sport] = str(exc)

    pd.DataFrame([_round_info(r) for r in records]).to_csv(output / "coverage.csv", index=False)
    base_rows, online_rows, flat_curves, availability, plan_pairs = [], [], [], [], []
    plots = set()
    for record in held_out:
        plan = record.plan
        snapshot = baselines[plan.round_id]
        models = {name: predict_baseline(plan, records, model=name) for name in MODELS if name != "nodes"}
        models["nodes"] = snapshot
        models["nodes-no-recent"] = predict_baseline(
            plan, records, node_parameters=(0.0, snapshot.cohort_shrinkage, ()))
        if regional is not None:
            models["fpca"] = regional.predict(plan, records, fallback=snapshot)
            models["fpca-personal-mean"] = replace(regional, use_ridge=False).predict(plan, records, fallback=snapshot)
            models["fpca-unconditioned"] = pooled.predict(plan, records)
            conditioned, unconditioned = models["fpca"], models["fpca-unconditioned"]
            if (conditioned.model_version.startswith("fpca") and
                    unconditioned.model_version.startswith("fpca") and
                    unconditioned.model_version != "fpca-unconditioned-unavailable"):
                paired = [(p.x, p.value, conditioned.values[p.x // plan.stride - 1],
                           unconditioned.values[p.x // plan.stride - 1]) for p in record.points
                          if p.value is not None and (unconditioned.unsupported_from is None
                                                      or p.x < unconditioned.unsupported_from)]
                for x, actual, with_plan, without in paired:
                    plan_pairs.append({**_round_info(record), "position": x,
                                       "with_plan_error": abs(actual - with_plan),
                                       "without_plan_error": abs(actual - without)})
        base_rows.extend(_baseline_rows(record, models))
        online = online_comparison(record, snapshot, trained[plan.sport].get("full"), trained[plan.sport].get("3"))
        online_rows.extend(online)
        decisions = [d for d in record.decisions if 0 < d.position < plan.coordinates[-1]
                     and d.published_s <= record.elapsed_s]
        issues = {(r["published_s"], r["position"]) for r in online}
        ages = [a.available_s - a.event_s for a in record.actions]
        event_times = {event.index: event.event_s for event in record.actions}
        delays = [published - (position if plan.sport == "running" else event_times[position])
                  for published, position in issues if plan.sport == "running" or position in event_times]
        availability.append({**_round_info(record), "update_count": len(decisions),
                             "valid_updates": sum(d.signal_valid for d in decisions),
                             "scoreable_updates": len(issues),
                             "first_issue_s": min((s for s, _ in issues), default=None),
                             "publication_device_clock_median_s": median(delays) if delays else None,
                             "publication_device_clock_p95_s": float(np.percentile(delays, 95)) if delays else None,
                             "event_confirmation_median_s": median(ages) if ages else None,
                             "event_confirmation_p95_s": float(np.percentile(ages, 95)) if ages else None})
        truth = {p.x: p.value for p in record.points}
        for i, x in enumerate(plan.coordinates):
            flat_curves.append({"round_id": plan.round_id, "sport": plan.sport, "position": x,
                                "unit": snapshot.unit, "observed": truth.get(x),
                                **{name: b.values[i] for name, b in models.items()}})
        if plan.sport not in plots and online:
            _overlay(output, record, models, online)
            plots.add(plan.sport)
    for sport in {r.plan.sport for r in held_out} - plots:
        record = next(r for r in held_out if r.plan.sport == sport)
        _overlay(output, record, {"nodes": baselines[record.plan.round_id]}, [])
    base = pd.DataFrame(base_rows)
    base.to_csv(output / "baseline-rounds.csv", index=False)
    pd.DataFrame(flat_curves).to_csv(output / "baseline-curves.csv", index=False)
    pd.DataFrame(availability).to_csv(output / "online-availability.csv", index=False)
    if plan_pairs:
        pairs = pd.DataFrame(plan_pairs)
        pairs.groupby(["participant_id", "round_id", "sport", "plan_length", "unit"],
                      as_index=False)[["with_plan_error", "without_plan_error"]].mean().to_csv(
                          output / "fpca-plan-comparison.csv", index=False)
    metrics = ["mae", "centered_mae", *[f"{stage}_mae" for stage in STAGES]]
    keys = ["participant_id", "sport", "plan_length", "unit", "model"]
    person = base[base.paired_positions > 0].groupby(keys, as_index=False)[metrics].mean()
    if not person.empty:
        reference = person[person.model == "mean"][keys[:-1] + ["mae"]].rename(columns={"mae": "mean_model_mae"})
        person = person.merge(reference, on=keys[:-1], how="left")
        person["mae_delta_vs_mean"] = person.mae - person.mean_model_mae
    person.to_csv(output / "baseline-by-person.csv", index=False)
    base[base.paired_positions > 0].groupby(
        ["date", *keys], as_index=False)[metrics].mean().to_csv(output / "baseline-by-date.csv", index=False)
    base_summary = person.groupby(keys[1:], as_index=False)[metrics].mean()
    if not person.empty:
        improved = (person.assign(improved=person.mae_delta_vs_mean < 0).groupby(keys[1:], as_index=False)
                    .agg(people_improved=("improved", "sum"), people_scored=("participant_id", "count")))
        base_summary = base_summary.merge(improved, on=keys[1:])
    summary = {"synthetic": synthetic, "feedback": feedback, "fit_before": fitting.isoformat(),
               "test_from": testing.isoformat(), "archive_rounds": len(records),
               "holdout_rounds": len(held_out), "holdout_dates": sorted({r.plan.started_at[:10] for r in held_out}),
               "fit_fpca_groups": len(regional.groups) if regional is not None else 0,
               "gru_training_issues": training_errors,
               "baseline": base_summary.astype(object).where(base_summary.notna(), None).to_dict("records"),
               "online": _write_online(output, online_rows)}
    for row in summary["online"]:
        for name, value in row.items():
            if isinstance(value, float) and not np.isfinite(value):
                row[name] = None
    write_json(output / "summary.json", summary)
    return summary
