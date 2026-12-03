"""Regression coverage for deterministic, causal music arrangement."""

from dataclasses import replace
from statistics import median
import unittest

from beatdance.paths import PROJECT_ROOT
from beatdance.studio.materials import Materials, demo_samples
from beatdance.studio.rhythm import BeatClock, MIN_LEAD, arrange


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


if __name__ == "__main__":
    unittest.main()
