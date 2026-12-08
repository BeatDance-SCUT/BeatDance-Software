"""Offline arrangements driven by individual running steps."""

from functools import partial
from itertools import pairwise
from statistics import median

from ..running_rhythm import RunningRhythmCounter
from ..running_steps import MAX_GAP_SECONDS, MAX_STEP_PERIOD, MIN_STEP_PERIOD, RunningCounter
from .experiments import drum
from .rhythm import BeatClock, EPSILON, FIXED_BRIGHTNESS, MAX_DURATION, MIN_LEAD, SCHEDULE_AHEAD, TAIL


RUN_DISTANCE_PRESETS = (400, 800, 1000)
RUN_DURATION_PRESETS = (120, 180, 300, 600, 1200)
MIN_RUN_DURATION = 60
DEFAULT_PACE_S_PER_M = 0.36


def estimate_running_duration(distance_m, pace_s_per_m):
    return min(MAX_DURATION, max(MIN_RUN_DURATION, round(distance_m * pace_s_per_m)))


def resolve_running_target(target, duration_s=None, distance_m=None, *, pace_s_per_m=DEFAULT_PACE_S_PER_M):
    if not isinstance(target, str):
        raise ValueError("请选择自由跑或定目标跑。")
    if target == "free":
        if duration_s is not None or distance_m is not None:
            raise ValueError("自由跑无需设置时长或距离。")
        return {"mode": "free", "plan_known": False, "duration_s": None, "distance_m": None,
                "estimated_duration_s": None}
    legacy_distance = {f"{distance}m": distance for distance in RUN_DISTANCE_PRESETS}
    legacy_duration = {f"{duration // 60}min": duration for duration in RUN_DURATION_PRESETS}
    if target in legacy_distance:
        distance_m = legacy_distance[target] if distance_m is None else distance_m
        if distance_m != legacy_distance[target]:
            raise ValueError("请选择同一个跑步距离。")
    elif target in legacy_duration:
        duration_s = legacy_duration[target] if duration_s is None else duration_s
    elif target != "planned":
        raise ValueError("请选择自由跑或定目标跑。")
    if distance_m is not None and (type(distance_m) is not int or distance_m not in RUN_DISTANCE_PRESETS):
        raise ValueError("请选择 400、800 或 1000 米。")
    estimated = estimate_running_duration(distance_m, pace_s_per_m) if distance_m is not None else None
    duration_s = estimated if duration_s is None else duration_s
    if type(duration_s) is not int or not MIN_RUN_DURATION <= duration_s <= MAX_DURATION:
        raise ValueError("跑步目标时长须在 1 至 60 分钟之间。")
    return {"mode": "planned", "plan_known": True, "duration_s": duration_s, "distance_m": distance_m,
            "estimated_duration_s": estimated}
from .song import PHRASE, SONG, pitched_note


class RunningLiveReplay:
    """Confirm impacts causally, then schedule at most one future beat per impact."""

    max_gap = MAX_GAP_SECONDS

    def __init__(self, style, *, schedule=True):
        self.style = style
        self.schedule = schedule
        self.counter = RunningRhythmCounter()
        self.clocks = {"motion": BeatClock()}
        self.previous = None
        self.states = []
        self.confirmations = []
        self.state = "seeking"
        self.period = self.target = self.last_step = None
        self.last_target = None
        self.index = 0

    def transition(self, state, reason):
        if state != self.state:
            self.state = state
            self.states.append({"state": state, "reason": reason})

    def push(self, sample):
        if self.previous is None:
            self.offset = sample.device_s
        self.previous = sample
        now = sample.device_s - self.offset
        update = self.counter.push(sample.device_s, *sample.axes, segment=sample.segment)
        for step in update.steps:
            self.confirmations.append({"type": "step", "estimated_s": step - self.offset, "available_s": now})
        for turn in update.arm_turns[len(update.arm_turns) - update.arm_cycles:]:
            self.confirmations.append({"type": "arm", "estimated_s": turn - self.offset, "available_s": now})
        self.swing_rate = update.swings_per_min
        if not self.schedule:
            return
        if update.steps and update.steps_per_min:
            self.last_step = update.steps[-1] - self.offset
            self.period = 60 / update.steps_per_min
            self.target = self.last_step + self.period
            self.transition("locked", "running_steps")
        if self.last_step is not None and now - self.last_step > MAX_STEP_PERIOD:
            self.target = None
            self.index = 0
            self.transition("lost", "steps_ended")
        if self.target is None or self.target > now + SCHEDULE_AHEAD:
            return
        target, self.target = self.target, None
        clock = self.clocks["motion"]
        if self.last_target is not None and target - self.last_target < MIN_STEP_PERIOD * .8:
            return
        if target < now + MIN_LEAD - EPSILON:
            clock.missed.append({"target_s": target})
            return
        bar, index = divmod(self.index, 4)
        self.last_target = target
        self.index += 1
        drums, music, _ = running_beat(target, self.period, bar, index, self.style)
        clock.beats.append({
            "target_s": target, "bar": bar + 1, "beat": index + 1, "step_spm": 60 / self.period,
            "drum_bpm": 60 / self.period, "brightness": FIXED_BRIGHTNESS, "gyro_dps": None,
            "notes": drums, "music": music, "cancelled_s": None,
        })


def recorded_steps(samples):
    """Return wrist-IMU impact estimates on the studio playback time axis."""
    counter = RunningCounter()
    spans, steps = [], []
    previous = None
    for sample in samples:
        restart = previous is not None and sample.segment != previous.segment
        gap = previous is not None and sample.device_s - previous.device_s > MAX_GAP_SECONDS + EPSILON
        if previous is None or restart or gap:
            if previous is None:
                offset = -sample.device_s
            elif restart:
                offset = now + MAX_GAP_SECONDS - sample.device_s
            span = {"id": len(spans), "segment": sample.segment, "start_s": sample.device_s + offset,
                    "reason": "start" if previous is None else "restart" if restart else "gap", "samples": 0}
            spans.append(span)
        now = sample.device_s + offset
        if now > MAX_DURATION:
            raise ValueError(f"编曲台支持 {MAX_DURATION // 60} 分钟以内的记录（含断流休止）。")
        span["samples"] += 1
        span["end_s"] = now
        previous = sample
        for step in counter.push(sample.device_s, *sample.axes[:3], sample.segment):
            steps.append({"span": span["id"], "at_s": step + offset, "available_s": now})
    if not spans:
        raise ValueError("只有表头，没有样本。")
    for span in spans:
        duration = span["end_s"] - span["start_s"]
        span["rate_hz"] = (span["samples"] - 1) / duration if duration else None
    return spans, steps


def step_runs(steps):
    run = []
    for step in steps:
        if run and (step["span"] != run[-1]["span"] or step["at_s"] - run[-1]["at_s"] > MAX_STEP_PERIOD):
            if len(run) >= 2:
                yield run
            run = []
        run.append(step)
    if len(run) >= 2:
        yield run


def running_beat(onset, period, bar, index, style):
    chord, root, harmony, line = PHRASE[bar % len(PHRASE)]
    drums, notes = [drum("hat", 0.42)], []
    section = "push" if style == "dnb-switch" and 16 <= bar % 48 < 32 else "cruise"

    def add(track, midi, offset, length, velocity, voice=None):
        notes.append(pitched_note(track, midi, onset, period, offset, length, velocity, voice))

    match style:
        case "steps":
            drums = [drum("wood", 0.45)]
        case "dnb" | "dnb-switch":
            if index in (0, 2):
                drums.append(drum("kick", 0.73 if index == 0 else 0.49, 0 if index == 0 else 0.5))
            if index in (1, 3):
                drums.append(drum("snare", 0.57))
            push = section == "push"
            if push and bar % 8 == 7 and index == 3:
                drums.extend([drum("snare", 0.28, 0.5), drum("hat", 0.27, 0.75)])
            add("bass", root + (0, 0, 7, 12)[index], 0.12, 0.36 if push else 0.72, 0.66,
                "grit" if push else None)
            if index in (0, 2):
                add("melody", line[index][0], 0, 1.64, 0.75)
            if index == 0:
                for midi in harmony:
                    add("harmony", midi, 0.10, 3.5, 0.52)
        case "techno":
            if index in (0, 2):
                drums.append(drum("kick", 0.80))
            else:
                drums.append(drum("rim", 0.33))
            add("bass", root, 0.40, 0.40, 0.72, "pluck")
            if index in (0, 2, 3):
                add("melody", line[0][0] + (0 if index != 3 else -12), 0.1, 0.34, 0.64, "pluck")
            if bar // 8 % 2 and index in (1, 3):
                drums.append(drum("hat", 0.28, 0.5))
        case "rock":
            if index in (0, 2):
                drums.append(drum("kick", 0.78))
            else:
                drums.append(drum("snare", 0.82))
            add("bass", root + (0, 7, 0, 12)[index], 0.03, 0.72, 0.74, "grit")
            if index in (0, 1, 3):
                add("melody", line[index][0] - 12, 0, 0.62, 0.80, "grit")
    return drums, {"chord": chord, "phrase_bar": bar % len(PHRASE), "notes": notes}, section


def arrange_step_grid(spans, steps, style, *, source):
    beats, sections = [], []
    states = [{"at_s": 0, "state": "seeking", "reason": "start"}]
    for run in step_runs(steps):
        span = spans[run[0]["span"]]
        intervals = [later["at_s"] - earlier["at_s"] for earlier, later in pairwise(run)]
        ending = min(span["end_s"] + TAIL, run[-1]["at_s"] + intervals[-1])
        if span["id"] + 1 < len(spans):
            ending = min(ending, spans[span["id"] + 1]["start_s"])
        states.append({"at_s": run[0]["at_s"], "state": "locked", "reason": "running_steps"})
        for i, step in enumerate(run):
            bar, index = divmod(i, 4)
            period = intervals[min(i, len(intervals) - 1)]
            onset = step["at_s"]
            drums, music, section = running_beat(onset, period, bar, index, style)
            if style == "dnb-switch" and index == 0 and bar % 48 in (0, 16, 32):
                sections.append({"at_s": onset, "span": span["id"], "bar": bar + 1, "section": section})
            beats.append({
                "span": span["id"], "bar": bar + 1, "beat": index + 1, "target_s": onset,
                "decided_s": step["available_s"], "cancelled_s": None, "cutoff_s": ending,
                "step_spm": 60 / period, "drum_bpm": 60 / period, "brightness": FIXED_BRIGHTNESS,
                "gyro_dps": None, "notes": drums, "music": {**music, "cutoff_s": ending},
            })
        states.append({"at_s": ending, "state": "lost", "reason": "steps_ended"})
    duration = spans[-1]["end_s"] + TAIL
    states.append({"at_s": duration, "state": "ended", "reason": "end_of_recording"})
    return {"schema_version": 2, "preset": "running-" + style, "song": SONG if style != "steps" else None,
            "duration_s": duration, "spans": spans, "states": states, "sections": sections,
            "step_source": source, "steps": steps, "variants": {"motion": beats}}


def arrange_running(samples, *, style):
    spans, steps = recorded_steps(samples)
    return arrange_step_grid(spans, steps, style, source="wrist_imu_estimated_single_steps")


def running_demo(style):
    period = 60 / 168
    steps = [{"span": 0, "at_s": 0.5 + i * period, "available_s": 0.5 + i * period}
             for i in range(48 * 4)]
    spans = [{"id": 0, "segment": 0, "reason": "start", "start_s": 0,
              "end_s": steps[-1]["at_s"] + period, "rate_hz": None}]
    return arrange_step_grid(spans, steps, style, source="synthetic_168_single_steps_per_minute")


RUNNING_CANDIDATES = {
    "running-steps": ("跑步 · 单步提示基线", partial(arrange_running, style="steps")),
    "running-dnb": ("跑步 · 旋律型 Drum & Bass", partial(arrange_running, style="dnb")),
    "running-dnb-switch": ("跑步 · DnB 巡航／提劲／巡航", partial(arrange_running, style="dnb-switch")),
    "running-techno": ("跑步 · Driving Techno", partial(arrange_running, style="techno")),
    "running-rock": ("跑步 · Big Beat / 电子摇滚", partial(arrange_running, style="rock")),
}
