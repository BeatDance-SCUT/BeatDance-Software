"""Coverage for Studio's personal reference, continuous clock and research export."""

import importlib.util
from math import cos, pi, sin
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4

import numpy as np

from beatdance.imu_udp import IMUSample
from beatdance.rhythm_capture import load_rounds
from beatdance.rhythm_fpca import RUNNING_FPCA_VERSION
from beatdance.rhythm_online import GRUForecast, _network
from beatdance.studio.continuous import CONTINUOUS_VERSIONS, ProgressiveGuide
from beatdance.studio.guidance import MODE
from beatdance.studio.guidance_review import take_review
from beatdance.studio.journal import Journal, encode
from beatdance.studio.live import Take
from beatdance.studio.live_rhythm import freeze_prior
from beatdance.studio.profiles import DEFAULT_SNAPSHOT
from beatdance.studio.records import Records, summarize
from beatdance.studio.running import resolve_running_target
from beatdance.studio.running_guide import RunningContinuousGuide
from beatdance.studio.trend_baseline import MODEL_DIR, project
from beatdance.studio.works import active_beats

STARTED = "2026-12-09T00:00:00+00:00"


def run_summary(seconds, period=.4):
    return summarize("running", [("step", i * period, 0) for i in range(int(seconds / period) + 1)], seconds)


class PersonalTrendTests(unittest.TestCase):
    def test_effective_progress_drops_the_gap_and_keeps_both_run_scales(self):
        events = [("step", i * .5, 0) for i in range(31)]
        events += [("step", 25 + i * .375, 1) for i in range(41)]
        summary = summarize("running", events, 40, [(17., "gap"), (21., "pause")])
        rate, clock, runs = project(summary)
        self.assertEqual(summary["effective"], 30)
        self.assertEqual(rate[:10], [120.] * 10)
        self.assertEqual(rate[11:], [160.] * 10)
        self.assertIsNone(rate[10])
        self.assertIsNone(clock[10])
        self.assertEqual((clock[0], clock[9], clock[11], clock[-1]), (0., 13.5, 26.5, 40.))
        self.assertEqual(runs[:11], [0] * 10 + [None])

    def test_cached_legacy_records_use_length_wear_and_strict_history_cutoff(self):
        with TemporaryDirectory() as directory:
            journal = Journal(directory)
            records = Records(journal, None, None)

            def put(key, started, seconds, wear="right", origin="capture", deleted=0):
                with journal.connect() as db:
                    db.execute("""INSERT INTO motion_records (id, started, sport, wear, origin, deleted)
                                   VALUES (?, ?, 'running', ?, ?, ?)""", (key, started, wear, origin, deleted))
                    db.execute("INSERT INTO motion_summaries VALUES (?, 1, ?)", (key, encode(run_summary(seconds))))

            put("target", STARTED, 40)
            put("future", "2026-12-10T00:00:00+00:00", 40)
            put("same-date", STARTED, 40)
            put("synthetic", "2026-12-08T16:00:00+00:00", 40, origin="synthetic")
            put("deleted", "2026-12-08T14:00:00+00:00", 40, deleted=1)
            put("other-wear", "2026-12-08T12:00:00+00:00", 35, wear="left")
            put("long", "2026-12-08T00:00:00+00:00", 110)
            start = "2026-12-07T00:00:00+00:00"
            put("first", start, 39, origin="import")
            warming = records.baseline("target")["trend"]
            self.assertEqual(warming["history_ids"], ["other-wear", "first"])
            self.assertTrue(warming["broadened"])
            self.assertEqual(warming["status"], "warming")
            self.assertEqual(warming["band"]["low"], [None] * 21)
            put("second", "2026-12-06T00:00:00+00:00", 31, origin="live")
            put("third", "2026-12-05T00:00:00+00:00", 52)
            result = records.baseline("target")
            ready = result["trend"]
            self.assertEqual(result["previous"]["id"], "other-wear")
            self.assertEqual(ready["history_ids"], ["first", "second", "third"])
            self.assertFalse(ready["broadened"])
            self.assertEqual(ready["status"], "ready")
            np.testing.assert_allclose(ready["band"]["low"], [150.] * 21)
            self.assertAlmostEqual(ready["phases"]["start_delta"], 0)


class ProgressiveGuideTests(unittest.TestCase):
    def replay(self, guide, sections, until, *, blackout=None):
        actions = []
        for start, end, period in sections:
            actions.extend(start + i * period for i in range(int((end - start) / period) + 1))
        count = 0
        pulses = []
        for i in range(round(until / .025)):
            now = i * .025
            if blackout is not None and abs(now - blackout) < 1e-8:
                guide.break_motion(now, "signal_gap")
            while count < len(actions) and actions[count] <= now + 1e-8:
                guide.observe({"estimated_s": actions[count], "source": next(iter(guide.sources))}, now)
                count += 1
            guide.motion_tick(now)
            pulses.extend(guide.tick(now))
        self.assertFalse(any(missed for _, missed in pulses))
        return [beat for beat, _ in pulses]

    def check_grid(self, beats):
        self.assertTrue(beats)
        for a, b in zip(beats, beats[1:]):
            self.assertEqual(b["number"], a["number"] + 1)
            self.assertAlmostEqual(b["target_s"] - a["target_s"], 60 / a["drum_bpm"])
            self.assertLessEqual(abs(b["drum_bpm"] - a["drum_bpm"]), 1.00001)

    def test_running_accelerates_in_settling_and_holds_clock_through_stop_and_gap(self):
        guide = RunningContinuousGuide("dnb")
        sections = [(.25, 3.3, .43), (3.68, 18., .36), (26.25, 39., .36), (47.25, 57., .36)]
        beats = self.replay(guide, sections, 56, blackout=39.25)
        phases = [row for row in guide.decisions if row.get("axis") == "phase"]
        self.assertEqual([p["reason"] for p in phases[:3]], ["listening", "settling", "guiding"])
        self.assertGreaterEqual(phases[2]["bpm"], 160.)
        self.assertEqual([p["trigger"] for p in phases if p["reason"] == "break_hold"],
                         ["motion_stopped", "signal_gap"])
        for start in (18., 39.25):
            held = [beat for beat in beats if start < beat["target_s"] < start + 8.]
            self.assertGreaterEqual(len(held), 20)
            self.assertEqual(len({beat["drum_bpm"] for beat in held}), 1)
        self.check_grid(beats)

    def test_rope_requires_qualified_phrases_before_fatigue_fallback(self):
        guide = ProgressiveGuide(prior_median=120, adaptive=True)
        guide.forecast_slow = True
        beats = self.replay(guide, [(.3, 25., .5), (25.4, 67., 60 / 108)], 67)
        self.check_grid(beats)
        support = next(row for row in guide.decisions if row["reason"] == "hold_forecast")
        change = next(row for row in guide.decisions if row["reason"] == "change_start")
        self.assertLess(support["at_s"], change["at_s"])
        self.assertEqual(len(change["evidence"]), 2)
        self.assertTrue(all(evidence["qualified"] for evidence in change["evidence"]))
        self.assertAlmostEqual(change["to_bpm"], 108.)
        for a, b in zip(beats, beats[1:]):
            self.assertLessEqual(abs(b["drum_bpm"] - a["drum_bpm"]), .50001)

    def test_clock_continuous_versions_use_receipt_supersession_and_cutoff(self):
        beats = [{"kind": "beat", "seq": i, "beat": {"target_s": t}}
                 for i, t in ((1, 2.), (2, 2.5), (3, 3.5))]
        beats[1]["supersedes"] = 1
        for version in CONTINUOUS_VERSIONS:
            take = {"snapshot": {"guidance_version": version},
                    "events": [*beats, {"kind": "transport", "reason": "end", "at_s": 3.}],
                    "receipts": [{"kind": "scheduled", "seq": i} for i in (1, 2, 3)]}
            self.assertEqual(active_beats(take), ([{"target_s": 2.5}], 0))


class LiveRoundTests(unittest.TestCase):
    def test_fixed_plan_archives_share_confirmed_actions_and_preserve_breaks(self):
        for sport, target, preset, version in (
                ("running", "400m", "running-dnb", "run-guide-v1"),
                ("jump-rope", "100", "classic", "rope-guide-v3")):
            with self.subTest(sport=sport), TemporaryDirectory() as directory:
                root = Path(directory)
                journal = Journal(root / "studio")
                key = uuid4().hex
                running = sport == "running"
                wear = "right"
                duration = resolve_running_target(target)["duration_s"] if running else 100
                prior = freeze_prior(None, sport, wear, STARTED, duration, "elapsed_s" if running else "actions")
                settings = {**DEFAULT_SNAPSHOT, "sport": sport, "mode": MODE,
                            "rhythm_target": target, "guidance_version": version, "prior_baseline": prior, "wear": wear}
                if running:
                    settings["preset"] = preset
                take = Take(journal, root / "recordings", key, settings, "127.0.0.1", 1000, started_utc=STARTED)
                try:
                    for seq in range(2100):
                        elapsed = seq / 60
                        now = 1000 + elapsed
                        if seq == 905:
                            take.break_motion(now, "signal_gap")
                        if not 15 <= elapsed < 23:
                            if running:
                                stride = elapsed % .36
                                axes = (0, 0, 4.6 if .06 < stride < .13 else 1, 0, 135 * sin(elapsed * 2 * pi / .72), 0)
                            else:
                                phase = elapsed * pi * 2 * 112 / 60
                                axes = (.16 * sin(phase), 0, 1.35 + .95 * cos(phase), 200 * sin(phase), 56 * cos(phase), 0)
                            take.push(IMUSample(seq, round(elapsed * 1e6), *axes), now, True)
                        if seq % 3 == 0:
                            take.advance_music(now)
                            take.forecast_rhythm(now)
                    take.finish(1035, "saved")
                finally:
                    take.csv.close()
                saved = journal.take(key)
                record, = load_rounds(take.path)
                self.assertEqual(record.plan.feedback, "studio-guide")
                self.assertEqual(record.plan.plan_length, duration)
                self.assertTrue((take.path / "rhythm_baseline.json").is_file())
                self.assertGreater(len(record.actions), 30)
                self.assertTrue(any(end - start >= 8 for start, end in record.gaps))
                self.assertTrue(all(action.available_s >= action.event_s for action in record.actions))
                guide = take_review(saved)
                self.assertEqual(guide["version"], version)
                self.assertTrue(guide["forecasts"])
                self.assertTrue(any(row["trigger"] == "signal_gap" for row in guide["phases"]))
                if running:
                    self.assertEqual(record.baseline.model_version, RUNNING_FPCA_VERSION)
                    self.assertTrue(all(row["method"] == "running-ewma-decay-v1" for row in guide["forecasts"]))
                    self.assertEqual(len(guide["forecasts"]), len(record.predictions))
                gap = [beat for beat in guide["beats"] if 15.1 <= beat["time_s"] < 23]
                self.assertGreaterEqual(len(gap), 13)
                self.assertFalse(any(beat["status"] == "missed" for beat in gap))
                self.assertTrue(all(b["number"] == a["number"] + 1 for a, b in zip(gap, gap[1:])))


class GRUParityTests(unittest.TestCase):
    @unittest.skipUnless(importlib.util.find_spec("torch"), "PyTorch is needed only to check parity")
    def test_numpy_matches_torch_forward_with_published_400m_weights(self):
        import torch

        model = GRUForecast.load(MODEL_DIR / "gru.json")
        artifact = model.artifact
        expected = _network(torch, 6, artifact["hidden_size"])
        expected.load_state_dict({key: torch.tensor(value) for key, value in artifact["weights"].items()})
        rng = np.random.default_rng(56)
        for size in range(1, 19):
            rows = rng.normal(size=(size, 8)).astype(np.float32)
            context = rng.normal(size=8).astype(np.float32)
            with torch.no_grad():
                result = expected(torch.from_numpy(rows[None]), torch.from_numpy(context[None]),
                                  torch.tensor([size]))[0].numpy()
            np.testing.assert_allclose(model._forward(rows, context), result, rtol=0, atol=1e-5)


class BaselineControlTests(unittest.TestCase):
    def test_baseline_inclusion_toggle_and_overview(self):
        from beatdance.studio.materials import Materials
        from beatdance.studio.works import Works

        with TemporaryDirectory() as directory:
            root = Path(directory)
            journal = Journal(root / "studio")
            materials = Materials(root)
            works = Works(journal, materials)
            records = Records(journal, materials, works)

            def put(key, started, seconds, *, included=1):
                with journal.connect() as db:
                    db.execute("""INSERT INTO motion_records (id, started, sport, wear, origin, deleted, include_in_baseline)
                                   VALUES (?, ?, 'running', 'right', 'capture', 0, ?)""", (key, started, included))
                    db.execute("INSERT INTO motion_summaries VALUES (?, 4, ?)", (key, encode(run_summary(seconds))))

            put("r1", "2026-12-01T00:00:00+00:00", 40, included=1)
            put("r2", "2026-12-02T00:00:00+00:00", 40, included=1)
            put("r3", "2026-12-03T00:00:00+00:00", 40, included=0)
            put("target", "2026-12-04T00:00:00+00:00", 40, included=1)

            overview_before = records.baseline_overview("running", "2026-12-05T00:00:00+00:00")
            self.assertEqual(overview_before["total_count"], 4)
            self.assertEqual(overview_before["included_count"], 3)
            self.assertEqual(overview_before["excluded_count"], 1)
            self.assertEqual(overview_before["eligible_count"], 3)
            self.assertEqual(overview_before["status"], "ready")

            base_before = records.baseline("target")
            self.assertEqual(base_before["trend"]["history_count"], 2)

            records.set_baseline_inclusion("r3", True)
            base_after = records.baseline("target")
            self.assertEqual(base_after["trend"]["history_count"], 3)
            self.assertEqual(base_after["trend"]["status"], "ready")

            records.set_baseline_inclusion("r1", False)
            overview_after = records.baseline_overview("running", "2026-12-05T00:00:00+00:00")
            self.assertEqual(overview_after["excluded_count"], 1)
            self.assertEqual(records.detail("r1")["include_in_baseline"], False)

    def test_end_with_include_in_baseline_false_preserves_archive_and_excludes_from_baseline(self):
        from beatdance.studio.materials import Materials
        from beatdance.studio.works import Works

        with TemporaryDirectory() as directory:
            root = Path(directory)
            journal = Journal(root / "studio")
            recordings = root / "recordings"
            materials = Materials(root)
            materials.store.recordings = recordings
            works = Works(journal, materials)
            records = Records(journal, materials, works)
            key = uuid4().hex
            snapshot = {**DEFAULT_SNAPSHOT, "sport": "running", "preset": "running-dnb",
                        "mode": MODE, "guidance_version": RunningContinuousGuide.version,
                        "guidance_intensity": "push", "rhythm_target": "free",
                        "running_target": resolve_running_target("free"),
                        "prior_baseline": freeze_prior(None, "running", "right", STARTED, None, "elapsed_s")}
            take = Take(journal, recordings, key, snapshot, "127.0.0.1", 1000.0, started_utc=STARTED)
            try:
                for step in range(40):
                    now = 1000.5 + step * 0.4
                    take.push(IMUSample(step + 1, round((step * 0.4) * 1e6), 0, 0, 4.5, 0, 120.0, 0), now, True)
                take.finish(1020.0, "saved", include_in_baseline=False)
            finally:
                take.csv.close()
            self.assertTrue((take.path / "imu_raw.csv").is_file())
            self.assertTrue((take.path / "rhythm_round.json").is_file())
            detail = records.detail(key, take_alias=True)
            self.assertFalse(detail["include_in_baseline"])
            self.assertEqual(records.baseline_overview("running", "2026-12-10T00:00:00+00:00")["excluded_count"], 1)
