"""Five-jump references, restart-aware predictions, and Studio round export."""

from dataclasses import replace
from datetime import timedelta
from importlib.util import find_spec
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

import numpy as np

from beatdance.motion_bounds import MotionBoundsTracker
from beatdance.personal_rhythm import (Action, ActiveRound, Point, RoundPlan, RoundRecord, UNITS,
                                       jump_baseline_at, measure, utc_time)
from beatdance.recordings import load_raw_csv
from beatdance.rhythm_capture import ROUND_FILE, read_round
from beatdance.rhythm_fpca import JumpFPCA, fit_jump_fpca, jump_plan
from beatdance.rhythm_online import (GRUForecast, JUMP_GRU_VERSION, JumpEWMA, JumpGRUForecast, _network,
                                    _running_context, _standardize, fit_jump_gru, issues, jump_features)
from beatdance.studio.jump_rope import resolve_jump_target
from beatdance.studio.live_rhythm import LiveRhythm, freeze_prior
from beatdance.studio.records import source_events
from beatdance.studio.trend_baseline import jump_online_model, studio_jump_plan


START = "2026-12-08T01:00:00+00:00"


def at(days):
    return (utc_time(START) + timedelta(days=days)).isoformat()


def action(index, stamp, span=0, delay=0):
    return Action(index, stamp, stamp + delay, span, source="waveform")


def fixture(day, target, person, cruise, trend=0., *, feedback="off"):
    plan = jump_plan(f"round-{day}", person, target, at(day), feedback=feedback)
    baseline = fit_jump_fpca([], plan.started_at).predict(plan)
    points = tuple(Point(x, cruise + (x - 15 if x <= 15 else trend * (x / (target or 45) - .5)),
                         span=0, reason="valid") for x in range(5, (target or 45) + 1, 5))
    return RoundRecord(plan, baseline, at(day + .01), 100., "fixture", points)


class WindowTests(TestCase):
    def test_legacy_and_nonoverlapping_five_jump_windows_with_causal_availability(self):
        plan = jump_plan("open", "p", None, START)
        legacy = RoundPlan("legacy", "p", "jump-rope", 30, START)
        stamps = (0., .30, .75, 1.11, 1.60, 1.92, 2.28, 2.64, 3., 3.36, 3.72)
        events = tuple(action(i, stamp, delay=.12) for i, stamp in enumerate(stamps, 1))
        self.assertEqual((legacy.stride, UNITS[legacy.sport]), (1, "jumps/s"))
        self.assertEqual(measure(legacy, events, elapsed_s=4)[1].value, 1 / .30)
        visible = measure(plan, events, elapsed_s=4, as_of=3.4)
        self.assertEqual([point.x for point in visible], [5])
        points = measure(plan, events, elapsed_s=4, as_of=4)
        self.assertEqual([point.x for point in points], [5, 10])
        self.assertAlmostEqual(points[0].value, 150.)
        self.assertAlmostEqual(points[1].value, 240 / (3.36 - 1.92))

    def test_trip_inside_window_and_at_boundary_reset_residual(self):
        plan = jump_plan("trips", "p", None, START)
        baseline = fit_jump_fpca([], START).predict(plan)
        stamps = [i * .35 + (2. if i >= 7 else 0.) + (2. if i >= 15 else 0.) for i in range(20)]
        points = measure(plan, [action(i, stamp) for i, stamp in enumerate(stamps, 1)], elapsed_s=20)
        self.assertEqual([point.pause_count for point in points], [0, 1, 1, 2])
        self.assertEqual([point.since_restart for point in points], [1, 0, 1, 1])
        self.assertEqual(points[1].reason, "interruption")
        self.assertIsNone(points[1].value)
        self.assertTrue(points[-1].interrupted)
        self.assertIsNotNone(points[-1].value)
        rows, residual = jump_features(plan, baseline, points, .6)
        self.assertEqual(rows.shape, (1, 10))
        np.testing.assert_allclose(rows[0, 3:6], [0., 0., 0.])
        np.testing.assert_allclose(rows[0, 6:], [1., 1., np.log(2), np.log(3)])
        self.assertAlmostEqual(residual, points[-1].value - jump_baseline_at(baseline, 20))

    def test_explicit_gap_and_device_segment_split_even_with_short_intervals(self):
        plan = jump_plan("clock", "p", 30, START)
        actions = [action(i, i * .4) for i in range(1, 11)]
        actions[7] = replace(actions[7], segment=1)
        actions[8] = replace(actions[8], segment=1)
        actions[9] = replace(actions[9], segment=1)
        points = measure(plan, actions, [(1.1, 1.2)], elapsed_s=5)
        self.assertEqual([(p.reason, p.pause_count) for p in points], [("interruption", 1), ("interruption", 2)])

    def test_available_windows_archive_past_arbitrary_target(self):
        plan = jump_plan("long", "p", 33, START)
        baseline = fit_jump_fpca([], START).predict(plan)
        active = ActiveRound(plan, baseline, JumpEWMA())
        for i in range(1, 46):
            event = action(i, (i - 1) * .4, delay=.1)
            active.observe(event.available_s, [event])
        self.assertEqual([row.position for row in active.predictions], list(range(5, 46, 5)))
        self.assertEqual(active.latest.coordinates, (50, 55, 60, 65, 70, 75))
        record = active.finish_round(at(.02), end_reason="saved")
        self.assertEqual(len(record.actions), 45)
        self.assertEqual(record.completion, 1.)
        self.assertEqual(len(tuple(issues(record, baseline))), 8)

    def test_late_confirmation_scores_only_future_occurrences(self):
        plan = jump_plan("delayed", "p", None, START)
        baseline = fit_jump_fpca([], START).predict(plan)
        active = ActiveRound(plan, baseline, JumpEWMA())
        for start, now in ((1, 4.3), (6, 4.4), (11, 6.1)):
            batch = [Action(i, i * .4, now, 0) for i in range(start, start + 5)]
            active.observe(now, batch)
        record = active.finish_round(at(.01), end_reason="saved")
        issue = next(issues(record, baseline))
        self.assertEqual((issue.position, issue.targets), (5, (15,)))


class FPCATests(TestCase):
    def test_shared_absolute_start_interpolated_body_and_feedback_isolation(self):
        history = [fixture(-4, 60, "a", 125., -20.), fixture(-3, 500, "b", 165., 30.),
                   fixture(-2, None, "c", 145.), fixture(-1, 100, "d", 215., 20., feedback="studio-guide")]
        model = fit_jump_fpca(history, START)
        model = JumpFPCA.from_dict(json.loads(json.dumps(model.to_dict(), allow_nan=False)))
        targets = (60, 123, 500, None, 2000)
        predictions = [model.predict(jump_plan("prediction", "new", n, START), history) for n in targets]
        self.assertEqual(predictions[0].unit, "jpm")
        self.assertTrue(predictions[0].cruise_level < predictions[1].cruise_level < predictions[2].cruise_level)
        self.assertGreater(predictions[1].duration_support, 0.)
        self.assertNotEqual(predictions[1].values[3], predictions[1].values[-1])
        for n, baseline in zip(targets, predictions):
            np.testing.assert_allclose(np.asarray(baseline.values[:3]) - baseline.cruise_level,
                                       np.asarray(predictions[0].values[:3]) - predictions[0].cruise_level)
            self.assertNotIn("round--1", baseline.history_round_ids)
            if n is None:
                self.assertEqual(set(baseline.values[3:]), {baseline.cruise_level})
                self.assertEqual(jump_baseline_at(baseline, 12345), baseline.cruise_level)
            else:
                self.assertEqual(len(set(baseline.values[-7:])), 1)

    def test_planned_body_can_learn_from_new_personal_round_after_open_only_fit(self):
        population = [fixture(-4, None, "other", 145.)]
        personal = [fixture(-2, 100, "p", 150., 40.)]
        model = fit_jump_fpca(population, at(-3))
        prediction = model.predict(jump_plan("next", "p", 100, START), personal)
        self.assertGreater(prediction.values[-1], prediction.values[7])


class LiveTests(TestCase):
    def test_resolve_count_timed_and_override(self):
        self.assertFalse(resolve_jump_target("free")["plan_known"])
        for n in (100, 200, 300, 500):
            self.assertEqual(resolve_jump_target(str(n))["jump_count"], n)
        self.assertEqual(resolve_jump_target("planned", 137)["jump_count"], 137)
        self.assertEqual(resolve_jump_target("planned", duration_s=90)["jump_count"], 225)
        self.assertEqual(resolve_jump_target("planned", duration_s=60, cadence_jpm=164.5)["jump_count"], 165)
        self.assertEqual(resolve_jump_target("planned", duration_s=1800)["jump_count"], 2000)
        resolved = resolve_jump_target("planned", 172, 90, cadence_jpm=160)
        self.assertEqual((resolved["jump_count"], resolved["estimated_jump_count"], resolved["count_override"]),
                         (172, 240, True))
        for args in (("planned", 29), ("planned", 2001), ("planned", 100., None), ("planned", None, 1801),
                     ("free", None, 60), ("600",), ("planned", True)):
            with self.subTest(args=args), self.assertRaises(ValueError):
                resolve_jump_target(*args)

    def test_live_issues_and_free_archive_have_matching_units_and_no_end(self):
        target = resolve_jump_target("free")
        plan = studio_jump_plan("trial", "test", START, "wrist", target, False)
        prior = freeze_prior(None, "jump-rope", "wrist", START, None, "actions", plan=plan)
        tracker = MotionBoundsTracker("jump-rope")
        rhythm = LiveRhythm({"sport": "jump-rope", "wear": "wrist", "profile": "test", "rhythm_target": "free",
                             "jump_target": target, "prior_baseline": prior}, "trial", START, tracker)
        reports = []
        for i in range(50):
            stamp = i * .4 + (3. if i >= 26 else 0.)
            now = stamp + .04
            tracker.update(now, [(stamp, "waveform")])
            rhythm.update_motion(now, [(stamp, 0, stamp, "waveform", True)])
            if result := rhythm.forecast(now):
                reports.append(result)
        self.assertTrue(reports)
        self.assertEqual([row["in_jumps"] for row in reports[-1]["forecast_next"]], [5, 10, 15, 20, 25, 30])
        with TemporaryDirectory() as directory:
            rhythm.finish(Path(directory), now, "saved")
            archive = read_round(Path(directory) / ROUND_FILE)
        self.assertIsNone(archive.plan.plan_length)
        self.assertEqual(archive.label_version, "jumprope-five-jump-labels-v1")
        self.assertEqual(len(archive.actions), 50)
        self.assertEqual(archive.baseline.unit, "jpm")
        self.assertEqual(archive.points[-1].pause_count, 1)
        self.assertEqual(len(reports), len(archive.predictions))
        self.assertEqual(archive.predictions[-1].coordinates[-1], 80)

    def test_real_fast_start_retains_225_confirmations(self):
        path = Path("data/recordings/2026-12-04/169f66e7a51b4adea183aabc64ae2693/imu_raw.csv")
        tracker = MotionBoundsTracker("jump-rope")
        events, duration, _ = source_events(load_raw_csv(path), "jump-rope", bounds=tracker)
        bounds = tracker.finish(duration)
        self.assertEqual(bounds["active_event_count"], len(events))
        self.assertEqual(len(events), 225)
        self.assertAlmostEqual(bounds["effective_start_s"], 1.968, places=3)


@skipUnless(find_spec("torch"), "PyTorch is needed for training and parity")
class JumpGRUTests(TestCase):
    def test_training_serialization_parity_and_safe_gates(self):
        import torch

        feedback = "studio-motion"
        records = []
        baselines = {}
        for d in range(-5, -1):
            plan = jump_plan(f"train-{d}", "p", None, at(d), feedback=feedback)
            baseline = fit_jump_fpca(records, plan.started_at).predict(plan, records)
            baselines[plan.round_id] = baseline
            active = ActiveRound(plan, baseline, JumpEWMA())
            stamp = 0.
            for i in range(1, 51):
                span = int(i >= 17)
                stamp += (.36 if i < 30 else .4) + (1.4 if i == 17 else 0.)
                active.observe(stamp, [action(i, stamp, span)])
            records.append(active.finish_round(at(d + .01), end_reason="saved"))

        thread_count = torch.get_num_threads()
        try:
            torch.set_num_threads(1)
            model = fit_jump_gru(records, baselines, at(-2), START, feedback=feedback, epochs=2, hidden_size=4)
        finally:
            torch.set_num_threads(thread_count)
        self.assertEqual(model.version, JUMP_GRU_VERSION)
        with TemporaryDirectory() as directory:
            artifact = Path(directory) / "gru.json"
            artifact.write_text(json.dumps(model.artifact, allow_nan=False), encoding="utf-8")
            reloaded = GRUForecast.load(artifact)
        self.assertIsInstance(reloaded, JumpGRUForecast)
        network = _network(torch, 6, 4, gated=True, input_size=10)
        network.load_state_dict({key: torch.tensor(value) for key, value in model.artifact["weights"].items()})
        # Nonzero weights also exercise the gate when validation selects epoch zero.
        with torch.no_grad():
            network.output.bias.fill_(.32)
        model.weights["output.bias"] = np.full(6, .32, dtype=np.float32)
        plan = jump_plan("new", "p", None, START, feedback=feedback)
        baseline = fit_jump_fpca(records, START).predict(plan, records)
        self.assertGreater(model.reliability(plan, baseline), 0.)
        with patch("beatdance.studio.trend_baseline.jump_artifacts", return_value=(None, model)):
            self.assertIs(jump_online_model(plan, baseline), model)
            self.assertIsInstance(jump_online_model(plan, replace(baseline, personal_round_count=1)), JumpEWMA)
        positions = (20, 25, 30, 35, 40, 45)
        prefix = records[-1].points[:3]
        rows, _ = jump_features(plan, baseline, prefix, model.alpha)
        art = model.artifact
        inputs = _standardize(rows, art["input_mean"], art["input_scale"])
        context = _standardize(_running_context(plan, baseline), art["context_mean"], art["context_scale"])
        reliability = model.reliability(plan, baseline)
        expected = network(torch.tensor(inputs[None]), torch.tensor(context[None]), torch.tensor([len(rows)]),
                           torch.tensor([reliability])).detach().numpy()[0]
        np.testing.assert_allclose(model._corrections(inputs, context, reliability), expected, atol=1e-7)
        ewma = JumpEWMA()
        self.assertNotEqual(model.predict(plan, baseline, prefix, positions, 6.),
                            ewma.predict(plan, baseline, prefix, positions, 6.))
        for variant, base in ((plan, replace(baseline, personal_round_count=1)), (replace(plan, feedback="off"), baseline),
                              (jump_plan("far", "p", 2000, START, feedback=feedback), baseline)):
            self.assertEqual(model.predict(variant, base, prefix, positions, 6.),
                             ewma.predict(variant, base, prefix, positions, 6.))
