"""Round data, causal cadence labels and short-horizon publication."""

from dataclasses import dataclass, field
from datetime import datetime, timezone
from math import ceil, floor, isfinite
from statistics import median

from .running_steps import MAX_STEP_PERIOD


WINDOW_S = 5
MIN_RUNNING_COVERAGE_S = 3.0
MAX_JUMP_INTERVAL_S = 1.5
MAX_RUNNING_UPDATE_AGE_S = 1.0
EPS = 1e-9
LABEL_VERSION = "rhythm-labels-1"
UNITS = {"jump-rope": "jumps/s", "running": "steps/min"}
HORIZONS = {"jump-rope": 10, "running": 6}


def utc_time(value):
    timestamp = datetime.fromisoformat(value) if isinstance(value, str) else value
    if not isinstance(timestamp, datetime) or timestamp.utcoffset() is None:
        raise ValueError("round timestamps must include a timezone")
    return timestamp.astimezone(timezone.utc)


@dataclass(frozen=True)
class RoundPlan:
    round_id: str
    participant_id: str
    sport: str
    plan_length: int
    started_at: str
    plan_known: bool = True
    synthetic: bool = False
    feedback: str = "off"
    placement: str = ""
    venue: str = ""
    day_order: int | None = None
    rest_s: float | None = None

    def __post_init__(self):
        if not self.round_id.strip() or not self.participant_id.strip() or self.sport not in UNITS:
            raise ValueError("a round requires an ID, participant and sport")
        if type(self.plan_length) is not int or self.plan_length < self.stride:
            raise ValueError("plan length must be an integer number of jumps or seconds")
        object.__setattr__(self, "started_at", utc_time(self.started_at).isoformat())

    @property
    def stride(self):
        return WINDOW_S if self.sport == "running" else 1

    @property
    def coordinates(self):
        return tuple(range(self.stride, self.plan_length + 1, self.stride))

    @property
    def group(self):
        return self.sport, self.plan_length, self.plan_known, self.synthetic, self.feedback


@dataclass(frozen=True)
class Action:
    index: int
    event_s: float
    available_s: float
    span: int
    segment: int = 0
    device_event_s: float | None = None
    source: str = "detected"
    quality: str = "valid"

    def __post_init__(self):
        if (type(self.index) is not int or self.index < 1
                or not isfinite(self.event_s) or not isfinite(self.available_s)
                or self.event_s < 0 or self.available_s + EPS < self.event_s):
            raise ValueError("invalid action index or causal timestamps")


@dataclass(frozen=True)
class Point:
    x: int
    value: float | None = None
    coverage_s: float = 0.0
    event_s: float | None = None
    span: int | None = None
    reason: str = "missing"


@dataclass(frozen=True)
class Baseline:
    coordinates: tuple
    values: tuple
    unit: str
    source: str
    model_version: str
    cutoff_at: str
    history_round_ids: tuple = ()
    personal_round_count: int = 0
    cohort_round_count: int = 0
    coefficients: tuple = ()
    node_support: tuple = ()
    recent_weight: float = 0.0
    unsupported_from: int | None = None
    tuning_round_ids: tuple = ()
    cohort_shrinkage: float = 0.5


@dataclass(frozen=True)
class Prediction:
    published_s: float
    position: int
    coordinates: tuple
    values: tuple
    model_version: str
    observed_events: int
    latest_event_age_s: float | None = None


@dataclass(frozen=True)
class DecisionTime:
    published_s: float
    position: int
    span: int | None
    signal_valid: bool
    observed_events: int | None = None
    observed_gaps: int | None = None


@dataclass(frozen=True)
class RoundRecord:
    plan: RoundPlan
    baseline: Baseline
    ended_at: str
    elapsed_s: float
    end_reason: str
    points: tuple
    actions: tuple = ()
    gaps: tuple = ()
    predictions: tuple = ()
    actual_start_source: str = "provided"
    actual_start_at: str | None = None
    start_segment: int | None = None
    start_device_s: float | None = None
    detector_version: str = ""
    raw_file: str = ""
    label_version: str = LABEL_VERSION
    tail_coverage_s: float = 0.0
    decisions: tuple = ()

    def __post_init__(self):
        if utc_time(self.ended_at) < utc_time(self.plan.started_at):
            raise ValueError("round end cannot precede its start")

    @property
    def completion(self):
        actual = (self.elapsed_s if self.plan.sport == "running"
                  else max((event.index for event in self.actions), default=0))
        return min(1.0, actual / self.plan.plan_length)


def _has_gap(gaps, start, end):
    return any(low < end - EPS and high > start + EPS for low, high in gaps)


def _jump_points(plan, actions, gaps):
    by_index = {event.index: event for event in actions}
    for x in range(1, min(max(by_index, default=0), plan.plan_length) + 1):
        event, previous = by_index.get(x), by_index.get(x - 1)
        if event is None:
            yield Point(x, reason="unaligned")
            continue
        point = Point(x, event_s=event.event_s, span=event.span)
        if previous is None or event.quality != "valid" or previous.quality != "valid":
            yield point
            continue
        elapsed = event.event_s - previous.event_s
        if (event.span != previous.span or event.segment != previous.segment
                or not EPS < elapsed <= MAX_JUMP_INTERVAL_S
                or _has_gap(gaps, previous.event_s, event.event_s)):
            yield Point(x, event_s=event.event_s, span=event.span, reason="interruption")
        else:
            yield Point(x, 1 / elapsed, elapsed, event.event_s, event.span, "valid")


def _running_points(plan, actions, gaps, elapsed_s):
    windows = {}
    for event in actions:
        # The origin itself belongs to the first right-closed window.
        x = max(1, ceil((event.event_s - EPS) / WINDOW_S)) * WINDOW_S
        windows.setdefault(x, []).append(event)
    last = min(plan.plan_length, floor((elapsed_s + EPS) / WINDOW_S) * WINDOW_S)
    for x in range(WINDOW_S, last + 1, WINDOW_S):
        window = sorted(windows.get(x, ()), key=lambda event: event.event_s)
        valid = [event for event in window if event.quality == "valid"]
        coverage = valid[-1].event_s - valid[0].event_s if len(valid) >= 2 else 0.0
        last_event = valid[-1].event_s if valid else None
        if (_has_gap(gaps, x - WINDOW_S, x)
                or len({(event.segment, event.span) for event in window}) > 1
                or any(b.event_s - a.event_s > MAX_STEP_PERIOD + EPS
                       for a, b in zip(valid, valid[1:]))):
            yield Point(x, coverage_s=coverage, event_s=last_event, reason="interruption")
        elif len(valid) != len(window):
            yield Point(x, coverage_s=coverage, event_s=last_event, reason="quality")
        elif coverage + EPS < MIN_RUNNING_COVERAGE_S:
            yield Point(x, coverage_s=coverage, event_s=last_event, reason="coverage")
        else:
            yield Point(x, 60 * (len(valid) - 1) / coverage, coverage,
                        last_event, valid[-1].span, "valid")


def measure(plan, actions, gaps=(), *, elapsed_s, as_of=None):
    """Score occurrence times. With a publication cutoff, late events are invisible."""
    visible = tuple(event for event in actions
                    if event.event_s <= elapsed_s + EPS
                    and (as_of is None or event.available_s <= as_of + EPS))
    if plan.sport == "jump-rope":
        return tuple(_jump_points(plan, visible, gaps))
    return tuple(_running_points(plan, visible, gaps, elapsed_s))


class RecentResidual:
    version = "recent-residual-3-v1"

    def predict(self, plan, baseline, prefix, targets, now):
        residuals = []
        for point in reversed(prefix):
            base = baseline.values[point.x // plan.stride - 1]
            if point.value is None or base is None or point.span != prefix[-1].span:
                break
            residuals.append(point.value - base)
            if len(residuals) == 3:
                break
        shift = median(residuals) if residuals else 0.0
        return tuple(max(0.0, baseline.values[x // plan.stride - 1] + shift) for x in targets)


@dataclass
class ActiveRound:
    plan: RoundPlan
    baseline: Baseline
    online_model: object = field(default_factory=RecentResidual)
    actions: list = field(default_factory=list, init=False)
    gaps: list = field(default_factory=list, init=False)
    predictions: list = field(default_factory=list, init=False)
    decisions: list = field(default_factory=list, init=False)
    points: tuple = field(default=(), init=False)
    now: float = field(default=0.0, init=False)
    latest: Prediction | None = field(default=None, init=False)
    finished: RoundRecord | None = field(default=None, init=False)
    signal_valid: bool = field(default=False, init=False)

    def observe(self, published_s, actions=(), *, gap=None, current_span=None, publish=True):
        if self.finished is not None:
            raise RuntimeError("cannot observe a finished round")
        incoming = tuple(actions)
        last_index = self.actions[-1].index if self.actions else 0
        indexes = [event.index for event in incoming]
        if (not isfinite(published_s) or published_s + EPS < self.now
                or any(event.available_s > published_s + EPS or event.available_s + EPS < self.now
                       for event in incoming)
                or indexes != sorted(set(indexes)) or (indexes and indexes[0] <= last_index)):
            raise ValueError("updates must be ordered by availability and have unique increasing indexes")
        self.now = published_s
        self.actions.extend(incoming)
        if gap is not None:
            self.gaps.append(gap)
        position = self.position
        affects_prefix = (bool(incoming) if self.plan.sport == "jump-rope" else
                          position > 0 and any(event.event_s <= position + EPS for event in incoming))
        recompute = affects_prefix or gap is not None or position != (self.points[-1].x if self.points else 0)
        if recompute:
            self.points = measure(self.plan, self.actions, self.gaps, elapsed_s=self.now, as_of=self.now)
        point = self.points[-1] if self.points else None
        self.signal_valid = (gap is None and point is not None and point.value is not None
                             and (current_span is None or point.span == current_span)
                             and self._fresh(point))
        if publish and recompute:
            self.decisions.append(DecisionTime(self.now, position, current_span, self.signal_valid,
                                               len(self.actions), len(self.gaps)))
        if not self.signal_valid:
            self.latest = None
            return None
        if position >= self.plan.coordinates[-1]:
            self.latest = None
            return None
        if not publish or not recompute:
            return None
        coords = self.baseline.coordinates
        stop = position // self.plan.stride + HORIZONS[self.plan.sport]
        targets = tuple(x for x in coords[position // self.plan.stride:stop]
                        if self.baseline.values[x // self.plan.stride - 1] is not None)
        if not targets:
            self.latest = None
            return None
        values = self.online_model.predict(self.plan, self.baseline, self.points, targets, self.now)
        self.latest = Prediction(self.now, position, targets, values, self.online_model.version,
                                 len(self.actions), self.now - point.event_s)
        self.predictions.append(self.latest)
        return self.latest

    def _fresh(self, point):
        if self.plan.sport == "running":
            return (self.now - point.x < WINDOW_S
                    and self.now - self.actions[-1].event_s <= MAX_RUNNING_UPDATE_AGE_S)
        # A late confirmation is usable once, then normal staleness rules resume.
        return self.now - self.actions[-1].available_s <= MAX_JUMP_INTERVAL_S

    @property
    def position(self):
        if self.plan.sport == "running":
            return min(len(self.baseline.coordinates) * WINDOW_S,
                       floor((self.now + EPS) / WINDOW_S) * WINDOW_S)
        return min(self.plan.plan_length, self.actions[-1].index if self.actions else 0)

    def finish_round(self, ended_at, *, end_reason, elapsed_s=None, **metadata):
        if self.finished is not None:
            return self.finished
        elapsed = self.now if elapsed_s is None else elapsed_s
        if not isfinite(elapsed) or elapsed < 0:
            raise ValueError("invalid round duration")
        complete_reason = "plan_complete" if self.plan.plan_known else "horizon_complete"
        if self.plan.sport == "running":
            if elapsed >= self.plan.plan_length - EPS:
                end_reason, elapsed = complete_reason, self.plan.plan_length
        else:
            final = next((event for event in self.actions
                          if event.index == self.plan.plan_length and event.event_s <= elapsed + EPS), None)
            if final is not None:
                end_reason, elapsed = complete_reason, final.event_s
        actions = tuple(event for event in self.actions if event.event_s <= elapsed + EPS
                        and (self.plan.sport == "running" or event.index <= self.plan.plan_length))
        points = measure(self.plan, actions, self.gaps, elapsed_s=elapsed)
        tail = max(0.0, elapsed - len(points) * WINDOW_S) if self.plan.sport == "running" else 0.0
        self.finished = RoundRecord(
            self.plan, self.baseline, utc_time(ended_at).isoformat(), elapsed, end_reason, points,
            actions, tuple(self.gaps), tuple(self.predictions), tail_coverage_s=tail,
            decisions=tuple(self.decisions), **metadata,
        )
        self.latest = None
        self.signal_valid = False
        return self.finished
