"""Fixed-tempo local drum playback driven by confirmed jump events."""

from collections import deque
from dataclasses import dataclass
from itertools import pairwise
from math import exp, floor, pi, sin
from pathlib import Path
from statistics import median
from struct import pack
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread
from time import monotonic
import wave

from .waveform import MAX_PERIOD, MIN_PERIOD


CALIBRATION_JUMPS = 10
INTERVAL_TOLERANCE = 0.15
CHALLENGE_BPM = 10
_AUDIO_OUTPUT = Lock()  # winsound playback is shared by all captures in this process.


@dataclass(frozen=True)
class BeatPlan:
    natural_bpm: float
    target_bpm: float
    first_beat: float  # Host monotonic time
    natural_period: float


class JumpGuidance:
    def __init__(self, mode):
        self.mode = mode
        self.plan = None
        self.status = "calibrating"
        self.error = None
        self._span = None
        self._times = deque(maxlen=CALIBRATION_JUMPS)
        self._stop = Event()
        self._worker = None

    def observe(self, events, span, device_time, received_at):
        if self.plan is not None:
            return
        if span != self._span:
            self._span = span
            self._times.clear()
        for event in events:
            if event.span != span:
                continue
            if self._times and not MIN_PERIOD <= event.time_s - self._times[-1] <= MAX_PERIOD:
                self._times.clear()
            self._times.append(event.time_s)
        if self._times and device_time - self._times[-1] > MAX_PERIOD * 1.5:
            self._times.clear()
        if len(self._times) < CALIBRATION_JUMPS:
            return
        intervals = [right - left for left, right in pairwise(self._times)]
        period = median(intervals)
        if any(abs(interval - period) > INTERVAL_TOLERANCE * period for interval in intervals):
            return
        if device_time - self._times[-1] > period * 1.5:
            return

        natural_bpm = 60 / period
        target_bpm = natural_bpm + (CHALLENGE_BPM if self.mode == "challenge" else 0)
        first_beat = received_at + (self._times[-1] + period - device_time)
        self.plan = BeatPlan(natural_bpm, target_bpm, first_beat, period)
        self.status = "scheduled"
        self._worker = Thread(target=self._play, args=(self.plan,), name="beatdance-drum", daemon=True)
        self._worker.start()

    def snapshot(self):
        plan = self.plan
        return {
            "guidance_mode": self.mode,
            "guidance_status": self.status,
            "guidance_jumps": len(self._times),
            "natural_bpm": plan.natural_bpm if plan else None,
            "target_bpm": plan.target_bpm if plan else None,
            "guidance_error": self.error,
        }

    def stop(self):
        self._stop.set()
        if self._worker is not None:
            self._worker.join()
        if self.status != "error":
            self.status = "stopped"

    def _play(self, plan):
        try:
            import winsound

            with TemporaryDirectory(prefix="beatdance-drum-") as directory:
                cue = Path(directory) / "drum.wav"
                write_drum_loop(cue, plan.target_bpm)
                first = plan.first_beat
                now = monotonic()
                if first < now:
                    skipped = floor((now - first) / plan.natural_period) + 1
                    first += skipped * plan.natural_period
                if self._stop.wait(max(0, first - monotonic())):
                    return
                if not _AUDIO_OUTPUT.acquire(blocking=False):
                    raise RuntimeError("The audio output is already playing another capture.")
                try:
                    if self._stop.is_set():
                        return
                    winsound.PlaySound(str(cue), winsound.SND_FILENAME | winsound.SND_ASYNC |
                                       winsound.SND_LOOP | winsound.SND_NODEFAULT)
                    self.status = "playing"
                    try:
                        self._stop.wait()
                    finally:
                        winsound.PlaySound(None, 0)
                finally:
                    _AUDIO_OUTPUT.release()
        except (ImportError, OSError, RuntimeError) as exc:
            self.error = str(exc)
            self.status = "error"


def write_drum_loop(path, bpm):
    rate = 44100
    frames = round(rate * 60 / bpm)
    hit_frames = min(frames, round(rate * 0.11))
    samples = bytearray()
    for index in range(hit_frames):
        t = index / rate
        envelope = min(1, t / 0.002, (hit_frames - 1 - index) / (rate * 0.008))
        phase = 2 * pi * (76 * t + 110 * 0.028 * (1 - exp(-t / 0.028)))
        drum = 0.76 * exp(-28 * t) * sin(phase) + 0.18 * exp(-125 * t) * sin(2 * pi * 1300 * t)
        samples.extend(pack("<h", round(32767 * envelope * drum)))
    samples.extend(bytes(2 * (frames - hit_frames)))
    with wave.open(str(path), "wb") as output:
        output.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        output.writeframes(samples)
