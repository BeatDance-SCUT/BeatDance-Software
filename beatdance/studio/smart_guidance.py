"""Closed-loop human-in-the-loop guidance metrics and 4-quadrant controller."""

from bisect import bisect_left
from collections import deque
from dataclasses import asdict, dataclass
from math import cos, hypot, pi, sin
from statistics import median


@dataclass(frozen=True)
class ResponseMetrics:
    count: int
    lock_r: float
    within_60ms: float
    mean_phase_s: float
    mad_ratio: float
    observed_bpm: float | None
    compliance: float | None
    quadrant: str

    def to_dict(self):
        return asdict(self)


class UserResponseTracker:
    """Tracks committed music beats and confirmed user actions to quantify entrainment."""

    def __init__(self, *, max_history=256):
        self.beats = deque(maxlen=max_history)
        self.actions = deque(maxlen=max_history)

    def add_beat(self, beat_s, bpm):
        if bpm and bpm > 0:
            self.beats.append((float(beat_s), float(bpm)))

    def add_action(self, action_s):
        self.actions.append(float(action_s))

    def clear(self):
        self.beats.clear()
        self.actions.clear()

    def measure_phrase(self, start_s, end_s, observed_bpm=None, *, compliance=None):
        actions = sorted(t for t in self.actions if start_s <= t <= end_s)
        beats = [(t, bpm) for t, bpm in self.beats if start_s - 1.0 <= t <= end_s + 1.0]
        if len(actions) < 3 or not beats:
            return ResponseMetrics(
                count=len(actions), lock_r=0.0, within_60ms=0.0, mean_phase_s=0.0,
                mad_ratio=0.0, observed_bpm=observed_bpm, compliance=compliance,
                quadrant="desynced_follow",
            )
        beat_times = [t for t, _ in beats]
        phases = []
        cos_sum = sin_sum = 0.0
        within = 0
        for stamp in actions:
            idx = bisect_left(beat_times, stamp)
            candidates = [j for j in (idx - 1, idx) if 0 <= j < len(beats)]
            nearest_t, nearest_bpm = min((beats[j] for j in candidates), key=lambda b: abs(stamp - b[0]))
            period = 60.0 / nearest_bpm
            err = stamp - nearest_t
            phases.append(err)
            if abs(err) <= 0.060:
                within += 1
            angle = 2.0 * pi * err / period
            cos_sum += cos(angle)
            sin_sum += sin(angle)
        n = len(phases)
        lock_r = hypot(cos_sum, sin_sum) / n
        mean_phase = sum(phases) / n
        dts = [b - a for a, b in zip(actions, actions[1:]) if 0.15 <= b - a <= 1.5]
        if dts:
            med_dt = median(dts)
            mad_ratio = median(abs(dt - med_dt) for dt in dts) / med_dt if med_dt > 0 else 0.0
            if observed_bpm is None and med_dt > 0:
                observed_bpm = 60.0 / med_dt
        else:
            mad_ratio = 0.0
        return ResponseMetrics(
            count=n,
            lock_r=round(lock_r, 4),
            within_60ms=round(within / n, 4),
            mean_phase_s=round(mean_phase, 4),
            mad_ratio=round(mad_ratio, 4),
            observed_bpm=round(observed_bpm, 2) if observed_bpm is not None else None,
            compliance=round(compliance, 3) if compliance is not None else None,
            quadrant="pending",
        )


class SmartGuidanceController:
    """Probe-and-Verify 4-quadrant closed-loop guidance controller."""

    def __init__(self, intensity="match", prior_bpm=None, *,
                 max_push_ratio=0.03, max_push_bpm=5.0, probe_step_bpm=2.0):
        self.intensity = intensity if intensity in ("follow", "match", "push") else "match"
        self.prior_bpm = prior_bpm
        self.max_push_ratio = max_push_ratio
        self.max_push_bpm = max_push_bpm
        self.probe_step_bpm = probe_step_bpm
        self.today_cruise_bpm = None
        self._active_probe = None  # (user_baseline_bpm, music_target_bpm)

    def desired_bpm(self, today_bpm):
        if today_bpm is None:
            return self.prior_bpm
        if self.intensity == "follow" or self.prior_bpm is None:
            if self.intensity == "push":
                return min(today_bpm * (1.0 + self.max_push_ratio), today_bpm + self.max_push_bpm)
            return today_bpm
        if self.intensity == "match":
            return min(max(self.prior_bpm, today_bpm * 0.95), today_bpm * 1.05)
        # push: respect poor-condition days where today's pace is >8% below personal prior
        if today_bpm < self.prior_bpm * 0.92:
            return today_bpm
        anchor = max(today_bpm, self.prior_bpm)
        return min(anchor * (1.0 + self.max_push_ratio), anchor + self.max_push_bpm)

    def evaluate(self, metrics: ResponseMetrics, *, music_bpm: float, qualified: bool):
        obs = metrics.observed_bpm
        if obs is not None and self.today_cruise_bpm is None:
            self.today_cruise_bpm = obs

        compliance = None
        if self._active_probe is not None and obs is not None:
            u0, target = self._active_probe
            denom = target - u0
            if abs(denom) >= 0.5:
                compliance = (obs - u0) / denom
        self._active_probe = None

        desynced = metrics.lock_r < 0.45 or (metrics.lock_r < 0.65 and metrics.within_60ms < 0.35)
        if not qualified or obs is None or desynced:
            if desynced:
                out = ResponseMetrics(**{**metrics.to_dict(), "compliance": compliance, "quadrant": "desynced_follow"})
                return {"action": "resync_follow", "target_bpm": round(obs, 2) if obs else None,
                        "arrangement_mode": "minimal", "metrics": out}
            if metrics.mean_phase_s > 0.035 or metrics.mad_ratio > 0.065:
                out = ResponseMetrics(**{**metrics.to_dict(), "compliance": compliance, "quadrant": "strained_hold"})
                return {"action": "hold", "target_bpm": None, "arrangement_mode": "support", "metrics": out}
            out = ResponseMetrics(**{**metrics.to_dict(), "compliance": compliance, "quadrant": "fatigued_yield"})
            return {"action": "hold", "target_bpm": None, "arrangement_mode": "support", "metrics": out}

        desired = self.desired_bpm(self.today_cruise_bpm or obs)

        # Quadrant 3: fatigued / lagging behind music
        if obs < music_bpm * 0.96 or (compliance is not None and compliance < 0.15 and obs < music_bpm - 1.0):
            out = ResponseMetrics(**{**metrics.to_dict(), "compliance": compliance, "quadrant": "fatigued_yield"})
            return {"action": "yield", "target_bpm": round(obs, 2), "arrangement_mode": "support", "metrics": out}

        # Quadrant 2: strained / keeping tempo with late phase lag or elevated MAD
        if metrics.mean_phase_s > 0.035 or metrics.mad_ratio > 0.065 or metrics.lock_r < 0.65:
            out = ResponseMetrics(**{**metrics.to_dict(), "compliance": compliance, "quadrant": "strained_hold"})
            return {"action": "hold", "target_bpm": None, "arrangement_mode": "support", "metrics": out}

        # Quadrant 1: synced and comfortable
        out = ResponseMetrics(**{**metrics.to_dict(), "compliance": compliance, "quadrant": "synced_easy"})
        if desired is not None and desired > music_bpm + 0.5 and self.intensity != "follow":
            next_target = round(min(desired, music_bpm + self.probe_step_bpm), 2)
            self._active_probe = (obs, next_target)
            return {"action": "probe_up", "target_bpm": next_target, "arrangement_mode": "push", "metrics": out}

        return {"action": "maintain", "target_bpm": None, "arrangement_mode": "normal", "metrics": out}
