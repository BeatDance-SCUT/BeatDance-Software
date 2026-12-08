import json
from math import isfinite, sin, tau
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from beatdance.imu_udp import IMUSample
from beatdance.running_distance import (
    DistanceCalibration, RunningDistanceEstimator, StepEvent, fit_calibration,
    replay_imu, replay_intervals, replay_steps,
)
from beatdance.running_steps import RunningCounter
from beatdance.studio.__main__ import StudioServer
from beatdance.studio.accounts import ADMIN
from beatdance.studio.guidance import MODE
from beatdance.studio.journal import encode
from beatdance.studio.records import METRIC_VERSION, summarize


def imu_bout(count=180, *, start=0, segment=0, paused=False, impact=4.8, swing=160):
    for i in range(count):
        t = i / 100
        az = impact if 6 <= i % 36 < 13 else 1
        yield (start + t, 0, 0, az, 0, swing * sin(t * tau / .72), 0, segment, paused)


class DistanceTests(unittest.TestCase):
    def test_empirical_prior_height_cadence_and_intervals(self):
        slow = replay_intervals([.48] * 10)
        fast = replay_intervals([.30] * 10)
        tall = replay_intervals([.30] * 10, height_cm=190)
        self.assertEqual(tall, replay_intervals([.30] * 10, height_m=1.9))
        self.assertEqual(fast["step_count"], 11)
        self.assertEqual(fast["source"], "steps")
        self.assertEqual(fast["method"], "empirical_prior")
        self.assertFalse(fast["calibrated"])
        self.assertLess(slow["distance_m"], fast["distance_m"])
        self.assertLess(fast["distance_m"], tall["distance_m"])
        self.assertAlmostEqual(fast["cadence_spm"], 200)
        self.assertAlmostEqual(fast["speed_mps"], fast["stride_length_m"] * 200 / 60)
        self.assertAlmostEqual(fast["pace_s_per_km"], 1000 / fast["speed_mps"])
        self.assertEqual(replay_intervals([])["step_count"], 0)

    def test_completed_round_calibration_improves_held_out_distance(self):
        first = replay_intervals([.38] * 89)
        second = replay_intervals([.36] * 119)
        interval = [.32] * 99
        target = replay_intervals(interval)
        known = target["distance_m"] * 1.30
        rounds = [(first["distance_m"] * 1.26, first), (second["distance_m"] * 1.34, second)]
        one = fit_calibration(rounds[:1])
        multi = fit_calibration(rounds)
        restored = DistanceCalibration.from_dict(json.loads(encode(multi.to_dict())))
        self.assertEqual(restored, multi)
        self.assertEqual(multi.rounds, 2)
        single_result = replay_intervals(interval, calibration=one)
        calibrated = replay_intervals(interval, calibration=restored)
        self.assertTrue(calibrated["calibrated"])
        self.assertEqual(calibrated["method"], "personal_calibration")
        self.assertLess(abs(single_result["distance_m"] - known), abs(target["distance_m"] - known))
        self.assertAlmostEqual(calibrated["distance_m"], known)
        with self.assertRaises(ValueError):
            fit_calibration([(known, calibrated)])
        with self.assertRaises(ValueError):
            fit_calibration([])

    def test_raw_wrist_acceleration_and_gyro_modulate_distance(self):
        weak = replay_imu(imu_bout(impact=4.8, swing=0))
        strong_impact = replay_imu(imu_bout(impact=6.8, swing=0))
        strong_swing = replay_imu(imu_bout(impact=4.8, swing=430))
        for strong in (strong_impact, strong_swing):
            self.assertEqual(weak["step_count"], strong["step_count"])
            self.assertGreater(strong["distance_m"], weak["distance_m"])
        known = weak["distance_m"] * 1.35
        calibrated = fit_calibration([(known, weak)])
        fitted = replay_imu(imu_bout(impact=4.8, swing=0), calibration=calibrated)
        self.assertAlmostEqual(fitted["distance_m"], known)
        self.assertGreater(replay_imu(imu_bout(impact=6.8, swing=0), calibration=calibrated)["distance_m"], known)
        with self.assertRaises(ValueError):
            fit_calibration([(known, weak), (known, replay_intervals([.36] * 5))])
        transferred = DistanceCalibration(1.2, 1, "steps")
        low = replay_imu(imu_bout(swing=0), calibration=transferred)
        high = replay_imu(imu_bout(swing=430), calibration=transferred)
        self.assertEqual(high["calibration_source"], "steps")
        self.assertGreater(high["distance_m"], low["distance_m"])

    def test_imu_streaming_matches_every_batch_prefix_and_counter(self):
        raw = list(imu_bout(150)) + list(imu_bout(150, segment=1))
        estimator = RunningDistanceEstimator()
        detector = RunningCounter()
        previous, steps = 0, 0
        for i, sample in enumerate(raw):
            t, ax, ay, az, _, _, _, segment, _ = sample
            steps += len(detector.push(t, ax, ay, az, segment))
            estimator.push_imu(*sample)
            current = estimator.snapshot()
            self.assertEqual(current, replay_imu(raw[:i + 1]))
            self.assertEqual(current["step_count"], steps)
            self.assertGreaterEqual(current["distance_m"], previous)
            self.assertEqual(json.loads(encode(current)), current)
            previous = current["distance_m"]
        self.assertGreater(steps, 4)

    def test_gap_restart_and_pause_discard_unconfirmed_steps(self):
        pending = list(imu_bout(65))  # two impacts, still waiting for running confirmation
        self.assertEqual(replay_imu(pending)["step_count"], 0)
        for boundary, after in (
            ([], list(imu_bout(start=1.7))),
            ([], list(imu_bout(segment=1))),
            (list(imu_bout(20, start=.65, paused=True)), list(imu_bout(start=.85))),
        ):
            expected = replay_imu(after)
            result = replay_imu(pending + boundary + after)
            self.assertGreater(expected["step_count"], 0)
            self.assertEqual(result["step_count"], expected["step_count"])
            self.assertAlmostEqual(result["distance_m"], expected["distance_m"])

    def test_quiet_tail_and_invalid_input_cannot_add_distance(self):
        moving = list(imu_bout())
        resting = [(1.80 + i / 100, 0, 0, 1, 0, 0, 0) for i in range(110)]
        active = replay_imu(moving)
        ended = replay_imu(moving + resting + [(float("inf"), 0, 0, 1, 0, 0, 0)])
        self.assertGreater(active["speed_mps"], 0)
        self.assertEqual(ended["step_count"], active["step_count"])
        self.assertEqual(ended["distance_m"], active["distance_m"])
        self.assertEqual(ended["status"], "inactive")
        self.assertEqual(ended["speed_mps"], 0)
        self.assertIsNone(ended["pace_s_per_km"])
        self.assertTrue(isfinite(ended["mean_stride_m"]))
        with self.assertRaises(ValueError):
            DistanceCalibration.from_dict({"version": 1, "reference_stride_m": float("nan"),
                                           "rounds": 1, "source": "imu"})

    def test_step_availability_segment_and_rest(self):
        events = [StepEvent(0, .77), StepEvent(.35, .77), StepEvent(.72, .77),
                  StepEvent(1.08, 1.13), StepEvent(4.5, 4.55),
                  StepEvent(.01, .06, 1), StepEvent(.36, .41, 1)]
        estimator = RunningDistanceEstimator(source="steps")
        estimator.push_step(.5, available_s=.4)
        self.assertEqual(estimator.step_count, 0)
        for i, event in enumerate(events):
            estimator.push_step(event.time_s, available_s=event.available_s, segment=event.segment)
            current = estimator.snapshot()
            self.assertEqual(current, replay_steps(events[:i + 1]))
            if i in (4, 5):
                self.assertEqual(current["speed_mps"], 0)
                self.assertEqual(current["stride_length_m"], current["reference_stride_m"])
        self.assertEqual(estimator.step_count, 7)
        self.assertIsNone(estimator.snapshot(now_s=2)["cadence_spm"])
        self.assertGreater(estimator.snapshot()["speed_mps"], 0)
        estimator.push_step(.36, available_s=.42, segment=1)
        self.assertEqual(estimator.step_count, 7)


class StudioDistanceTests(unittest.TestCase):
    def test_live_and_saved_record_in_both_running_modes(self):
        for mode in ("motion", MODE):
            with self.subTest(mode=mode), TemporaryDirectory() as root, StudioServer(0, root) as server:
                live = server.live
                live.stop.set()
                live.guard.join()
                now, seq, ip = 100., 0, "127.0.0.1"
                client, key = uuid4().hex, uuid4().hex
                calibration = DistanceCalibration(1.22, 2, "imu")

                def command(action, **data):
                    return live.command(action, {"client": client, "id": key, **data})

                def feed(samples, base):
                    nonlocal now, seq
                    for t, *axes, _, _ in samples:
                        now = base + t
                        live.take.push(IMUSample(seq, round(t * 1e6), *axes), now, True)
                        seq += 1
                    return live.status(client)["running_distance"]

                with patch("beatdance.studio.live.monotonic", side_effect=lambda: now):
                    command("control")
                    live.sources[ip] = {"ip": ip, "seen": now}
                    command("claim", ip=ip)
                    started = command("start", sport="running", mode=mode, height_cm=180,
                                      running_distance_calibration=calibration.to_dict())
                    self.assertEqual(started["running_distance"]["distance_m"], 0)
                    active = feed(imu_bout(), 100.)
                    self.assertGreater(active["distance_m"], 0)
                    self.assertTrue(active["calibrated"])
                    self.assertEqual(active["step_count"], live.take.count)
                    self.assertGreater(active["speed_mps"], 0)
                    paused = command("pause")["running_distance"]
                    self.assertEqual(paused["status"], "paused")
                    self.assertEqual(paused["speed_mps"], 0)
                    self.assertEqual(feed(imu_bout(start=1.8), 100.)["distance_m"], active["distance_m"])
                    command("resume")
                    resumed = feed(imu_bout(start=3.6), 100.)
                    self.assertAlmostEqual(resumed["distance_m"], 2 * active["distance_m"])
                    now += .4
                    self.assertEqual(live.status(client)["running_distance"]["status"], "signal_gap")
                    self.assertEqual(live.status(client)["running_distance"]["speed_mps"], 0)
                    self.assertEqual(feed(imu_bout(65, start=6.), 100.)["distance_m"], resumed["distance_m"])
                    seq = 0
                    now += 2.1
                    rebooted = feed(imu_bout(), now)
                    self.assertEqual(live.take.clock.segment, 1)
                    self.assertAlmostEqual(rebooted["distance_m"], 3 * active["distance_m"])
                    now += .02
                    command("end")

                saved = server.journal.take(key)
                self.assertEqual(saved["snapshot"]["height_m"], 1.8)
                ended = next(event for event in saved["events"] if event.get("state") == "ended")
                records = server.workspace({"id": ADMIN}).records
                estimated = records.detail(key)["metrics"]["running_distance"]
                self.assertEqual(estimated, ended["running_distance"])
                self.assertEqual(estimated["distance_m"], rebooted["distance_m"])
                self.assertEqual(estimated["speed_mps"], 0)
                self.assertEqual(estimated["status"], "ended")
                raw = records.raw(key)
                archive = records.import_csv(raw + b"\n", "running")
                imported = records.detail(archive["id"])["metrics"]
                self.assertEqual(imported["running_distance"]["source"], "imu")
                self.assertEqual(imported["running_distance"]["step_count"], imported["count"])

    def test_legacy_confirmation_fallback_and_cache_recomputes(self):
        with TemporaryDirectory() as root, StudioServer(0, root) as server:
            journal, key = server.journal, uuid4().hex
            started = "2026-12-08T00:00:00+00:00"
            journal.start(key, started, {"sport": "running"}, "")
            rows = []
            for segment, shift in ((1, 0), (2, 1)):
                for t in (.1, .45, .8):
                    rows.append({"seq": len(rows) + 1, "kind": "confirmation", "at_s": .87 + shift,
                                 "segment": segment, "motion": "step", "estimate_s": t + shift,
                                 "confirmation": {"estimated_s": t, "available_s": .87}})
            journal.append(key, rows, 2)
            journal.finish(key, "saved", 2)
            records = server.workspace({"id": ADMIN}).records
            records.sync()
            with journal.connect() as db:
                db.execute("INSERT INTO motion_summaries VALUES (?,1,?)", (key, encode({"count": 99})))
            metrics = records.detail(key)["metrics"]
            self.assertEqual(metrics["count"], 6)
            distance = metrics["running_distance"]
            self.assertEqual(distance["source"], "steps")
            self.assertEqual(distance["step_count"], 6)
            self.assertAlmostEqual(distance["distance_m"], 2 * replay_steps([.1, .45, .8])["distance_m"])
            with journal.connect() as db:
                payload = db.execute("SELECT payload FROM motion_summaries WHERE record_id=? AND version=?",
                                     (key, METRIC_VERSION)).fetchone()[0]
            self.assertEqual(json.loads(payload), metrics)

    def test_jump_rope_has_no_running_distance(self):
        self.assertIsNone(summarize("jump-rope", [("jump", 1, 0)], 2)["running_distance"])
        with TemporaryDirectory() as root, StudioServer(0, root) as server:
            live = server.live
            client, key, ip = uuid4().hex, uuid4().hex, "127.0.0.1"
            live.command("control", {"client": client})
            live.sources[ip] = {"ip": ip, "seen": live.status()["server_mono"]}
            live.command("claim", {"client": client, "ip": ip})
            live.command("start", {"client": client, "id": key, "sport": "jump-rope"})
            self.assertIsNone(live.take.running_distance)
            self.assertIsNone(live.status(client)["running_distance"])
            live.command("end", {"client": client, "id": key})
            records = server.workspace({"id": ADMIN}).records
            self.assertIsNone(records.detail(key)["metrics"]["running_distance"])


if __name__ == "__main__":
    unittest.main()
