"""Continuous beat clock driven by confirmed running impacts."""

from dataclasses import replace

from .continuous import PARAMETERS, RUNNING_VERSION, ProgressiveGuide
from .running import running_beat

PARAMETERS = replace(PARAMETERS, coverage=.70)


class RunningContinuousGuide(ProgressiveGuide):
    version = RUNNING_VERSION
    fit = replace(ProgressiveGuide.fit, min_period_s=60 / 210, max_period_s=60 / 110)
    sources = {"step"}

    def __init__(self, style, **options):
        options.setdefault("sport", "running")
        super().__init__(parameters=PARAMETERS, **options)
        self.style = style

    def snapshot(self):
        result = super().snapshot()
        if result["visual"] is not None:
            result["visual"]["cadence"] = self.cadence_spm
        return result

    def arrange(self, beat, notes, music):
        drums, song, _ = running_beat(beat["target_s"], 60 / beat["drum_bpm"],
                                      beat["bar"] - 1, beat["beat"] - 1, self.style)
        primary = notes[0]
        if self.style == "steps":
            primary = drums[0]
            drums = []
        arranged = super().arrange(beat, [primary, *(note for note in drums if note["track"] != "kick")], song)
        arranged.pop("jump_spm")
        arranged["step_spm"] = self.cadence_spm
        return arranged
