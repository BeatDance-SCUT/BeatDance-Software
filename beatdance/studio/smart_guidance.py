"""Subtle closed-loop personalized guidance metrics, controller, and profile aggregation."""

from bisect import bisect_left
from collections import deque
from dataclasses import asdict, dataclass
from math import cos, hypot, isfinite, pi, sin
from statistics import median


PACE_BIAS_LIMIT = 0.03
PHASE_BIAS_LIMIT_S = 0.08
PROBE_STEP_RANGE = (1.0, 2.2)
MAX_PUSH_RATIO_RANGE = (0.015, 0.035)
MAX_PUSH_BPM = 4.0

PACE_FEEL_SCORES = {"slow": 1.0, "just_right": 0.0, "fast": -1.0}
RECENCY_DECAY = 0.75

SPORT_THRESHOLDS = {
    "jump-rope": {
        "strain_phase_s": 0.035,
        "strain_mad": 0.060,
        "desync_lock_r": 0.45,
        "weak_lock_r": 0.65,
        "min_within_60ms": 0.35,
    },
    "running": {
        "strain_phase_s": 0.045,
        "strain_mad": 0.068,
        "desync_lock_r": 0.42,
        "weak_lock_r": 0.62,
        "min_within_60ms": 0.32,
    },
}


def _clamp(value, low, high):
    return max(low, min(high, value))


def _finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and isfinite(value)


def default_personal_guidance():
    """Return conservative default cross-round guidance parameters."""
    return {
        "source": "default",
        "pace_bias_ratio": 0.0,
        "probe_step_bpm": 1.5,
        "max_push_ratio": 0.025,
        "phase_bias_s": 0.0,
        "responsiveness": None,
        "feedback_count": 0,
        "phase_samples": 0,
    }


def normalize_personal_guidance(profile):
    """Fill missing keys and clamp all fields to safe runtime bounds."""
    base = default_personal_guidance()
    if not isinstance(profile, dict):
        return base
    if _finite(profile.get("pace_bias_ratio")):
        base["pace_bias_ratio"] = round(_clamp(float(profile["pace_bias_ratio"]), -PACE_BIAS_LIMIT, PACE_BIAS_LIMIT), 4)
    if _finite(profile.get("probe_step_bpm")):
        base["probe_step_bpm"] = round(_clamp(float(profile["probe_step_bpm"]), *PROBE_STEP_RANGE), 2)
    if _finite(profile.get("max_push_ratio")):
        base["max_push_ratio"] = round(_clamp(float(profile["max_push_ratio"]), *MAX_PUSH_RATIO_RANGE), 4)
    if _finite(profile.get("phase_bias_s")):
        base["phase_bias_s"] = round(_clamp(float(profile["phase_bias_s"]), -PHASE_BIAS_LIMIT_S, PHASE_BIAS_LIMIT_S), 4)
    if _finite(profile.get("responsiveness")):
        base["responsiveness"] = round(_clamp(float(profile["responsiveness"]), 0.0, 1.0), 3)
    if isinstance(profile.get("feedback_count"), int) and not isinstance(profile.get("feedback_count"), bool):
        base["feedback_count"] = max(0, profile["feedback_count"])
    if isinstance(profile.get("phase_samples"), int) and not isinstance(profile.get("phase_samples"), bool):
        base["phase_samples"] = max(0, profile["phase_samples"])
    if profile.get("source") in ("default", "personal"):
        base["source"] = profile["source"]
    elif base["feedback_count"] > 0 or base["phase_samples"] > 0:
        base["source"] = "personal"
    return base


def aggregate_personal_guidance(history):
    """Aggregate newest-first guided take summaries into bounded guidance parameters."""
    feel_weighted = 0.0
    feel_weight_total = 0.0
    feedback_count = 0

    phase_weighted = 0.0
    phase_weight_total = 0.0
    phase_samples = 0

    compliance_values = []

    for idx, item in enumerate(history):
        weight = RECENCY_DECAY ** idx
        feel = item.get("pace_feel")
        if feel in PACE_FEEL_SCORES:
            feel_weighted += weight * PACE_FEEL_SCORES[feel]
            feel_weight_total += weight
            feedback_count += 1

        phases = [float(v) for v in (item.get("phase_values") or ()) if _finite(v)]
        if phases:
            phase_weighted += weight * float(median(phases))
            phase_weight_total += weight
            phase_samples += len(phases)

        for value in (item.get("compliance_values") or ()):
            if _finite(value):
                compliance_values.append(_clamp(float(value), 0.0, 1.0))

    feel_score = feel_weighted / feel_weight_total if feel_weight_total > 0 else 0.0
    pace_bias_ratio = round(_clamp(0.012 * feel_score, -PACE_BIAS_LIMIT, PACE_BIAS_LIMIT), 4)
    probe_step_bpm = round(_clamp(1.5 + 0.4 * feel_score, *PROBE_STEP_RANGE), 2)
    max_push_ratio = round(_clamp(0.025 + 0.008 * feel_score, *MAX_PUSH_RATIO_RANGE), 4)

    phase_bias_s = 0.0
    if phase_weight_total > 0:
        phase_bias_s = round(_clamp(phase_weighted / phase_weight_total, -PHASE_BIAS_LIMIT_S, PHASE_BIAS_LIMIT_S), 4)

    responsiveness = None
    if compliance_values:
        responsiveness = round(_clamp(sum(compliance_values) / len(compliance_values), 0.0, 1.0), 3)
        if responsiveness < 0.30:
            max_push_ratio = min(max_push_ratio, 0.018)
            probe_step_bpm = min(probe_step_bpm, 1.2)

    source = "personal" if feedback_count > 0 or phase_samples > 0 else "default"
    return {
        "source": source,
        "pace_bias_ratio": pace_bias_ratio,
        "probe_step_bpm": probe_step_bpm,
        "max_push_ratio": max_push_ratio,
        "phase_bias_s": phase_bias_s,
        "responsiveness": responsiveness,
        "feedback_count": feedback_count,
        "phase_samples": phase_samples,
    }


@dataclass(frozen=True)
class ResponseMetrics:
    count: int
    lock_r: float
    within_60ms: float
    mean_phase_s: float
    relative_phase_s: float
    phase_bias_s: float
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

    def measure_phrase(self, start_s, end_s, observed_bpm=None, *, compliance=None, phase_bias_s=0.0):
        bias = _clamp(float(phase_bias_s), -PHASE_BIAS_LIMIT_S, PHASE_BIAS_LIMIT_S) if _finite(phase_bias_s) else 0.0
        actions = sorted(t for t in self.actions if start_s <= t <= end_s)
        beats = [(t, bpm) for t, bpm in self.beats if start_s - 1.0 <= t <= end_s + 1.0]
        if len(actions) < 3 or not beats:
            return ResponseMetrics(
                count=len(actions),
                lock_r=0.0,
                within_60ms=0.0,
                mean_phase_s=0.0,
                relative_phase_s=0.0,
                phase_bias_s=round(bias, 4),
                mad_ratio=0.0,
                observed_bpm=round(observed_bpm, 2) if _finite(observed_bpm) else None,
                compliance=round(compliance, 3) if _finite(compliance) else None,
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
            if abs(err - bias) <= 0.060:
                within += 1
            angle = 2.0 * pi * err / period
            cos_sum += cos(angle)
            sin_sum += sin(angle)
        n = len(phases)
        lock_r = hypot(cos_sum, sin_sum) / n
        mean_phase = sum(phases) / n
        relative_phase = mean_phase - bias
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
            relative_phase_s=round(relative_phase, 4),
            phase_bias_s=round(bias, 4),
            mad_ratio=round(mad_ratio, 4),
            observed_bpm=round(observed_bpm, 2) if _finite(observed_bpm) else None,
            compliance=round(compliance, 3) if _finite(compliance) else None,
            quadrant="pending",
        )


class SmartGuidanceController:
    """Conservative, phase-debiased 4-quadrant closed-loop guidance controller."""

    def __init__(self, intensity="match", prior_bpm=None, *, sport="jump-rope", personal_guidance=None):
        self.intensity = intensity if intensity in ("follow", "match", "push") else "match"
        self.sport = "running" if sport == "running" else "jump-rope"
        self.thresholds = SPORT_THRESHOLDS[self.sport]
        profile = normalize_personal_guidance(personal_guidance)
        self.profile = profile

        self.phase_bias_s = profile["phase_bias_s"]
        self.phase_calibrated = profile["phase_samples"] > 0
        self.pace_bias_ratio = profile["pace_bias_ratio"]
        self.probe_step_bpm = profile["probe_step_bpm"]
        self.max_push_ratio = profile["max_push_ratio"]
        self.max_push_bpm = MAX_PUSH_BPM

        self.prior_bpm = float(prior_bpm) if _finite(prior_bpm) and prior_bpm > 0 else None
        self.dynamic_prior_bpm = self.prior_bpm
        self.today_offset_bpm = None
        self.today_cruise_bpm = None
        self.session_ceiling_bpm = None
        self.probe_cooldown = 0
        self.easy_streak = 0
        self._active_probe = None  # (user_baseline_bpm, music_target_bpm)

    def update_reference(self, *, prior_rate=None, today_offset=None):
        if _finite(prior_rate) and prior_rate > 0:
            self.dynamic_prior_bpm = float(prior_rate)
        if _finite(today_offset):
            self.today_offset_bpm = float(today_offset)

    def desired_bpm(self, today_bpm):
        base_prior = self.dynamic_prior_bpm if self.dynamic_prior_bpm is not None else self.prior_bpm
        if today_bpm is None:
            return round(base_prior, 2) if base_prior is not None else None
        if self.intensity == "follow":
            return round(today_bpm, 2)
        if self.intensity == "match":
            anchor = today_bpm
            if base_prior is not None:
                anchor = _clamp(base_prior, today_bpm * 0.97, today_bpm * 1.03)
            target = anchor * (1.0 + self.pace_bias_ratio)
            target = _clamp(target, today_bpm * 0.96, min(today_bpm * 1.03, today_bpm + 3.0))
            if self.session_ceiling_bpm is not None:
                target = min(target, self.session_ceiling_bpm)
            return round(target, 2)
        # push: respect poor-condition days where today's pace is >8% below personal prior
        if base_prior is not None and today_bpm < base_prior * 0.92:
            return round(today_bpm, 2)
        anchor = max(today_bpm, base_prior) if base_prior is not None else today_bpm
        anchor = min(anchor, today_bpm * 1.03)
        target = min(anchor * (1.0 + self.max_push_ratio), anchor + self.max_push_bpm)
        if self.pace_bias_ratio < 0:
            target *= (1.0 + self.pace_bias_ratio)
        if self.session_ceiling_bpm is not None:
            target = min(target, self.session_ceiling_bpm)
        return round(max(today_bpm, target), 2)

    def _result(self, action, target_bpm, arrangement_mode, desired, metrics, *, quadrant, compliance):
        out = ResponseMetrics(**{
            **metrics.to_dict(),
            "relative_phase_s": round(metrics.mean_phase_s - self.phase_bias_s, 4),
            "phase_bias_s": round(self.phase_bias_s, 4),
            "compliance": round(compliance, 3) if _finite(compliance) else None,
            "quadrant": quadrant,
        })
        return {
            "action": action,
            "target_bpm": target_bpm,
            "desired_bpm": desired,
            "arrangement_mode": arrangement_mode,
            "metrics": out,
        }

    def evaluate(self, metrics: ResponseMetrics, *, music_bpm: float, qualified: bool, forecast_slow: bool = False):
        obs = metrics.observed_bpm
        if obs is not None and self.today_cruise_bpm is None:
            self.today_cruise_bpm = obs

        probe_was_active = self._active_probe is not None
        compliance = None
        if self._active_probe is not None and obs is not None:
            u0, target = self._active_probe
            denom = target - u0
            if abs(denom) >= 0.5:
                compliance = (obs - u0) / denom
        self._active_probe = None

        self.probe_cooldown = max(0, self.probe_cooldown - 1)

        th = self.thresholds
        strain_phase_s = th["strain_phase_s"]
        strain_mad = th["strain_mad"]
        desync_lock_r = th["desync_lock_r"]
        weak_lock_r = th["weak_lock_r"]
        min_within_60ms = th["min_within_60ms"]

        # Phase-bias online calibration on steady, well-locked phrases
        if qualified and metrics.count >= 4 and metrics.lock_r >= weak_lock_r and metrics.mad_ratio <= strain_mad:
            if not self.phase_calibrated:
                self.phase_bias_s = round(_clamp(metrics.mean_phase_s, -PHASE_BIAS_LIMIT_S, PHASE_BIAS_LIMIT_S), 4)
                self.phase_calibrated = True
            else:
                self.phase_bias_s = round(
                    _clamp(0.85 * self.phase_bias_s + 0.15 * metrics.mean_phase_s, -PHASE_BIAS_LIMIT_S, PHASE_BIAS_LIMIT_S),
                    4,
                )

        relative_phase_s = metrics.mean_phase_s - self.phase_bias_s
        desired = self.desired_bpm(self.today_cruise_bpm or obs)

        # Quadrant 4: desynced (never strip harmony/melody — use gentle support pulse)
        if metrics.lock_r < desync_lock_r or (metrics.lock_r < weak_lock_r and metrics.within_60ms < min_within_60ms):
            self.easy_streak = 0
            if probe_was_active:
                self.probe_cooldown = 3
                self.session_ceiling_bpm = round(music_bpm, 2)
            return self._result("hold", None, "support", desired, metrics,
                                quadrant="desynced_follow", compliance=compliance)

        # Quadrant 3: fatigued / lagging behind music
        lagging = obs is not None and (
            obs < music_bpm * 0.96
            or (compliance is not None and compliance < 0.20 and obs < music_bpm - 1.0)
        )
        if (not qualified and obs is not None and obs < music_bpm * 0.96) or lagging:
            self.easy_streak = 0
            self.probe_cooldown = 3
            ceiling = min(music_bpm, obs) if obs is not None else music_bpm
            self.session_ceiling_bpm = round(ceiling, 2)
            return self._result("yield", round(obs, 2) if obs is not None else None, "support", desired, metrics,
                                quadrant="fatigued_yield", compliance=compliance)

        # Quadrant 2: strained / keeping tempo with excess relative phase lag or elevated MAD
        if relative_phase_s > strain_phase_s or metrics.mad_ratio > strain_mad or metrics.lock_r < weak_lock_r or not qualified:
            self.easy_streak = 0
            if probe_was_active or (compliance is not None and compliance < 0.35):
                self.probe_cooldown = 3
                self.session_ceiling_bpm = round(music_bpm, 2)
            return self._result("hold", None, "support", desired, metrics,
                                quadrant="strained_hold", compliance=compliance)

        # Quadrant 1: synced and comfortable
        self.easy_streak += 1
        can_probe = (
            not forecast_slow
            and self.probe_cooldown == 0
            and self.intensity != "follow"
            and desired is not None
        )
        if can_probe:
            if self.intensity == "match":
                should_nudge = (
                    self.easy_streak >= 2
                    and desired > music_bpm + 1.0
                    and (self.pace_bias_ratio > 0 or (self.prior_bpm is not None and desired > music_bpm + 1.5))
                )
                if should_nudge:
                    step = min(self.probe_step_bpm, 1.2)
                    next_target = round(min(desired, music_bpm + step), 2)
                    self._active_probe = (obs, next_target)
                    self.probe_cooldown = 2
                    return self._result("probe_up", next_target, "push", desired, metrics,
                                        quadrant="synced_easy", compliance=compliance)
            elif self.intensity == "push" and desired > music_bpm + 0.6:
                next_target = round(min(desired, music_bpm + self.probe_step_bpm), 2)
                self._active_probe = (obs, next_target)
                self.probe_cooldown = 1
                return self._result("probe_up", next_target, "push", desired, metrics,
                                    quadrant="synced_easy", compliance=compliance)

        return self._result("maintain", None, "normal", desired, metrics,
                            quadrant="synced_easy", compliance=compliance)
