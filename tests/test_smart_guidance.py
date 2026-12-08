"""Tests and 4-persona closed-loop simulations for human-in-the-loop smart guidance."""

import random
import unittest

from beatdance.studio.running_guide import RunningContinuousGuide
from beatdance.studio.smart_guidance import ResponseMetrics, SmartGuidanceController, UserResponseTracker


def simulate_persona(persona, *, duration_s=58.0, prior_bpm=170.0, intensity="push"):
    guide = RunningContinuousGuide("dnb", prior_median=prior_bpm, intensity=intensity)
    rng = random.Random(42)
    t = 0.0
    dt = 0.01
    next_action = 0.10
    user_bpm = 168.0
    music_trace = []
    user_trace = []
    responses = []
    cursor = 0
    latest_beat_s = None

    while t <= duration_s:
        if t >= next_action:
            guide.observe({"estimated_s": t, "source": "step"}, t, eligible=True)
            user_trace.append((t, user_bpm))
            music_bpm = guide.bpm or user_bpm
            if persona == "EasySync":
                user_bpm += 0.35 * (music_bpm - user_bpm)
                jitter = rng.uniform(-0.006, 0.006)
                phase_pull = 0.0
                if latest_beat_s is not None:
                    period = 60.0 / user_bpm
                    phase_pull = 0.25 * (((latest_beat_s - t + period / 2) % period) - period / 2)
                next_action = t + 60.0 / user_bpm + phase_pull + jitter
            elif persona == "Strained":
                # Follows tempo under push but develops late lag and elevated MAD after t=20s
                user_bpm += 0.30 * (music_bpm - user_bpm)
                if t >= 20.0:
                    jitter = 0.032 if (int(t * 3) % 2 == 0) else -0.024
                    lag = 0.048
                else:
                    jitter = rng.uniform(-0.005, 0.005)
                    lag = 0.0
                period = 60.0 / user_bpm
                target_t = (latest_beat_s + period + lag) if (latest_beat_s is not None and t >= 20.0 and latest_beat_s + period > t + 0.05) else (t + period)
                next_action = max(t + 0.25, target_t + jitter)
            elif persona == "LateFatigue":
                if t < 24.0:
                    user_bpm += 0.30 * (music_bpm - user_bpm)
                else:
                    user_bpm = max(152.0, user_bpm - 0.85)
                next_action = t + 60.0 / user_bpm + rng.uniform(-0.005, 0.005)
            elif persona == "Desynced":
                # Ignores beat phase at an unrelated drifting cadence after t=18s
                if t < 18.0:
                    next_action = t + 60.0 / 168.0
                else:
                    user_bpm = 142.0 + 8.0 * ((int(t * 2.0) % 3) - 1)
                    next_action = t + 60.0 / user_bpm
        for beat, _ in guide.tick(t):
            latest_beat_s = beat["target_s"]
            music_trace.append((beat["target_s"], beat["drum_bpm"], beat["number"]))
        while cursor < len(guide.decisions):
            dec = guide.decisions[cursor]
            cursor += 1
            if dec.get("axis") == "response":
                responses.append(dec)
        t += dt

    return guide, music_trace, user_trace, responses


class SmartGuidanceUnitTests(unittest.TestCase):
    def test_tracker_quantifies_perfect_lock_and_late_bias(self):
        tracker = UserResponseTracker()
        for i in range(16):
            beat_s = 1.0 + i * 0.35
            tracker.add_beat(beat_s, 60.0 / 0.35)
            tracker.add_action(beat_s + 0.045)
        metrics = tracker.measure_phrase(1.0, 6.6)
        self.assertEqual(metrics.count, 16)
        self.assertGreater(metrics.lock_r, 0.99)
        self.assertAlmostEqual(metrics.mean_phase_s, 0.045, places=3)
        self.assertEqual(metrics.within_60ms, 1.0)
        self.assertLess(metrics.mad_ratio, 0.01)

    def test_tracker_detects_desynced_uniform_phases(self):
        tracker = UserResponseTracker()
        for i in range(16):
            tracker.add_beat(1.0 + i * 0.40, 150.0)
            tracker.add_action(1.0 + i * 0.40 + ((i % 4) - 1.5) * 0.11)
        metrics = tracker.measure_phrase(1.0, 7.4)
        self.assertLess(metrics.lock_r, 0.50)

    def test_controller_four_quadrants(self):
        ctrl = SmartGuidanceController(intensity="push", prior_bpm=170.0)
        easy = ResponseMetrics(16, 0.92, 0.95, 0.010, 0.02, 169.0, None, "pending")
        d1 = ctrl.evaluate(easy, music_bpm=169.0, qualified=True)
        self.assertEqual(d1["metrics"].quadrant, "synced_easy")
        self.assertEqual(d1["action"], "probe_up")
        self.assertEqual(d1["arrangement_mode"], "push")
        self.assertAlmostEqual(d1["target_bpm"], 171.0, places=2)

        strained = ResponseMetrics(16, 0.78, 0.60, 0.046, 0.04, 171.0, 1.0, "pending")
        d2 = ctrl.evaluate(strained, music_bpm=171.0, qualified=True)
        self.assertEqual(d2["metrics"].quadrant, "strained_hold")
        self.assertEqual(d2["action"], "hold")
        self.assertEqual(d2["arrangement_mode"], "support")

        fatigued = ResponseMetrics(16, 0.80, 0.70, 0.020, 0.03, 160.0, None, "pending")
        d3 = ctrl.evaluate(fatigued, music_bpm=171.0, qualified=True)
        self.assertEqual(d3["metrics"].quadrant, "fatigued_yield")
        self.assertEqual(d3["action"], "yield")
        self.assertEqual(d3["target_bpm"], 160.0)

        desynced = ResponseMetrics(16, 0.25, 0.20, 0.010, 0.09, 168.0, None, "pending")
        d4 = ctrl.evaluate(desynced, music_bpm=171.0, qualified=True)
        self.assertEqual(d4["metrics"].quadrant, "desynced_follow")
        self.assertEqual(d4["action"], "resync_follow")
        self.assertEqual(d4["arrangement_mode"], "minimal")


class SmartGuidanceSimulationTests(unittest.TestCase):
    def test_four_personas_closed_loop_behavior(self):
        # 1. EasySync: smoothly probes up toward push target (<= 170 * 1.03 = 175.1)
        guide_easy, beats_easy, _, resp_easy = simulate_persona("EasySync", intensity="push")
        self.assertTrue(any(r["action"] == "probe_up" for r in resp_easy))
        self.assertGreater(beats_easy[-1][1], 171.5)
        self.assertLessEqual(beats_easy[-1][1], 175.5)
        self.assertTrue(all(b[2] == a[2] + 1 for a, b in zip(beats_easy, beats_easy[1:])))

        # 2. Strained: enters strained_hold and stops pushing
        _, beats_strain, _, resp_strain = simulate_persona("Strained", intensity="push")
        self.assertTrue(any(r["quadrant"] == "strained_hold" for r in resp_strain))
        self.assertTrue(all(abs(b[1] - a[1]) <= 2.05 for a, b in zip(beats_strain, beats_strain[1:])))

        # 3. LateFatigue: yields smoothly to catch user
        _, beats_fat, _, resp_fat = simulate_persona("LateFatigue", intensity="match")
        self.assertTrue(any(r["quadrant"] == "fatigued_yield" for r in resp_fat))
        self.assertLess(beats_fat[-1][1], 162.0)

        # 4. Desynced: switches to desynced_follow and minimal arrangement, does not push
        _, beats_desync, _, resp_desync = simulate_persona("Desynced", intensity="push")
        self.assertTrue(any(r["quadrant"] == "desynced_follow" for r in resp_desync))
        self.assertTrue(any(r["arrangement"] == "minimal" for r in resp_desync))
        self.assertLessEqual(max(b[1] for b in beats_desync), 171.0)
        self.assertTrue(all(b[2] == a[2] + 1 for a, b in zip(beats_desync, beats_desync[1:])))
