"""Acceptance of the continuous rope score and its motion evidence."""

from fractions import Fraction
import unittest

from beatdance.studio.continuous import ContinuousGuide
from beatdance.studio.guidance_review import nearest_beats, rejoin


def run(actions, duration=44, *, interruptions=(), adaptive=True):
    guide = ContinuousGuide(adaptive=adaptive)
    beats = []
    observations = {}
    for stamp in actions:
        observations.setdefault(round((stamp + .10) * 100), []).append(stamp)
    breaks = {round(at * 100): reason for at, reason in interruptions}
    for clock in range(round(duration * 100) + 1):
        now = clock / 100
        if clock in breaks:
            guide.break_motion(now, breaks[clock])
        for stamp in observations.get(clock, ()):
            guide.observe({"source": "waveform", "estimated_s": stamp}, now)
        guide.motion_tick(now)
        for beat, late in guide.tick(now):
            assert not late
            beats.append(beat)
    return guide, beats


def grid(begin, end, bpm):
    period = Fraction(60, bpm)
    return [float(begin + k * period) for k in range(1, int((end - begin) / period) + 1)]


class ContinuousTests(unittest.TestCase):
    def test_stop_requires_three_seconds_with_or_without_quiet_samples(self):
        guide, _ = run(grid(0, 10, 120), 10.1)
        guide.motion_tick(12.999)
        self.assertEqual(guide.activity, "moving")
        guide.motion_tick(13.)
        self.assertEqual(guide.activity, "motion_stopped")
        self.assertEqual(guide.cadence_spm, 120)
        self.assertIsNone(guide.motion_period)

        quiet = ContinuousGuide()
        quiet.motion_tick(1., quiet=True)
        quiet.motion_tick(3.999, quiet=True)
        self.assertEqual(quiet.activity, "listening")
        quiet.motion_tick(4., quiet=True)
        self.assertEqual(quiet.activity, "motion_stopped")

    def test_cadence_holds_across_gap_until_a_new_valid_interval(self):
        guide, _ = run(grid(0, 10, 120), 10.1)
        guide.break_motion(10.4, "signal_gap")
        self.assertEqual(guide.cadence_spm, 120)
        first = guide.observe({"source": "waveform", "estimated_s": 18.}, 18.1)
        self.assertIsNone(first["interval_s"])
        self.assertEqual(guide.cadence_spm, 120)
        second = guide.observe({"source": "waveform", "estimated_s": 18.6}, 18.7)
        self.assertTrue(second["valid_interval"])
        self.assertAlmostEqual(guide.cadence_spm, 100)

    def test_unchanged_grid_and_arrangement_during_phase_shifts_rest_gap_and_restart(self):
        actions = grid(0, 40, 120)
        baseline, expected = run(actions)
        self.assertEqual(baseline.initial["bpm"], 120)
        self.assertEqual(baseline.initial["origin_s"], 5.5)
        cases = [
            ([stamp + .05 if stamp == 7 else stamp for stamp in actions], ()),
            ([stamp + .08 if stamp >= 8 else stamp for stamp in actions], ()),
            ([stamp for stamp in actions if not 10 <= stamp < 14], ()),
            ([stamp for stamp in actions if not 12 <= stamp < 20], [(12.25, "signal_gap")]),
            (actions, [(20, "device_restart")]),
        ]
        for motion, breaks in cases:
            guide, beats = run(motion, interruptions=breaks)
            self.assertEqual(beats, [{**beat, "jump_spm": beats[i]["jump_spm"]}
                                    for i, beat in enumerate(expected)])
            self.assertFalse(any(item["reason"] == "change_start" for item in guide.decisions))
            self.assertEqual(len([beat for beat in beats if 10 <= beat["target_s"] < 14]), 8)
            self.assertTrue(all(sum(n["track"] == "kick" for n in beat["notes"]) == 1 for beat in beats))

    def test_two_full_phrases_then_ramp_both_directions_with_fixed_audio_control(self):
        for bpm in [110, 132]:
            motion = grid(0, 13, 120) + grid(13, 53, bpm)
            guide, adapted = run(motion, 54)
            _, fixed = run(motion, 54, adaptive=False)
            change, = [decision for decision in guide.decisions if decision["reason"] == "change_start"]
            self.assertEqual(len(change["evidence"]), 2)
            self.assertTrue(all(p["coverage"] >= .75 for p in change["evidence"]))
            first, last = change["first_number"] - 1, change["last_number"] - 1
            self.assertEqual(adapted[first]["beat"], 1)
            self.assertLess(change["evidence"][-1]["end_s"], adapted[first]["target_s"])
            self.assertEqual(adapted[last]["drum_bpm"], bpm)
            self.assertEqual(adapted[:first + 1], fixed[:first + 1])
            self.assertTrue(all(b["drum_bpm"] == 120 for b in fixed))
            for a, b in zip(adapted, adapted[1:]):
                self.assertEqual(b["number"], a["number"] + 1)
                self.assertAlmostEqual(b["target_s"] - a["target_s"], 60 / a["drum_bpm"], places=9)
                self.assertLessEqual(abs(a["drum_bpm"] - b["drum_bpm"]), .5 + 1e-9)
            endings = [adapted[i]["drum_bpm"] for i in range(first + 4, last + 1, 4)]
            direction = 1 if bpm > 120 else -1
            self.assertEqual(endings, list(range(120 + direction * 2, bpm + direction, direction * 2)))

    def test_single_phrase_alternating_near_threshold_half_rate_and_low_coverage_hold(self):
        steady = grid(0, 13, 120)
        candidates = [
            grid(13, 21.6, 110) + grid(21.6, 52, 120),
            grid(13, 21.5, 114) + grid(21.5, 29.6, 127) + grid(29.6, 38.2, 113) + grid(38.2, 52, 127),
            grid(13, 52, 60),
            grid(13, 52, 220),
            grid(13, 16, 110) + grid(21, 25, 110) + grid(29, 34, 110) + grid(38, 43, 110),
        ]
        for action in candidates:
            with self.subTest(actions=len(action)):
                guide, beats = run(steady + action, 52)
                self.assertTrue(all(beat["drum_bpm"] == 120 for beat in beats))
                self.assertFalse(any(d["reason"] == "change_start" for d in guide.decisions))

    def test_ramp_holds_achieved_tempo_on_signal_loss(self):
        guide, beats = run(grid(0, 13, 120) + grid(13, 34, 110), 49,
                           interruptions=[(34.25, "signal_gap")])
        change, = [d for d in guide.decisions if d["reason"] == "change_start"]
        hold, = [d for d in guide.decisions if d["reason"] == "change_hold"]
        self.assertLess(change["at_s"], hold["at_s"])
        self.assertTrue(110 < hold["bpm"] < 120)
        self.assertEqual({b["drum_bpm"] for b in beats if b["target_s"] >= 35}, {hold["bpm"]})

    def test_pause_reuses_next_complete_pulse_and_accent_keeps_grid(self):
        guide, beats = run(grid(0, 10, 120), 10.35)
        self.assertEqual(beats[-1]["target_s"], 10.5)
        guide.pause(10.36)
        self.assertEqual(list(guide.tick(14)), [])
        guide.resume(15)
        guide.accent(15)
        (resumed, late), = list(guide.tick(15.05))
        self.assertFalse(late)
        self.assertAlmostEqual(resumed["target_s"], 15.23)
        self.assertEqual(resumed["number"], beats[-1]["number"])
        self.assertEqual(resumed["epoch"], 1)
        self.assertEqual(guide.accent_number % 4, 1)
        pulses = [beat for i in range(1506, 1800) for beat, late in guide.tick(i / 100) if not late]
        highlighted, = [beat for beat in [resumed, *pulses] if beat["accent"]]
        self.assertEqual(highlighted["beat"], 1)
        self.assertEqual(highlighted["notes"][0]["velocity"], 1.)
        self.assertAlmostEqual(highlighted["target_s"], 15.23 + (highlighted["number"] - resumed["number"]) / 2)

    def test_review_pairs_each_pulse_once_and_counts_three_consecutive_pulses(self):
        grid = [{"time_s": n / 2, "number": n, "bpm": 120} for n in range(1, 20)]
        times = [2.01, 2.08, 2.5, 2.99, 4.24]
        matches = nearest_beats(times, grid)
        paired = [p for p in matches if p["kind"] == "matched"]
        self.assertEqual([p["number"] for p in paired], [4, 5, 6, 8])
        self.assertAlmostEqual(paired[0]["offset_seconds"], .01)
        self.assertAlmostEqual(paired[-1]["offset_seconds"], .24)
        self.assertEqual(rejoin(matches, [2.01, 2.5, 2.99], 2, 4)["beats_to_return"], 3)
