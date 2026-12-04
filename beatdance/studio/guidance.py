"""Causal personal rope guidance, independent of the detector and audio transport."""

from collections import deque
from dataclasses import dataclass
from statistics import median


VERSION = "rope-guide-v1"
MODE = "personal-guide"


def guide_orchestration(beat, pattern=None):
    """Keep the downbeat audible while opening layers over the first bars."""
    bar = beat["phrase_bar"]
    accent = beat["accent"]
    pattern = beat["notes"] if pattern is None else pattern
    kick = max((note["velocity"] for note in pattern if note["track"] == "kick"
                and not note.get("offset_beats")), default=.70)
    notes = [{"track": "kick", "velocity": max(.93, kick) if accent else max(.70, kick)}]
    if bar or not accent:
        notes.extend(note for note in pattern if note["track"] != "kick"
                     and (not accent and bar >= 2 or note["track"] == "hat" and not note.get("offset_beats")))
    music = beat["music"]
    pitched = [note for note in music["notes"] if note["track"] == "bass"
               or not accent and (bar >= 2 or bar == 1 and note["track"] == "harmony")]
    return {**beat, "notes": notes, "music": {**music, "notes": pitched}}


@dataclass(frozen=True)
class GuideParameters:
    initial_actions: int = 10
    reentry_actions: int = 5
    window: int = 9
    min_period_s: float = .28
    max_period_s: float = .82
    fresh_s: float = .23
    initial_spread: float = .065
    change_spread: float = .055
    change_enter: float = .062
    change_exit: float = .018
    change_actions: int = 5
    speed_step: float = .024
    phase_enter_s: float = .045
    phase_step_s: float = .012
    large_phase_s: float = .090
    large_phase_step_s: float = .024
    phase_actions: int = 3
    stop_periods: float = 2.35
    quiet_s: float = .22
    cue_cooldown_s: float = 5.0


PARAMETERS = GuideParameters()


def center_spread(values):
    if not values:
        return None, None
    center = median(values)
    return center, median(abs(value - center) for value in values)


def signed_phase(time, anchor, period):
    return (time - anchor + period / 2) % period - period / 2


class PersonalGuide:
    def __init__(self, clock, *, parameters=PARAMETERS, initial=None):
        self.clock = clock
        self.p = parameters
        self.initial = initial
        self.actions = []
        self.decisions = []
        self.section = -1
        self.next_number = 1
        self.cue_until = self.last_cue = float("-inf")
        self.reset(0.)

    def reset(self, now):
        self.section += 1
        self.since = now
        self.last_action = self.quiet_since = None
        self.period = self.spread = self.output = self.goal = None
        self.last_reason = "listening"
        self.cue_until = float("-inf")
        self.intervals = deque(maxlen=self.p.window)
        self.phase_errors = deque(maxlen=self.p.phase_actions)
        self.shift_evidence = deque(maxlen=self.p.change_actions)

    def snapshot(self):
        return {"section": self.section, "reason": self.last_reason, "initial": self.initial,
                "motion_period_s": self.period, "spread_s": self.spread,
                "output_period_s": self.output, "target_period_s": self.goal or self.output,
                "next_s": self.clock.target, "evidence": len(self.intervals)}

    def decision(self, now, reason, **evidence):
        self.last_reason = reason
        self.decisions.append({**self.snapshot(), "at_s": now, "next_number": self.next_number, **evidence})

    def stop(self, now, reason):
        if self.output is not None or self.last_action is not None:
            self.clock.stop(now)
            if self.clock.beats and self.clock.beats[-1]["target_s"] <= now:
                last = self.clock.beats[-1]
                if now - last["target_s"] < .22:
                    last["cutoff_s"] = now
            self.decision(now, reason)
            self.reset(now)
        self.last_reason = reason

    def observe(self, event, now, *, current=True, batch=False, delayed=False, settled=False):
        time = event["estimated_s"]
        fresh = (current and not (batch or delayed or settled) and event["source"] in {"waveform", "startup_landing"}
                 and -.001 <= now - time <= self.p.fresh_s)
        usable = fresh and time >= self.since
        interval = time - self.last_action if usable and self.last_action is not None else None
        valid = interval is not None and self.p.min_period_s <= interval <= self.p.max_period_s
        quality = "fresh" if fresh else "batch" if batch else "late" if current else "previous_section"
        phase = None
        if usable and (interval is None or interval >= self.p.min_period_s):
            self.last_action = time
            if valid:
                self.intervals.append(interval)
            else:
                self.intervals.clear()
            self.period, self.spread = center_spread(self.intervals)
            if self.output is not None:
                phase = signed_phase(time, self.clock.target, self.output)
                self.adjust(now, interval if valid else None, phase)
            elif fresh:
                self.acquire(now, time)
        self.actions.append({**event, **self.snapshot(), "interval_s": interval, "phase_error_s": phase,
                             "phase_anchor_s": self.last_action,
                             "quality": quality, "eligible": usable, "valid_interval": valid,
                             "confidence": self.confidence() if usable else 0.0})

    def confidence(self):
        if self.period is None:
            return 0.0
        return min(1., len(self.intervals) / (self.p.initial_actions - 1)) * max(
            0., 1 - self.spread / (self.period * .20))

    def acquire(self, now, time):
        needed = (self.p.reentry_actions if self.initial else self.p.initial_actions) - 1
        if len(self.intervals) < needed or self.spread > self.period * self.p.initial_spread:
            return
        reentry = self.initial is not None
        if not reentry:
            self.initial = {"period_s": self.period, "spread_s": self.spread, "intervals": len(self.intervals),
                            "at_s": now, "section": self.section}
        self.output = self.period
        self.clock.follow(time, self.period, now)
        self.decision(now, "reentry" if reentry else "entry", anchor_s=time, confidence=self.confidence())

    def adjust(self, now, interval, phase):
        p = self.p
        if interval is None:
            self.shift_evidence.clear()
            self.phase_errors.clear()
            self.decision(now, "hold_missing", phase_error_s=phase)
            return
        self.shift_evidence.append(interval)
        error = interval - self.output
        if self.goal is None and len(self.shift_evidence) == p.change_actions:
            center, spread = center_spread(self.shift_evidence)
            sustained = all((value - self.output) * (center - self.output) > 0
                            and abs(value - self.output) >= self.output * p.change_enter
                            for value in self.shift_evidence)
            if sustained and spread <= center * p.change_spread:
                self.goal = center
                self.decision(now, "change_start", intervals_s=list(self.shift_evidence), phase_error_s=phase)
                return
        if self.goal is not None or abs(error) <= self.output * p.change_enter:
            if self.phase_errors:
                # Compare neighboring errors around the same point on the phase circle.
                phase = self.phase_errors[-1] + signed_phase(phase, self.phase_errors[-1], self.output)
            self.phase_errors.append(phase)
        else:
            self.phase_errors.clear()
        if len(self.phase_errors) == p.phase_actions and (min(self.phase_errors) >= p.phase_enter_s
                                                         or max(self.phase_errors) <= -p.phase_enter_s):
            error_s = signed_phase(median(self.phase_errors), 0, self.output)
            limit = p.large_phase_step_s if abs(error_s) >= p.large_phase_s else p.phase_step_s
            correction = max(-limit, min(limit, error_s))
            lower = now + .04
            if self.clock.last_target is not None:
                lower = max(lower, self.clock.last_target + self.output * .72)
            updated = max(lower, self.clock.target + correction)
            if 1e-9 < abs(updated - self.clock.target) <= limit + 1e-9:
                correction = updated - self.clock.target
                self.clock.target = updated
                self.phase_errors = deque((value - correction for value in self.phase_errors), maxlen=p.phase_actions)
                self.decision(now, "phase", correction_s=correction, phase_error_s=phase)
                return
        if self.goal is not None:
            return
        if abs(phase) >= p.phase_enter_s or abs(error) > self.output * p.change_enter:
            self.decision(now, "hold_variation", interval_s=interval, phase_error_s=phase)
            if now - self.last_cue >= p.cue_cooldown_s and len(self.shift_evidence) >= 3:
                recent = list(self.shift_evidence)[-3:]
                _, spread = center_spread(recent)
                if spread > self.output * p.change_spread:
                    self.last_cue, self.cue_until = now, now + self.output * 2
                    self.decision(now, "accent", intervals_s=recent, phase_error_s=phase)
        else:
            self.last_reason = "steady"

    def tick(self, now, span, gyro, brightness, *, quiet=False, delayed=False):
        if quiet:
            if self.quiet_since is None:
                self.quiet_since = now
        else:
            self.quiet_since = None
        if self.output is None:
            if self.last_action is not None and now - self.last_action > self.p.stop_periods * self.p.max_period_s:
                self.reset(now)
            return
        if (now - self.last_action > self.output * self.p.stop_periods
                or self.quiet_since is not None and now - self.quiet_since >= self.p.quiet_s):
            self.stop(now, "motion_stopped")
            return
        # A delayed transport cannot commit sound against its historical device clock.
        if delayed:
            return
        before = len(self.clock.beats)
        missed = len(self.clock.missed)
        self.clock.schedule(now, span, self.output, gyro, brightness)
        for item in self.clock.missed[missed:]:
            item.update(number=self.next_number, section=self.section)
            self.next_number += 1
        if len(self.clock.beats) == before:
            return
        beat = self.clock.beats[-1]
        beat.update(number=self.next_number, section=self.section, guide_reason=self.last_reason,
                    accent=now < self.cue_until, phrase_bar=self.clock.phrase_bar,
                    jump_spm=60 / self.period if self.period else None)
        self.next_number += 1
        if self.goal is not None:
            difference = self.goal - self.output
            step = self.output * self.p.speed_step
            change = max(-step, min(step, difference))
            self.output += change
            self.clock.target += change
            if abs(difference) <= step or abs(self.goal - self.output) <= self.output * self.p.change_exit:
                goal, self.goal = self.goal, None
                self.shift_evidence.clear()
                self.decision(now, "change_settled", accepted_period_s=goal, correction_s=change)
            else:
                self.decision(now, "change_step", correction_s=change)
