"""Causal annotations for one recording, on a single monotonic timeline."""

from collections import deque
from dataclasses import dataclass
from itertools import pairwise
from math import hypot, isfinite
from statistics import median


IDLE, STARTING, ACTIVE, PAUSED = "IDLE", "STARTING", "ACTIVE", "PAUSED"
EPS = 1e-8
WARMUP_PAUSE_S = 3.0
MAX_PAUSE_RATIO = 0.50
CLOCK_BREAKS = {"signal_gap", "device_restart"}
VERSION = 2


@dataclass(frozen=True)
class Rules:
    min_period: float
    max_period: float
    min_span: float
    max_deviation: float
    candidate_idle: float
    candidate_age: float
    warmup_duration: float
    quiet_idle: float
    quiet_duration: float
    hard_idle: float
    baseline_duration: float


RULES = {
    "running": Rules(.23, .58, .8, .50, .95, 3., 5., .85, .40, 1.5, 25.),
    # Confirmed crossings can arrive at 90% of the waveform period floor.
    "jump-rope": Rules(.252, .82, .75, .35, 1.3, 4., 4., 1., .35, 1.8, 15.),
}


class QuietMotion:
    """Trailing acceleration range and gyro magnitude, in g and deg/s."""

    def __init__(self, sport):
        self.running = sport == "running"
        self.window = .50 if self.running else .12
        self.samples = deque()

    def push(self, now, axes):
        acceleration, gyro = hypot(*axes[:3]), hypot(*axes[3:])
        if not (isfinite(acceleration) and isfinite(gyro)):
            self.samples.clear()
            return False
        self.samples.append((now, acceleration, gyro))
        while self.samples[0][0] < now - self.window:
            self.samples.popleft()
        _, acceleration, gyro = zip(*self.samples)
        if self.running:
            return max(acceleration) - min(acceleration) < .20 and sum(x * x for x in gyro) < 1600 * len(gyro)
        return max(acceleration) - min(acceleration) < .12 and max(gyro) < 45


class MotionBoundsTracker:
    def __init__(self, sport):
        self.sport = sport
        self.rules = RULES[sport]
        self.state = IDLE
        self.effective_start_s = self.last_active_s = None
        self.active_event_count = 0
        self.pauses = []
        self._candidate = []
        self._pause_at = self._pause_reason = None
        self._active_duration = 0.
        self._warmup_reset = self._manual = self._clock_break = False
        self._quiet = QuietMotion(sport)
        self._quiet_since = None
        self._floor = self.now = 0.

    @property
    def candidate_start_s(self):
        return self._candidate[0][0] if self._candidate else None

    def start(self, event_s):
        """Use an explicit start on this timeline and retain it through pauses."""
        self.effective_start_s = self._floor = self._time(event_s)
        self._manual = True
        self.state = ACTIVE
        self._candidate.clear()

    @staticmethod
    def _time(value):
        value = float(value)
        if not isfinite(value) or value < 0:
            raise ValueError("motion times must be finite and nonnegative")
        return value

    def _begin_pause(self, now, reason):
        self.state = PAUSED
        self._pause_at, self._pause_reason = now, reason

    def break_motion(self, now, reason):
        """An explicit interruption. Call after settling the preceding span."""
        self.now = self._floor = max(self.now, self._time(now))
        self._quiet.samples.clear()
        self._quiet_since = None
        if self.state == ACTIVE:
            if self.last_active_s is not None and self.now - self.last_active_s >= self.rules.hard_idle - EPS:
                self._begin_pause(self.last_active_s + self.rules.hard_idle, "inactivity")
            else:
                if reason in CLOCK_BREAKS:
                    self._clock_break = True
                self._begin_pause(self.now, reason)
        elif self.state == STARTING:
            self.state = IDLE
            self._candidate.clear()
        self._expire_warmup(self.now)

    def _expire_warmup(self, now):
        if (self.state == PAUSED and not self._manual and not self._warmup_reset
                and self._active_duration < self.rules.warmup_duration - EPS
                and now - self._pause_at >= WARMUP_PAUSE_S - EPS):
            self.state = IDLE
            self.effective_start_s = self.last_active_s = None
            self.active_event_count = 0
            self._active_duration = 0.
            self.pauses.clear()
            self._floor = max(self._floor, self._pause_at + WARMUP_PAUSE_S)
            self._warmup_reset = True

    def _track_start(self, stamp, source, now):
        rules = self.rules
        chain = self._candidate
        if chain:
            interval = stamp - chain[-1][0]
            if interval <= EPS:
                return
            if (not rules.min_period - EPS <= interval <= rules.max_period + EPS
                    or stamp - chain[0][0] >= rules.candidate_age - EPS):
                chain.clear()
        chain.append((stamp, source))
        self.state = STARTING
        for i in range(len(chain) - 3):
            suffix = chain[i:]
            span = stamp - suffix[0][0]
            if span < rules.min_span - EPS or now - suffix[0][0] >= rules.candidate_age - EPS:
                continue
            intervals = [b[0] - a[0] for a, b in pairwise(suffix)]
            typical = median(intervals)
            if any(abs(dt - typical) > typical * rules.max_deviation + EPS for dt in intervals):
                continue
            if self.sport == "jump-rope" and sum(src == "waveform" for _, src in suffix) < 2:
                continue
            self.state = ACTIVE
            self.effective_start_s, self.last_active_s = suffix[0][0], stamp
            self._active_duration, self.active_event_count = span, len(suffix)
            chain.clear()
            break

    def _observe_action(self, stamp, source, now):
        last = self.last_active_s
        if stamp < self._floor - EPS or (last is not None and stamp <= last + EPS):
            return
        self._clock_break = False
        if self.state == ACTIVE and last is not None and stamp - last >= self.rules.hard_idle - EPS:
            self._begin_pause(last + self.rules.hard_idle, "inactivity")
        self._expire_warmup(stamp)
        if self.state in (IDLE, STARTING):
            self._track_start(stamp, source, now)
            return
        fills_idle = (self.state == PAUSED and self._pause_reason == "inactivity"
                      and stamp - last < self.rules.quiet_idle - EPS)
        if fills_idle:
            self.state = ACTIVE
        if self.state == PAUSED and stamp >= self._pause_at - EPS:
            start = last if self._pause_reason == "inactivity" else self._pause_at
            self.pauses.append({"start_s": start if start is not None else self._pause_at,
                                "end_s": max(stamp, self._pause_at), "reason": self._pause_reason})
            self.state = ACTIVE
        elif last is not None:
            # A delayed confirmation can still extend the active span before a pause.
            self._active_duration += stamp - last
        self.last_active_s = stamp
        self.active_event_count += 1

    def update(self, now, events=(), *, axes=None, quiet_motion=None):
        """Apply (event_s, source) confirmations, then evaluate inactivity at availability."""
        now = self.now = max(self.now, self._time(now))
        if quiet_motion is None and axes is not None:
            quiet_motion = self._quiet.push(now, axes)
        if quiet_motion is not None:
            self._quiet_since = (now if self._quiet_since is None else self._quiet_since) if quiet_motion else None
        for stamp, source in events:
            if isfinite(stamp) and 0 <= stamp <= now + EPS:
                self._observe_action(min(float(stamp), now), source, now)
        rules = self.rules
        if self.state == STARTING:
            first, last = self._candidate[0][0], self._candidate[-1][0]
            if now - last >= rules.candidate_idle - EPS or now - first >= rules.candidate_age - EPS:
                self._candidate.clear()
                self.state = IDLE
        if self.state == ACTIVE and self.last_active_s is not None:
            due = self.last_active_s + rules.hard_idle
            if self._quiet_since is not None:
                due = min(due, max(self.last_active_s + rules.quiet_idle, self._quiet_since + rules.quiet_duration))
            if now >= due - EPS:
                self._begin_pause(due, "inactivity")
        self._expire_warmup(now)

    def snapshot(self, end_s=None):
        end = self.now if end_s is None else self._time(end_s)
        start, last = self.effective_start_s, self.last_active_s
        duration = self._active_duration
        span = last - start if start is not None and last is not None else 0.
        reasons = []
        if start is None or last is None:
            reasons.append("uncommitted_bounds")
        if duration < self.rules.baseline_duration - EPS:
            reasons.append("insufficient_active_duration")
        if self.active_event_count < 30:
            reasons.append("insufficient_active_events")
        if span > 0 and span - duration > MAX_PAUSE_RATIO * span + EPS:
            reasons.append("pause_ratio")
        if self._clock_break:
            reasons.append("unresolved_clock_break")
        return {"version": VERSION, "sport": self.sport, "state": self.state,
                "effective_start_s": start, "effective_end_s": last,
                "trimmed_head_s": start if start is not None else 0.,
                "trimmed_tail_s": max(0., end - last) if last is not None else 0.,
                "pauses": [pause.copy() for pause in self.pauses], "active_duration_s": duration,
                "active_event_count": self.active_event_count, "baseline_eligible": not reasons,
                "rejection_reasons": reasons}

    def finish(self, end_s):
        self.update(end_s)
        return self.snapshot(end_s)


def compute_motion_bounds(sport, updates, end_s):
    """Replay (available_s, events, options) tuples in causal order.

    Options accept axes or quiet_motion, and an optional reason for a hard break
    before this update. Event time and availability use the recording's clock.
    """
    tracker = MotionBoundsTracker(sport)
    for now, events, options in updates:
        if reason := options.get("break_reason"):
            tracker.break_motion(now, reason)
        tracker.update(now, events, axes=options.get("axes"), quiet_motion=options.get("quiet_motion"))
    return tracker.finish(end_s)
