"""Pre-exercise baselines using only completed rounds before the issue time."""

from collections import defaultdict
from statistics import mean, median

import numpy as np

from .personal_rhythm import Baseline, LABEL_VERSION, UNITS, utc_time


MODELS = ("mean", "median", "point-median", "nodes")
NODE_PROGRESS = (0.0, 0.25, 0.5, 0.75, 1.0)
RECENT_ROUNDS = 3
RECENT_WEIGHTS = (0.0, 0.5, 1.0)
DEFAULT_SHRINKAGE = 0.5


def available_history(history, plan, cutoff_at=None, *, label_versions=(LABEL_VERSION,)):
    cutoff = utc_time(cutoff_at or plan.started_at)
    if cutoff > utc_time(plan.started_at):
        raise ValueError("history cutoff cannot follow the round start")
    seen = set()
    completed = []
    for record in history:
        previous = record.plan
        if (previous.round_id == plan.round_id or utc_time(previous.started_at) >= cutoff
                or utc_time(record.ended_at) > cutoff or record.label_version not in label_versions
                or not any(point.value is not None for point in record.points)):
            continue
        if previous.round_id in seen:
            raise ValueError(f"duplicate history round: {previous.round_id}")
        seen.add(previous.round_id)
        completed.append(record)
    completed.sort(key=lambda record: (record.plan.started_at, record.plan.round_id))
    return completed, cutoff.isoformat()


def _prediction_groups(plan, history):
    personal, cohort = [], []
    for record in history:
        if record.plan.group == plan.group:
            (personal if record.plan.participant_id == plan.participant_id else cohort).append(record)
    return personal, cohort


def _mix(personal, cohort, aggregate, shrinkage):
    own, population = aggregate(personal, False), aggregate(cohort, True)
    if own is None:
        return population
    if population is None or len(personal) > 1:
        return own
    return (1 - shrinkage) * own + shrinkage * population


def _aggregate(values, pool, statistic=median):
    by_person = defaultdict(list)
    for participant, value in values:
        if value is not None:
            by_person[participant].append(value)
    if not by_person:
        return None
    if pool:
        return float(median(statistic(items) for items in by_person.values()))
    return float(statistic(next(iter(by_person.values()))))


def _pointwise(plan, personal, cohort, shrinkage):
    per_round = {record.plan.round_id: {p.x: p.value for p in record.points}
                 for record in (*personal, *cohort)}

    def at(x, records, pool):
        return _aggregate(((r.plan.participant_id, per_round[r.plan.round_id].get(x)) for r in records), pool)

    return tuple(_mix(personal, cohort, lambda records, pool: at(x, records, pool), shrinkage)
                 for x in plan.coordinates)


def _level(records, pool, statistic):
    return _aggregate(((r.plan.participant_id,
                        statistic(p.value for p in r.points if p.value is not None))
                       for r in records), pool, statistic)


def round_nodes(record, positions):
    """Piecewise linear within consecutive observed points, with no gap bridging."""
    points = {p.x: p for p in record.points}
    plan = record.plan
    stride, last = plan.stride, plan.coordinates[-1]
    values = []
    for x in positions:
        if x < stride:
            # Running's first label covers the first window. A jump needs two events.
            low = high = stride if plan.sport == "running" else 2
        elif plan.sport == "jump-rope" and x < 2:
            low = high = 2
        elif plan.sport == "running" and x > last:
            # Model the last full window, even for a plan ending in a partial window.
            low = high = last
        else:
            low, high = int(np.floor(x / stride)) * stride, int(np.ceil(x / stride)) * stride
        lo, hi = points.get(low), points.get(high)
        if (lo is None or hi is None or lo.value is None or hi.value is None
                or lo.span != hi.span):
            values.append(None)
        elif low == high:
            values.append(lo.value)
        else:
            values.append(float(lo.value + (x - low) / (high - low) * (hi.value - lo.value)))
    return tuple(values)


def _nodes(plan, personal, cohort, weight, shrinkage):
    start = 1 if plan.sport == "jump-rope" else 0
    positions = tuple(start + progress * (plan.plan_length - start) for progress in NODE_PROGRESS)
    per_round = {r.plan.round_id: round_nodes(r, positions) for r in (*personal, *cohort)}

    def combine(records, pool, i, *, difference):
        samples = []
        for record in records:
            nodes = per_round[record.plan.round_id]
            value, level = nodes[i], nodes[2]
            if value is not None and (not difference or level is not None):
                samples.append((record.plan.participant_id, value - level if difference else value))
        estimate = _aggregate(samples, pool)
        if estimate is None or pool:
            return estimate
        return estimate + weight * (mean(v for _, v in samples[-RECENT_ROUNDS:]) - estimate)

    def predict(i, difference=False):
        return _mix(personal, cohort, lambda records, pool: combine(records, pool, i, difference=difference),
                    shrinkage)

    level = predict(2)
    deltas = tuple(predict(i, difference=True) for i in range(len(positions)))
    predicted = tuple(max(0.0, level + delta) if level is not None and delta is not None
                      else predict(i) for i, delta in enumerate(deltas))
    support = tuple(sum(nodes[i] is not None for nodes in per_round.values()) for i in range(len(positions)))
    anchors = [(x, v) for x, v in zip(positions, predicted, strict=True) if v is not None]
    if not anchors:
        # Small fragments can miss all five references. Use their measured level.
        fallback = _mix(personal, cohort, lambda records, pool: _level(records, pool, median), shrinkage)
        return ((fallback,) * len(plan.coordinates), (level, *deltas), support,
                plan.coordinates[0] if fallback is not None else None)
    grid, values = zip(*anchors)
    forecast = tuple(float(value) for value in np.interp(plan.coordinates, grid, values))
    unsupported_from = next((x for x in plan.coordinates if x > grid[-1]), None)
    return forecast, (level, *deltas), support, unsupported_from


def select_node_parameters(plan, history):
    candidates = [(weight, shrinkage) for weight in RECENT_WEIGHTS for shrinkage in (0.0, 0.5, 1.0)]
    errors = defaultdict(list)
    tuning_ids = []
    # With few repetitions, learn one weight using past targets of the same sport.
    for target in history:
        other = target.plan
        if other.plan_length is None or (other.sport, other.synthetic, other.feedback, other.plan_known) != (
                plan.sport, plan.synthetic, plan.feedback, plan.plan_known):
            continue
        day = utc_time(other.started_at).replace(hour=0, minute=0, second=0, microsecond=0)
        past, _ = available_history(history, other, day)
        personal, cohort = _prediction_groups(other, past)
        if not personal or (len(personal) == 1 and not cohort):
            continue
        truth = [(p.x // other.stride - 1, p.value) for p in target.points if p.value is not None]
        tuning_ids.append(other.round_id)
        for weight, shrinkage in candidates:
            predicted, _, _, _ = _nodes(other, personal, cohort, weight, shrinkage)
            errors[weight, shrinkage, other.participant_id].append(
                mean(abs(predicted[i] - y) for i, y in truth))
    if not tuning_ids:
        return 0.0, DEFAULT_SHRINKAGE, ()
    people = {key[2] for key in errors}

    def score(candidate):
        weight, shrinkage = candidate
        return (mean(mean(errors[weight, shrinkage, person]) for person in sorted(people)),
                weight, abs(shrinkage - DEFAULT_SHRINKAGE))

    weight, shrinkage = min(candidates, key=score)
    return weight, shrinkage, tuple(tuning_ids)


def predict_baseline(plan, history=(), *, model="nodes", cutoff_at=None, node_parameters=None):
    if model not in MODELS:
        raise ValueError(f"unknown baseline model: {model}")
    history, cutoff = available_history(history, plan, cutoff_at)
    personal, cohort = _prediction_groups(plan, history)
    source = ("personal" if len(personal) >= 2 or personal and not cohort else
              "personal-plus-cohort" if personal else "cohort" if cohort else "collect-first-round")
    weight, shrinkage, tuning_ids = 0.0, DEFAULT_SHRINKAGE, ()
    coefficients, support, unsupported_from = (), (), None
    if not personal and not cohort:
        values = (None,) * len(plan.coordinates)
    elif model == "nodes" and plan.plan_length is not None:
        weight, shrinkage, tuning_ids = (node_parameters if node_parameters is not None
                                         else select_node_parameters(plan, history))
        values, coefficients, support, unsupported_from = _nodes(plan, personal, cohort, weight, shrinkage)
    elif model == "point-median":
        values = _pointwise(plan, personal, cohort, shrinkage)
    else:
        statistic = mean if model == "mean" else median
        level = _mix(personal, cohort, lambda records, pool: _level(records, pool, statistic), shrinkage)
        values = (level,) * len(plan.coordinates)
    return Baseline(plan.coordinates, values, UNITS[plan.sport], source, f"{model}-v1", cutoff,
                    tuple(r.plan.round_id for r in (*personal, *cohort)), len(personal), len(cohort),
                    coefficients, support, weight, unsupported_from, tuning_ids, shrinkage)


def start_round(plan, history=(), *, cutoff_at=None, baseline_model="nodes", online_model=None):
    from .personal_rhythm import ActiveRound

    model = (predict_baseline(plan, history, model=baseline_model, cutoff_at=cutoff_at)
             if isinstance(baseline_model, str) else baseline_model.predict(plan, history, cutoff_at))
    return ActiveRound(plan, model) if online_model is None else ActiveRound(plan, model, online_model)
