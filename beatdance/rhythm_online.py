"""Replay common causal issue times and train an optional multi-horizon GRU."""

from collections import Counter
from dataclasses import dataclass
import json
from pathlib import Path

import numpy as np

from .personal_rhythm import (EPS, HORIZONS, JUMP_HORIZON, JUMP_LABEL_VERSION, JUMP_WINDOW, LABEL_VERSION,
                              jump_baseline_at, measure, utc_time)
from .rhythm_baseline import predict_baseline, select_node_parameters
from .rhythm_fpca import DEFAULT_CRUISE, JUMP_FPCA_VERSION, RUNNING_FPCA_VERSION, duration_kernel


@dataclass(frozen=True)
class Issue:
    published_s: float
    position: int
    prefix: tuple
    targets: tuple
    truth: tuple


def issues(record, baseline, *, common_targets=True):
    plan = record.plan
    actual = {p.x: p for p in record.points if p.value is not None}
    for decision in record.decisions:
        if not decision.signal_valid or decision.published_s > record.elapsed_s + EPS:
            continue
        now, position = decision.published_s, decision.position
        start = position // plan.stride
        if plan.windowed_jumps:
            future = range(position + JUMP_WINDOW, position + (JUMP_HORIZON + 1) * JUMP_WINDOW, JUMP_WINDOW)
            targets = tuple(x for x in future if not common_targets
                            or (x in actual and actual[x].event_s is not None and actual[x].event_s > now + EPS))
        else:
            end = start + HORIZONS[plan.sport]
            targets = tuple(x for x, value in zip(baseline.coordinates[start:end], baseline.values[start:end])
                            if value is not None and (not common_targets or x in actual))
        if not targets:
            continue
        actions = record.actions[:decision.observed_events]
        gaps = tuple((low, high) for low, high in record.gaps[:decision.observed_gaps] if high <= now + EPS)
        prefix = measure(plan, actions, gaps, elapsed_s=now, as_of=now)
        if prefix and prefix[-1].x == position and prefix[-1].value is not None:
            yield Issue(now, position, prefix, targets, tuple(actual[x].value if x in actual else None for x in targets))


def _features(plan, baseline, prefix):
    rows = []
    last_x = None
    for point in prefix:
        base = baseline.values[point.x // plan.stride - 1]
        measured = point.value
        valid = measured is not None
        missing = float("nan")
        rows.append((measured if valid else missing, base if base is not None else missing,
                     measured - base if valid and base is not None else missing,
                     point.x, point.x / plan.plan_length if plan.plan_known else missing,
                     float(valid), point.x - last_x if last_x is not None else missing,
                     float(point.reason in ("interruption", "unaligned"))))
        if valid:
            last_x = point.x
    return np.asarray(rows, dtype=np.float32)


def _context(plan, baseline, use_coefficients=True):
    values = baseline.coefficients[:6] if use_coefficients else ()
    coefficients = [value if value is not None else float("nan") for value in values]
    coefficients += [float("nan")] * (6 - len(coefficients))
    return np.asarray([plan.plan_length if plan.plan_known else float("nan"),
                       float(plan.plan_known), *coefficients], dtype=np.float32)


def _standardization(rows):
    valid = np.isfinite(rows)
    count = np.maximum(1, valid.sum(axis=0))
    center = np.where(valid, rows, 0).sum(axis=0) / count
    scale = np.sqrt(np.where(valid, (rows - center) ** 2, 0).sum(axis=0) / count)
    return center, np.where(scale > 1e-6, scale, 1.0)


def _standardize(rows, center, scale):
    return np.nan_to_num((rows - center) / scale, nan=0.0).astype(np.float32)


def _network(torch, horizon, hidden_size, *, gated=False, input_size=8):
    class Network(torch.nn.Module):
        def __init__(self):
            super().__init__()
            self.initialize = torch.nn.Linear(10 if gated else 8, hidden_size)
            self.gru = torch.nn.GRU(input_size, hidden_size, batch_first=True)
            self.output = torch.nn.Linear(hidden_size, horizon)
            if gated:
                self.gate = torch.nn.Linear(10, 1)

        def forward(self, x, context, lengths, reliability=None):
            initial = torch.tanh(self.initialize(context)).unsqueeze(0)
            sequence, _ = self.gru(x, initial)
            last = sequence[torch.arange(len(x)), lengths - 1]
            correction = self.output(last)
            if gated:
                return torch.tanh(correction) * (0.1 * reliability[:, None] * torch.sigmoid(self.gate(context)))
            return correction

    return Network()


def _initialize_network(torch, network, method):
    if method == "torch-default":
        return
    if method != "xavier-orthogonal":
        raise ValueError(f"unknown GRU initialization: {method}")
    for linear in (network.initialize, network.output):
        torch.nn.init.xavier_uniform_(linear.weight)
        torch.nn.init.zeros_(linear.bias)
    with torch.no_grad():
        for gate in network.gru.weight_ih_l0.chunk(3):
            torch.nn.init.xavier_uniform_(gate)
        for gate in network.gru.weight_hh_l0.chunk(3):
            torch.nn.init.orthogonal_(gate)
    torch.nn.init.zeros_(network.gru.bias_ih_l0)
    torch.nn.init.zeros_(network.gru.bias_hh_l0)


class GRUForecast:
    def __init__(self, artifact):
        self.artifact = artifact
        self.sport = artifact["sport"]
        self.prefix_limit = artifact["prefix_limit"]
        self.version = f"gru-{self.prefix_limit or 'full'}-v1"
        self.weights = {key: np.asarray(value, dtype=np.float32)
                        for key, value in artifact["weights"].items()}

    @classmethod
    def load(cls, path):
        artifact = json.loads(Path(path).read_text(encoding="utf-8"))
        if artifact.get("version") == RUNNING_GRU_VERSION:
            return RunningGRUForecast(artifact)
        if artifact.get("version") == JUMP_GRU_VERSION:
            return JumpGRUForecast(artifact)
        return cls(artifact)

    def supports(self, plan, baseline):
        artifact = self.artifact
        return (plan.sport == self.sport and plan.synthetic == artifact.get("synthetic", False)
                and plan.feedback == artifact["feedback"] and plan.plan_known == artifact["plan_known"]
                and plan.plan_length in artifact["plan_lengths"]
                and utc_time(baseline.cutoff_at) >= utc_time(artifact["frozen_at"])
                and baseline.model_version in artifact.get("baseline_versions", ("nodes-v1",)))

    def _forward(self, rows, context):
        w = self.weights
        hidden = np.tanh(w["initialize.weight"] @ context + w["initialize.bias"])
        projected = rows @ w["gru.weight_ih_l0"].T + w["gru.bias_ih_l0"]

        def sigmoid(value):
            return 1.0 / (1.0 + np.exp(-np.clip(value, -80, 80)))

        for gates in projected:
            reset_x, update_x, state_x = np.split(gates, 3)
            reset_h, update_h, state_h = np.split(w["gru.weight_hh_l0"] @ hidden + w["gru.bias_hh_l0"], 3)
            reset = sigmoid(reset_x + reset_h)
            update = sigmoid(update_x + update_h)
            candidate = np.tanh(state_x + reset * state_h)
            hidden = (1 - update) * candidate + update * hidden
        return w["output.weight"] @ hidden + w["output.bias"]

    def predict(self, plan, baseline, prefix, targets, now):
        if not self.supports(plan, baseline):
            raise ValueError("GRU requires a compatible baseline and a round after the model freeze")
        rows = _features(plan, baseline, prefix)
        if self.prefix_limit is not None:
            rows = rows[-self.prefix_limit:]
        artifact = self.artifact
        x = _standardize(rows, artifact["input_mean"], artifact["input_scale"])
        inputs = _context(plan, baseline, artifact.get("use_baseline_coefficients", True))
        context = _standardize(inputs, artifact["context_mean"], artifact["context_scale"])
        corrections = self._forward(x, context).tolist()
        start = prefix[-1].x
        return tuple(max(0.0, baseline.values[x // plan.stride - 1]
                         + corrections[(x - start) // plan.stride - 1] * artifact["target_scale"])
                     for x in targets)


def rolling_node_baselines(records, frozen_at):
    """Generate residual baselines for training without fitting on the target round."""
    history = tuple(records)
    frozen_at = utc_time(frozen_at)
    earlier = [r for r in history if utc_time(r.plan.started_at) < frozen_at and utc_time(r.ended_at) <= frozen_at]
    fixed = {}
    result = {}
    for record in history:
        plan = record.plan
        parameters = None
        if utc_time(plan.started_at) >= frozen_at:
            key = plan.sport, plan.synthetic, plan.feedback, plan.plan_known
            if key not in fixed:
                fixed[key] = select_node_parameters(plan, earlier)
            parameters = fixed[key]
        result[plan.round_id] = predict_baseline(plan, history, node_parameters=parameters)
    return result


def _examples(records, baselines, prefix_limit, use_coefficients=True, release_times=None):
    examples = []
    release_times = {} if release_times is None else release_times
    for record in records:
        plan = record.plan
        baseline = baselines[plan.round_id]
        context = _context(plan, baseline, use_coefficients)
        group = []
        earliest = release_times.get(plan.round_id, 0.0)
        for issue in issues(record, baseline):
            if issue.published_s + EPS < earliest:
                continue
            points = issue.prefix
            features = _features(plan, baseline, points)
            target = np.full(HORIZONS[plan.sport], np.nan, dtype=np.float32)
            for x, measured in zip(issue.targets, issue.truth, strict=True):
                target[(x - issue.position) // plan.stride - 1] = measured - baseline.values[x // plan.stride - 1]
            group.append((features[-prefix_limit:] if prefix_limit else features, context, target))
        if group:
            examples.append((record, group))
    return examples


def _tensor_batches(torch, examples, input_mean, input_scale, context_mean, context_scale, target_scale):
    people = Counter(record.plan.participant_id for record, _ in examples)
    for record, group in examples:
        for start in range(0, len(group), 32):
            rows, contexts, targets = zip(*group[start:start + 32])
            lengths = [len(row) for row in rows]
            inputs = np.zeros((len(rows), max(lengths), 8), dtype=np.float32)
            for i, row in enumerate(rows):
                inputs[i, :len(row)] = _standardize(row, input_mean, input_scale)
            target = np.stack(targets) / target_scale
            mask = np.isfinite(target)
            weights = len(rows) / (len(group) * people[record.plan.participant_id])
            yield (torch.tensor(inputs), torch.tensor(_standardize(np.stack(contexts), context_mean, context_scale)),
                   torch.tensor(lengths), torch.tensor(np.nan_to_num(target)), torch.tensor(mask), weights)


def _loss(network, batch):
    rows, context, lengths, target, mask, _ = batch
    errors = (network(rows, context, lengths) - target).abs()
    return ((errors * mask).sum(dim=1) / mask.sum(dim=1)).mean()


def fit_gru(records, baselines, fit_before, frozen_at, *, sport, synthetic, feedback,
            plan_known=True, prefix_limit=None, hidden_size=16, epochs=40, patience=6, seed=7,
            initialization="torch-default", batch_seed=None, baseline_versions=("nodes-v1",),
            use_baseline_coefficients=True, training_release_times=None):
    import torch

    fit_before, frozen_at = utc_time(fit_before), utc_time(frozen_at)
    if fit_before >= frozen_at or epochs < 1 or patience < 1 or hidden_size < 1:
        raise ValueError("invalid GRU training configuration")
    records = [r for r in records if r.plan.sport == sport and r.plan.synthetic == synthetic
               and r.plan.feedback == feedback and r.plan.plan_known == plan_known
               and r.label_version == LABEL_VERSION]
    train = _examples([r for r in records if utc_time(r.plan.started_at) < fit_before
                       and utc_time(r.ended_at) <= fit_before], baselines, prefix_limit,
                      use_baseline_coefficients, training_release_times)
    if not train:
        raise ValueError(f"GRU {sport} has no training rounds with a causal baseline and valid future targets")
    trained_lengths = {record.plan.plan_length for record, _ in train}
    validation = _examples([r for r in records if fit_before <= utc_time(r.plan.started_at) < frozen_at
                            and utc_time(r.ended_at) <= frozen_at and r.plan.plan_length in trained_lengths],
                           baselines, prefix_limit, use_baseline_coefficients)
    if not validation:
        raise ValueError(f"GRU {sport} requires a later validation date with scoreable targets")
    inputs = np.concatenate([rows for _, group in train for rows, _, _ in group])
    contexts = np.stack([group[0][1] for _, group in train])
    input_mean, input_scale = _standardization(inputs)
    context_mean, context_scale = _standardization(contexts)
    target_scale = float(input_scale[2])
    stats = input_mean, input_scale, context_mean, context_scale, target_scale
    torch.manual_seed(seed)
    network = _network(torch, HORIZONS[sport], hidden_size)
    _initialize_network(torch, network, initialization)
    batch_generator = None if batch_seed is None else torch.Generator().manual_seed(batch_seed)
    optimizer = torch.optim.Adam(network.parameters(), lr=0.01)
    training_batches = list(_tensor_batches(torch, train, *stats))
    validation_batches = list(_tensor_batches(torch, validation, *stats))
    best, best_epoch, weights = float("inf"), 0, None
    for epoch in range(1, epochs + 1):
        network.train()
        for i in torch.randperm(len(training_batches), generator=batch_generator).tolist():
            batch = training_batches[i]
            optimizer.zero_grad()
            (_loss(network, batch) * batch[-1]).backward()
            torch.nn.utils.clip_grad_norm_(network.parameters(), 1.0)
            optimizer.step()
        network.eval()
        with torch.no_grad():
            score = (sum(float(_loss(network, batch)) * batch[-1] for batch in validation_batches)
                     / sum(batch[-1] for batch in validation_batches) * target_scale)
        if score < best - 1e-7:
            best, best_epoch = score, epoch
            weights = {k: v.detach().tolist() for k, v in network.state_dict().items()}
        if epoch - best_epoch >= patience:
            break
    if weights is None:
        raise ValueError("GRU training did not produce a finite validation score")
    return GRUForecast({
        "sport": sport, "prefix_limit": prefix_limit, "synthetic": synthetic, "feedback": feedback,
        "plan_known": plan_known, "plan_lengths": sorted(trained_lengths), "hidden_size": hidden_size,
        "baseline_versions": list(baseline_versions), "use_baseline_coefficients": use_baseline_coefficients,
        "initialization": initialization, "seed": seed, "batch_seed": batch_seed,
        "fit_before": fit_before.isoformat(), "frozen_at": frozen_at.isoformat(), "best_epoch": best_epoch,
        "validation_mae": best, "training_round_ids": [r.plan.round_id for r, _ in train],
        "validation_round_ids": [r.plan.round_id for r, _ in validation],
        "input_mean": input_mean.tolist(), "input_scale": input_scale.tolist(),
        "context_mean": context_mean.tolist(), "context_scale": context_scale.tolist(),
        "target_scale": target_scale, "weights": weights,
    })


def online_comparison(record, baseline, full=None, short=None):
    from .personal_rhythm import RecentResidual

    rows = []
    recent = RecentResidual()
    for issue in issues(record, baseline):
        inputs = (record.plan, baseline, issue.prefix, issue.targets, issue.published_s)
        fixed = tuple(baseline.values[x // record.plan.stride - 1] for x in issue.targets)
        values = {"fixed-baseline": fixed, "current-frequency": (issue.prefix[-1].value,) * len(fixed),
                  "recent-3": recent.predict(*inputs)}
        for model in (short, full):
            if model is not None and model.supports(record.plan, baseline):
                values[model.version] = model.predict(*inputs)
        for name, prediction in values.items():
            for x, y, value in zip(issue.targets, issue.truth, prediction, strict=True):
                rows.append({"round_id": record.plan.round_id, "participant_id": record.plan.participant_id,
                             "sport": record.plan.sport, "plan_length": record.plan.plan_length,
                             "unit": baseline.unit, "model": name, "published_s": issue.published_s,
                             "position": issue.position, "target": x,
                             "horizon": (x - issue.position) // record.plan.stride,
                             "actual": y, "prediction": value, "absolute_error": abs(value - y)})
    return rows


RUNNING_GRU_VERSION = "running-residual-ewma-gru-v1"


def _running_scale(baseline):
    return baseline.cruise_level if baseline.cruise_level is not None and baseline.cruise_level > 0 else DEFAULT_CRUISE


def _running_features(plan, baseline, prefix, alpha, *, prefix_limit=None):
    rows = []
    previous = None
    residual = filtered = 0.0
    scale = _running_scale(baseline)
    for point in prefix:
        base = baseline.values[point.x // plan.stride - 1]
        valid = point.value is not None and base is not None
        adjacent = (previous is not None and previous.span == point.span
                    and point.x - previous.x == plan.stride)
        interrupted = point.reason in ("interruption", "unaligned") or bool(rows and not adjacent)
        if not valid or (not adjacent and previous is not None):
            rows.clear()
        new_residual = (point.value - base) / scale if valid else 0.0
        delta = new_residual - residual if valid and adjacent else 0.0
        filtered = alpha * new_residual + (1 - alpha) * filtered if valid and adjacent else new_residual
        progress = min(1.0, point.x / plan.plan_length) if plan.plan_known else 0.0
        rows.append((new_residual, delta, filtered, progress, 1.0 - progress if plan.plan_known else 0.0,
                     float(plan.plan_known), float(interrupted), float(valid)))
        previous = point if valid else None
        residual = new_residual
    return np.asarray(rows[-prefix_limit:] if prefix_limit else rows, dtype=np.float32), filtered * scale


def _running_context(plan, baseline):
    coefficients = tuple(baseline.coefficients[:6])
    shape = [value / _running_scale(baseline) for value in coefficients] + [0.0] * (6 - len(coefficients))
    return np.asarray([np.log(plan.plan_length) if plan.plan_known else 0.0, float(plan.plan_known),
                       baseline.personal_confidence, baseline.duration_support, *shape], dtype=np.float32)


def _running_reliability(plan, baseline, planned_range, trained_open):
    if plan.plan_known:
        if not planned_range:
            return 0.0
        nearest = min(max(plan.plan_length, planned_range[0]), planned_range[1])
        trained_support = float(duration_kernel(plan.plan_length, nearest))
    else:
        trained_support = float(trained_open)
    return baseline.personal_confidence ** 2 * baseline.duration_support * trained_support


class RunningEWMA:
    version = "running-ewma-decay-v1"

    def __init__(self, alpha=0.6, gamma=0.9):
        self.alpha = alpha
        self.gamma = gamma

    def _levels(self, plan, baseline, position, targets, residual):
        horizons = np.asarray([(x - position) // plan.stride for x in targets], dtype=int)
        values = np.asarray([baseline.values[x // plan.stride - 1] for x in targets])
        return values + self.gamma ** horizons * residual, horizons

    def predict(self, plan, baseline, prefix, targets, now):
        _, residual = _running_features(plan, baseline, prefix, self.alpha)
        values, _ = self._levels(plan, baseline, prefix[-1].x, targets, residual)
        return tuple(np.maximum(0.0, values))


class RunningGRUForecast(GRUForecast, RunningEWMA):
    def __init__(self, artifact):
        self.artifact = artifact
        self.sport = artifact["sport"]
        self.prefix_limit = artifact["prefix_limit"]
        self.version = RUNNING_GRU_VERSION
        self.alpha, self.gamma = artifact["alpha"], artifact["gamma"]
        self.weights = {key: np.asarray(value, dtype=np.float32)
                        for key, value in artifact["weights"].items()}

    def supports(self, plan, baseline):
        artifact = self.artifact
        return (plan.sport == self.sport == "running" and plan.synthetic == artifact["synthetic"]
                and plan.feedback == artifact["feedback"]
                and (not plan.plan_known or 60 <= plan.plan_length <= 3600)
                and utc_time(artifact["frozen_at"]) <= utc_time(baseline.cutoff_at) <= utc_time(plan.started_at)
                and baseline.model_version == RUNNING_FPCA_VERSION)

    def reliability(self, plan, baseline):
        return _running_reliability(plan, baseline, self.artifact["planned_range"], self.artifact["trained_open"])

    def _corrections(self, rows, context, reliability):
        w = self.weights
        logit = float((w["gate.weight"] @ context + w["gate.bias"])[0])
        gate = reliability / (1 + np.exp(-np.clip(logit, -80, 80)))
        return 0.1 * gate * np.tanh(self._forward(rows, context))

    def predict(self, plan, baseline, prefix, targets, now):
        if not self.supports(plan, baseline):
            raise ValueError("running GRU requires a compatible baseline and a round after the model freeze")
        artifact = self.artifact
        rows, residual = _running_features(plan, baseline, prefix, self.alpha, prefix_limit=self.prefix_limit)
        levels, horizons = self._levels(plan, baseline, prefix[-1].x, targets, residual)
        reliability = self.reliability(plan, baseline)
        if reliability > 0.0:
            inputs = _standardize(rows, artifact["input_mean"], artifact["input_scale"])
            context = _standardize(_running_context(plan, baseline), artifact["context_mean"], artifact["context_scale"])
            levels += _running_scale(baseline) * self._corrections(inputs, context, reliability)[horizons - 1]
        return tuple(np.maximum(0.0, levels))


JUMP_GRU_VERSION = "jumprope-residual-ewma-gru-v1"


def jump_features(plan, baseline, prefix, alpha, *, prefix_limit=None):
    rows = []
    previous = None
    filtered = residual = 0.
    scale = _running_scale(baseline)
    for point in prefix:
        valid = point.value is not None
        adjacent = (previous is not None and previous.span == point.span and not point.interrupted
                    and point.x == previous.x + JUMP_WINDOW)
        interrupted = point.interrupted or point.reason in {"interruption", "unaligned"}
        if interrupted or previous is not None and not adjacent:
            rows.clear()
        level = (point.value - jump_baseline_at(baseline, point.x)) / scale if valid else 0.
        delta = level - residual if valid and adjacent else 0.
        filtered = alpha * level + (1 - alpha) * filtered if valid and adjacent else level
        progress = min(1., point.x / plan.plan_length) if plan.plan_known else 0.
        rows.append((level, delta, filtered, progress, 1. - progress if plan.plan_known else 0.,
                     float(plan.plan_known), float(interrupted), float(valid),
                     np.log1p(point.since_restart), np.log1p(point.pause_count)))
        previous = point if valid else None
        residual = level
    return np.asarray(rows[-prefix_limit:] if prefix_limit else rows, dtype=np.float32), filtered * scale


class JumpEWMA(RunningEWMA):
    version = "jumprope-ewma-decay-v1"

    def _levels(self, plan, baseline, position, targets, residual):
        horizons = np.asarray([(x - position) // JUMP_WINDOW for x in targets])
        levels = np.asarray([jump_baseline_at(baseline, x) for x in targets])
        return levels + self.gamma ** horizons * residual, horizons

    def predict(self, plan, baseline, prefix, targets, now):
        _, residual = jump_features(plan, baseline, prefix, self.alpha)
        levels, _ = self._levels(plan, baseline, prefix[-1].x, targets, residual)
        return tuple(np.maximum(0., levels))


class JumpGRUForecast(RunningGRUForecast, JumpEWMA):
    def __init__(self, artifact):
        super().__init__(artifact)
        self.version = JUMP_GRU_VERSION

    def supports(self, plan, baseline):
        artifact = self.artifact
        return (plan.windowed_jumps and plan.sport == self.sport and plan.synthetic == artifact["synthetic"]
                and plan.feedback == artifact["feedback"] and baseline.model_version == JUMP_FPCA_VERSION
                and utc_time(artifact["frozen_at"]) <= utc_time(baseline.cutoff_at) <= utc_time(plan.started_at))

    def reliability(self, plan, baseline):
        return _jump_reliability(plan, baseline, self.artifact["planned_range"], self.artifact["trained_open"])

    def predict(self, plan, baseline, prefix, targets, now):
        artifact = self.artifact
        rows, residual = jump_features(plan, baseline, prefix, self.alpha, prefix_limit=self.prefix_limit)
        levels, horizons = self._levels(plan, baseline, prefix[-1].x, targets, residual)
        reliability = self.reliability(plan, baseline) if self.supports(plan, baseline) else 0.
        if reliability > 0.:
            inputs = _standardize(rows, artifact["input_mean"], artifact["input_scale"])
            context = _standardize(_running_context(plan, baseline), artifact["context_mean"], artifact["context_scale"])
            levels += _running_scale(baseline) * self._corrections(inputs, context, reliability)[horizons - 1]
        return tuple(np.maximum(0., levels))


def _jump_reliability(plan, baseline, planned_range, trained_open):
    if baseline.personal_round_count < 2:
        return 0.
    if plan.plan_known:
        return _running_reliability(plan, baseline, planned_range, trained_open)
    return baseline.personal_confidence ** 2 * float(trained_open)


def fit_running_gru(records, baselines, fit_before, frozen_at, *, feedback, synthetic=False,
                    alpha=0.6, gamma=0.9, prefix_limit=24, hidden_size=12, epochs=30, patience=6, seed=7,
                    learning_rate=0.003):
    return _fit_residual_gru(records, baselines, fit_before, frozen_at, sport="running", feedback=feedback,
                             synthetic=synthetic, alpha=alpha, gamma=gamma, prefix_limit=prefix_limit,
                             hidden_size=hidden_size, epochs=epochs, patience=patience, seed=seed,
                             learning_rate=learning_rate)


def fit_jump_gru(records, baselines, fit_before, frozen_at, *, feedback, **options):
    return _fit_residual_gru(records, baselines, fit_before, frozen_at, sport="jump-rope", feedback=feedback, **options)


def _fit_residual_gru(records, baselines, fit_before, frozen_at, *, sport, feedback, synthetic=False,
                      alpha=0.6, gamma=0.9, prefix_limit=24, hidden_size=12, epochs=30, patience=6,
                      seed=7, learning_rate=0.003):
    import torch

    fit_before, frozen_at = utc_time(fit_before), utc_time(frozen_at)
    if (fit_before >= frozen_at or not 0 < alpha <= 1 or not 0 <= gamma <= 1
            or min(hidden_size, epochs, patience) < 1 or (prefix_limit is not None and prefix_limit < 1)
            or not np.isfinite(learning_rate) or learning_rate <= 0):
        raise ValueError("invalid residual GRU training configuration")
    jump = sport == "jump-rope"
    horizon, input_size = (JUMP_HORIZON, 10) if jump else (HORIZONS["running"], 8)
    baseline_version = JUMP_FPCA_VERSION if jump else RUNNING_FPCA_VERSION
    features = jump_features if jump else _running_features
    reliability_at = _jump_reliability if jump else _running_reliability
    ewma = (JumpEWMA if jump else RunningEWMA)(alpha, gamma)
    label_version = JUMP_LABEL_VERSION if jump else LABEL_VERSION
    records = [r for r in records if r.plan.sport == sport and (not jump or r.plan.windowed_jumps)
               and r.plan.synthetic == synthetic and r.plan.feedback == feedback and r.label_version == label_version]

    def examples(partition):
        result = []
        for record in partition:
            plan = record.plan
            baseline = baselines[plan.round_id]
            if baseline.model_version != baseline_version or utc_time(baseline.cutoff_at) > utc_time(plan.started_at):
                raise ValueError("residual GRU training requires causal two-stage baselines")
            group = []
            for issue in issues(record, baseline):
                rows, residual = features(plan, baseline, issue.prefix, alpha, prefix_limit=prefix_limit)
                base, horizons = ewma._levels(plan, baseline, issue.position, issue.targets, residual)
                target = np.full(horizon, np.nan, dtype=np.float32)
                target[horizons - 1] = (np.asarray(issue.truth) - base) / _running_scale(baseline)
                group.append((rows, target))
            if group:
                result.append((record, baseline, group))
        return result

    training = examples(r for r in records if utc_time(r.plan.started_at) < fit_before
                        and utc_time(r.ended_at) <= fit_before)
    validation = examples(r for r in records if fit_before <= utc_time(r.plan.started_at) < frozen_at
                          and utc_time(r.ended_at) <= frozen_at)
    if not training or not validation:
        raise ValueError("residual GRU requires chronological training and validation rounds with valid targets")
    lengths = [record.plan.plan_length for record, _, _ in training if record.plan.plan_known]
    planned_range = (min(lengths), max(lengths)) if lengths else ()
    trained_open = any(not r.plan.plan_known for r, _, _ in training)
    input_mean, input_scale = _standardization(np.concatenate([x for _, _, group in training for x, _ in group]))
    context_mean, context_scale = _standardization(np.stack([_running_context(r.plan, b) for r, b, _ in training]))

    def batches(examples):
        people = Counter(r.plan.participant_id for r, _, _ in examples)
        for record, baseline, group in examples:
            context = _standardize(_running_context(record.plan, baseline), context_mean, context_scale)
            reliability = reliability_at(record.plan, baseline, planned_range, trained_open)
            for start in range(0, len(group), 32):
                rows, targets = zip(*group[start:start + 32])
                sizes = [len(row) for row in rows]
                inputs = np.zeros((len(rows), max(sizes), input_size), dtype=np.float32)
                for i, row in enumerate(rows):
                    inputs[i, :len(row)] = _standardize(row, input_mean, input_scale)
                targets = np.stack(targets)
                weight = len(rows) / (len(group) * people[record.plan.participant_id])
                yield (torch.from_numpy(inputs), torch.tensor(np.tile(context, (len(rows), 1))), torch.tensor(sizes),
                       torch.full((len(rows),), reliability, dtype=torch.float32),
                       torch.tensor(np.nan_to_num(targets)), torch.tensor(np.isfinite(targets)),
                       _running_scale(baseline), weight)

    def loss(batch):
        rows, context, sizes, reliability, target, mask, _, _ = batch
        errors = (network(rows, context, sizes, reliability) - target).abs() * mask
        return (errors.sum(dim=1) / mask.sum(dim=1)).mean()

    torch.manual_seed(seed)
    generator = torch.Generator().manual_seed(seed)
    network = _network(torch, horizon, hidden_size, gated=True, input_size=input_size)
    torch.nn.init.zeros_(network.output.weight)
    torch.nn.init.zeros_(network.output.bias)
    optimizer = torch.optim.Adam(network.parameters(), lr=learning_rate)
    train_batches, validation_batches = list(batches(training)), list(batches(validation))
    validation_weight = sum(batch[-1] for batch in validation_batches)
    best, best_epoch, weights = float("inf"), 0, None
    for epoch in range(epochs + 1):
        if epoch:
            network.train()
            for index in torch.randperm(len(train_batches), generator=generator).tolist():
                batch = train_batches[index]
                optimizer.zero_grad()
                (loss(batch) * batch[-1]).backward()
                torch.nn.utils.clip_grad_norm_(network.parameters(), 1.0)
                optimizer.step()
        network.eval()
        with torch.no_grad():
            score = sum(float(loss(batch)) * batch[-2] * batch[-1] for batch in validation_batches) / validation_weight
        if score < best - 1e-7:
            best, best_epoch = score, epoch
            weights = {k: v.detach().tolist() for k, v in network.state_dict().items()}
        if epoch - best_epoch >= patience:
            break
    if weights is None:
        raise ValueError("residual GRU training did not produce a finite validation score")
    model = JumpGRUForecast if jump else RunningGRUForecast
    return model({
        "version": JUMP_GRU_VERSION if jump else RUNNING_GRU_VERSION,
        "sport": sport, "feedback": feedback, "synthetic": synthetic,
        "prefix_limit": prefix_limit, "hidden_size": hidden_size, "seed": seed, "alpha": alpha, "gamma": gamma,
        "learning_rate": learning_rate,
        "planned_range": planned_range, "trained_open": trained_open,
        "fit_before": fit_before.isoformat(), "frozen_at": frozen_at.isoformat(), "best_epoch": best_epoch,
        "validation_mae": best, "training_round_ids": [r.plan.round_id for r, _, _ in training],
        "validation_round_ids": [r.plan.round_id for r, _, _ in validation],
        "input_mean": input_mean.tolist(), "input_scale": input_scale.tolist(),
        "context_mean": context_mean.tolist(), "context_scale": context_scale.tolist(), "weights": weights,
    })
