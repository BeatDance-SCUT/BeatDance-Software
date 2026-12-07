"""Person-balanced functional PCA and frozen next-round coefficient models."""

from collections import Counter, defaultdict
from dataclasses import dataclass, replace
import json
from pathlib import Path
from statistics import mean

import numpy as np

from .personal_rhythm import Baseline, LABEL_VERSION, UNITS, utc_time
from .rhythm_baseline import available_history, predict_baseline


MIN_COMPLETE = 4
MIN_COVERAGE = 0.9
RIDGE_VALUES = (0.1, 1.0, 10.0)


def _key(plan, conditioned):
    return plan.sport, plan.plan_length if conditioned else None, plan.plan_known, plan.synthetic, plan.feedback


def _before(records, cutoff):
    return [r for r in records if r.label_version == LABEL_VERSION
            and utc_time(r.plan.started_at) < cutoff and utc_time(r.ended_at) <= cutoff]


def _sample(record, grid):
    by_x = {p.x: p.value for p in record.points if p.value is not None}
    return np.array([by_x.get(x, np.nan) for x in grid], dtype=float)


def _features(history, at):
    values = np.stack([coefficients for _, coefficients in history])
    days = max(0.0, (utc_time(at) - utc_time(history[-1][0].plan.started_at)).total_seconds() / 86400)
    return np.r_[values.mean(axis=0), values[-1], np.log1p(days)]


@dataclass(frozen=True)
class ShapeGroup:
    key: tuple
    coordinates: tuple
    reference: tuple
    components: tuple
    fitted_round_ids: tuple
    candidate_round_count: int
    ridge: float | None = None
    feature_mean: tuple = ()
    feature_scale: tuple = ()
    weights: tuple = ()
    regression_round_ids: tuple = ()
    shrinkage: float = 0.5
    validation_mae: float | None = None
    validation_mean_mae: float | None = None

    def project(self, record):
        values = _sample(record, self.coordinates)
        valid = np.isfinite(values)
        dimensions = len(self.components)
        if valid.sum() < dimensions:
            return None
        matrix = np.asarray(self.components).T[valid]
        coefficients, _, rank, singular = np.linalg.lstsq(
            matrix, values[valid] - np.asarray(self.reference)[valid], rcond=1e-7)
        if rank < dimensions or singular[-1] < 1e-7:
            return None
        return coefficients

    def _own_history(self, plan, history):
        own = []
        for record in history:
            if record.plan.participant_id == plan.participant_id:
                coefficients = self.project(record)
                if coefficients is not None:
                    own.append((record, coefficients))
        return own

    def forecast(self, plan, history, *, use_ridge=True):
        own = self._own_history(plan, history)
        if not own:
            return np.zeros(len(self.components)), ()
        if len(own) == 1:
            return (1 - self.shrinkage) * own[0][1], (own[0][0].plan.round_id,)
        features = _features(own, plan.started_at)
        predicted = features[:len(self.components)]
        if use_ridge and self.weights:
            normalized = (features - self.feature_mean) / self.feature_scale
            predicted = np.r_[1.0, normalized] @ np.asarray(self.weights)
        return predicted, tuple(r.plan.round_id for r, _ in own)


def _basis(key, records):
    last = min(r.plan.coordinates[-1] for r in records)
    grid = tuple(x for x in records[0].plan.coordinates if x <= last
                 and (key[0] != "jump-rope" or x >= 2))
    if len(grid) < 3:
        return None
    curves, eligible = [], []
    for record in records:
        values = _sample(record, grid)
        valid = np.isfinite(values)
        if not valid[0] or not valid[-1] or valid.mean() < MIN_COVERAGE:
            continue
        values = np.interp(grid, np.asarray(grid)[valid], values[valid])
        curves.append(np.convolve(np.pad(values, 1, mode="edge"), [0.25, 0.5, 0.25], mode="valid"))
        eligible.append(record)
    people = Counter(r.plan.participant_id for r in eligible)
    if len(eligible) < MIN_COMPLETE or len(people) < 2:
        return None
    weights = np.array([1 / people[r.plan.participant_id] for r in eligible])
    weights /= weights.sum()
    data = np.stack(curves)
    center = np.average(data, axis=0, weights=weights)
    _, singular, components = np.linalg.svd((data - center) * np.sqrt(weights[:, None]), full_matrices=False)
    rank = min(3, int((singular > 1e-9).sum()))
    if rank == 0:
        return None
    return ShapeGroup(key, grid, tuple(center), tuple(tuple(row) for row in components[:rank]),
                      tuple(r.plan.round_id for r in eligible), len(records))


def _fit_ridge(group, records, alpha):
    projected = [(r, a) for r in records if (a := group.project(r)) is not None]
    rows, targets, eligible = [], [], []
    for record, coefficients in projected:
        at = utc_time(record.plan.started_at)
        past = [(r, a) for r, a in projected
                if r.plan.participant_id == record.plan.participant_id
                and utc_time(r.plan.started_at) < at and utc_time(r.ended_at) <= at]
        if len(past) >= 2:
            rows.append(_features(past, at))
            targets.append(coefficients)
            eligible.append(record)
    if len(rows) < 3:
        return group
    people = Counter(r.plan.participant_id for r in eligible)
    weight = np.asarray([1 / people[r.plan.participant_id] for r in eligible])
    weight /= weight.mean()
    x, y = np.stack(rows), np.stack(targets)
    center = np.average(x, axis=0, weights=weight)
    scale = np.sqrt(np.average((x - center) ** 2, axis=0, weights=weight))
    scale[scale < 1e-8] = 1.0
    design = np.column_stack((np.ones(len(x)), (x - center) / scale))
    penalty = np.eye(design.shape[1]) * alpha
    penalty[0, 0] = 0
    fitted = np.linalg.solve(design.T @ (weight[:, None] * design) + penalty,
                             design.T @ (weight[:, None] * y))
    return replace(group, ridge=alpha, feature_mean=tuple(center), feature_scale=tuple(scale),
                   weights=tuple(tuple(row) for row in fitted),
                   regression_round_ids=tuple(r.plan.round_id for r in eligible))


def _validation_error(group, targets, history):
    people = defaultdict(list)
    reference, shapes = np.asarray(group.reference), np.asarray(group.components)
    for record in targets:
        previous, _ = available_history(history, record.plan)
        coefficients, _ = group.forecast(record.plan, previous)
        predicted = reference + coefficients @ shapes
        actual = _sample(record, group.coordinates)
        valid = np.isfinite(actual)
        if valid.any():
            people[record.plan.participant_id].append(float(np.mean(abs(actual[valid] - predicted[valid]))))
    return mean(mean(errors) for errors in people.values()) if people else float("inf")


@dataclass(frozen=True)
class FunctionalBaseline:
    groups: tuple
    fit_before: str
    frozen_at: str
    conditioned: bool = True
    use_ridge: bool = True

    @classmethod
    def load(cls, path):
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        data["groups"] = tuple(ShapeGroup(**{**group, "key": tuple(group["key"])})
                               for group in data["groups"])
        return cls(**data)

    def predict(self, plan, history, cutoff_at=None, *, fallback=None):
        previous, cutoff = available_history(history, plan, cutoff_at)
        if utc_time(cutoff) < utc_time(self.frozen_at):
            raise ValueError("FPCA model was frozen after the requested prediction cutoff")
        key = _key(plan, self.conditioned)
        group = next((item for item in self.groups if item.key == key), None)
        if group is None:
            if self.conditioned:
                return fallback if fallback is not None else predict_baseline(plan, previous, cutoff_at=cutoff)
            return Baseline(plan.coordinates, (None,) * len(plan.coordinates), UNITS[plan.sport],
                            "collect-first-round", "fpca-unconditioned-unavailable", cutoff)
        comparable = [record for record in previous if _key(record.plan, self.conditioned) == key]
        coefficients, personal = group.forecast(plan, comparable, use_ridge=self.use_ridge)
        values = np.asarray(group.reference) + coefficients @ np.asarray(group.components)
        prediction = np.maximum(0.0, np.interp(plan.coordinates, group.coordinates, values))
        tail = next((x for x in plan.coordinates if x > group.coordinates[-1]), None)
        person = plan.participant_id
        cohort = tuple(r.plan.round_id for r in comparable
                       if r.plan.participant_id != person and r.plan.round_id in group.fitted_round_ids)
        source = "cohort" if not personal else "personal-plus-cohort"
        version = "fpca-ridge-v1" if self.use_ridge and group.ridge is not None else "fpca-mean-v1"
        return Baseline(plan.coordinates, tuple(map(float, prediction)), UNITS[plan.sport], source, version,
                        cutoff, tuple(dict.fromkeys((*group.fitted_round_ids, *group.regression_round_ids,
                                                      *personal))),
                        len(personal), len(cohort), tuple(map(float, coefficients)), unsupported_from=tail)


def fit_fpca(history, fit_before, frozen_at, *, conditioned=True):
    fit_before, frozen_at = utc_time(fit_before), utc_time(frozen_at)
    if fit_before >= frozen_at:
        raise ValueError("FPCA fitting and validation boundaries must be chronological")
    fitting = _before(history, fit_before)
    training_and_validation = _before(history, frozen_at)
    by_group = defaultdict(list)
    for record in sorted(fitting, key=lambda r: r.plan.started_at):
        by_group[_key(record.plan, conditioned)].append(record)
    groups = []
    for key, records in by_group.items():
        basis = _basis(key, records)
        if basis is None:
            continue
        targets = [r for r in training_and_validation if utc_time(r.plan.started_at) >= fit_before
                   and _key(r.plan, conditioned) == key]
        comparable = [r for r in training_and_validation if _key(r.plan, conditioned) == key]
        candidates = []
        for size in range(1, len(basis.components) + 1):
            group = replace(basis, components=basis.components[:size])
            candidates.append(group)
            for alpha in RIDGE_VALUES:
                candidates.append(_fit_ridge(group, records, alpha))
        candidates.sort(key=lambda item: (len(item.components), item.ridge is not None, item.ridge or 0))
        if targets:
            candidates = [replace(item, shrinkage=shrinkage) for item in candidates
                          for shrinkage in (0.5, 0.0, 1.0)]
        if not targets:
            groups.append(candidates[0])
            continue
        fitted = [item for item in candidates if item.ridge is not None]
        score, best = min(((_validation_error(item, targets, comparable), item)
                           for item in (fitted or candidates)), key=lambda result: result[0])
        mean_error = _validation_error(replace(best, weights=()), targets, comparable)
        groups.append(replace(best, validation_mae=score if np.isfinite(score) else None,
                              validation_mean_mae=mean_error if np.isfinite(mean_error) else None))
    return FunctionalBaseline(tuple(groups), fit_before.isoformat(), frozen_at.isoformat(), conditioned)


def fit_fpca_reference(history, cutoff, *, components=2):
    """Fit an FPCA reference up to one forecast origin, with fixed hyperparameters."""
    if type(components) is not int or not 1 <= components <= 3:
        raise ValueError("FPCA requires between one and three components")
    cutoff = utc_time(cutoff)
    by_group = defaultdict(list)
    for record in sorted(_before(history, cutoff), key=lambda r: r.plan.started_at):
        by_group[_key(record.plan, True)].append(record)
    groups = []
    for key, records in by_group.items():
        basis = _basis(key, records)
        if basis is not None:
            groups.append(replace(basis, components=basis.components[:components]))
    return FunctionalBaseline(tuple(groups), cutoff.isoformat(), cutoff.isoformat(), use_ridge=False)
