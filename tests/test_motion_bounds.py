"""Causal boundaries, backend integration and smoke checks on recorded IMU."""

import json
from math import cos, pi, sin
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from uuid import uuid4

from beatdance.imu_udp import IMUSample
from beatdance.motion_bounds import ACTIVE, IDLE, PAUSED, STARTING, MotionBoundsTracker, compute_motion_bounds
from beatdance.personal_rhythm import RoundPlan
from beatdance.recordings import load_raw_csv
from beatdance.rhythm_baseline import start_round
from beatdance.rhythm_capture import CaptureRhythm, load_rounds
from beatdance.studio.guidance import MODE
from beatdance.studio.journal import Journal, encode
from beatdance.studio.live import LiveStudio, Take
from beatdance.studio.live_rhythm import freeze_prior
from beatdance.studio.profiles import DEFAULT_SNAPSHOT
from beatdance.studio.records import METRIC_VERSION, Records, source_events, summarize


STARTED = "2026-12-09T00:00:00+00:00"
ENDED = "2026-12-09T00:01:00+00:00"
QUIET = (0, 0, 1, 0, 0, 0)
MOVING = (0, 0, 1, 0, 100, 0)


def confirmed(tracker, times, source=None):
    source = source or ("step" if tracker.sport == "running" else "waveform")
    for stamp in times:
        tracker.update(stamp, ((stamp, source),))


def step_packet(adapter, now, *steps, segment=0, axes=QUIET):
    adapter.packet(segment, now, 1_800_000_000 + now, SimpleNamespace(steps=steps), axes=axes)


class TrackerTests(unittest.TestCase):
    def test_short_warmups_do_not_commit_and_raw_counts_survive(self):
        for sport, event, source in (("running", "step", "step"), ("jump-rope", "jump", "startup_landing")):
            for count in (2, 3):
                with self.subTest(sport=sport, count=count):
                    stamps = [1 + i * .4 for i in range(count)]
                    tracker = MotionBoundsTracker(sport)
                    confirmed(tracker, stamps, source)
                    self.assertEqual(tracker.state, STARTING)
                    bounds = tracker.finish(5)
                    self.assertEqual(bounds["state"], IDLE)
                    self.assertIsNone(bounds["effective_start_s"])
                    self.assertIsNone(bounds["effective_end_s"])
                    self.assertFalse(bounds["baseline_eligible"])
                    self.assertEqual(summarize(sport, [(event, t, 0) for t in stamps], 5,
                                               motion_bounds=bounds)["count"], count)

    def test_start_uses_occurrence_time_and_rope_requires_waveform(self):
        tracker = MotionBoundsTracker("jump-rope")
        confirmed(tracker, (1., 1.4, 1.8, 2.2), "startup_landing")
        self.assertIsNone(tracker.effective_start_s)
        tracker.update(2.9, ((2.6, "waveform"),))
        self.assertIsNone(tracker.effective_start_s)
        tracker.update(3.3, ((3., "waveform"),))
        self.assertEqual(tracker.effective_start_s, 1.)
        self.assertEqual(tracker.last_active_s, 3.)

    def test_start_requires_valid_intervals_span_and_regularity(self):
        for sport, times in (("running", (0, .24, .48, .72)), ("running", (0, .24, .48, 1.05)),
                             ("jump-rope", (0, .29, .58, 1.37)), ("jump-rope", (0, .2, .6, 1.))):
            with self.subTest(sport=sport, times=times):
                tracker = MotionBoundsTracker(sport)
                confirmed(tracker, times)
                self.assertIsNone(tracker.effective_start_s)
                tracker.break_motion(times[-1] + .01, "device_restart")
                self.assertEqual(tracker.state, IDLE)

    def test_warmup_resets_once_for_each_sport(self):
        for sport in ("running", "jump-rope"):
            with self.subTest(sport=sport):
                tracker = MotionBoundsTracker(sport)
                confirmed(tracker, (0, .4, .8, 1.2))
                self.assertEqual(tracker.effective_start_s, 0)
                tracker.break_motion(1.3, "pause")
                tracker.update(4.29)
                self.assertEqual(tracker.state, PAUSED)
                tracker.update(4.3)
                self.assertEqual(tracker.state, IDLE)
                self.assertIsNone(tracker.effective_start_s)
                self.assertEqual(tracker.active_event_count, 0)
                confirmed(tracker, (5, 5.4, 5.8, 6.2))
                tracker.break_motion(6.3, "pause")
                tracker.update(9.3)
                self.assertEqual(tracker.effective_start_s, 5)
                confirmed(tracker, (10,))
                self.assertEqual(tracker.state, ACTIVE)
                self.assertEqual(tracker.snapshot()["pauses"], [{"start_s": 6.3, "end_s": 10., "reason": "pause"}])

    def test_quiet_inactivity_resumes_in_one_round_and_ignores_idle_tail(self):
        for sport, threshold in (("running", .85), ("jump-rope", 1.)):
            with self.subTest(sport=sport):
                tracker = MotionBoundsTracker(sport)
                confirmed(tracker, (i * .4 for i in range(21)))
                tracker.update(8, axes=MOVING)
                for i in range(1, 84):
                    tracker.update(8 + i * .01, axes=QUIET)
                self.assertEqual(tracker.state, ACTIVE)
                tracker.update(8 + threshold + .08, axes=QUIET)
                self.assertEqual(tracker.state, PAUSED)
                self.assertEqual(tracker.snapshot()["pauses"], [])
                confirmed(tracker, (11, 11.4, 11.8))
                bounds = tracker.finish(18)
                self.assertEqual(bounds["effective_start_s"], 0)
                self.assertEqual(bounds["effective_end_s"], 11.8)
                self.assertAlmostEqual(bounds["trimmed_tail_s"], 6.2)
                self.assertEqual(bounds["pauses"], [{"start_s": 8., "end_s": 11., "reason": "inactivity"}])
                self.assertAlmostEqual(bounds["active_duration_s"], 8.8)
                self.assertEqual(bounds["active_event_count"], 24)
                json.dumps(bounds, allow_nan=False)

    def test_late_step_can_fill_a_provisional_pause(self):
        tracker = MotionBoundsTracker("running")
        confirmed(tracker, (0, .4, .8, 1.2))
        tracker.update(1.5, quiet_motion=True)
        tracker.update(2.1, quiet_motion=True)
        self.assertEqual(tracker.state, PAUSED)
        tracker.update(2.11, ((1.6, "step"), (2., "step")))
        self.assertEqual(tracker.state, ACTIVE)
        self.assertEqual(tracker.pauses, [])

    def test_replay_preserves_slowdown_and_gates_unresolved_clock_break(self):
        times = [2. + i * 60 / 175 for i in range(80)]
        for rate in (172, 168, 165, 160, 155, 150):
            times.append(times[-1] + 60 / rate)
        updates = [(stamp + .03, ((stamp, "step"),), {}) for stamp in times]
        end = times[-1] + 4
        bounds = compute_motion_bounds("running", updates, end)
        self.assertEqual(bounds["effective_start_s"], 2.)
        self.assertEqual(bounds["effective_end_s"], times[-1])
        self.assertEqual(bounds["active_event_count"], len(times))
        self.assertAlmostEqual(bounds["trimmed_tail_s"], 4)
        self.assertTrue(bounds["baseline_eligible"])
        updates.append((times[-1] + .25, (), {"break_reason": "device_restart"}))
        bounds = compute_motion_bounds("running", updates, end)
        self.assertEqual(bounds["rejection_reasons"], ["unresolved_clock_break"])

    def test_trimmed_head_and_tail_clock_breaks_do_not_reject_eligible_round(self):
        times = [12.0 + i * 60 / 170 for i in range(85)]
        updates = [
            (4.0, (), {"break_reason": "signal_gap"}),
            *[(stamp + .03, ((stamp, "step"),), {}) for stamp in times],
            (times[-1] + 2.0, (), {"break_reason": "signal_gap"}),
        ]
        bounds = compute_motion_bounds("running", updates, times[-1] + 5.0)
        self.assertTrue(bounds["baseline_eligible"])
        self.assertEqual(bounds["rejection_reasons"], [])
        self.assertEqual(bounds["pauses"], [])


class CaptureTests(unittest.TestCase):
    def test_capture_defers_origin_and_idle_does_not_complete_plan(self):
        spec = RoundPlan("capture-test", "runner", "running", 10, STARTED)
        for forced in (None, 10.):
            with self.subTest(forced=forced):
                capture = CaptureRhythm(start_round(spec), jump_gap_s=.2)
                steps = {80 + 16 * i for i in range(21)}
                for tick in range(601):
                    stamp = tick / 40
                    step_packet(capture, stamp, *((stamp,) if tick in steps else ()))
                    if tick < 128:
                        self.assertIsNone(capture.origin_s)
                result = capture.finish(ENDED, "user_stop", elapsed_s=forced)
                self.assertEqual(result.start_device_s, 2.)
                self.assertEqual(len(result.actions), 21)
                self.assertAlmostEqual(result.elapsed_s, 8. if forced is None else 10.)
                self.assertEqual(result.end_reason, "user_stop" if forced is None else "plan_complete")
                self.assertAlmostEqual(capture.snapshot()["motion_bounds"]["trimmed_tail_s"], 5.)

    def test_explicit_device_origin_survives_a_short_recording(self):
        spec = RoundPlan("manual", "runner", "running", 10, STARTED)
        capture = CaptureRhythm(start_round(spec), jump_gap_s=.2, actual_start=(0, .1))
        for tick in range(401):
            now = tick / 100
            step_packet(capture, now, *((now,) if tick in (12, 52) else ()))
        saved = capture.finish(ENDED, "user_stop")
        self.assertEqual(saved.actual_start_source, "manual-device-clock")
        self.assertEqual(saved.start_device_s, .1)
        self.assertAlmostEqual(saved.elapsed_s, .42)
        self.assertEqual(len(saved.actions), 2)


class StudioTests(unittest.TestCase):
    def test_status_end_event_archive_and_saved_summary_share_bounds(self):
        for sport, target, preset, version in (
                ("running", "3min", "running-dnb", "run-guide-v1"),
                ("jump-rope", "100", DEFAULT_SNAPSHOT["preset"], "rope-guide-v3")):
            with self.subTest(sport=sport), TemporaryDirectory() as directory:
                root = Path(directory)
                journal = Journal(root / "studio")
                live = LiveStudio(journal, root / "recordings")
                live.stop.set()
                live.guard.join()
                key = uuid4().hex
                running = sport == "running"
                speed = "effective_s" if running else "actions"
                prior = freeze_prior(None, sport, "right", STARTED, 180 if running else 100, speed)
                settings = {**DEFAULT_SNAPSHOT, "sport": sport, "mode": MODE, "preset": preset,
                            "rhythm_target": target, "guidance_version": version, "prior_baseline": prior}
                start = live.status()["server_mono"]
                take = live.take = Take(journal, root / "recordings", key, settings, "127.0.0.1", start, started_utc=STARTED)
                try:
                    for seq in range(25 * 60):
                        t = seq / 60
                        active = 2 <= t < 10 or 13 <= t < 20
                        if active and running:
                            axes = (0, 0, 4.6 if .06 < t % .36 < .13 else 1, 0, 135 * sin(t * 2 * pi / .72), 0)
                        elif active:
                            phase = t * pi * 2 * 112 / 60
                            axes = (.16 * sin(phase), 0, 1.35 + .95 * cos(phase),
                                    200 * sin(phase), 56 * cos(phase), 0)
                        else:
                            axes = QUIET
                        take.push(IMUSample(seq, round(t * 1e6), *axes), start + t, True)
                        if seq == 11 * 60 + 30:
                            self.assertEqual(live.status()["motion_bounds"]["state"], PAUSED)
                        if seq % 3 == 0:
                            take.advance_music(start + t)
                            take.forecast_rhythm(start + t)
                    status = live.status()
                    raw = (take.path / "imu_raw.csv").read_bytes()
                    self.assertEqual(live.finish(start + 25, "saved"), key)
                finally:
                    live.close()
                    take.csv.close()

                saved = journal.take(key)
                ended, = [event for event in saved["events"] if event.get("state") == "ended"]
                bounds = ended["motion_bounds"]
                self.assertEqual(status["motion_bounds"]["effective_start_s"], bounds["effective_start_s"])
                self.assertEqual(take.rhythm.origin, bounds["effective_start_s"])
                self.assertEqual(len(bounds["pauses"]), 1)
                self.assertGreater(bounds["trimmed_tail_s"], 4)
                self.assertEqual((take.path / "imu_raw.csv").read_bytes(), raw)
                self.assertEqual(raw.count(b"\n"), 25 * 60 + 1)
                archive, = load_rounds(take.path)
                self.assertAlmostEqual(archive.elapsed_s, bounds["effective_end_s"] - bounds["effective_start_s"])
                self.assertEqual(archive.end_reason, "saved")
                with journal.connect() as db:
                    db.execute("INSERT INTO motion_records(id, take_id, started, sport, wear, origin) VALUES (?, ?, ?, ?, ?, 'live')",
                               (key, key, STARTED, sport, "right"))
                    db.execute("INSERT INTO motion_summaries VALUES (?, 2, ?)", (key, encode({"count": -1})))
                    records = Records(journal, None, None)
                    summary = records.summary(db, records.row(db, key))
                    self.assertEqual(summary["motion_bounds"], bounds)
                    self.assertEqual(summary["count"], take.count)
                    self.assertLessEqual(status["count"], take.count)
                    payload = db.execute("SELECT payload FROM motion_summaries WHERE record_id=? AND version=?",
                                         (key, METRIC_VERSION)).fetchone()[0]
                    self.assertEqual(json.loads(payload), summary)


class SavedIMUTests(unittest.TestCase):
    def test_real_recordings_preserve_detector_events_and_trim_ends(self):
        fixtures = (
            ("running", "2026-11-16/100706_068655_e52fae57", (22, 25), (7, 10)),
            ("running", "2026-12-04/36c157f636af4557b02c43b59275c7eb", (12, 16), (18, 22)),
            ("jump-rope", "2026-11-04/125933_337845_8e4eafd3", (16, 19), (6, 9)),
        )
        root = Path(__file__).resolve().parents[1] / "data" / "recordings"
        for sport, key, head, tail in fixtures:
            with self.subTest(sport=sport, recording=key):
                frame = load_raw_csv(root / key / "imu_raw.csv")
                tracker = MotionBoundsTracker(sport)
                events, duration, breaks = source_events(frame, sport, bounds=tracker)
                self.assertEqual((events, duration, breaks), source_events(frame, sport))
                bounds = tracker.finish(duration)
                summary = summarize(sport, events, duration, breaks, motion_bounds=bounds)
                self.assertTrue(head[0] <= bounds["trimmed_head_s"] <= head[1], bounds)
                self.assertTrue(tail[0] <= bounds["trimmed_tail_s"] <= tail[1], bounds)
                self.assertEqual(bounds["effective_end_s"], summary["last"])
                self.assertGreaterEqual(summary["count"], bounds["active_event_count"])
                self.assertEqual(summary["motion_bounds"], bounds)


if __name__ == "__main__":
    unittest.main()
