"""Optional arrangement candidates for the offline studio."""

from functools import partial
from statistics import median

from .rhythm import GUARD_ACCEL_RANGE, GUARD_GYRO, GUARD_WINDOW, BeatClock, MAX_PERIOD, PHASE_LIMIT, arrange
from .song import EXTENDED_PHRASE, PHRASE, ending_pitch, pitched_beat, pitched_note


RELEASE = {"melody": 0.10, "bass": 0.10, "harmony": 0.25}
WRIST_ENTER, WRIST_EXIT = 230, 185


def drum(track, velocity, offset=0):
    return {"track": track, "velocity": velocity, "offset_beats": offset}


class ExperimentClock(BeatClock):
    def __init__(self, *args, lifecycle=False, phrase=PHRASE, **kwargs):
        self.lifecycle = lifecycle
        self.phrase = phrase
        self.cues = []
        self.close_at = self.ending_midi = self.last_period = self.pickup = None
        self.ending = None
        self.opening = "intro"
        self.next_bar = 0
        self.section_start = 0
        super().__init__(*args, **kwargs)

    def interrupt(self, time, reason):
        section = self.beats[self.section_start:]
        self.section_start = len(self.beats)
        for beat in reversed(section):
            if beat["target_s"] < time - 2 * MAX_PERIOD:
                break
            if beat["target_s"] < time:
                beat["cutoff_s"] = time
                beat["music"]["cutoff_s"] = time
                if self.lifecycle:
                    beat["music"]["release_s"] = RELEASE
        if not self.lifecycle:
            return
        if self.pickup and self.pickup["at_s"] >= time and self.pickup["cancelled_s"] is None:
            self.pickup["cancelled_s"] = time
            self.pickup = None
        if reason not in {"motion_stopped", "uncertain_period"}:
            if self.ending and self.ending["at_s"] >= time:
                self.ending["cancelled_s"] = time
            elif self.ending and self.ending["note"]["end_s"] > time:
                self.ending["cutoff_s"] = time
            self.ending = None
            self.reset_phrase()
            return
        played = [beat for beat in section if beat["target_s"] < time]
        if not played:
            return
        if all(beat["section"] == "intro" for beat in played):
            self.reset_phrase()
            return
        music = played[-1]["music"]
        bar = music["phrase_bar"]
        self.next_bar = (bar + 1) % len(self.phrase)
        last = next((note["midi"] for beat in reversed(played) for note in reversed(beat["music"]["notes"])
                     if note["track"] == "melody" and note["start_s"] < time), 72)
        self.ending_midi = ending_pitch(music["chord"], last)
        self.last_period = 60 / played[-1]["drum_bpm"]
        self.opening = "resume"
        self.close_at = time + 4 * self.last_period

    def reset_phrase(self):
        self.close_at = self.ending_midi = self.last_period = self.pickup = None
        self.opening = "intro"
        self.next_bar = 0

    def tick(self, now, span, fresh, *, allow_pickup):
        if not self.lifecycle or self.target is not None:
            return
        if self.close_at is not None:
            if fresh:
                self.close_at = now + 4 * self.last_period
            elif now >= self.close_at:
                self.ending = {
                    "kind": "ending", "span": span, "at_s": now, "cancelled_s": None,
                    "note": pitched_note("melody", self.ending_midi, now, 1, 0, 0.32, 0.46),
                }
                self.cues.append(self.ending)
                self.reset_phrase()
            return
        if fresh and allow_pickup and self.opening == "intro" and self.pickup is None:
            self.pickup = {"kind": "pickup", "span": span, "at_s": now + 0.02,
                           "cancelled_s": None, "drum": drum("wood", 0.34)}
            self.cues.append(self.pickup)

    def follow(self, phase, period, now):
        starting = self.target is None
        super().follow(phase, period, now)
        if self.lifecycle and starting:
            self.close_at = None

    def schedule(self, now, span, period, gyro, brightness, *, hold=False):
        size = len(self.beats)
        super().schedule(now, span, period, gyro, brightness, hold=hold)
        if len(self.beats) == size:
            return
        beat = self.beats[-1]
        index = beat["beat"] - 1
        onset, period = beat["target_s"], 60 / beat["drum_bpm"]
        bar = self.phrase_bar % len(self.phrase)
        if self.lifecycle and self.pickup and self.pickup["cancelled_s"] is None:
            if now <= self.pickup["at_s"] and onset - self.pickup["at_s"] < 0.14:
                self.pickup["cancelled_s"] = now
        intro = self.lifecycle and self.opening == "intro" and self.phrase_bar == 0
        resume = self.lifecycle and self.opening == "resume" and self.phrase_bar == 0 and index == 0
        if self.lifecycle:
            bar = (self.next_bar + self.phrase_bar - (self.opening == "intro")) % len(self.phrase)
        music = pitched_beat(0 if intro else bar, index, onset, period, self.phrase)
        if intro:
            beat["notes"] = [drum("kick", 0.90 if index == 0 else 0.69)]
            if index >= 1:
                beat["notes"].append(drum("hat", 0.4))
            tracks = {"bass"} if index == 0 else {"harmony"} if index == 2 else set()
            music["notes"] = [note for note in music["notes"] if note["track"] in tracks]
        elif resume:
            beat["notes"] = [drum("kick", 0.88)]
            music["notes"] = [note for note in music["notes"] if note["track"] == "bass"]
        music["phrase_bar"] = None if intro else bar
        beat["music"] = music
        beat["section"] = "intro" if intro else "resume" if resume else "theme"


def wrist_layers(beats, cycles, states, enabled):
    """Use completed IMU cycles available before each downbeat decision."""
    active = started = False
    streak = 0
    values = []
    cycle_index = state_index = 0
    for beat in beats:
        while state_index < len(states) and states[state_index]["at_s"] <= beat["decided_s"]:
            state = states[state_index]
            state_index += 1
            if state["state"] != "locked":
                active, started, streak, values = False, False, 0, []
                while cycle_index < len(cycles) and cycles[cycle_index]["at_s"] <= state["at_s"]:
                    cycle_index += 1
        while cycle_index < len(cycles) and cycles[cycle_index]["at_s"] <= beat["decided_s"]:
            values.append(cycles[cycle_index]["gyro_dps"])
            cycle_index += 1
        if beat["beat"] == 1:
            if enabled and started and values:
                level = median(values)
                qualifying = level <= WRIST_EXIT if active else level >= WRIST_ENTER
                streak = streak + 1 if qualifying else 0
                if streak == 2:
                    active, streak = not active, 0
                    beat["wrist_change"] = {"active": active, "gyro_dps": level,
                                            "reason": "sustained_high" if active else "sustained_low"}
            else:
                streak = 0
            started = True
            values = []
        beat["wrist_layer"] = active
        if active and beat["section"] == "theme":
            beat["notes"].append(drum("hat", 0.24, 0.5))


def style_beat(beat, style):
    index = beat["beat"] - 1
    onset, period = beat["target_s"], 60 / beat["drum_bpm"]
    bar = beat["music"]["phrase_bar"]
    _, root, harmony, line = PHRASE[bar % len(PHRASE)]
    drums = beat["notes"]
    notes = beat["music"]["notes"]

    def add(track, midi, offset, length, velocity, voice=None):
        notes.append(pitched_note(track, midi, onset, period, offset, length, velocity, voice))

    match style:
        case "rim" | "rim-fill":
            if index in (1, 3):
                drums.append(drum("rim", 0.44))
            if style == "rim-fill" and bar % 8 == 7 and index == 3:
                drums.append(drum("rim", 0.25, 0.5))
        case "house":
            if index in (1, 3):
                drums.append(drum("clap", 0.44))
            drums.append(drum("hat", 0.31, 0.5))
            notes[:] = [note for note in notes if note["track"] != "bass"]
            add("bass", root if index != 2 else root + 7, 0.18, 0.28, 0.71, "pluck")
        case "funk":
            if index in (1, 3):
                drums.append(drum("rim", 0.57))
            notes[:] = [note for note in notes if note["track"] == "melody"]
            if index in (0, 2):
                add("bass", root if index == 0 else root + 7, 0, 0.49, 0.76, "pluck")
            if index == 3 and bar % 2 == 0:
                next_root = PHRASE[(bar + 1) % len(PHRASE)][1]
                add("bass", next_root, 0.5, 0.47, 0.64, "pluck")
            if index in (1, 3):
                for midi in harmony:
                    add("harmony", midi, 0.18, 0.28, 0.58)
        case "half-time":
            drums[:] = [drum("hat", 0.39)]
            if index in (0, 2):
                drums.append(drum("kick", 0.64 if index == 0 else 0.45))
            if index == 2:
                drums.append(drum("snare", 0.63))
            notes[:] = []
            if index in (0, 2):
                add("melody", line[index][0], 0, 1.68, 0.78)
                add("bass", root if index == 0 else root + 7, 0, 1.52, 0.73)
            if index == 0:
                for midi in harmony:
                    add("harmony", midi, 0.06, 1.55, 0.56)


def arrange_candidate(samples, *, style=None, lifecycle=False, extended=False, wrist=None,
                      phase_limit=PHASE_LIMIT, interval_window=3, guard=False):
    phrase = EXTENDED_PHRASE if extended else PHRASE
    result = arrange(samples, clock=partial(ExperimentClock, lifecycle=lifecycle, phrase=phrase,
                                            phase_limit=phase_limit),
                     interval_window=interval_window, guard=guard, experiments=True)
    cycles = result.pop("completed_cycles")
    for name, beats in result["variants"].items():
        if wrist is not None:
            wrist_layers(beats, cycles, result["states"], enabled=wrist and name != "fixed-tone")
        if style:
            for beat in beats:
                style_beat(beat, style)
    if wrist is not None:
        result["wrist"] = {"cycles": cycles, "enter_dps": WRIST_ENTER, "exit_dps": WRIST_EXIT,
                           "bars_to_switch": 2, "layer_enabled": wrist}
    if extended:
        result["song"] = {**result["song"], "id": "rope-song-v2-16",
                          "progression": [bar[0] for bar in phrase]}
    result["schema_version"] = 2
    result["clock"] = {"phase_limit_s": phase_limit, "interval_window": interval_window,
                       "hold_unconfirmed": guard}
    if guard:
        result["clock"]["motion_evidence"] = {"window_s": GUARD_WINDOW, "acceleration_range_g": GUARD_ACCEL_RANGE,
                                                "rotation_dps": GUARD_GYRO}
    return result


ROPE_CANDIDATES = {
    "rope-start-stop": ("起跳、续跳与收束", partial(arrange_candidate, lifecycle=True)),
    "rope-rim": ("鼓型 · 第 2、4 拍边击", partial(arrange_candidate, style="rim")),
    "rope-rim-fill": ("鼓型 · 边击与句尾鼓花", partial(arrange_candidate, style="rim-fill")),
    "rope-clock-phase": ("跟拍 · 降低单次相位修正", partial(arrange_candidate, phase_limit=0.045)),
    "rope-clock-tempo": ("跟拍 · 缩短周期平滑窗口", partial(arrange_candidate, interval_window=2)),
    "rope-clock-guard": ("跟拍 · 暂缓缺少动作证据的拍点", partial(arrange_candidate, guard=True)),
    "rope-wrist-brightness": ("转腕 · 仅改变踩镲亮度", partial(arrange_candidate, wrist=False)),
    "rope-wrist-layer": ("转腕 · 亮度与反拍加层", partial(arrange_candidate, wrist=True)),
    "rope-phrase-16": ("旋律 · 16 小节变奏", partial(arrange_candidate, extended=True)),
    "rope-phrase-16-resume": ("旋律 · 16 小节变奏与起停", partial(arrange_candidate, lifecycle=True, extended=True)),
    "rope-house": ("跳绳 · House", partial(arrange_candidate, style="house")),
    "rope-funk": ("跳绳 · Funk Pop", partial(arrange_candidate, style="funk")),
    "rope-half-time": ("跳绳 · Half-time Hip-hop", partial(arrange_candidate, style="half-time")),
}
