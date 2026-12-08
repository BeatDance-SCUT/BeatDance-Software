"""Host-time rope guidance. Motion supplies evidence, the score supplies the pulse."""

from collections import deque
from dataclasses import dataclass, replace
from math import ceil

from .guidance import PARAMETERS as FIT, center_spread
from .smart_guidance import SmartGuidanceController, UserResponseTracker
from .song import pitched_beat


VERSION = "rope-guide-v2"
PROGRESSIVE_VERSION = "rope-guide-v3"
RUNNING_VERSION = "run-guide-v1"
CONTINUOUS_VERSIONS = {VERSION, PROGRESSIVE_VERSION, RUNNING_VERSION}
BEATS_PER_BAR = 4
LEAD_S = .20
MIN_LEAD_S = .035


@dataclass(frozen=True)
class ContinuousParameters:
    stop_s: float = 3.
    bars_per_phrase: int = 4
    coverage: float = .75
    entry_difference: float = .05
    exit_difference: float = .025
    stable_spread: float = .055
    consistent_intervals: float = .85
    evidence_phrases: int = 2
    bpm_per_bar: float = 2.
    reversal_phrases: int = 2


PARAMETERS = ContinuousParameters()


class ContinuousGuide:
    version = VERSION
    fit = FIT
    sources = {"waveform", "startup_landing"}
    lead_s = LEAD_S

    def __init__(self, *, parameters=PARAMETERS, adaptive=True):
        self.p = parameters
        self.adaptive = adaptive
        self.initial = None
        self.bpm = self.goal = self.target = None
        self.number = 1
        self.epoch = 0
        self.held = None
        self.paused = False
        self.last_slot = self.visual = None
        self.grid_time = self.grid_number = None
        self.phrase = 0
        self.phrase_start = None
        self.phrases = deque()
        self.last_break = float("-inf")
        self.intervals = deque()
        self.recent = deque(maxlen=self.fit.window)
        self.evidence = deque(maxlen=self.p.evidence_phrases)
        self.last_action = self.quiet_since = None
        self.motion_period = None
        # The displayed cadence survives gaps while the fitting window starts fresh.
        self.cadence_spm = None
        self.activity = "listening"
        self.decisions = []
        self.direction = self.last_direction = self.cooldown = 0
        self.ramp_started = False
        self.accent_number = None

    def snapshot(self):
        beat = self.visual
        return {"version": self.version, "initial": self.initial, "reason": self.activity,
                "output_period_s": 60 / (beat["drum_bpm"] if beat else self.bpm) if self.bpm else None,
                "target_bpm": self.goal, "motion_period_s": self.motion_period,
                "next_s": self.target, "next_number": self.number, "epoch": self.epoch,
                "evidence": len(self.recent), "fit_intervals": self.fit.initial_actions - 1,
                "visual": None if beat is None else {
                    "seq": f'{beat["epoch"]}/{beat["number"]}', "beat": beat["beat"],
                    "bpm": beat["drum_bpm"], "brightness": beat["brightness"]}}

    def decision(self, now, reason, **fields):
        self.decisions.append({"at_s": now, "reason": reason, **fields})

    def set_activity(self, now, activity):
        if activity != self.activity:
            self.activity = activity
            self.decision(now, activity, axis="motion")

    def break_motion(self, now, reason):
        self.set_activity(now, reason)
        self.last_break = now
        self.last_action = self.quiet_since = self.motion_period = None
        self.recent.clear()
        self.evidence.clear()
        self.interrupt_ramp(now)

    def interrupt_ramp(self, now):
        if self.goal is not None:
            self.decision(now, "change_hold", bpm=self.bpm, number=self.number)
            self.goal = None
            self.direction = 0
            self.ramp_started = False

    def period_limits(self):
        if self.bpm is None:
            return self.fit.min_period_s, self.fit.max_period_s
        return max(self.fit.min_period_s, 60 / self.bpm * .67), min(self.fit.max_period_s, 60 / self.bpm * 1.5)

    def entry_ready(self, spread):
        return (len(self.recent) >= self.fit.initial_actions - 1
                and spread <= self.motion_period * self.fit.initial_spread)

    def observe(self, event, now, *, eligible=True):
        stamp = event["estimated_s"]
        fresh = (eligible and not self.paused and event["source"] in self.sources
                 and -.001 <= now - stamp <= self.fit.fresh_s)
        interval = stamp - self.last_action if fresh and self.last_action is not None else None
        valid = False
        if fresh and (interval is None or interval > 0):
            self.last_action = stamp
            low, high = self.period_limits()
            valid = interval is not None and low <= interval <= high
            if valid:
                self.recent.append(interval)
                if self.initial is not None:
                    self.intervals.append((stamp - interval, stamp))
            else:
                self.recent.clear()
            self.motion_period, spread = center_spread(self.recent)
            if self.motion_period is not None:
                self.cadence_spm = 60 / self.motion_period
            if self.initial is None:
                if self.entry_ready(spread):
                    self.bpm = round(60 / self.motion_period, 2)
                    period = 60 / self.bpm
                    cycles = max(1, ceil((now + self.lead_s - stamp) / period))
                    self.target = self.grid_time = stamp + cycles * period
                    self.grid_number = self.number
                    self.initial = {"period_s": period, "bpm": self.bpm, "fitted_period_s": self.motion_period,
                                    "spread_s": spread, "intervals": len(self.recent),
                                    "at_s": now, "origin_s": self.target, "number": self.number}
                    self.decision(now, "entry", **{k: v for k, v in self.initial.items() if k != "at_s"})
            if self.initial is not None:
                self.set_activity(now, "moving")
            elif self.activity != "listening":
                self.set_activity(now, "listening")
        return {"eligible": fresh, "quality": "fresh" if fresh else "ineligible", "interval_s": interval,
                "valid_interval": valid, "motion_period_s": self.motion_period, "section": 0}

    def motion_tick(self, now, *, quiet=False):
        if quiet:
            if self.quiet_since is None:
                self.quiet_since = now
        else:
            self.quiet_since = None
        overdue = self.last_action is not None and now - self.last_action >= self.p.stop_s
        still = self.quiet_since is not None and now - self.quiet_since >= self.p.stop_s
        if overdue or (still and self.activity in {"moving", "receiving", "listening"}):
            self.break_motion(now, "motion_stopped")

    def finish_phrase(self, now, start, end, reference, number):
        while self.intervals and self.intervals[0][1] <= start:
            self.intervals.popleft()
        spans = [(a, b, min(b, end) - max(a, start)) for a, b in self.intervals if a < end and b > start]
        period, spread = center_spread([b - a for a, b, _ in spans])
        coverage = min(1., sum(overlap for _, _, overlap in spans) / (end - start))
        bpm = 60 / period if period else None
        consistent = (sum(abs((b - a) / period - 1) <= .12 for a, b, _ in spans) / len(spans)
                      if period else 0.)
        qualified = (coverage >= self.p.coverage and period is not None
                     and spread <= period * self.p.stable_spread and consistent >= self.p.consistent_intervals)
        delta = (bpm - reference) / reference if qualified else 0.
        direction = (1 if delta > 0 else -1) if abs(delta) + 1e-9 >= self.p.entry_difference else 0
        stats = {"start_s": start, "end_s": end, "first_number": number,
                 "last_number": number + self.p.bars_per_phrase * BEATS_PER_BAR - 1,
                 "reference_bpm": reference, "observed_bpm": bpm, "coverage": coverage,
                 "spread_s": spread, "consistent": consistent, "qualified": qualified, "direction": direction}
        self.decision(now, "phrase", **stats)
        cooling = self.cooldown > 0
        self.cooldown = max(0, self.cooldown - 1)
        # A phrase ending before a stop still describes real evidence, but cannot start a new ramp during it.
        if not qualified or self.activity != "moving" or start < self.last_break:
            self.evidence.clear()
            self.interrupt_ramp(now)
            return
        if self.goal is not None:
            if abs(bpm / self.goal - 1) > self.p.entry_difference:
                self.interrupt_ramp(now)
            else:
                return
        if not direction or direction != self.last_direction and cooling:
            self.evidence.clear()
            return
        if self.evidence and self.evidence[-1]["direction"] != direction:
            self.evidence.clear()
        self.evidence.append(stats)
        if self.adaptive and len(self.evidence) == self.p.evidence_phrases:
            target = round(sum(phrase["observed_bpm"] for phrase in self.evidence) / len(self.evidence), 2)
            if abs(target / self.bpm - 1) > self.p.exit_difference:
                self.goal = target
                self.direction = direction

    def pause(self, now):
        self.paused = True
        if self.last_slot and self.last_slot["target_s"] >= now:
            self.held = self.last_slot
        self.visual = None
        self.phrase_start = None
        self.phrases.clear()
        self.intervals.clear()
        self.break_motion(now, "motion_paused")

    def resume(self, now):
        self.paused = False
        self.epoch += 1
        self.last_slot = None
        if self.target is not None:
            self.grid_time = now + self.lead_s + .03
            if self.held:
                self.number = self.held["number"]
                self.held = None
            self.target, self.grid_number = self.grid_time, self.number
        self.set_activity(now, "receiving" if self.initial else "listening")

    def accent(self, now):
        self.accent_number = self.number + (-(self.number - 1) % BEATS_PER_BAR)
        self.decision(now, "accent_next_bar", number=self.accent_number)

    def tick(self, now, *, gyro=None, brightness=.5):
        if self.paused or self.target is None:
            return
        if self.last_slot and self.last_slot["target_s"] <= now + 1e-9:
            self.visual = self.last_slot
        while self.phrases and self.phrases[0][1] + self.fit.fresh_s <= now:
            self.finish_phrase(now, *self.phrases.popleft())
        while self.target <= now + self.lead_s + 1e-9:
            yield self.commit(now, gyro, brightness)

    def start_bar(self, now, bar):
        pass

    def ramp_step(self):
        return self.p.bpm_per_bar / BEATS_PER_BAR

    def commit(self, now, gyro, brightness):
        target, number, bpm = self.target, self.number, self.bpm
        bar, index = divmod(number - 1, BEATS_PER_BAR)
        phrase, phrase_bar = divmod(bar, self.p.bars_per_phrase)
        if index == 0:
            self.start_bar(now, bar)
        if index == 0 and phrase_bar == 0:
            if self.phrase_start is not None:
                self.phrases.append((self.phrase_start, target, self.phrase_bpm, self.phrase_number))
            self.phrase_start, self.phrase_bpm, self.phrase_number = target, bpm, number
        step = self.ramp_step()
        if self.goal is not None and not self.ramp_started and index == 0:
            last_number = number + ceil(abs(self.goal - bpm) / step - 1e-9)
            self.decision(now, "change_start", start_s=target, from_bpm=bpm, to_bpm=self.goal,
                          first_number=number, last_number=last_number, evidence=list(self.evidence))
            self.last_direction = self.direction
            self.cooldown = self.p.reversal_phrases
            self.evidence.clear()
            self.ramp_started = True
        # Each outgoing pulse uses one tempo for drums, subdivisions, and pitched voices.
        ramping = self.ramp_started
        if ramping:
            self.bpm += max(-step, min(step, self.goal - bpm))
            if abs(self.bpm - self.goal) < 1e-9:
                self.decision(now, "change_settled", bpm=self.bpm, number=number + 1)
                self.goal = None
                self.direction = 0
                self.ramp_started = False
        period = 60 / bpm
        accent = number == self.accent_number
        beat = {"target_s": target, "decided_s": now, "number": number, "epoch": self.epoch,
                "section": 0, "bar": bar + 1, "beat": index + 1, "phrase": phrase + 1,
                "phrase_bar": phrase_bar, "accent": accent, "drum_bpm": bpm,
                "jump_spm": 60 / self.motion_period if self.motion_period else None,
                "brightness": brightness, "gyro_dps": gyro, "cancelled_s": None,
                "music": pitched_beat(bar, index, target, period),
                "notes": [{"track": "kick", "velocity": 1. if accent else .9 if index == 0 else .72},
                          {"track": "hat", "velocity": .54 if index % 2 == 0 else .45}]}
        self.last_slot = beat
        self.number += 1
        if ramping:
            self.grid_time, self.grid_number = target + period, self.number
        self.target = self.grid_time + (self.number - self.grid_number) * 60 / self.bpm
        missed = target < now + MIN_LEAD_S - 1e-9
        if missed and (not self.visual or target <= now):
            self.visual = beat
        return beat, missed


class ProgressiveGuide(ContinuousGuide):
    """Fit the first beat, then adapt the independent clock at bar boundaries."""

    version = PROGRESSIVE_VERSION
    fit = replace(FIT, initial_actions=7, window=7)
    # Stay within one beat at the fastest allowed cadence so only one plan is pending.
    lead_s = .28
    settling_bpm_per_bar = 4.

    def __init__(self, *, prior_median=None, intensity="match", **options):
        super().__init__(**options)
        self.prior_median = prior_median
        self.intensity = intensity if intensity in ("follow", "match", "push") else "match"
        self.response_tracker = UserResponseTracker()
        self.smart_controller = SmartGuidanceController(intensity=self.intensity, prior_bpm=prior_median)
        self.arrangement_mode = "normal"
        self.last_response = None
        self.stage = "listening"
        self.settled_bars = 0
        self.guiding_since = float("inf")
        self.forecast_slow = False
        self.support_pulse = False
        self.phase(0., "listening", "start")

    def phase(self, now, stage, trigger):
        self.stage = stage
        self.decision(now, stage, axis="phase", trigger=trigger, bpm=self.bpm)

    def entry_ready(self, spread):
        if not super().entry_ready(spread):
            return False
        level = 60 / self.motion_period
        return (not self.prior_median or abs(level / self.prior_median - 1) <= .35
                or len(self.recent) == self.fit.window)

    def observe(self, event, now, *, eligible=True):
        result = super().observe(event, now, eligible=eligible)
        if result["eligible"]:
            self.response_tracker.add_action(event["estimated_s"])
        if self.initial is not None and self.stage == "listening":
            self.phase(now, "settling", "cadence_fit")
        if self.stage == "break_hold" and result["valid_interval"] and len(self.recent) >= 3:
            self.guiding_since = now
            self.phase(now, "guiding", "motion_returned")
        return result

    def commit(self, now, gyro, brightness):
        beat, missed = super().commit(now, gyro, brightness)
        self.response_tracker.add_beat(beat["target_s"], beat["drum_bpm"])
        return beat, missed

    def break_motion(self, now, reason):
        super().break_motion(now, reason)
        self.forecast_slow = False
        self.support_pulse = False
        if reason == "motion_ended" and self.stage != "ended":
            self.phase(now, "ended", reason)
        elif self.stage in {"settling", "guiding"}:
            self.phase(now, "break_hold", reason)

    def start_bar(self, now, bar):
        if self.stage != "settling":
            support = self.stage == "guiding" and self.forecast_slow and self.goal is None
            if support and not self.support_pulse:
                self.decision(now, "hold_forecast", bpm=self.bpm, number=self.number)
            self.support_pulse = support
            return
        has_motion = self.activity == "moving" and len(self.recent) >= 3
        target = self.cadence_spm if has_motion else self.bpm
        near = has_motion and abs(target / self.bpm - 1) <= self.p.exit_difference
        self.settled_bars = self.settled_bars + 1 if near and bar else 0
        minimum = self.p.bars_per_phrase
        if bar >= 2 * minimum or bar >= minimum and self.settled_bars >= 2:
            self.interrupt_ramp(now)
            self.evidence.clear()
            self.last_direction = self.cooldown = 0
            self.guiding_since = now
            self.phase(now, "guiding", "cadence_converged" if self.settled_bars >= 2 else "settling_limit")
        elif bar and has_motion and self.adaptive:
            self.goal = target if abs(target - self.bpm) >= .5 else None
            self.direction = (1 if target > self.bpm else -1) if self.goal is not None else 0
            self.ramp_started = False

    def ramp_step(self):
        cap = self.settling_bpm_per_bar if self.stage == "settling" else self.p.bpm_per_bar
        return cap / BEATS_PER_BAR

    def finish_phrase(self, now, start, end, reference, number):
        if self.stage != "guiding" or start < self.guiding_since - 1e-9:
            while self.intervals and self.intervals[0][1] <= start:
                self.intervals.popleft()
            return
        if self.intensity in ("follow", "match"):
            spans = [(a, b, min(b, end) - max(a, start)) for a, b in self.intervals if a < end and b > start]
            period, spread = center_spread([b - a for a, b, _ in spans])
            coverage = min(1., sum(overlap for _, _, overlap in spans) / (end - start))
            bpm = 60 / period if period else None
            consistent = (sum(abs((b - a) / period - 1) <= .12 for a, b, _ in spans) / len(spans)
                          if period else 0.)
            qualified = (coverage >= self.p.coverage and period is not None
                         and spread <= period * self.p.stable_spread and consistent >= self.p.consistent_intervals)
            raw_metrics = self.response_tracker.measure_phrase(start, end, observed_bpm=bpm)
            decision = self.smart_controller.evaluate(raw_metrics, music_bpm=self.bpm, qualified=qualified)
            self.last_response = decision["metrics"].to_dict()
            self.arrangement_mode = decision["arrangement_mode"]
            self.decision(now, "smart_response", axis="response", action=decision["action"],
                          target_bpm=decision["target_bpm"], arrangement=self.arrangement_mode, **self.last_response)
            super().finish_phrase(now, start, end, reference, number)
            return
        while self.intervals and self.intervals[0][1] <= start:
            self.intervals.popleft()
        spans = [(a, b, min(b, end) - max(a, start)) for a, b in self.intervals if a < end and b > start]
        period, spread = center_spread([b - a for a, b, _ in spans])
        coverage = min(1., sum(overlap for _, _, overlap in spans) / (end - start))
        bpm = 60 / period if period else None
        consistent = (sum(abs((b - a) / period - 1) <= .12 for a, b, _ in spans) / len(spans)
                      if period else 0.)
        qualified = (coverage >= self.p.coverage and period is not None
                     and spread <= period * self.p.stable_spread and consistent >= self.p.consistent_intervals)
        raw_metrics = self.response_tracker.measure_phrase(start, end, observed_bpm=bpm)
        decision = self.smart_controller.evaluate(raw_metrics, music_bpm=self.bpm, qualified=qualified)
        self.last_response = decision["metrics"].to_dict()
        self.arrangement_mode = decision["arrangement_mode"]
        self.decision(now, "smart_response", axis="response", action=decision["action"],
                      target_bpm=decision["target_bpm"], arrangement=self.arrangement_mode, **self.last_response)
        action = decision["action"]
        target = decision["target_bpm"]
        if not self.adaptive or self.activity != "moving" or start < self.last_break:
            self.interrupt_ramp(now)
            return
        if action == "probe_up" and target is not None and abs(target / self.bpm - 1) > .003:
            self.goal = target
            self.direction = 1
            self.ramp_started = False
        elif action in ("yield", "resync_follow") and target is not None and abs(target / self.bpm - 1) > self.p.exit_difference:
            self.goal = target
            self.direction = -1 if target < self.bpm else 1
            self.ramp_started = False
        elif action in ("hold", "maintain"):
            self.interrupt_ramp(now)

    def arrange(self, beat, notes, music):
        """Add percussion, then bass, harmony and melody across the first four bars."""
        layer = min(3, beat["bar"] - 1)
        voices = ((), ("bass",), ("bass", "harmony"), ("bass", "harmony", "melody"))[layer]
        drums = notes if layer >= 2 else notes[:1] + [
            note for note in notes[1:] if layer and note["track"] == "hat" and not note.get("offset_beats")]
        brightness = beat.get("brightness", .5)
        if self.arrangement_mode == "minimal":
            drums = notes[:1]
            voices = ()
        elif self.support_pulse or self.arrangement_mode == "support":
            drums = [{**drums[0], "velocity": min(1., drums[0]["velocity"] + .10)}, *drums[1:]]
        elif self.arrangement_mode == "push":
            brightness = min(1., brightness + .12)
        return {**beat, "brightness": brightness, "notes": drums, "music": {**music, "notes": [
            note for note in music["notes"] if note["track"] in voices]}}
