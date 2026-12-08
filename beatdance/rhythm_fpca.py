"""Person-balanced functional PCA and frozen next-round coefficient models."""

from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, replace
import json
from pathlib import Path
from statistics import mean

import numpy as np

from .personal_rhythm import (Baseline, JUMP_HORIZON, JUMP_LABEL_VERSION, JUMP_START, JUMP_TARGET_MAX, JUMP_TARGET_MIN,
                              JUMP_UNIT, JUMP_WINDOW, LABEL_VERSION, RoundPlan, UNITS, WINDOW_S,
                              jump_window_points, utc_time)
from .rhythm_baseline import available_history, predict_baseline


MIN_COMPLETE = 4
MIN_COVERAGE = 0.9
RIDGE_VALUES = (0.1, 1.0, 10.0)


def _key(plan, conditioned):
    return plan.sport, plan.plan_length if conditioned else None, plan.plan_known, plan.synthetic, plan.feedback


def _before(records, cutoff, *, label_versions=(LABEL_VERSION,)):
    return [r for r in records if r.label_version in label_versions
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
        if data.get("version") == RUNNING_FPCA_VERSION:
            return RunningFPCA.from_dict(data)
        if data.get("version") == JUMP_FPCA_VERSION:
            return JumpFPCA.from_dict(data)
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


RUNNING_FPCA_VERSION = "running-fpca-twostage-v1"
DEFAULT_START_S = 25
BODY_GRID = np.linspace(0.0, 1.0, 21)
DEFAULT_CRUISE = 155.0
DEFAULT_DURATION_TAU = 0.55


def duration_kernel(length, lengths, tau=DEFAULT_DURATION_TAU):
    return np.exp(-abs(np.log(np.asarray(lengths, dtype=float) / length)) / tau)


def _running_group(plan):
    return plan.synthetic, plan.feedback


def _running_curves(record, start_s):
    length = record.plan.plan_length
    known = record.plan.plan_known
    valid = [p for p in record.points
             if p.value is not None and np.isfinite(p.value) and (not known or p.x <= length)]
    x = np.asarray([p.x for p in valid])
    y = np.asarray([p.value for p in valid])
    body = x > start_s
    if body.sum() < 2:
        return None
    cruise = float(np.median(y[body]))
    start_x = np.arange(WINDOW_S, start_s + 1, WINDOW_S)
    start = x <= start_s
    startup = None
    if start.sum() >= max(2, len(start_x) - 1) and x[start][0] <= 2 * WINDOW_S:
        startup = np.interp(start_x, x[start], y[start] - cruise)
    shape = None
    if (known and length >= 60 and record.elapsed_s >= length - WINDOW_S
            and x[body][0] <= start_s + 2 * WINDOW_S and x[-1] >= length - WINDOW_S
            and body.sum() >= MIN_COVERAGE * ((length - start_s) // WINDOW_S)):
        progress = (x[body] - start_s) / (length - start_s)
        shape = np.interp(BODY_GRID, np.r_[0.0, progress], np.r_[0.0, y[body] - cruise])
    return cruise, startup, shape


@dataclass(frozen=True)
class RunningShapeBasis:
    center: tuple
    components: tuple

    def project(self, curve):
        if curve is None:
            return None
        if not self.components:
            return ()
        return tuple(np.asarray(self.components) @ (curve - self.center))

    def reconstruct(self, coefficients):
        center = np.asarray(self.center)
        return center + coefficients @ np.asarray(self.components) if self.components else center.copy()


def _running_basis(curves, size, rank):
    if not curves:
        return RunningShapeBasis((0.0,) * size, ())
    counts = Counter(person for person, _ in curves)
    data = np.stack([curve for _, curve in curves])
    weights = np.asarray([1 / counts[person] for person, _ in curves])
    center = np.average(data, axis=0, weights=weights)
    _, singular, components = np.linalg.svd(
        (data - center) * np.sqrt(weights[:, None]), full_matrices=False)
    count = min(rank, int((singular > 1e-9).sum()))
    pivots = np.argmax(abs(components), axis=1)
    components *= np.sign(components[np.arange(len(components)), pivots])[:, None]
    return RunningShapeBasis(tuple(center), tuple(tuple(row) for row in components[:count]))


@dataclass(frozen=True)
class RunningSample:
    round_id: str
    participant_id: str
    ended_at: str
    length: int | None
    cruise: float
    start: tuple | None
    body: tuple | None


@dataclass(frozen=True)
class RunningGroup:
    key: tuple
    start_basis: RunningShapeBasis
    body_basis: RunningShapeBasis
    population: tuple

    def project(self, record, curves):
        cruise, start, body = curves
        plan = record.plan
        return RunningSample(plan.round_id, plan.participant_id, record.ended_at,
                             plan.plan_length if plan.plan_known else None, cruise,
                             self.start_basis.project(start), self.body_basis.project(body))


def _groups_from_dict(groups):
    return tuple(RunningGroup(tuple(group["key"]), RunningShapeBasis(**group["start_basis"]),
                              RunningShapeBasis(**group["body_basis"]),
                              tuple(RunningSample(**row) for row in group["population"]))
                 for group in groups)


def _running_average(samples, field, origin, length, duration_tau, recency_tau, *, population=False):
    samples = [row for row in samples if getattr(row, field) is not None]
    if length is not None:
        planned = [row for row in samples if row.length is not None]
        if planned:
            samples = planned
    if not samples:
        return None, 0.0, ()
    days = [(origin - utc_time(row.ended_at)).total_seconds() / 86400 for row in samples]
    weights = np.exp(-np.asarray(days) / recency_tau)
    if length is not None:
        weights *= duration_kernel(length, [row.length or length for row in samples], duration_tau)
    n_eff = float(weights.sum())
    if n_eff < 1e-12:
        return None, 0.0, ()
    if population:
        counts = Counter(row.participant_id for row in samples)
        weights /= [counts[row.participant_id] for row in samples]
    value = np.average(np.asarray([getattr(row, field) for row in samples]), axis=0, weights=weights)
    return value, n_eff, samples


@dataclass(frozen=True)
class RunningFPCA:
    groups: tuple
    fit_before: str
    frozen_at: str
    start_s: int = DEFAULT_START_S
    duration_tau: float = DEFAULT_DURATION_TAU
    recency_tau_days: float = 45.0
    shrinkage: float = 1.0
    version: str = RUNNING_FPCA_VERSION

    def to_dict(self):
        return asdict(self)

    @classmethod
    def from_dict(cls, data):
        return cls(**{**data, "groups": _groups_from_dict(data["groups"])})

    @classmethod
    def load(cls, path):
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if data.get("version") != RUNNING_FPCA_VERSION:
            raise ValueError("unsupported running FPCA artifact")
        return cls.from_dict(data)

    def predict(self, plan, history=(), cutoff_at=None):
        if plan.sport != "running" or (plan.plan_known and not 60 <= plan.plan_length <= 3600):
            raise ValueError("running FPCA requires an open run or a planned duration of 60–3600 seconds")
        previous, cutoff = available_history(history, plan, cutoff_at)
        origin = utc_time(cutoff)
        if origin < utc_time(self.frozen_at):
            raise ValueError("FPCA model was frozen after the requested prediction cutoff")
        key = _running_group(plan)
        start_x = np.arange(WINDOW_S, self.start_s + 1, WINDOW_S)
        group = next((group for group in self.groups if group.key == key), None)
        if group is None:
            group = RunningGroup(key, _running_basis([], len(start_x), 0),
                                 _running_basis([], len(BODY_GRID), 0), ())
        own = []
        for record in previous:
            if (record.plan.sport == "running" and record.plan.participant_id == plan.participant_id
                    and _running_group(record.plan) == key and (curves := _running_curves(record, self.start_s))):
                own.append(group.project(record, curves))
        population = [row for row in group.population if row.participant_id != plan.participant_id]
        length = plan.plan_length if plan.plan_known else None
        used_own, used_cohort = set(), set()

        def estimate(field, condition, default, basis=None):
            args = field, origin, condition, self.duration_tau, self.recency_tau_days
            prior, _, cohort_rows = _running_average(population, *args, population=True)
            personal, n_eff, own_rows = _running_average(own, *args)
            used_cohort.update(row.round_id for row in cohort_rows)
            used_own.update(row.round_id for row in own_rows)
            alpha = n_eff / (n_eff + self.shrinkage)
            if basis is not None:
                prior = basis.reconstruct(prior) if prior is not None else None
                personal = basis.reconstruct(personal) if personal is not None else None
            level = default if prior is None else prior
            return (level if personal is None else (1 - alpha) * level + alpha * personal), alpha

        cruise, confidence = estimate("cruise", length, DEFAULT_CRUISE)
        default_start = np.interp(start_x / self.start_s, [0, .2, .4, .6, .8, 1], [-10, -10, -5, -2, -1, 0])
        start, _ = estimate("start", None, default_start, group.start_basis)
        body = np.zeros(len(BODY_GRID))
        support = 0.0
        if length is not None:
            supported = [row.length for row in (*population, *own) if row.body is not None]
            support = float(max(duration_kernel(length, supported, self.duration_tau), default=0.0))
            body, _ = estimate("body", length, body, group.body_basis)
            body *= support
        else:
            open_samples = [row for row in (*population, *own) if row.length is None]
            support = len(open_samples) / (len(open_samples) + self.shrinkage)

        coordinates = np.asarray(plan.coordinates, dtype=float)
        offsets = np.interp(coordinates, start_x, start, right=0.0)
        if length is not None:
            progress = (coordinates - self.start_s) / (length - self.start_s)
            offsets += np.interp(progress, BODY_GRID, body, left=0.0)
        start_coefficients = group.start_basis.project(start)
        body_coefficients = group.body_basis.project(body) if plan.plan_known else ()
        coefficients = (*start_coefficients, *((0.0,) * (3 - len(start_coefficients))),
                        *body_coefficients, *((0.0,) * (3 - len(body_coefficients))))
        personal = tuple(row.round_id for row in own if row.round_id in used_own)
        cohort = tuple(row.round_id for row in population if row.round_id in used_cohort)
        source = "personal-plus-cohort" if personal and cohort else (
            "personal-plus-default" if personal else "cohort" if cohort else "running-default")
        return Baseline(plan.coordinates, tuple(np.maximum(0.0, cruise + offsets)), UNITS["running"],
                        source, self.version, cutoff,
                        tuple(dict.fromkeys((*(row.round_id for row in group.population), *personal))),
                        len(personal), len(cohort), coefficients,
                        cohort_shrinkage=1 - confidence, personal_confidence=confidence, duration_support=support,
                        cruise_level=float(cruise))


def fit_running_fpca(history, fit_before, frozen_at=None, *, components=3, start_s=DEFAULT_START_S,
                     duration_tau=DEFAULT_DURATION_TAU, recency_tau_days=45.0, shrinkage=1.0):
    fit_before = utc_time(fit_before)
    frozen_at = utc_time(frozen_at) if frozen_at is not None else fit_before
    if (fit_before > frozen_at or not 10 <= start_s < 60 or start_s % WINDOW_S
            or type(components) is not int or not 1 <= components <= 3
            or not all(np.isfinite(x) and x > 0 for x in (duration_tau, recency_tau_days, shrinkage))):
        raise ValueError("invalid two-stage running FPCA configuration")
    by_group = defaultdict(list)
    for record in sorted(_before(history, fit_before), key=lambda r: r.plan.started_at):
        if record.plan.sport == "running" and (curves := _running_curves(record, start_s)):
            by_group[_running_group(record.plan)].append((record, curves))
    result = []
    for key, rows in by_group.items():
        start = _running_basis([(r.plan.participant_id, values[1]) for r, values in rows if values[1] is not None],
                               start_s // WINDOW_S, components)
        body = _running_basis([(r.plan.participant_id, values[2]) for r, values in rows if values[2] is not None],
                              len(BODY_GRID), components)
        group = RunningGroup(key, start, body, ())
        result.append(replace(group, population=tuple(group.project(r, values) for r, values in rows)))
    return RunningFPCA(tuple(result), fit_before.isoformat(), frozen_at.isoformat(), start_s,
                       duration_tau, recency_tau_days, shrinkage)


JUMP_FPCA_VERSION = "jumprope-fpca-twostage-v1"
JUMP_DEFAULT_CRUISE = 150.0
JUMP_START_GRID = np.arange(JUMP_WINDOW, JUMP_START + 1, JUMP_WINDOW)
JUMP_HISTORY_LABELS = (JUMP_LABEL_VERSION, LABEL_VERSION)


def jump_plan(round_id, participant_id, target, started, **metadata):
    if target is not None and (type(target) is not int or not JUMP_TARGET_MIN <= target <= JUMP_TARGET_MAX):
        raise ValueError("jump-rope targets must be integer counts between 30 and 2000")
    # Materialize the prior through the terminal hold for export. Observation is unbounded.
    last = (target + JUMP_WINDOW - 1) // JUMP_WINDOW * JUMP_WINDOW if target is not None else JUMP_START
    return RoundPlan(round_id, participant_id, "jump-rope", target, started, plan_known=target is not None,
                     observation_length=last + JUMP_WINDOW * JUMP_HORIZON, jump_window=JUMP_WINDOW, **metadata)


def _jump_curves(record):
    plan = record.plan
    length = plan.plan_length if plan.plan_known else None
    if length is not None and not JUMP_TARGET_MIN <= length <= JUMP_TARGET_MAX:
        length = None
    # Older jump rounds store single-jump values. The original action stream can be rewindowed.
    if plan.windowed_jumps:
        points = record.points
    else:
        points = jump_window_points(record.actions, record.gaps)
    valid = [(p.x, p.value) for p in points
             if p.value is not None and np.isfinite(p.value) and (length is None or p.x <= length)]
    if not valid:
        return None
    x, y = map(np.asarray, zip(*valid))
    body = x > JUMP_START
    if body.sum() < 2:
        return None
    cruise = float(np.median(y[body]))
    early = ~body
    startup = np.interp(JUMP_START_GRID, x[early], y[early] - cruise) if early.sum() >= 2 else None
    shape = None
    if length is not None:
        last_window = length // JUMP_WINDOW * JUMP_WINDOW
        expected = (last_window - JUMP_START) // JUMP_WINDOW
        if (body.sum() >= max(3, .8 * expected) and x[body][0] <= JUMP_START + 2 * JUMP_WINDOW
                and x[-1] >= last_window - JUMP_WINDOW
                and (not record.actions or record.actions[-1].index >= length)):
            progress = (x[body] - JUMP_START) / (length - JUMP_START)
            shape = np.interp(BODY_GRID, np.r_[0., progress], np.r_[0., y[body] - cruise])
    return cruise, startup, shape


def _jump_basis(rows, index, size, rank):
    return _running_basis([(record.plan.participant_id, curves[index]) for record, curves in rows
                           if curves[index] is not None], size, rank)


@dataclass(frozen=True)
class JumpFPCA:
    groups: tuple
    fit_before: str
    frozen_at: str
    duration_tau: float = DEFAULT_DURATION_TAU
    recency_tau_days: float = 45.0
    shrinkage: float = 1.0
    version: str = JUMP_FPCA_VERSION

    def to_dict(self):
        return asdict(self)

    @classmethod
    def from_dict(cls, data):
        if data.get("version") != JUMP_FPCA_VERSION:
            raise ValueError("unsupported jump-rope FPCA artifact")
        return cls(**{**data, "groups": _groups_from_dict(data["groups"])})

    @classmethod
    def load(cls, path):
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))

    def predict(self, plan, history=(), cutoff_at=None):
        if not plan.windowed_jumps:
            raise ValueError("jump-rope FPCA requires five-jump observations")
        previous, cutoff = available_history(history, plan, cutoff_at, label_versions=JUMP_HISTORY_LABELS)
        origin = utc_time(cutoff)
        if origin < utc_time(self.frozen_at):
            raise ValueError("FPCA model was frozen after the requested prediction cutoff")
        key = _running_group(plan)
        own_curves = [(record, curves) for record in previous
                      if record.plan.sport == plan.sport and _running_group(record.plan) == key
                      and record.plan.participant_id == plan.participant_id and (curves := _jump_curves(record))]
        group = next((item for item in self.groups if item.key == key), None)
        if group is None:
            group = RunningGroup(key, _running_basis([], len(JUMP_START_GRID), 0),
                                 _running_basis([], len(BODY_GRID), 0), ())
        if not any(row.start is not None for row in group.population):
            group = replace(group, start_basis=_jump_basis(own_curves, 1, len(JUMP_START_GRID), 3))
        if not any(row.body is not None for row in group.population):
            group = replace(group, body_basis=_jump_basis(own_curves, 2, len(BODY_GRID), 3))
        own = [group.project(record, curves) for record, curves in own_curves]
        population = [row for row in group.population if row.participant_id != plan.participant_id]
        length = plan.plan_length if plan.plan_known else None
        used_own, used_cohort = set(), set()

        def estimate(field, target, default, basis=None):
            args = field, origin, target, self.duration_tau, self.recency_tau_days
            prior, _, cohort_rows = _running_average(population, *args, population=True)
            personal, n_eff, own_rows = _running_average(own, *args)
            used_own.update(row.round_id for row in own_rows)
            used_cohort.update(row.round_id for row in cohort_rows)
            alpha = n_eff / (n_eff + self.shrinkage)
            if basis is not None:
                prior = None if prior is None else basis.reconstruct(prior)
                personal = None if personal is None else basis.reconstruct(personal)
            prior = default if prior is None else prior
            return (prior if personal is None else (1 - alpha) * prior + alpha * personal), alpha

        cruise, confidence = estimate("cruise", length, JUMP_DEFAULT_CRUISE)
        startup, _ = estimate("start", None, np.array([-10., -5., -2.]), group.start_basis)
        coordinates = np.asarray(plan.coordinates)
        offsets = np.interp(coordinates, JUMP_START_GRID, startup, right=0.0)
        support, body_coefficients = 0., ()
        if length is not None:
            lengths = [row.length for row in (*own, *population) if row.body is not None]
            support = float(max(duration_kernel(length, lengths, self.duration_tau), default=0.0))
            body, _ = estimate("body", length, np.zeros(len(BODY_GRID)), group.body_basis)
            body *= support
            progress = (coordinates - JUMP_START) / (length - JUMP_START)
            after_start = coordinates > JUMP_START
            offsets[after_start] += np.interp(progress[after_start], BODY_GRID, body)
            body_coefficients = group.body_basis.project(body)
        start_coefficients = group.start_basis.project(startup)
        coefficients = (*start_coefficients, *((0.,) * (3 - len(start_coefficients))),
                        *body_coefficients, *((0.,) * (3 - len(body_coefficients))))
        source = ("personal-plus-cohort" if used_own and used_cohort else "personal-plus-default" if used_own
                  else "cohort" if used_cohort else "jumprope-default")
        return Baseline(plan.coordinates, tuple(np.maximum(0., cruise + offsets)), JUMP_UNIT, source, self.version,
                        cutoff, tuple(sorted(used_own | used_cohort | {row.round_id for row in group.population})),
                        len(used_own), len(used_cohort), coefficients, cohort_shrinkage=1 - confidence,
                        personal_confidence=confidence, duration_support=support, cruise_level=float(cruise))


def fit_jump_fpca(history, fit_before, frozen_at=None, *, components=3, duration_tau=DEFAULT_DURATION_TAU,
                  recency_tau_days=45., shrinkage=1.):
    fit_before = utc_time(fit_before)
    frozen_at = utc_time(frozen_at) if frozen_at is not None else fit_before
    if (fit_before > frozen_at or type(components) is not int or not 1 <= components <= 3
            or not all(np.isfinite(x) and x > 0 for x in (duration_tau, recency_tau_days, shrinkage))):
        raise ValueError("invalid two-stage jump-rope FPCA configuration")
    by_group = defaultdict(list)
    for record in sorted(_before(history, fit_before, label_versions=JUMP_HISTORY_LABELS), key=lambda r: r.plan.started_at):
        if record.plan.sport == "jump-rope" and (curves := _jump_curves(record)):
            by_group[_running_group(record.plan)].append((record, curves))
    groups = []
    for key, rows in by_group.items():
        start = _jump_basis(rows, 1, len(JUMP_START_GRID), components)
        body = _jump_basis(rows, 2, len(BODY_GRID), components)
        group = RunningGroup(key, start, body, ())
        groups.append(replace(group, population=tuple(group.project(r, values) for r, values in rows)))
    return JumpFPCA(tuple(groups), fit_before.isoformat(), frozen_at.isoformat(), duration_tau=duration_tau,
                    recency_tau_days=recency_tau_days, shrinkage=shrinkage)
