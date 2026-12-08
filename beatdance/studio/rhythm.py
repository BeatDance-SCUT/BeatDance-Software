"""Causal music arrangement from the accepted IMU sample stream."""

from collections import deque
from dataclasses import asdict, dataclass
from math import hypot
from statistics import median

import numpy as np

from ..counting import AXES, new_counter
from ..waveform import MAX_PERIOD, MIN_PERIOD
from .continuous import ContinuousGuide, PARAMETERS as CONTINUOUS_PARAMETERS, VERSION as CONTINUOUS_VERSION
from .guidance import MODE, PARAMETERS, VERSION as GUIDE_VERSION, PersonalGuide, guide_orchestration
from .song import SONG, pitched_beat


PRESET = "minimal-duo-v1"
FIXED_BPM = 120
FIXED_BRIGHTNESS = 0.5
GYRO_ANCHORS = (100, 300)
SCHEDULE_AHEAD = 0.10
MIN_LEAD = 0.04
MAX_DURATION = 3600
TAIL = 0.22
EPSILON = 1e-9
PHASE_LIMIT = 0.09
GUARD_WINDOW = 0.12
GUARD_ACCEL_RANGE = 0.12
GUARD_GYRO = 45


@dataclass(frozen=True)
class MotionSample:
    segment: int
    device_s: float
    axes: tuple[float, ...]


def samples_from_frame(frame):
    """Adapt either saved CSV format after recordings.normalize_frame."""
    for segment, time, *axes in frame[["segment", "time", *AXES]].itertuples(index=False, name=None):
        yield MotionSample(int(segment), float(time), tuple(map(float, axes)))


class BeatClock:
    """One arrangement's musical phase and precommitted drum and pitch events."""

    def __init__(self, fixed_period=None, fixed_brightness=None, *, phase_limit=PHASE_LIMIT):
        self.fixed_period = fixed_period
        self.fixed_brightness = fixed_brightness
        self.phase_limit = phase_limit
        self.beats = []
        self.missed = []
        self.held = []
        self.bar = 0
        self.stop()

    def stop(self, cutoff=None):
        if (cutoff is not None and self.beats and self.beats[-1]["target_s"] >= cutoff
                and self.beats[-1]["cancelled_s"] is None):
            self.beats[-1]["cancelled_s"] = cutoff
        if cutoff is not None:
            # A beat already in flight can contain an eighth note after the
            # lock is lost. Keep the plan and record the playback boundary.
            for beat in reversed(self.beats):
                if beat["target_s"] < cutoff - MAX_PERIOD:
                    break
                music = beat["music"]
                if (beat["cancelled_s"] is None and "cutoff_s" not in music
                        and any(note["end_s"] > cutoff for note in music["notes"])):
                    music["cutoff_s"] = cutoff
        self.phrase_bar = -1
        self.target = None
        self.last_target = None
        self.beat = 0

    def follow(self, phase, period, now):
        if self.target is not None and self.fixed_period is not None:
            return
        period = self.fixed_period or period
        after = now + MIN_LEAD
        if self.last_target is not None:
            after = max(after, self.last_target + period * 0.72)
        # A confirmation arriving after its deadline can only influence future beats.
        target = phase + period
        while target < after:
            target += period
        if self.target is None:
            self.target = target
        else:
            correction = float(np.clip(target - self.target, -self.phase_limit, self.phase_limit))
            self.target = max(after, self.target + correction)

    def schedule(self, now, span, period, gyro, brightness, *, hold=False):
        if self.target is None or self.target > now + SCHEDULE_AHEAD:
            return
        beat_period = self.fixed_period or period
        if hold and self.fixed_period is None:
            if not self.held or self.held[-1]["target_s"] != self.target:
                self.held.append({"span": span, "target_s": self.target, "noticed_s": now})
            return
        if self.target < now + MIN_LEAD - EPSILON:
            # Sparse packets may miss the window. Never insert late notes.
            while self.target < now + MIN_LEAD - EPSILON:
                self.missed.append({"span": span, "target_s": self.target, "noticed_s": now})
                self.target += beat_period
            return
        if self.beat == 0:
            self.bar += 1
            self.phrase_bar += 1
        level = brightness if self.fixed_brightness is None else self.fixed_brightness
        self.beats.append({
            "span": span, "bar": self.bar, "beat": self.beat + 1,
            "target_s": self.target, "decided_s": now, "cancelled_s": None,
            "jump_spm": 60 / period, "drum_bpm": 60 / beat_period,
            "gyro_dps": gyro, "brightness": level,
            "music": pitched_beat(self.phrase_bar, self.beat, self.target, beat_period),
            "notes": [
                {"track": "kick", "velocity": 0.90 if self.beat == 0 else 0.69},
                {"track": "hat", "velocity": 0.56 if self.beat % 2 == 0 else 0.47},
            ],
        })
        self.beat = (self.beat + 1) % 4
        self.last_target = self.target
        self.target += beat_period


class RhythmReplay:
    """Translate packets to a versioned arrangement and an evidence log.

    Timestamped decisions use packets available by that time. The complete
    recording is never used to set a tempo or normalize a control value.
    """

    def __init__(self, *, clock=BeatClock, interval_window=3, guard=False, experiments=False, guidance=False,
                 initial_reference=None, max_duration_s=MAX_DURATION):
        self.counter = new_counter()
        self.max_duration_s = max_duration_s
        self.max_gap = self.counter.landings.config.max_gap_s
        self.clocks = {
            "motion": clock(),
            "fixed-tempo": clock(fixed_period=60 / FIXED_BPM),
            "fixed-tone": clock(fixed_brightness=FIXED_BRIGHTNESS),
        }
        self.guide = PersonalGuide(BeatClock(), initial=initial_reference) if guidance else None
        self.guard = guard
        self.guard_samples = deque()
        self.experiments = experiments
        self.cycles = []
        self.states = []
        self.confirmations = []
        self.spans = []
        self.previous = None
        self.now = 0.0
        self.offset = 0.0
        self.intervals = deque(maxlen=interval_window)
        self.gyro_samples = deque()
        self.state = None
        self.crossing = None
        self.quiet_since = None
        self.quiet_motion = False
        self.period = None
        self.gyro = None
        self.finished = False

    def transition(self, state, time, reason):
        if state != self.state or reason != self.states[-1]["reason"]:
            self.states.append({"at_s": time, "state": state, "reason": reason})
            self.state = state

    def reset_pulse(self, time, state, reason):
        for clock in self.clocks.values():
            if self.experiments:
                clock.interrupt(time, reason)
            clock.stop(time)
        self.intervals.clear()
        self.crossing = self.period = self.gyro = self.quiet_since = None
        self.transition(state, time, reason)

    def open_span(self, sample, time, reason):
        self.gyro_samples.clear()
        self.guard_samples.clear()
        self.spans.append({
            "id": len(self.spans), "segment": sample.segment, "reason": reason,
            "start_s": time, "end_s": time, "device_start_s": sample.device_s,
            "samples": 0, "rate_hz": None,
        })
        self.transition("seeking", time, reason)

    def advance_time(self, sample):
        if self.previous is None:
            self.offset = -sample.device_s
            self.transition("waiting", 0.0, "start")
            self.open_span(sample, 0.0, "start")
        elif sample.segment != self.previous.segment:
            boundary = self.now + self.max_gap
            if self.guide:
                self.guide.stop(boundary, "restart")
            self.reset_pulse(boundary, "lost", "restart")
            self.offset = boundary - sample.device_s
            self.open_span(sample, boundary, "restart")
        elif sample.device_s - self.previous.device_s > self.max_gap + EPSILON:
            if self.guide:
                self.guide.stop(self.now + self.max_gap, "gap")
            self.reset_pulse(self.now + self.max_gap, "lost", "gap")
            self.open_span(sample, sample.device_s + self.offset, "gap")
        return sample.device_s + self.offset

    def log_confirmations(self, events, *, delayed=False, settled=False):
        for event in events:
            span = self.spans[event.span]
            offset = span["start_s"] - span["device_start_s"]
            self.confirmations.append({
                **asdict(event), "estimated_s": event.time_s + offset,
                "available_s": self.now,
            })
            if self.guide:
                self.guide.observe(self.confirmations[-1], self.now, current=event.span == self.spans[-1]["id"],
                                   batch=len(events) > 1, delayed=delayed, settled=settled)

    def observe_crossing(self, time, period, confirmed):
        if self.crossing is None:
            self.crossing = time
            return
        interval = time - self.crossing
        if interval < max(MIN_PERIOD * 0.9, period * 0.65):
            return
        if interval > MAX_PERIOD * 1.1 or abs(interval - period) > period * 0.28:
            self.reset_pulse(self.now, "seeking", "uncertain_period")
            self.crossing = time
            return
        self.intervals.append(interval)
        completed_cycle = [value for stamp, value in self.gyro_samples if self.crossing <= stamp < time]
        self.crossing = time
        if len(self.intervals) < 2:
            return
        self.period = median([*self.intervals, period])
        if len(completed_cycle) >= 3:
            self.gyro = float(np.percentile(completed_cycle, 85))
            if self.experiments:
                self.cycles.append({"at_s": self.now, "gyro_dps": self.gyro})
        self.transition("locked", self.now, "periodic_motion")
        # Corroborate a fresh waveform crossing with a nearby landing estimate.
        nearby = [event.time_s + self.offset for event in confirmed
                  if event.span == self.spans[-1]["id"] and abs(event.time_s + self.offset - time) <= 0.08]
        phase = (time + min(nearby, key=lambda estimate: abs(estimate - time))) / 2 if nearby else time
        for clock in self.clocks.values():
            clock.follow(phase, self.period, self.now)

    def missing_motion_evidence(self, axes, gyro):
        self.guard_samples.append((self.now, hypot(*axes[:3]), gyro))
        while self.guard_samples[0][0] < self.now - GUARD_WINDOW:
            self.guard_samples.popleft()
        _, acceleration, rotation = zip(*self.guard_samples)
        return max(acceleration) - min(acceleration) < GUARD_ACCEL_RANGE and max(rotation) < GUARD_GYRO

    def push(self, sample, *, delayed=False):
        if self.finished:
            raise RuntimeError("cannot push a finished replay")
        self.now = self.advance_time(sample)
        if self.max_duration_s is not None and self.now > self.max_duration_s:
            raise ValueError(f"支持 {self.max_duration_s / 60:g} 分钟以内的记录（含断流休止）。")
        self.previous = sample
        span = self.spans[-1]
        span["end_s"] = self.now
        span["samples"] += 1
        confirmed = self.counter.push(sample.device_s, *sample.axes, segment=sample.segment)
        self.log_confirmations(confirmed, delayed=delayed)
        if self.experiments:
            fresh = any(event.span == span["id"] and event.source == "waveform"
                        and 0 <= self.now - (event.time_s + self.offset) <= 0.14 for event in confirmed)
            for clock in self.clocks.values():
                clock.tick(self.now, span["id"], fresh, allow_pickup=len(self.intervals) < 2)
        gyro = hypot(*sample.axes[3:])
        self.gyro_samples.append((self.now, gyro))
        missing_evidence = (self.guard or self.guide is not None) and self.missing_motion_evidence(sample.axes, gyro)
        self.quiet_motion = missing_evidence
        while self.gyro_samples[0][0] < self.now - 2 * MAX_PERIOD:
            self.gyro_samples.popleft()
        for hop in self.counter.last_hops:
            if hop.period_s is None:
                if self.quiet_since is None:
                    self.quiet_since = self.now
                continue
            self.quiet_since = None
            if hop.event_s is not None:
                if self.state == "lost":
                    self.transition("seeking", self.now, "motion_returned")
                self.observe_crossing(hop.event_s + self.offset, hop.period_s, confirmed)
        low, high = GYRO_ANCHORS
        brightness = FIXED_BRIGHTNESS if self.gyro is None else float(np.clip((self.gyro - low) / (high - low), 0, 1))
        if self.guide:
            self.guide.tick(self.now, span["id"], self.gyro, brightness, quiet=missing_evidence, delayed=delayed)
        if self.state == "locked":
            quiet = self.quiet_since is not None and self.now - self.quiet_since >= self.max_gap
            overdue = self.now - self.crossing > self.period * 1.45
            if quiet or overdue:
                self.reset_pulse(self.now, "lost", "motion_stopped")
                return
            for clock in self.clocks.values():
                hold = (self.guard and clock.target is not None and
                        (missing_evidence or clock.target > self.crossing + self.period * 1.25))
                clock.schedule(self.now, span["id"], self.period, self.gyro, brightness, hold=hold)

    def finish(self):
        if self.previous is None:
            raise ValueError("只有表头，没有样本。")
        if not self.finished:
            self.log_confirmations(self.counter.finish(), settled=True)
            if self.guide:
                self.guide.stop(self.now, "end_of_recording")
            self.reset_pulse(self.now, "ended", "end_of_recording")
            for span in self.spans:
                elapsed = span["end_s"] - span["start_s"]
                if elapsed > 0:
                    span["rate_hz"] = (span["samples"] - 1) / elapsed
            self.finished = True
        return {
            "schema_version": 1, "preset": PRESET, "song": SONG, "duration_s": self.now + TAIL,
            "fixed_bpm": FIXED_BPM, "fixed_brightness": FIXED_BRIGHTNESS, "gyro_anchors_dps": GYRO_ANCHORS,
            "spans": self.spans, "states": self.states, "confirmations": self.confirmations,
            "variants": {name: clock.beats for name, clock in self.clocks.items()},
            "missed": {name: clock.missed for name, clock in self.clocks.items()},
        }


def arrange(samples, **options):
    replay = RhythmReplay(**options)
    for sample in samples:
        replay.push(sample)
    result = replay.finish()
    if replay.experiments:
        result["completed_cycles"] = replay.cycles
        result["cues"] = {name: clock.cues for name, clock in replay.clocks.items()}
    if replay.guard:
        result["held"] = {name: clock.held for name, clock in replay.clocks.items()}
    if replay.guide:
        guide = replay.guide
        result["variants"][MODE] = [guide_orchestration(beat) for beat in guide.clock.beats]
        result["missed"][MODE] = guide.clock.missed
        result["guidance"] = {"version": GUIDE_VERSION, "parameters": asdict(PARAMETERS), "initial": guide.initial,
                              "actions": guide.actions, "decisions": guide.decisions,
                              "clock": {"timeline": "device_elapsed", "acknowledgements": "unknown"}}
    return result


def arrange_continuous(samples):
    """Replay the detector and both score clocks on one recording timeline."""
    replay = RhythmReplay(guard=True)
    adaptive, fixed = ContinuousGuide(), ContinuousGuide(adaptive=False)
    scores = {MODE: [], "fixed-tempo": []}
    missed = {MODE: [], "fixed-tempo": []}
    clocks = {MODE: adaptive, "fixed-tempo": fixed}
    actions = []
    tick = 0
    gyro, brightness = None, FIXED_BRIGHTNESS

    def advance(until):
        nonlocal tick
        while tick / 40 <= until + EPSILON:
            now = tick / 40
            for mode, clock in clocks.items():
                for beat, late in clock.tick(now, gyro=gyro, brightness=brightness):
                    (missed if late else scores)[mode].append({**beat, "span": 0})
            tick += 1

    for sample in samples:
        previous = replay.previous
        old = replay.now
        before = len(replay.confirmations)
        replay.push(sample)
        now = replay.now
        if previous is not None and len(replay.spans) > 1 and replay.spans[-1]["samples"] == 1:
            boundary = min(now, old + replay.max_gap)
            advance(boundary - EPSILON * 2)
            reason = "device_restart" if sample.segment != previous.segment else "signal_gap"
            for clock in clocks.values():
                clock.break_motion(boundary, reason)
        advance(now - EPSILON * 2)
        rows = replay.confirmations[before:]
        for event in rows:
            eligible = len(rows) == 1 and event["span"] == replay.spans[-1]["id"]
            action = adaptive.observe(event, now, eligible=eligible)
            fixed.observe(event, now, eligible=eligible)
            actions.append({**event, **action})
        for clock in clocks.values():
            if clock.activity in {"signal_gap", "device_restart"}:
                clock.set_activity(now, "receiving")
            clock.motion_tick(now, quiet=replay.quiet_motion)
        if replay.gyro is not None and adaptive.activity == "moving":
            gyro = replay.gyro
            low, high = GYRO_ANCHORS
            brightness = float(np.clip((gyro - low) / (high - low), 0, 1))
        advance(now)
    result = replay.finish()
    for mode, beats in scores.items():
        for beat in reversed(beats):
            if beat["target_s"] >= replay.now:
                beat["cancelled_s"] = replay.now
            elif beat["target_s"] + 60 / beat["drum_bpm"] > replay.now:
                beat["cutoff_s"] = replay.now
                beat["music"]["cutoff_s"] = replay.now
                break
            else:
                break
        result["variants"][mode] = beats
        result["missed"][mode] = missed[mode]
    result["guidance"] = {"version": CONTINUOUS_VERSION, "parameters": asdict(CONTINUOUS_PARAMETERS),
                          "initial": adaptive.initial, "actions": actions, "decisions": adaptive.decisions,
                          "clock": {"timeline": "recording_elapsed", "acknowledgements": "unknown"}}
    return result
