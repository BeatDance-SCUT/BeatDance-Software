"""Causal running distance from confirmed single footfalls and optional wrist IMU.

Stride fields here are meters per detected step. The prior coefficients are
heuristics. Personal calibration scales the entire cadence/intensity model
from completed, known-distance rounds supplied by the caller.
"""

from collections import deque
from dataclasses import asdict, dataclass
from itertools import accumulate, chain
from math import hypot, isfinite, sqrt
from statistics import fmean, mean, median

from .running_steps import MAX_GAP_SECONDS, MAX_STEP_PERIOD, MIN_STEP_PERIOD, RunningCounter


DEFAULT_HEIGHT_M = 1.75
REFERENCE_CADENCE_SPM = 170.0
FEATURE_WINDOW_S = 0.16
EPSILON = 1e-9


def resolve_height(height_m=None, height_cm=None):
    """Normalize an optional height to meters for the empirical prior."""
    if height_m is not None and height_cm is not None:
        raise ValueError("Supply height_m or height_cm, or omit both.")
    try:
        height = (float(height_cm) / 100 if height_cm is not None else
                  float(height_m) if height_m is not None else DEFAULT_HEIGHT_M)
    except (TypeError, OverflowError) as error:
        raise ValueError("Height must be numeric.") from error
    if not 0.50 <= height <= 2.75:
        raise ValueError("Height must be between 0.50 and 2.75 m.")
    return height


@dataclass(frozen=True)
class DistanceCalibration:
    reference_stride_m: float
    rounds: int
    source: str

    def __post_init__(self):
        if (type(self.reference_stride_m) not in (int, float)
                or not 0.15 <= self.reference_stride_m <= 4.0):
            raise ValueError("Calibrated reference stride must be between 0.15 and 4 m per step.")
        if type(self.rounds) is not int or self.rounds < 1 or self.source not in ("imu", "steps"):
            raise ValueError("Calibration requires completed rounds from one input source.")

    def to_dict(self):
        return {"version": 1, **asdict(self)}

    @classmethod
    def from_dict(cls, value):
        if not isinstance(value, dict) or type(value.get("version")) is not int or value["version"] != 1:
            raise ValueError("Unsupported running distance calibration version.")
        try:
            return cls(value["reference_stride_m"], value["rounds"], value["source"])
        except KeyError as error:
            raise ValueError("Incomplete running distance calibration.") from error


def fit_calibration(rounds):
    """Fit from (known meters, uncalibrated snapshot) pairs, one vote per round.

    Feed only completed rounds available before the target run. Use an IMU
    snapshot for IMU calibration and a step-only snapshot for archive calibration.
    """
    strides, source = [], None
    for known_m, estimate in rounds:
        known_m = float(known_m)
        if (not isfinite(known_m) or known_m <= 0 or estimate["method"] != "empirical_prior"
                or estimate["distance_m"] <= 0):
            raise ValueError("Use positive known distances and nonempty empirical-prior estimates.")
        if source is not None and estimate["source"] != source:
            raise ValueError("Fit IMU and step-only calibrations separately.")
        source = estimate["source"]
        strides.append(known_m / estimate["distance_m"] * estimate["reference_stride_m"])
    if not strides or not all(isfinite(stride) for stride in strides):
        raise ValueError("Calibration needs at least one usable completed round.")
    return DistanceCalibration(mean(strides), len(strides), source)


@dataclass(frozen=True)
class StepEvent:
    time_s: float
    available_s: float | None = None
    segment: int | tuple[int, int] = 0  # Use a new value for each gap, restart, or paused bout.


class RunningDistanceEstimator:
    def __init__(self, *, source="imu", height_m=None, height_cm=None, calibration=None):
        if source not in ("imu", "steps"):
            raise ValueError("Running distance source must be 'imu' or 'steps'.")
        height = resolve_height(height_m, height_cm)
        self.source = source
        self.calibration = calibration
        self.reference_stride_m = calibration.reference_stride_m if calibration else 0.65 * height
        self.distance_m = 0.0
        self.step_count = 0
        self.break_motion()

    def break_motion(self):
        """Close the current bout at a pause or discontinuity, keeping its distance."""
        self._counter = RunningCounter()
        self._wrist = deque()
        self._intervals = deque(maxlen=5)
        self._segment = self._now = self._last_step = self._stride = None

    def _advance(self, now, segment):
        if self._segment != segment:
            self.break_motion()
        if self._now is not None and now < self._now:
            return False
        self._segment, self._now = segment, now
        return True

    def push_imu(self, t, ax, ay, az, gx, gy, gz, segment=0, paused=False, *, confirmed_steps=None):
        """Consume a packet in seconds, g and deg/s. Update distance in place.

        Supply confirmed step timestamps in the same device clock when a caller
        already runs the detector. An empty iterable means this packet has no steps.
        Return each accepted step's timestamp and estimated stride in meters.
        """
        if self.source != "imu":
            raise ValueError("Create an IMU estimator to consume raw packets.")
        if paused:
            self.break_motion()
            return ()
        t = float(t)
        impact = hypot(ax, ay, az)
        if not isfinite(t) or not isfinite(impact):
            return ()
        previous = self._now if self._segment == segment else None
        if previous is not None and t <= previous:
            return ()
        if previous is not None and t - previous > MAX_GAP_SECONDS + EPSILON:
            self.break_motion()
        self._advance(t, segment)
        swing = hypot(gx, gy, gz)
        if isfinite(swing):
            self._wrist.append((t, min(impact, 12.0), min(swing, 1500.0)))
        # The detector normally releases two earlier onsets on the third impact.
        # Keep enough history for those steps and the packet that confirms the peak.
        while self._wrist and self._wrist[0][0] < t - 3 * MAX_STEP_PERIOD - FEATURE_WINDOW_S:
            self._wrist.popleft()
        if confirmed_steps is None:
            confirmed_steps = self._counter.push(t, ax, ay, az, segment)
        return tuple((step, stride) for step in map(float, confirmed_steps)
                     if (stride := self._add_step(step)) is not None)

    def push_step(self, time_s, *, available_s=None, segment=0):
        """Consume an already confirmed event in publication order.

        The availability clock is segment-local, and several events can share a
        confirmation time. Without availability metadata, use the event time.
        """
        if self.source != "steps":
            raise ValueError("Create a step-only estimator to consume step events.")
        step = float(time_s)
        now = step if available_s is None else float(available_s)
        if isfinite(step) and isfinite(now) and step <= now + EPSILON and self._advance(now, segment):
            return self._add_step(step)

    def _add_step(self, step):
        if not isfinite(step) or step > self._now + EPSILON:
            return
        if self._last_step is not None:
            dt = step - self._last_step
            if dt < MIN_STEP_PERIOD - EPSILON:
                return
            if dt <= MAX_STEP_PERIOD + EPSILON:
                self._intervals.append(dt)
            else:
                self._intervals.clear()
        self._last_step = step
        cadence = self._cadence() or REFERENCE_CADENCE_SPM
        cadence_factor = min(1.30, max(0.75, cadence / REFERENCE_CADENCE_SPM)) ** 0.35
        self._stride = self.reference_stride_m * cadence_factor * self._intensity(step)
        self.distance_m += self._stride
        self.step_count += 1
        return self._stride

    def _cadence(self):
        return 60 / median(self._intervals) if self._intervals else None

    def _intensity(self, step):
        window = [(acc, gyro) for t, acc, gyro in self._wrist
                  if step - FEATURE_WINDOW_S - EPSILON <= t <= step + EPSILON]
        if not window:
            return 1.0
        impact = max(acc for acc, _ in window)
        swing = sqrt(fmean(gyro * gyro for _, gyro in window))
        impact_term = min(1.0, max(-1.0, (impact - 3.0) / 2.0))
        swing_term = min(1.0, max(-1.0, (swing - 180.0) / 180.0))
        return 1 + 0.08 * impact_term + 0.06 * swing_term

    def snapshot(self, *, now_s=None, inactive=None):
        """Return a finite JSON payload, optionally aging pace on the current segment clock."""
        active = (inactive is None and self._last_step is not None and
                  max(self._now, now_s if now_s is not None else self._now) - self._last_step
                  <= MAX_STEP_PERIOD + EPSILON)
        cadence = self._cadence() if active else None
        speed = self._stride * cadence / 60 if cadence is not None else 0.0
        if inactive is None:
            inactive = "inactive" if self.step_count else "waiting_for_steps"
            if active:
                inactive = "running" if cadence else "waiting_for_cadence"
        if self.calibration is None:
            note = "Empirical stride prior. Accuracy varies by runner, pace and wrist motion."
        elif self.calibration.source != self.source:
            note = "Calibration transferred between input sources. Verify against a measured run."
        else:
            note = "Personal estimate. Accuracy depends on step detection and similarity to calibration runs."
        return {
            "method": "personal_calibration" if self.calibration else "empirical_prior",
            "source": self.source,
            "calibrated": self.calibration is not None,
            "calibration_rounds": self.calibration.rounds if self.calibration else 0,
            "calibration_source": self.calibration.source if self.calibration else None,
            "status": inactive,
            "distance_m": self.distance_m,
            "step_count": self.step_count,
            "reference_stride_m": self.reference_stride_m,
            "stride_length_m": self._stride if active else None,
            "mean_stride_m": self.distance_m / self.step_count if self.step_count else None,
            "cadence_spm": cadence,
            "speed_mps": speed,
            "pace_s_per_km": 1000 / speed if speed else None,
            "uncertainty_note": note,
        }


def replay_imu(samples, **options):
    """Replay (time, ax, ay, az, gx, gy, gz[, segment[, paused]]) in arrival order."""
    estimator = RunningDistanceEstimator(source="imu", **options)
    for sample in samples:
        estimator.push_imu(*sample)
    return estimator.snapshot()


def distance_in_bounds(steps, bounds):
    start, end = bounds["effective_start_s"], bounds["effective_end_s"]
    if start is None or end is None:
        return None
    pauses = bounds["pauses"]
    return sum(stride for stamp, stride in steps
               if start - EPSILON <= stamp <= end + EPSILON and
               not any(pause["start_s"] + EPSILON < stamp < pause["end_s"] - EPSILON for pause in pauses))


def replay_steps(events, *, inactive=None, **options):
    """Replay timestamps or StepEvents in confirmation order, without sorting."""
    estimator = RunningDistanceEstimator(source="steps", **options)
    for event in events:
        if isinstance(event, StepEvent):
            estimator.push_step(event.time_s, available_s=event.available_s, segment=event.segment)
        else:
            estimator.push_step(event)
    return estimator.snapshot(inactive=inactive)


def replay_intervals(intervals, **options):
    """Replay positive step intervals, with an initial step at 0 if any exist."""
    def checked():
        for interval in intervals:
            seconds = float(interval)
            if not isfinite(seconds) or seconds <= 0:
                raise ValueError("Step intervals must be finite and positive.")
            yield seconds

    elapsed = accumulate(checked())
    first = next(elapsed, None)
    return replay_steps(() if first is None else chain((0.0, first), elapsed), **options)
