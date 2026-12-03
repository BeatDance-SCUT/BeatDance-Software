"""Regression coverage for deterministic, causal music arrangement."""

from dataclasses import replace
from statistics import median
import unittest
from unittest.mock import Mock, patch

from beatdance.paths import PROJECT_ROOT
from beatdance.studio.experiments import ExperimentClock, wrist_layers
from beatdance.studio.materials import ARRANGEMENT_ALGORITHMS, DEFAULT_ALGORITHM, Materials, demo_samples
from beatdance.studio.rhythm import BeatClock, MIN_LEAD, arrange
from beatdance.studio.song import EXTENDED_PHRASE


class StudioTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.samples = list(demo_samples())
        cls.demo = arrange(cls.samples)

    def test_demo_is_reproducible_and_control_variants_are_independent(self):
        self.assertEqual(arrange(self.samples), self.demo)
        variants = self.demo["variants"]
        tone = variants["fixed-tone"]
        motion = variants["motion"]
        self.assertEqual([beat["target_s"] for beat in motion], [beat["target_s"] for beat in tone])
        self.assertTrue(all(beat["brightness"] == 0.5 for beat in tone))
        fixed = [beat for beat in variants["fixed-tempo"] if 4 <= beat["target_s"] < 24]
        self.assertGreater(len(fixed), 30)
        for beat, following in zip(fixed, fixed[1:]):
            self.assertAlmostEqual(following["target_s"] - beat["target_s"], 0.5)

        def section(start, end):
            return [beat for beat in motion if start <= beat["target_s"] < end]

        light, strong, fast = section(4, 8), section(11, 16), section(21, 26)
        self.assertAlmostEqual(median(b["drum_bpm"] for b in light), median(b["drum_bpm"] for b in strong), delta=2)
        self.assertGreater(median(b["brightness"] for b in strong) - median(b["brightness"] for b in light), 0.6)
        self.assertGreater(median(b["drum_bpm"] for b in fast), 140)
        self.assertFalse(section(27, 28))
        self.assertTrue(section(31, 35))
        self.assertAlmostEqual(self.demo["spans"][0]["rate_hz"], 50)

    def test_replay_keeps_scheduled_drums_and_pitches_when_a_prefix_is_extended(self):
        short = arrange(self.samples[:600])
        cutoff = self.samples[599].device_s
        def planned_prefix(beats):
            return [
                {**beat, "music": {"chord": beat["music"]["chord"], "notes": beat["music"]["notes"]}}
                for beat in beats if beat["target_s"] < cutoff
            ]

        for variant, beats in self.demo["variants"].items():
            self.assertEqual(planned_prefix(short["variants"][variant]), planned_prefix(beats))
            self.assertTrue(all(beat["target_s"] - beat["decided_s"] >= MIN_LEAD - 1e-9 for beat in beats))
            self.assertTrue(all(len(beat["notes"]) == 2 for beat in beats))

    def test_song_has_tonal_phrases_and_follows_each_mix_clock(self):
        variants = self.demo["variants"]
        self.assertEqual(self.demo["song"]["progression"], ["C", "G", "Am", "F", "C", "F", "G7", "C"])
        self.assertEqual([beat["music"] for beat in variants["motion"]],
                         [beat["music"] for beat in variants["fixed-tone"]])
        for name, beats in variants.items():
            with self.subTest(variant=name):
                bars = [beat["music"]["chord"] for beat in beats[:32] if beat["beat"] == 1]
                self.assertEqual(bars, self.demo["song"]["progression"])
                for beat in beats:
                    period = 60 / beat["drum_bpm"]
                    lead = [note for note in beat["music"]["notes"] if note["track"] == "melody"]
                    self.assertEqual(lead[0]["start_s"], beat["target_s"])
                    for note in beat["music"]["notes"]:
                        self.assertIn(note["midi"] % 12, {0, 2, 4, 5, 7, 9, 11})
                        self.assertLess(note["start_s"], note["end_s"])
                        self.assertLessEqual(note["end_s"], beat["target_s"] + period)
                split = beats[1]["music"]["notes"]
                self.assertAlmostEqual(split[1]["start_s"] - split[0]["start_s"], 30 / beats[1]["drum_bpm"])
                self.assertEqual(next(n for n in beats[31]["music"]["notes"] if n["track"] == "melody")["midi"], 72)
                self.assertFalse(any(
                    note["start_s"] < 28 and min(beat["music"].get("cutoff_s", float("inf")), note["end_s"]) > 27
                    for beat in beats if beat["cancelled_s"] is None for note in beat["music"]["notes"]
                ))

    def test_losing_lock_records_cutoff_without_changing_planned_notes(self):
        clock = BeatClock()
        clock.follow(0, 0.5, 0)
        clock.schedule(0.42, 0, 0.5, 200, 0.5)
        clock.schedule(0.91, 0, 0.5, 200, 0.5)
        clock.stop(1.2)
        beat = clock.beats[1]
        self.assertIsNone(beat["cancelled_s"])
        self.assertEqual(beat["music"]["cutoff_s"], 1.2)
        self.assertEqual([note["start_s"] for note in beat["music"]["notes"]], [1.0, 1.25])

    def test_gap_and_reboot_relock_without_carrying_phase(self):
        first = self.samples[:300]
        gap = [replace(sample, device_s=sample.device_s + 2) for sample in self.samples[300:650]]
        reboot = [replace(sample, segment=1) for sample in self.samples[:400]]
        result = arrange(first + gap + reboot)
        self.assertEqual([span["reason"] for span in result["spans"]], ["start", "gap", "restart"])
        self.assertEqual([span["segment"] for span in result["spans"]], [0, 0, 1])
        self.assertEqual([round(span["rate_hz"]) for span in result["spans"]], [50, 50, 50])
        for beats in result["variants"].values():
            self.assertEqual({beat["span"] for beat in beats}, {0, 1, 2})
            for span in result["spans"]:
                first_beat = next(beat for beat in beats if beat["span"] == span["id"])
                self.assertEqual(first_beat["beat"], 1)
                self.assertEqual(first_beat["music"]["chord"], "C")
                self.assertGreater(first_beat["target_s"], span["start_s"] + 1)
            self.assertTrue(all(not 6.2 < beat["target_s"] < 8 for beat in beats))

    def test_late_target_is_logged_without_emitting_a_note(self):
        clock = BeatClock()
        clock.follow(0, 0.5, 0)
        clock.schedule(0.49, 0, 0.5, 200, 0.5)
        self.assertEqual(clock.beats, [])
        self.assertEqual(clock.missed, [{"span": 0, "target_s": 0.5, "noticed_s": 0.49}])
        clock.schedule(0.91, 0, 0.5, 200, 0.5)
        self.assertEqual([beat["target_s"] for beat in clock.beats], [1.0])

    def test_existing_capture_catalog_and_raw_csv_replay(self):
        materials = Materials(PROJECT_ROOT)
        listing = materials.listing()
        self.assertEqual(listing["available"][0]["id"], "demo")
        empty = "2026-11-03/132646_667922_a901f397"
        self.assertIn({"id": empty, "reason": "只有表头，没有样本。"}, listing["skipped"])
        with self.assertRaisesRegex(ValueError, "只有表头"):
            materials.composition(empty)
        key = "2026-11-04/125933_337845_8e4eafd3"
        real = materials.composition(key)
        self.assertFalse(real["material"]["synthetic"])
        self.assertEqual(len(real["raw_sha256"]), 64)
        self.assertGreater(len(real["variants"]["motion"]), 20)
        self.assertAlmostEqual(real["spans"][0]["rate_hz"], 100, delta=2)

    def test_arrangement_algorithm_catalog_dispatches_the_selected_algorithm(self):
        materials = Materials(PROJECT_ROOT)
        listing = materials.listing()
        self.assertEqual(listing["default_algorithm"], DEFAULT_ALGORITHM)
        self.assertIn(DEFAULT_ALGORITHM, [entry["id"] for entry in listing["algorithms"]])
        default = materials.composition("demo")
        self.assertEqual(default, materials.composition("demo", DEFAULT_ALGORITHM))
        self.assertEqual(default["algorithm"], DEFAULT_ALGORITHM)
        with self.assertRaisesRegex(ValueError, "编曲算法"):
            materials.composition("demo", "missing")

        alternative = Mock(return_value={"variants": {}})
        with patch.dict(ARRANGEMENT_ALGORITHMS, {"test": ("测试算法", alternative)}):
            self.assertIn({"id": "test", "label": "测试算法"}, materials.listing()["algorithms"])
            result = materials.composition("demo", "test")
        alternative.assert_called_once()
        self.assertEqual(next(alternative.call_args.args[0]), next(demo_samples()))
        self.assertEqual(result["algorithm"], "test")
        self.assertEqual(result["variants"], {})

    def test_start_stop_demo_plays_one_ending_and_resumes_the_next_theme_bar(self):
        materials = Materials(PROJECT_ROOT)
        result = materials.composition("demo-start-stop", "rope-start-stop")
        beats = [beat for beat in result["variants"]["motion"] if beat["cancelled_s"] is None]
        self.assertEqual([beat["section"] for beat in beats[:5]], ["intro"] * 4 + ["theme"])
        self.assertEqual({note["track"] for note in beats[0]["music"]["notes"]}, {"bass"})
        resume = next(i for i, beat in enumerate(beats) if beat["section"] == "resume")
        self.assertEqual(beats[resume]["music"]["phrase_bar"], (beats[resume - 1]["music"]["phrase_bar"] + 1) % 8)
        endings = [cue for cue in result["cues"]["motion"] if cue["kind"] == "ending" and cue["cancelled_s"] is None]
        self.assertEqual(len(endings), 1)
        self.assertTrue(28 < endings[0]["at_s"] < 31)
        self.assertTrue(any(beat["section"] == "intro" and beat["target_s"] > 31 for beat in beats))
        pickups = [cue for cue in result["cues"]["motion"] if cue["kind"] == "pickup" and cue["cancelled_s"] is None]
        self.assertEqual(len(pickups), 2)
        for cue in pickups:
            self.assertTrue(all(abs(beat["target_s"] - cue["at_s"]) >= 0.14 for beat in beats))

    def test_extended_theme_retains_the_next_bar_on_short_resumes_and_cancels_ending_at_eof(self):
        for bar, next_bar in ((12, 12), (16, 0)):
            with self.subTest(theme_bar=bar):
                clock = ExperimentClock(lifecycle=True, phrase=EXTENDED_PHRASE)
                clock.follow(0, 0.5, 0)
                for i in range(4 + bar * 4):
                    clock.schedule(0.42 + i * 0.5, 0, 0.5, 200, 0.5)
                stop = clock.last_target + 0.12
                self.assertEqual(clock.beats[-1]["music"]["phrase_bar"], bar - 1)
                clock.interrupt(stop, "motion_stopped")
                clock.stop(stop)
                clock.tick(stop + 1, 0, True, allow_pickup=True)
                clock.follow(stop + 1.5, 0.5, stop + 1.5)
                clock.schedule(stop + 1.92, 0, 0.5, 200, 0.5)
                self.assertEqual(clock.beats[-1]["music"]["phrase_bar"], next_bar)
                self.assertFalse(clock.cues)
                stop = clock.last_target + 0.12
                clock.interrupt(stop, "motion_stopped")
                clock.stop(stop)
                clock.tick(stop + 2, 0, False, allow_pickup=True)
                clock.interrupt(stop + 2, "end_of_recording")
                self.assertEqual(clock.cues[-1]["cancelled_s"], stop + 2)

    def test_rim_and_wrist_controls_leave_beat_times_identical(self):
        materials = Materials(PROJECT_ROOT)
        base = self.demo["variants"]["motion"]
        timestamps = [(beat["target_s"], beat["cancelled_s"]) for beat in base]
        for algorithm in ("rope-rim", "rope-rim-fill", "rope-wrist-brightness", "rope-wrist-layer",
                          "rope-phrase-16", "rope-house", "rope-funk", "rope-half-time"):
            with self.subTest(algorithm=algorithm):
                result = materials.composition("demo", algorithm)
                actual = [(beat["target_s"], beat["cancelled_s"]) for beat in result["variants"]["motion"]]
                self.assertEqual(actual, timestamps)
        fill = materials.composition("demo", "rope-rim-fill")["variants"]["motion"]
        for beat in fill:
            rims = [note["offset_beats"] for note in beat["notes"] if note["track"] == "rim"]
            expected = [0] if beat["beat"] in (2, 4) else []
            if beat["music"]["phrase_bar"] == 7 and beat["beat"] == 4:
                expected.append(0.5)
            self.assertEqual(rims, expected)
        wrist = materials.composition("demo", "rope-wrist-layer")["variants"]
        self.assertTrue(any(beat.get("wrist_layer") for beat in wrist["motion"]))
        self.assertFalse(any(beat.get("wrist_layer") for beat in wrist["fixed-tone"]))

    def test_wrist_density_requires_consecutive_bars_and_exits_on_a_downbeat(self):
        levels = [140, 250, 140, 250, 250, 210, 140, 140, 140]
        beats = [{"beat": i % 4 + 1, "decided_s": i * 0.5, "section": "theme", "notes": []}
                 for i in range(len(levels) * 4)]
        cycles = [{"at_s": i * 0.5 + 0.1, "gyro_dps": levels[i // 4]} for i in range(len(beats))]
        wrist_layers(beats, cycles, [{"state": "locked", "at_s": 0}], enabled=True)
        changes = [(i, beat["wrist_layer"]) for i, beat in enumerate(beats) if "wrist_change" in beat]
        self.assertEqual(changes, [(20, True), (32, False)])

    def test_guard_holds_imminent_beats_when_the_imu_has_gone_quiet(self):
        materials = Materials(PROJECT_ROOT)
        result = materials.composition("demo-start-stop", "rope-clock-guard")
        held = result["held"]["motion"]
        self.assertEqual(len(held), 2)
        self.assertTrue(all(14 < event["noticed_s"] < 15 or 26 < event["noticed_s"] < 27 for event in held))
        audible = {beat["target_s"] for beat in result["variants"]["motion"] if beat["cancelled_s"] is None}
        self.assertTrue(audible.isdisjoint(event["target_s"] for event in held))

    def test_running_presets_share_every_step_and_switch_at_the_intended_bars(self):
        materials = Materials(PROJECT_ROOT)
        choices = materials.listing()["running_algorithms"]
        results = [materials.composition("demo-running", algorithm) for algorithm in choices]
        reference = [beat["target_s"] for beat in results[0]["variants"]["motion"]]
        self.assertEqual(len(reference), 192)
        for result in results:
            self.assertEqual([beat["target_s"] for beat in result["variants"]["motion"]], reference)
        switched = next(result for result in results if result["algorithm"] == "running-dnb-switch")
        self.assertEqual([(entry["bar"], entry["section"], entry["at_s"]) for entry in switched["sections"]],
                         [(1, "cruise", reference[0]), (17, "push", reference[64]), (33, "cruise", reference[128])])
        real = materials.composition("2026-11-16/100706_068655_e52fae57", "running-dnb")
        self.assertEqual(real["step_source"], "wrist_imu_estimated_single_steps")
        self.assertGreater(len(real["variants"]["motion"]), 20)
        with self.assertRaisesRegex(ValueError, "运动类型"):
            materials.composition("demo", "running-dnb")


if __name__ == "__main__":
    unittest.main()
