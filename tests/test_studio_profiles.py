from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from beatdance.imu_udp import IMUSample
from beatdance.studio.journal import Journal
from beatdance.studio.materials import demo_samples
from beatdance.studio.profiles import CalibrationRun, Profiles, calibration_result, preset_beat, tone


class ProfileTests(unittest.TestCase):
    def test_same_speed_calibration_and_alternating_performers(self):
        samples = list(demo_samples())

        def sample_group(begin, end, kind):
            run = CalibrationRun("127.0.0.1", "test", kind, 100)
            for index, sample in enumerate(samples[begin:end]):
                now = 100 + index / 50
                run.push(IMUSample(index, index * 20_000, *sample.axes), now)
            return run.result()

        low = sample_group(0, 400, "light")
        high = sample_group(400, 800, "strong")
        combined = calibration_result(low, high)
        self.assertLess(abs(low["spm"] - high["spm"]), 2)
        self.assertGreater(combined["high"] - combined["low"], 100)
        with TemporaryDirectory() as directory:
            profiles = Profiles(Journal(Path(directory)))
            a, b = profiles.create("甲"), profiles.create("乙")
            profiles.change(a, {"parent": 1, "preset": "half-time-v1", "wear": "左腕"}, combined)
            profiles.change(b, {"parent": 1, "preset": "room-break-v1", "sensitivity": 2})
            old = profiles.snapshot(a)
            self.assertEqual(old["profile"], "甲")
            self.assertEqual(profiles.snapshot(b)["profile"], "乙")
            self.assertIsNone(profiles.snapshot(None)["profile_id"])
            self.assertEqual(tone(old, low["gyro"]), 0)
            self.assertEqual(tone(old, high["gyro"]), 1)
            self.assertIsNone(preset_beat(old, {}, 1))
            self.assertEqual(preset_beat(old, {"drum_bpm": 112, "gyro_dps": 170}, 2)["drum_bpm"], 56)
            with self.assertRaises(ValueError):
                profiles.change(a, {"parent": 1})
            profiles.change(a, {"parent": 2}, undo=True)
            self.assertIsNone(profiles.snapshot(a)["calibration"])
            self.assertEqual(old["calibration"], combined)
            profiles.change(a, {"parent": 1, "copy_version": 2})
            self.assertEqual(profiles.snapshot(a)["calibration"], combined)
            self.assertEqual(profiles.snapshot(a)["profile_version"], 3)
