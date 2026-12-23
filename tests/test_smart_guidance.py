"""Tests for subtle, bounded, phase-debiased personalized guidance."""

import ast
from math import cos, pi, sin
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4

from beatdance.imu_udp import IMUSample
from beatdance.studio.continuous import PROGRESSIVE_VERSION, ProgressiveGuide
from beatdance.studio.guidance import MODE
from beatdance.studio.journal import Journal, encode
from beatdance.studio.live import LiveStudio, Take
from beatdance.studio.live_rhythm import freeze_prior
from beatdance.studio.materials import Materials
from beatdance.studio.profiles import DEFAULT_SNAPSHOT
from beatdance.studio.records import Records
from beatdance.studio.running import resolve_running_target
from beatdance.studio.running_guide import RunningContinuousGuide
from beatdance.studio.smart_guidance import (
    ResponseMetrics,
    SmartGuidanceController,
    UserResponseTracker,
    aggregate_personal_guidance,
)
from beatdance.studio.works import Works

STARTED = "2026-12-09T00:00:00+00:00"
REPO_ROOT = Path(__file__).resolve().parents[1]


def make_metrics(
    *,
    count=12,
    lock_r=0.96,
    within_60ms=0.92,
    mean_phase_s=0.0,
    phase_bias_s=0.0,
    mad_ratio=0.02,
    observed_bpm=120.0,
    compliance=None,
    quadrant="pending",
):
    return ResponseMetrics(
        count=count,
        lock_r=lock_r,
        within_60ms=within_60ms,
        mean_phase_s=mean_phase_s,
        relative_phase_s=mean_phase_s - phase_bias_s,
        phase_bias_s=phase_bias_s,
        mad_ratio=mad_ratio,
        observed_bpm=observed_bpm,
        compliance=compliance,
        quadrant=quadrant,
    )


def _replay(guide, sections, until):
    actions = []
    for start, end, period in sections:
        actions.extend(start + i * period for i in range(int((end - start) / period) + 1))
    count = 0
    pulses = []
    for i in range(round(until / 0.025)):
        now = i * 0.025
        while count < len(actions) and actions[count] <= now + 1e-8:
            guide.observe({"estimated_s": actions[count], "source": next(iter(guide.sources))}, now)
            count += 1
        guide.motion_tick(now)
        pulses.extend(beat for beat, _ in guide.tick(now))
    return pulses


class SmartGuidanceControllerTests(unittest.TestCase):
    def test_phase_bias_calibration_handles_constant_lag_and_detects_extra_drift(self):
        tracker = UserResponseTracker()
        for k in range(16):
            beat_s = 10.0 + k * 0.5
            tracker.add_beat(beat_s, 120.0)
            tracker.add_action(beat_s + 0.050)  # constant +50 ms audio/BLE lag
        controller = SmartGuidanceController(intensity="match", prior_bpm=120.0, sport="jump-rope")

        first = tracker.measure_phrase(10.0, 17.5, observed_bpm=120.0, phase_bias_s=controller.phase_bias_s)
        d1 = controller.evaluate(first, music_bpm=120.0, qualified=True)
        self.assertEqual(d1["metrics"].quadrant, "synced_easy")
        self.assertAlmostEqual(controller.phase_bias_s, 0.050, places=3)
        self.assertAlmostEqual(d1["metrics"].relative_phase_s, 0.0, places=3)

        # Confirm hit rate respects calibrated bias
        rechecked = tracker.measure_phrase(10.0, 17.5, observed_bpm=120.0, phase_bias_s=controller.phase_bias_s)
        self.assertGreaterEqual(rechecked.within_60ms, 0.99)

        # Extra +45 ms lag beyond bias (total +95 ms) MUST trigger strained_hold
        drift_metrics = make_metrics(mean_phase_s=0.095, phase_bias_s=controller.phase_bias_s)
        d2 = controller.evaluate(drift_metrics, music_bpm=120.0, qualified=True)
        self.assertEqual(d2["metrics"].quadrant, "strained_hold")
        self.assertEqual(d2["action"], "hold")
        self.assertEqual(d2["arrangement_mode"], "support")

    def test_intensity_isolation_follow_match_push_and_cooldown_ceiling(self):
        # follow: never probes up even well below prior
        follow = SmartGuidanceController(intensity="follow", prior_bpm=135.0, sport="jump-rope")
        for _ in range(4):
            d = follow.evaluate(make_metrics(observed_bpm=120.0), music_bpm=120.0, qualified=True)
            self.assertNotEqual(d["action"], "probe_up")
            self.assertEqual(d["desired_bpm"], 120.0)

        # match (default, neutral pace_feel): never probes up when near prior
        match = SmartGuidanceController(intensity="match", prior_bpm=120.0, sport="jump-rope")
        for _ in range(4):
            d = match.evaluate(make_metrics(observed_bpm=120.0), music_bpm=120.0, qualified=True)
            self.assertEqual(d["action"], "maintain")
            self.assertEqual(d["arrangement_mode"], "normal")

        # push: bounded probe_up, then failed probe engages cooldown + session ceiling
        push = SmartGuidanceController(intensity="push", prior_bpm=120.0, sport="jump-rope")
        d1 = push.evaluate(make_metrics(observed_bpm=120.0), music_bpm=120.0, qualified=True)
        self.assertEqual(d1["action"], "probe_up")
        self.assertGreater(d1["target_bpm"], 120.0)
        self.assertLessEqual(d1["target_bpm"], 120.0 + push.probe_step_bpm + 1e-6)
        self.assertLessEqual(d1["target_bpm"], 120.0 * (1.0 + push.max_push_ratio) + 1e-6)
        self.assertEqual(d1["arrangement_mode"], "push")

        # Next phrase is strained -> cancels upward push, sets ceiling & 3-phrase cooldown
        d2 = push.evaluate(make_metrics(observed_bpm=120.5, mean_phase_s=0.060), music_bpm=121.5, qualified=True)
        self.assertEqual(d2["metrics"].quadrant, "strained_hold")
        self.assertEqual(d2["action"], "hold")
        self.assertEqual(push.probe_cooldown, 3)
        self.assertEqual(push.session_ceiling_bpm, 121.5)

        # During cooldown, easy phrases do not nag with probe_up
        for _ in range(2):
            d = push.evaluate(make_metrics(observed_bpm=121.5), music_bpm=121.5, qualified=True)
            self.assertNotEqual(d["action"], "probe_up")

    def test_arrangement_never_strips_voices_even_when_desynced(self):
        music = {
            "notes": [
                {"track": "bass", "pitch": 40},
                {"track": "harmony", "pitch": 60},
                {"track": "melody", "pitch": 67},
            ]
        }
        notes = [{"track": "kick", "velocity": 0.8}, {"track": "hat", "velocity": 0.5}]
        beat = {"target_s": 10.0, "drum_bpm": 120.0, "bar": 6, "beat": 1, "brightness": 0.5}

        rope = ProgressiveGuide(prior_median=120.0)
        d_rope = rope.smart_controller.evaluate(
            make_metrics(lock_r=0.20, within_60ms=0.10, observed_bpm=120.0),
            music_bpm=120.0,
            qualified=False,
        )
        self.assertEqual(d_rope["metrics"].quadrant, "desynced_follow")
        self.assertNotEqual(d_rope["arrangement_mode"], "minimal")
        rope.arrangement_mode = d_rope["arrangement_mode"]
        arranged_rope = rope.arrange(beat, notes, music)
        self.assertEqual({n["track"] for n in arranged_rope["music"]["notes"]}, {"bass", "harmony", "melody"})
        self.assertAlmostEqual(arranged_rope["notes"][0]["velocity"], 0.9)

        runner = RunningContinuousGuide("dnb", prior_median=165.0)
        d_run = runner.smart_controller.evaluate(
            make_metrics(lock_r=0.20, within_60ms=0.10, observed_bpm=165.0),
            music_bpm=165.0,
            qualified=False,
        )
        self.assertNotEqual(d_run["arrangement_mode"], "minimal")
        runner.arrangement_mode = d_run["arrangement_mode"]
        arranged_run = runner.arrange({**beat, "drum_bpm": 165.0, "jump_spm": 165.0}, notes, music)
        self.assertTrue(arranged_run["music"]["notes"])

    def test_match_mode_preserves_two_phrase_hysteresis_on_fatigue(self):
        guide = ProgressiveGuide(prior_median=120.0, intensity="match", adaptive=True)
        _replay(guide, [(0.3, 25.0, 0.5), (25.4, 67.0, 60.0 / 108.0)], 67.0)
        change = next(row for row in guide.decisions if row["reason"] == "change_start")
        self.assertEqual(len(change["evidence"]), 2)
        self.assertAlmostEqual(change["to_bpm"], 108.0)
        responses = [row for row in guide.decisions if row.get("axis") == "response"]
        self.assertTrue(responses)
        self.assertTrue(all(row["arrangement"] in ("normal", "support", "push") for row in responses))


class PersonalGuidanceAggregationTests(unittest.TestCase):
    def test_aggregate_bounds_and_low_responsiveness_cap(self):
        fast = aggregate_personal_guidance([{"pace_feel": "fast", "phase_values": [0.12], "compliance_values": []}] * 5)
        self.assertEqual(fast["source"], "personal")
        self.assertLess(fast["pace_bias_ratio"], 0.0)
        self.assertGreaterEqual(fast["pace_bias_ratio"], -0.03)
        self.assertLess(fast["probe_step_bpm"], 1.5)
        self.assertGreaterEqual(fast["probe_step_bpm"], 1.0)
        self.assertEqual(fast["phase_bias_s"], 0.08)

        slow = aggregate_personal_guidance([{"pace_feel": "slow", "phase_values": [-0.15], "compliance_values": [0.8]}] * 5)
        self.assertGreater(slow["pace_bias_ratio"], 0.0)
        self.assertLessEqual(slow["pace_bias_ratio"], 0.03)
        self.assertEqual(slow["phase_bias_s"], -0.08)

        low_resp = aggregate_personal_guidance([{"pace_feel": "slow", "phase_values": [], "compliance_values": [0.1, 0.2]}])
        self.assertLessEqual(low_resp["max_push_ratio"], 0.018)
        self.assertLessEqual(low_resp["probe_step_bpm"], 1.2)

    def test_records_personal_guidance_respects_causal_and_inclusion_boundaries(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            journal = Journal(root / "studio")
            materials = Materials(root)
            works = Works(journal, materials)
            records = Records(journal, materials, works)

            def add_take(take_id, started, *, sport="jump-rope", feel=None, included=1, deleted=0,
                         guided=True, phase=None, lock_r=0.92, count=12, compliance=None):
                snap = {
                    **DEFAULT_SNAPSHOT,
                    "sport": sport,
                    "guidance_version": PROGRESSIVE_VERSION if guided else None,
                    "assessment": {"effort": 5, "comfort": 6, "difficulty": 5, **({"pace_feel": feel} if feel else {})},
                }
                with journal.connect() as db:
                    db.execute(
                        "INSERT INTO takes(id, started, status, duration, snapshot, capture) VALUES (?,?,?,?,?,?)",
                        (take_id, started, "saved", 60.0, encode(snap), ""),
                    )
                    db.execute(
                        "INSERT INTO motion_records(id, capture, take_id, source_key, started, sport, wear, origin, deleted, include_in_baseline) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (uuid4().hex, None, take_id, None, started, sport, "left", "live", deleted, included),
                    )
                    if phase is not None:
                        payload = {
                            "version": 1, "performance_id": take_id, "segment": 0, "seq": 1,
                            "kind": "smart_response", "at_s": 20.0, "count": count,
                            "lock_r": lock_r, "mean_phase_s": phase, "compliance": compliance,
                        }
                        db.execute(
                            "INSERT INTO take_events(take_id, seq, kind, at_s, payload) VALUES (?,?,?,?,?)",
                            (take_id, 1, "smart_response", 20.0, encode(payload)),
                        )

            cutoff = "2026-12-10T00:00:00+00:00"
            add_take("t1", "2026-12-09T00:00:00+00:00", feel="fast", phase=0.042, compliance=0.25)
            add_take("t2", "2026-12-08T00:00:00+00:00", feel="fast", phase=0.038, compliance=0.20)
            # Must all be excluded:
            add_take("t_future", "2026-12-10T00:00:00+00:00", feel="slow", phase=-0.07)
            add_take("t_excluded", "2026-12-09T12:00:00+00:00", feel="slow", included=0, phase=-0.07)
            add_take("t_deleted", "2026-12-09T11:00:00+00:00", feel="slow", deleted=1, phase=-0.07)
            add_take("t_other_sport", "2026-12-09T10:00:00+00:00", sport="running", feel="slow", phase=-0.07)
            add_take("t_unguided", "2026-12-09T09:00:00+00:00", guided=False, feel="slow", phase=-0.07)

            profile = records.personal_guidance("jump-rope", cutoff)
            self.assertEqual(profile["source"], "personal")
            self.assertEqual(profile["feedback_count"], 2)
            self.assertLess(profile["pace_bias_ratio"], 0.0)
            self.assertAlmostEqual(profile["phase_bias_s"], 0.040, delta=0.003)
            self.assertLessEqual(profile["probe_step_bpm"], 1.2)
            self.assertLessEqual(profile["max_push_ratio"], 0.018)


class LiveIntegrationAndAndroidAnchorTests(unittest.TestCase):
    def test_live_takes_log_smart_response_and_expose_status_fields(self):
        for sport, target, preset, version in (
                ("running", "400m", "running-dnb", "run-guide-v1"),
                ("jump-rope", "100", "classic", "rope-guide-v3")):
            with self.subTest(sport=sport), TemporaryDirectory() as directory:
                root = Path(directory)
                journal = Journal(root / "studio")
                materials = Materials(root)
                works = Works(journal, materials)
                records = Records(journal, materials, works)
                key = uuid4().hex
                running = sport == "running"
                duration = resolve_running_target(target)["duration_s"] if running else 100
                prior = freeze_prior(None, sport, "right", STARTED, duration, "elapsed_s" if running else "actions")
                personal = records.personal_guidance(sport, STARTED)
                settings = {
                    **DEFAULT_SNAPSHOT, "sport": sport, "mode": MODE,
                    "rhythm_target": target, "guidance_version": version,
                    "guidance_intensity": "match",
                    "personal_guidance": personal,
                    "prior_baseline": prior, "wear": "right",
                }
                if running:
                    settings["preset"] = preset
                take = Take(journal, root / "recordings", key, settings, "127.0.0.1", 1000, started_utc=STARTED)
                try:
                    for seq in range(1800):
                        elapsed = seq / 60
                        now = 1000 + elapsed
                        if running:
                            stride = elapsed % 0.36
                            axes = (0, 0, 4.6 if 0.06 < stride < 0.13 else 1, 0, 135 * sin(elapsed * 2 * pi / 0.72), 0)
                        else:
                            phase = elapsed * pi * 2 * 112 / 60
                            axes = (0.16 * sin(phase), 0, 1.35 + 0.95 * cos(phase), 200 * sin(phase), 56 * cos(phase), 0)
                        take.push(IMUSample(seq, round(elapsed * 1e6), *axes), now, True)
                        if seq % 3 == 0:
                            take.advance_music(now)
                            take.forecast_rhythm(now)
                    take.finish(1030, "saved")
                finally:
                    take.csv.close()

                saved = journal.take(key)
                self.assertIn("personal_guidance", saved["snapshot"])
                responses = [e for e in saved["events"] if e["kind"] == "smart_response"]
                self.assertTrue(responses, f"expected smart_response events for {sport}")
                self.assertTrue(all(e["arrangement"] in ("normal", "support", "push") for e in responses))

                studio = LiveStudio(journal, root / "recordings")
                studio.records = records
                studio.take = take
                try:
                    status = studio.status()
                    pr = status["personal_rhythm"]
                    self.assertEqual(pr["guidance_intensity"], "match")
                    self.assertIn("response_quadrant", pr)
                    self.assertEqual(pr["personal_guidance"], personal)
                finally:
                    studio.take = None
                    studio.stop.set()

    def test_android_prepare_studio_live_anchors_remain_unique(self):
        script = (REPO_ROOT / "android" / "scripts" / "prepare_studio.py").read_text(encoding="utf-8")
        live_src = (REPO_ROOT / "beatdance" / "studio" / "live.py").read_text(encoding="utf-8")
        tree = ast.parse(script)
        anchors = []
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id == "replace_once"
                    and len(node.args) == 3
                    and isinstance(node.args[1], ast.Constant)
                    and isinstance(node.args[1].value, str)):
                target_arg = node.args[0]
                is_live = (
                    (isinstance(target_arg, ast.Name) and target_arg.id == "live")
                    or (isinstance(target_arg, ast.BinOp)
                        and isinstance(target_arg.right, ast.Constant)
                        and target_arg.right.value == "live.py")
                )
                if is_live:
                    anchors.append(node.args[1].value)
        self.assertGreaterEqual(len(anchors), 15)
        for anchor in anchors:
            self.assertEqual(live_src.count(anchor), 1, f"Android anchor broken: {anchor!r}")
