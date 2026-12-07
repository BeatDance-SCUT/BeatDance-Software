"""Causal Studio observations, frozen references, and fixed-target round export."""

from collections import deque
from dataclasses import replace
from datetime import timedelta
from functools import lru_cache
from statistics import median

from ..personal_rhythm import Action, ActiveRound, Baseline, RoundPlan, UNITS, measure, utc_time
from ..counting import ALGORITHM_ID as JUMP_DETECTOR
from ..rhythm_capture import ROUND_FILE, write_baseline, write_round
from ..rhythm_online import GRUForecast
from ..running_rhythm import ALGORITHM_ID as RUN_DETECTOR
from .records import PERIOD
from .trend_baseline import MODEL_DIR, reference_at, running_shape, trend_baseline

# The 400 m distance is chosen by the runner. Its archive uses the study's 90 s scoring window.
TARGETS = {
    "running": {"400m": (100, 90), "3min": (180, 180), "5min": (300, 300)},
    "jump-rope": {"100": (100, 100), "200": (200, 200), "300": (300, 300)},
}
WINDOW_S = 5


def target_lengths(sport, target):
    if target == "free":
        return None, None, "effective_s"
    if not isinstance(target, str) or target not in TARGETS[sport]:
        raise ValueError("请选择适用于该运动的目标。")
    length, archive = TARGETS[sport][target]
    return length, archive, "actions" if sport == "jump-rope" else "effective_s"


def freeze_prior(records, sport, wear, cutoff, length, unit):
    if records is None:
        return trend_baseline(sport, wear, cutoff, (), length=length, unit=unit)
    return records.preexercise(sport, wear, cutoff, length, unit)


@lru_cache(maxsize=1)
def running_gru():
    try:
        return GRUForecast.load(MODEL_DIR / "gru.json")
    except (OSError, KeyError, TypeError, ValueError):
        return None


class LiveRhythm:
    def __init__(self, snapshot, take_id, started):
        self.sport = snapshot["sport"]
        self.prior = snapshot["prior_baseline"]
        self.target = snapshot["rhythm_target"]
        _, length, self.unit = target_lengths(self.sport, self.target)
        self.started = utc_time(started)
        self.origin = self.origin_device = self.last = self.last_motion = None
        self.first_segment = None
        self.span = 0
        self.intervals = deque()
        self.effective = 0.
        self.count = 0
        self.pending = []
        self.gap_start = None
        self.closed_gaps = []
        self.levels = deque(maxlen=3)
        self.offsets = deque(maxlen=3)
        self.next_running_issue = WINDOW_S
        self.last_phrase = None
        self.summary = {"prior_median": self.prior["phases"]["cruise"] or self.prior.get("free_level"),
                        "today_offset": None,
                        "forecast_next": [], "trend_note": ""}
        self.archive = None
        self.reference = None
        if length is not None:
            plan = RoundPlan(take_id, snapshot.get("account_id") or snapshot["profile"], self.sport,
                             length, started, feedback="studio-guide" if snapshot.get("guidance_version") else "studio-motion",
                             placement=snapshot["wear"])
            scale = 60 if self.sport == "jump-rope" else 1
            reference = [reference_at(self.prior, x / length) for x in plan.coordinates]
            personal = Baseline(plan.coordinates, tuple(value / scale if value is not None else None
                                                       for value in reference), UNITS[self.sport],
                                "studio-personal" if self.prior["history_count"] else "collect-first-round",
                                "studio-trend-v1", started, tuple(self.prior["history_ids"]),
                                self.prior["history_count"])
            self.archive = ActiveRound(plan, personal)
            if self.target == "400m":
                self.prepare_reference(plan)

    def prepare_reference(self, plan):
        """Run the 400 m artifact as a population reference under its own research protocol."""
        fpca, gru = running_shape(), running_gru()
        if fpca is None or gru is None or self.started < utc_time(fpca.frozen_at):
            return
        reference_plan = replace(plan, feedback=gru.artifact["feedback"])
        baseline = fpca.predict(reference_plan, ())
        if gru.supports(reference_plan, baseline):
            self.reference = reference_plan, baseline, gru

    def observe(self, stamp, now, segment, device_s, source, *, fresh):
        stamp = max(0., min(stamp, now))
        if self.origin is None:
            if not fresh:
                return
            self.origin, self.origin_device, self.first_segment = stamp, device_s, segment
        if self.last is not None and stamp <= self.last:
            return
        low, high = PERIOD[self.sport]
        if self.last_motion is not None and (not fresh or stamp - self.last_motion > high + 1e-8):
            self.break_motion()
        if fresh and self.gap_start is not None:
            self.closed_gaps.append((self.gap_start - self.origin, stamp - self.origin))
            self.gap_start = None
        self.count += 1
        if self.archive is not None:
            self.pending.append(Action(self.count, max(0., stamp - self.origin), now - self.origin,
                                       self.span, segment, device_s, source))
        if fresh and self.last_motion is not None:
            interval = stamp - self.last_motion
            if low - 1e-8 <= interval <= high + 1e-8:
                self.effective += interval
                self.intervals.append((stamp, 60 / interval))
        self.last = stamp
        self.last_motion = stamp if fresh else None

    def break_motion(self):
        if self.last_motion is not None:
            self.gap_start = self.last_motion
            self.last_motion = None
            self.span += 1
        self.intervals.clear()
        self.levels.clear()
        self.offsets.clear()
        self.summary.update(today_offset=None, forecast_next=[], trend_note="")

    def archive_observe(self, now, *, publish):
        active = self.archive
        if active is None or self.origin is None:
            return
        elapsed = now - self.origin
        gaps = self.closed_gaps
        if self.gap_start is not None and not publish:
            gaps = [*gaps, (self.gap_start - self.origin, elapsed)]
        active.gaps.extend(gaps[:-1])
        active.observe(elapsed, self.pending, gap=gaps[-1] if gaps else None,
                       current_span=self.span, publish=publish)
        self.pending.clear()
        self.closed_gaps.clear()

    def forecast(self, now, phrase=None):
        if self.origin is None or self.last_motion is None:
            return None
        if now - self.last_motion > 1.3:
            self.break_motion()
            return None
        if self.sport == "running":
            elapsed = now - self.origin
            if elapsed < self.next_running_issue:
                return None
            self.next_running_issue = (int(elapsed / WINDOW_S) + 1) * WINDOW_S
        else:
            if phrase is None or phrase == self.last_phrase or now - self.origin < 2:
                return None
            self.last_phrase = phrase
        while self.intervals and self.intervals[0][0] < now - WINDOW_S:
            self.intervals.popleft()
        if len(self.intervals) < 3:
            return None
        self.archive_observe(now, publish=True)
        observed = median(rate for _, rate in self.intervals)
        self.levels.append(observed)
        length = self.prior["target_length"]
        position = self.count if self.unit == "actions" else self.effective
        base = self.level_at(position)
        if base is not None:
            self.offsets.append(observed - base)
        offset = median(self.offsets) if self.offsets and base is not None else None
        shift = offset or 0.
        horizons = (5, 10, 15, 20, 25, 30)
        forecast = []
        for seconds in horizons:
            upcoming = position + (seconds * observed / 60 if self.unit == "actions" else seconds)
            value = self.level_at(upcoming) if length else None
            forecast.append({"in_s": seconds, "rate": round(value + shift if value is not None else median(self.levels), 2)})
        note = ("当前节律略快于平时" if shift >= 2 else "当前节律略慢于平时" if shift <= -2
                else "当前节律接近平时" if offset is not None else "")
        self.summary.update(today_offset=round(offset, 2) if offset is not None else None,
                            forecast_next=forecast, trend_note=note)
        reference_forecast = self.forecast_reference()
        return {**self.summary, "observed": round(observed, 2), "method": "recent-3",
                "reference_400m": reference_forecast}

    def level_at(self, position):
        length = self.prior["target_length"]
        if length is None:
            return None
        if self.target == "free" and position > length:
            return self.summary["prior_median"]
        return reference_at(self.prior, position / length) or self.prior.get("free_level")

    def forecast_reference(self):
        if self.reference is None:
            return None
        plan, baseline, model = self.reference
        active = self.archive
        prefix = measure(plan, active.actions, active.gaps, elapsed_s=active.now, as_of=active.now)
        if not prefix or prefix[-1].value is None or prefix[-1].span != self.span:
            return None
        targets = plan.coordinates[prefix[-1].x // plan.stride:][:6]
        if not targets:
            return None
        values = model.predict(plan, baseline, prefix, targets, active.now)
        return {"method": model.version, "scope": "400m-cohort-reference",
                "forecast": [{"at_s": x, "rate": round(value, 2)} for x, value in zip(targets, values)]}

    def finish(self, directory, now, reason):
        if self.archive is None:
            return
        self.archive_observe(now, publish=False)
        archive = self.archive
        record = archive.finish_round(
            (self.started + timedelta(seconds=now)).isoformat(),
            elapsed_s=now - self.origin if self.origin is not None else 0.,
            end_reason=reason if self.origin is not None else "no_motion",
            actual_start_source="first-detected-action" if self.origin is not None else "unobserved",
            actual_start_at=(self.started + timedelta(seconds=self.origin)).isoformat() if self.origin is not None else None,
            start_segment=self.first_segment, start_device_s=self.origin_device,
            detector_version=RUN_DETECTOR if self.sport == "running" else JUMP_DETECTOR,
            raw_file="imu_raw.csv")
        write_baseline(directory, archive.plan, archive.baseline)
        write_round(directory / ROUND_FILE, record)
