"""Causal Studio observations, frozen references, and round export."""

from datetime import timedelta

from ..motion_bounds import PAUSED
from ..personal_rhythm import Action, ActiveRound, Baseline, JUMP_WINDOW, WINDOW_S, jump_baseline_at, utc_time
from ..counting import ALGORITHM_ID as JUMP_DETECTOR
from ..rhythm_capture import ROUND_FILE, write_baseline, write_round
from ..running_rhythm import ALGORITHM_ID as RUN_DETECTOR
from .jump_rope import resolve_jump_target
from .records import PERIOD
from .running import resolve_running_target
from .trend_baseline import (jump_online_model, jump_prior, running_online_model, running_plan, running_prior,
                             studio_jump_plan)


def target_lengths(sport, target):
    if sport == "running":
        duration = resolve_running_target(target)["duration_s"]
        return duration, duration, "elapsed_s"
    length = resolve_jump_target(target)["jump_count"]
    return length, length, "actions" if length is not None else "effective_s"


def freeze_prior(records, sport, wear, cutoff, length, unit, *, plan=None):
    if sport == "running":
        if plan is None:
            target = {"duration_s": length, "plan_known": length is not None}
            plan = running_plan("studio-preexercise", "studio-default", cutoff, wear, target, False)
        return (running_prior(plan) if records is None else
                records.preexercise(sport, wear, cutoff, length, unit, plan=plan))
    if plan is None:
        plan = studio_jump_plan("studio-preexercise", "studio-default", cutoff, wear, {"jump_count": length}, False)
    return jump_prior(plan) if records is None else records.preexercise(sport, wear, cutoff, length, unit, plan=plan)


class LiveRhythm:
    def __init__(self, snapshot, take_id, started, motion_bounds):
        self.sport = snapshot["sport"]
        self.prior = snapshot["prior_baseline"]
        self.target = snapshot["rhythm_target"]
        self.started = utc_time(started)
        self.motion_bounds = motion_bounds
        self.start_events = []
        self.origin = self.origin_device = self.last = self.last_motion = None
        self.first_segment = None
        self.span = 0
        self.count = 0
        self.pending = []
        self.gap_start = None
        self.closed_gaps = []
        self.next_running_issue = WINDOW_S
        participant = snapshot.get("account_id") or snapshot["profile"]
        guided = bool(snapshot.get("guidance_version"))
        if self.sport == "running":
            target = snapshot.get("running_target") or resolve_running_target(self.target)
            plan = running_plan(take_id, participant, started, snapshot["wear"], target, guided)
            if "running_baseline" not in self.prior or self.prior["target_length"] != target["duration_s"]:
                self.prior = running_prior(plan)
            baseline = Baseline(**self.prior["running_baseline"])
            self.archive = ActiveRound(plan, baseline, running_online_model(plan, baseline))
        else:
            target = snapshot.get("jump_target") or resolve_jump_target(self.target)
            plan = studio_jump_plan(take_id, participant, started, snapshot["wear"], target, guided)
            if "jump_baseline" not in self.prior or self.prior["target_length"] != plan.plan_length:
                self.prior = jump_prior(plan)
            baseline = Baseline(**self.prior["jump_baseline"])
            self.archive = ActiveRound(plan, baseline, jump_online_model(plan, baseline))
        self.summary = {"prior_median": self.prior["phases"]["cruise"], "prior_source": baseline.source,
                        "today_offset": None, "forecast_next": [], "trend_note": ""}

    def update_motion(self, now, actions=()):
        origin = self.motion_bounds.effective_start_s
        if self.origin is not None and origin != self.origin:
            self.reset_origin()
        if self.origin is None:
            self.start_events.extend((now, *action) for action in actions if action[-1])
            first = origin if origin is not None else self.motion_bounds.candidate_start_s
            self.start_events = [row for row in self.start_events if first is not None and row[1] >= first]
            if origin is None:
                return
            self.origin = origin
            _, _, self.first_segment, self.origin_device, _, _ = self.start_events[0]
            for available, stamp, segment, device, source, fresh in self.start_events:
                self._observe(stamp, available, segment, device, source, fresh=fresh)
            self.start_events.clear()
        else:
            for stamp, segment, device, source, fresh in actions:
                self._observe(stamp, now, segment, device, source, fresh=fresh)
        if self.motion_bounds.state == PAUSED:
            self.break_motion()

    def reset_origin(self):
        self.break_motion()
        self.origin = self.origin_device = self.first_segment = self.last = None
        self.gap_start = None
        self.pending.clear()
        self.closed_gaps.clear()
        self.start_events.clear()
        self.span = self.count = 0
        self.next_running_issue = WINDOW_S
        if self.archive is not None:
            active = self.archive
            self.archive = ActiveRound(active.plan, active.baseline, active.online_model)

    def _observe(self, stamp, now, segment, device_s, source, *, fresh):
        if (self.last is not None and stamp <= self.last) or (self.sport == "jump-rope" and not fresh):
            return
        _, high = PERIOD[self.sport]
        if self.last_motion is not None and (not fresh or stamp - self.last_motion > high + 1e-8):
            self.break_motion()
        if fresh and self.gap_start is not None:
            self.closed_gaps.append((self.gap_start - self.origin, stamp - self.origin))
            self.gap_start = None
        self.count += 1
        if self.archive is not None:
            self.pending.append(Action(self.count, max(0., stamp - self.origin), now - self.origin,
                                       self.span, segment, device_s, source))
        self.last = stamp
        self.last_motion = stamp if fresh else None

    def break_motion(self):
        if self.last_motion is not None:
            self.gap_start = self.last_motion
            self.last_motion = None
            self.span += 1
        self.summary.update(today_offset=None, forecast_next=[], trend_note="")

    def archive_observe(self, now, *, publish):
        active = self.archive
        if active is None or self.origin is None:
            return
        elapsed = now - self.origin
        gaps = self.closed_gaps
        active.gaps.extend(gaps[:-1])
        active.observe(elapsed, self.pending, gap=gaps[-1] if gaps else None,
                       current_span=self.span, publish=publish)
        self.pending.clear()
        self.closed_gaps.clear()

    def forecast(self, now):
        if self.origin is None or self.last_motion is None:
            return None
        if now - self.last_motion > 1.3:
            self.break_motion()
            return None
        if self.sport == "running":
            elapsed = now - self.origin
            if elapsed < self.next_running_issue:
                return None
            position = min(int(elapsed / WINDOW_S) * WINDOW_S, self.archive.baseline.coordinates[-1])
            if (position == self.archive.position and not self.closed_gaps
                    and not any(action.event_s <= position for action in self.pending)):
                return None
            self.archive_observe(now, publish=True)
            prediction = self.archive.latest
            if prediction is None or prediction.published_s != elapsed:
                self.summary.update(today_offset=None, forecast_next=[], trend_note="")
                return None
            self.next_running_issue = (int(elapsed / WINDOW_S) + 1) * WINDOW_S
            observed = self.archive.points[-1].value
            base = self.archive.baseline.values[prediction.position // WINDOW_S - 1]
            forecast = [{"in_s": x - prediction.position, "rate": round(value, 2)}
                        for x, value in zip(prediction.coordinates, prediction.values, strict=True)]
            return self.report(observed, observed - base, forecast, prediction.model_version)
        if self.count // JUMP_WINDOW * JUMP_WINDOW == self.archive.position and not self.closed_gaps:
            return None
        self.archive_observe(now, publish=True)
        prediction = self.archive.latest
        if prediction is None or prediction.published_s != now - self.origin:
            self.summary.update(today_offset=None, forecast_next=[], trend_note="")
            return None
        observed = self.archive.points[-1].value
        base = jump_baseline_at(self.archive.baseline, prediction.position)
        seconds = 0.
        forecast = []
        for x, value in zip(prediction.coordinates, prediction.values, strict=True):
            seconds += 60 * JUMP_WINDOW / max(value, 1.)
            forecast.append({"in_s": round(seconds, 2), "in_jumps": x - prediction.position,
                             "rate": round(value, 2)})
        return self.report(observed, observed - base, forecast, prediction.model_version)

    def report(self, observed, offset, forecast, method):
        shift = offset or 0.0
        reference = "参考步频" if self.sport == "running" else "参考跳频"
        comparison = reference if self.summary["prior_source"] in {"running-default", "jumprope-default", "cohort"} else "平时"
        note = ("当前节律略快于" + comparison if shift >= 2 else "当前节律略慢于" + comparison if shift <= -2
                else "当前节律接近" + comparison if offset is not None else "")
        self.summary.update(today_offset=round(offset, 2) if offset is not None else None,
                            forecast_next=forecast, trend_note=note)
        return {**self.summary, "observed": round(observed, 2), "method": method}

    def finish(self, directory, now, reason):
        if self.archive is None:
            return
        self.update_motion(now)
        self.archive_observe(now, publish=False)
        archive = self.archive
        end = self.motion_bounds.last_active_s
        record = archive.finish_round(
            (self.started + timedelta(seconds=now)).isoformat(),
            elapsed_s=end - self.origin if self.origin is not None and end is not None else 0.,
            end_reason=reason if self.origin is not None else "no_motion",
            actual_start_source="first-detected-action" if self.origin is not None else "unobserved",
            actual_start_at=(self.started + timedelta(seconds=self.origin)).isoformat() if self.origin is not None else None,
            start_segment=self.first_segment, start_device_s=self.origin_device,
            detector_version=RUN_DETECTOR if self.sport == "running" else JUMP_DETECTOR,
            raw_file="imu_raw.csv")
        write_baseline(directory, archive.plan, archive.baseline)
        write_round(directory / ROUND_FILE, record)
