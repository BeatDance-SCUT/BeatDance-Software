"""Two-stage running curves, causal residuals and Studio's run targets."""

from dataclasses import replace
from datetime import timedelta
import importlib.util
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from uuid import uuid4

import numpy as np

from beatdance.motion_bounds import MotionBoundsTracker
from beatdance.personal_rhythm import Action, ActiveRound, Point, RoundPlan, RoundRecord, utc_time
from beatdance.rhythm_capture import load_rounds, write_json, write_round
from beatdance.rhythm_fpca import FunctionalBaseline, RUNNING_FPCA_VERSION, duration_kernel, fit_running_fpca
from beatdance.rhythm_online import GRUForecast, RunningEWMA, RunningGRUForecast, _network, _running_context, _running_features, _standardize
from beatdance.studio.__main__ import StudioServer
from beatdance.studio.journal import encode
from beatdance.studio.live_rhythm import LiveRhythm, target_lengths
from beatdance.studio.rhythm import MAX_DURATION, MotionSample, RhythmReplay
from beatdance.studio.running import recorded_steps, resolve_running_target
from beatdance.studio.trend_baseline import RUNNING_MODEL_DIR, running_artifacts, running_plan, running_prior
from scripts.train_running_twostage import train
from test_studio_11 import BrowserSession


CUTOFF = "2026-12-07T00:00:00+00:00"
START = "2026-12-09T00:00:00+00:00"
FEEDBACK = "400m-development"


def plan(length=90, *, known=True, feedback=FEEDBACK, participant="runner", observation_length=None):
    return RoundPlan("target", participant, "running", length, START, plan_known=known, feedback=feedback,
                     observation_length=observation_length)


def prior_round(key, length, level, *, person="runner", day=4, known=True, amplitude=0.0, feedback=FEEDBACK):
    session = replace(plan(length, known=known, feedback=feedback, participant=person), round_id=key,
                      started_at=f"2026-12-{day:02}T09:00:00+00:00")
    baseline = fit_running_fpca((), session.started_at).predict(session)
    points = tuple(Point(x, level - max(0, 30 - x) / 2 + amplitude * max(0, (x - 25) / (length - 25)) ** 4,
                         4.5, x, 0, "valid") for x in session.coordinates)
    end = utc_time(session.started_at) + timedelta(seconds=length)
    return RoundRecord(session, baseline, end.isoformat(), length, "saved", points)


class RunningFPCATests(unittest.TestCase):
    def test_shared_start_open_hold_and_planned_terminal(self):
        history = [
            prior_round("a", 60, 152, person="a", amplitude=8),
            prior_round("b", 180, 169, person="b", amplitude=12),
            prior_round("open", 120, 163, person="c", known=False),
        ]
        model = fit_running_fpca(history, CUTOFF)
        short = model.predict(plan(60, observation_length=100))
        long = model.predict(plan(MAX_DURATION, observation_length=MAX_DURATION + 30))
        open_run = model.predict(plan(90, known=False))
        open_long = model.predict(plan(MAX_DURATION, known=False))
        for candidate in (long, open_run, open_long):
            np.testing.assert_allclose(np.asarray(short.values[:5]) - short.cruise_level,
                                       np.asarray(candidate.values[:5]) - candidate.cruise_level)
        self.assertEqual(open_run.values, open_long.values[:len(open_run.values)])
        self.assertEqual(set(open_long.values[5:]), {open_long.cruise_level})
        self.assertEqual(len(long.values), 726)
        self.assertGreater(short.values[11], short.cruise_level)
        self.assertEqual(set(short.values[11:]), {short.values[11]})
        self.assertEqual(set(long.values[719:]), {long.values[719]})

    def test_kernel_interpolation_person_balance_and_feedback_isolation(self):
        low = prior_round("a", 60, 150, person="a")
        high = prior_round("b", 180, 170, person="b")
        other_feedback = prior_round("different-protocol", 90, 250, person="c", feedback="off")
        model = fit_running_fpca([low, high, other_feedback], CUTOFF)
        results = [model.predict(plan(length)) for length in (60, 90, 120, 180)]
        observed = [result.cruise_level for result in results]
        self.assertTrue(all(a < b for a, b in zip(observed, observed[1:])))
        age = np.asarray([(utc_time(START) - utc_time(r.ended_at)).total_seconds() / 86400 for r in (low, high)])
        weights = duration_kernel(90, [60, 180]) * np.exp(-age / model.recency_tau_days)
        self.assertAlmostEqual(observed[1], np.average([150, 170], weights=weights))
        self.assertEqual(results[1].history_round_ids, ("a", "b"))
        repeated = replace(low, plan=replace(low.plan, round_id="a-repeat"))
        duplicate_model = fit_running_fpca([low, high, repeated], CUTOFF)
        self.assertAlmostEqual(duplicate_model.predict(plan()).cruise_level, observed[1])
        with self.assertRaisesRegex(ValueError, "frozen"):
            model.predict(plan(), cutoff_at="2026-12-06T00:00:00+00:00")

    def test_continuous_shrinkage_recency_and_json_reload(self):
        cohort = [prior_round("cohort", 90, 151, person="cohort")]
        own = [prior_round(f"p{i}", 90, 169, day=i + 3) for i in range(3)]
        model = fit_running_fpca(cohort, CUTOFF)
        predictions = [model.predict(plan(), own[:i]) for i in range(4)]
        self.assertEqual([p.personal_round_count for p in predictions], [0, 1, 2, 3])
        self.assertEqual(predictions[0].personal_confidence, 0)
        for earlier, later in zip(predictions, predictions[1:]):
            self.assertLess(earlier.personal_confidence, later.personal_confidence)
            self.assertLess(earlier.cruise_level, later.cruise_level)
        self.assertLess(model.predict(plan(), own[:1]).personal_confidence,
                        model.predict(plan(), own[2:]).personal_confidence)
        future = prior_round("later", 90, 250, day=10)
        self.assertEqual(model.predict(plan(), own + [future]), predictions[-1])
        with TemporaryDirectory() as directory:
            path = Path(directory) / "fpca.json"
            write_json(path, model.to_dict())
            self.assertEqual(FunctionalBaseline.load(path).predict(plan(), own), predictions[-1])


class RunningOnlineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.model = GRUForecast.load(RUNNING_MODEL_DIR / "gru.json")
        cls.shape = FunctionalBaseline.load(RUNNING_MODEL_DIR / "fpca.json")

    def test_gap_reset_in_both_features_and_ewma(self):
        session = plan()
        baseline = self.shape.predict(session)
        p = Point(5, baseline.values[0] + 36, span=1)
        q = Point(15, baseline.values[2] + 8, span=1)
        interrupted = (p, Point(10, reason="interruption"), q)
        rows, residual = _running_features(session, baseline, interrupted, .5)
        self.assertAlmostEqual(residual, 8)
        self.assertEqual(tuple(rows[:, 7]), (0.0, 1.0))
        self.assertEqual(rows[-1, 6], 1)
        self.assertEqual(rows[-1, 1], 0)
        ewma = RunningEWMA(alpha=.5, gamma=.8)
        self.assertAlmostEqual(ewma.predict(session, baseline, interrupted, (20,), 15.0)[0], baseline.values[3] + 6.4)
        self.assertEqual(ewma.predict(session, baseline, interrupted, (20,), 15.0),
                         ewma.predict(session, baseline, (p, replace(q, span=2)), (20,), 15.0))

    def test_cold_start_and_long_duration_are_supported_with_gating(self):
        ewma = RunningEWMA(self.model.alpha, self.model.gamma)
        own = prior_round("own", 90, 172)
        short, long, open_run = plan(), plan(3600), plan(3600, known=False)
        self.assertIsInstance(self.model, RunningGRUForecast)
        cold = self.shape.predict(short)
        warm = self.shape.predict(short, [own])
        distant = self.shape.predict(long, [own])
        free = self.shape.predict(open_run, [own])
        inputs = (Point(5, 162, span=0),), (10, 15), 5.0
        for session, base in ((short, cold), (short, warm), (long, distant), (open_run, free)):
            self.assertTrue(self.model.supports(session, base))
            predicted = self.model.predict(session, base, *inputs)
            control = ewma.predict(session, base, *inputs)
            if base is warm:
                self.assertLess(self.model.reliability(session, base), .26)
            elif base is distant:
                self.assertLess(max(abs(x - y) for x, y in zip(predicted, control)), .01)
            else:
                self.assertEqual(predicted, control)
        self.assertFalse(self.model.supports(replace(short, feedback="studio-guide"), warm))
        self.assertFalse(self.model.supports(replace(short, synthetic=True), warm))
        self.assertFalse(self.model.supports(short, replace(warm, cutoff_at="2026-12-06T00:00:00+00:00")))

    @unittest.skipUnless(importlib.util.find_spec("torch"), "PyTorch is needed for parity")
    def test_numpy_torch_parity_and_dimensionless_features(self):
        import torch

        model = self.model
        artifact = model.artifact
        network = _network(torch, 6, artifact["hidden_size"], gated=True)
        network.load_state_dict({name: torch.tensor(weight) for name, weight in artifact["weights"].items()})
        session = plan(105)
        baseline = self.shape.predict(session, [prior_round("own", 90, 172)])
        prefix = tuple(Point(x, baseline.values[x // 5 - 1] + offset, span=1) for x, offset in
                       ((5, -9), (10, 6), (15, 1)))
        for count in range(1, len(prefix) + 1):
            rows, _ = _running_features(session, baseline, prefix[:count], model.alpha)
            rows = _standardize(rows, artifact["input_mean"], artifact["input_scale"])
            context = _standardize(_running_context(session, baseline), artifact["context_mean"], artifact["context_scale"])
            reliability = model.reliability(session, baseline)
            with torch.no_grad():
                expected = network(torch.tensor(rows[None]), torch.tensor(context[None]),
                                   torch.tensor([count]), torch.tensor([reliability]))[0].numpy()
            np.testing.assert_allclose(model._corrections(rows, context, reliability), expected, atol=1e-7)
        scaled = replace(baseline, values=tuple(2 * x for x in baseline.values),
                         coefficients=tuple(2 * x for x in baseline.coefficients), cruise_level=2 * baseline.cruise_level)
        scaled_prefix = tuple(replace(point, value=2 * point.value) for point in prefix)
        actual = model.predict(session, baseline, prefix, (20, 25), 15.0)
        np.testing.assert_allclose(model.predict(session, scaled, scaled_prefix, (20, 25), 15.0), 2 * np.asarray(actual))
        open_rows, _ = _running_features(plan(105, known=False), baseline, prefix, model.alpha)
        np.testing.assert_array_equal(open_rows[:, 3:6], 0.0)


class RunningStudioTests(unittest.TestCase):
    def test_target_validation_and_long_recording_windows(self):
        self.assertEqual(MAX_DURATION, 3600)
        for legacy, expected in (("3min", 180), ("5min", 300), ("400m", 144)):
            self.assertEqual(target_lengths("running", legacy), (expected, expected, "elapsed_s"))
        for key in ("100", "200", "300"):
            self.assertEqual(target_lengths("jump-rope", key), (int(key), int(key), "actions"))
        self.assertEqual(target_lengths("jump-rope", "free"), (None, None, "effective_s"))
        for duration in (59, 3601, 90.5, True, "600"):
            with self.assertRaises(ValueError):
                resolve_running_target("planned", duration)
        for seconds in (601, 1800, 3600):
            sample = MotionSample(0, 0, (0, 0, 1, 0, 0, 0))
            samples = (sample, replace(sample, device_s=seconds))
            self.assertEqual(recorded_steps(samples)[0][-1]["end_s"], seconds)
            replay = RhythmReplay()
            for row in samples:
                replay.push(row)
            self.assertEqual(replay.now, seconds)
        with self.assertRaisesRegex(ValueError, "60 分钟"):
            recorded_steps((sample, replace(sample, device_s=3601)))

    def test_forecasts_continue_past_long_plan_and_round_keeps_actual_length(self):
        session = plan(625, observation_length=3630)
        baseline = fit_running_fpca((), CUTOFF).predict(session)
        active = ActiveRound(session, baseline, RunningEWMA())
        events = tuple(Action(i, x / 4, x / 4, 1) for i, x in enumerate(range(2460, 2521), 1))
        prediction = active.observe(630, events, current_span=1)
        self.assertEqual(prediction.coordinates, (635, 640, 645, 650, 655, 660))
        self.assertAlmostEqual(prediction.values[0], 240 * .9 + baseline.cruise_level * .1)
        ended = (utc_time(START) + timedelta(seconds=630)).isoformat()
        self.assertEqual(active.finish_round(ended, end_reason="saved").elapsed_s, 630)

    @unittest.skipUnless(importlib.util.find_spec("torch"), "PyTorch is needed to train the Studio fixture")
    def test_train_and_load_an_open_studio_protocol(self):
        feedback = "studio-motion"
        with TemporaryDirectory() as directory:
            root = Path(directory)
            archive = root / "rounds"
            for day in (1, 2, 3, 5, 6):
                fixture = prior_round(str(day), 60, 165 + day, day=day, known=day % 2 == 0, feedback=feedback)
                base = fit_running_fpca((), fixture.plan.started_at).predict(fixture.plan)
                active = ActiveRound(fixture.plan, base, RunningEWMA())
                for x in fixture.plan.coordinates:
                    first = (x - 5) * 3
                    actions = [Action(i + 1, i / 3, i / 3, 1) for i in range(first, x * 3)]
                    active.observe(x, actions, current_span=1)
                folder = archive / str(day)
                folder.mkdir(parents=True)
                write_round(folder / "rhythm_round.json", active.finish_round(fixture.ended_at, end_reason="saved"))
            output = root / "models"
            train(archive, output / feedback, feedback=feedback, fit_before="2026-12-05T00:00:00+00:00",
                  frozen_at=CUTOFF, epochs=2)
            with patch("beatdance.studio.trend_baseline.RUNNING_MODEL_DIR", output):
                running_artifacts.cache_clear()
                try:
                    target = resolve_running_target("free")
                    session = running_plan("fresh", "runner", START, "wrist", target, False)
                    snapshot = {"sport": "running", "profile": "runner", "rhythm_target": "free", "wear": "wrist",
                                "running_target": target, "prior_baseline": running_prior(session, load_rounds(archive))}
                    rhythm = LiveRhythm(snapshot, "fresh", START, MotionBoundsTracker("running"))
                    model = rhythm.archive.online_model
                    self.assertIsInstance(model, RunningGRUForecast)
                    self.assertTrue(model.artifact["trained_open"])
                    self.assertGreater(model.reliability(session, rhythm.archive.baseline), 0)
                    self.assertFalse(rhythm.archive.plan.plan_known)
                    self.assertIsNone(rhythm.prior["target_length"])
                    self.assertEqual(running_artifacts("studio-guide"), (None, None))
                finally:
                    running_artifacts.cache_clear()

    def test_live_http_targets_and_causal_personal_pace(self):
        with TemporaryDirectory() as directory, StudioServer(0, directory) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                browser = BrowserSession(server.server_port)
                browser.authenticate("setup", "admin", code=server.accounts.setup_code())
                target_url = "/api/live/running-targets"
                self.assertEqual(browser.request(target_url)["estimates"]["400"], 144)
                client = uuid4().hex
                browser.request("/api/live/control", {"client": client})
                space = server.workspace({"id": server.live_access[0]})
                with space.journal.connect() as db:
                    def save(key, started, seconds, distance, origin):
                        summary = {"duration": seconds, "effective": seconds, "count": 350,
                                   "running_distance": {"active_distance_m": distance}}
                        db.execute("""INSERT INTO motion_records (id,started,sport,wear,origin)
                                   VALUES (?,?,'running','wrist',?)""", (key, started, origin))
                        db.execute("INSERT INTO motion_summaries VALUES (?,3,?)", (key, encode(summary)))
                    save("personal", "2026-11-01T12:00:00+00:00", 120, 400, "capture")
                    save("future", "2099-11-01T12:00:00+00:00", 400, 400, "capture")
                    save("synthetic", "2026-11-01T12:00:00+00:00", 400, 400, "synthetic")
                self.assertEqual(browser.request(target_url), {
                    "estimates": {"400": 120, "800": 240, "1000": 300}, "source": "personal"})
                with server.live.lock:
                    server.live.sources["127.0.0.1"] = {"ip": "127.0.0.1", "seen": monotonic(), "gyro_dps": 0.0}
                browser.request("/api/live/claim", {"client": client, "ip": "127.0.0.1"})
                for payload, expected in (({"rhythm_target": "free"}, None),
                                          ({"rhythm_target": "400m"}, 120),
                                          ({"rhythm_target": "planned", "distance_m": 1000, "plan_duration_s": 875}, 875),
                                          ({"rhythm_target": "planned", "plan_duration_s": 3600}, 3600)):
                    with server.live.lock:
                        server.live.sources["127.0.0.1"]["seen"] = monotonic()
                    key = uuid4().hex
                    result = browser.request("/api/live/start", {"client": client, "sport": "running", "id": key, **payload})
                    target = result["instrument"]["running_target"]
                    self.assertEqual(target["duration_s"], expected)
                    self.assertEqual(target["plan_known"], expected is not None)
                    browser.request("/api/live/end", {"client": client, "id": key})
                    take = space.journal.take(key)
                    self.assertEqual(take["status"], "saved", server.live.error)
                    saved, = load_rounds(space.materials.store.capture_path(take["capture"]))
                    self.assertEqual(saved.plan.plan_known, expected is not None)
                    self.assertEqual(saved.plan.plan_length, expected)
                with self.assertRaises(HTTPError) as invalid:
                    browser.request("/api/live/start", {"client": client, "sport": "running", "id": uuid4().hex,
                                                         "rhythm_target": "planned", "plan_duration_s": 3601})
                self.assertEqual(invalid.exception.code, 422)
            finally:
                server.shutdown()
                thread.join()
