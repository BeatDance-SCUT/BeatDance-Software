from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from beatdance.loss_longer import CountEvent
from beatdance.personal_rhythm import Action, RoundPlan, measure
from beatdance.rhythm_baseline import predict_baseline, start_round
from beatdance.rhythm_capture import CaptureRhythm, ROUND_FILE, read_round, write_round
from beatdance.rhythm_online import issues


def plan(round_id="target", day=4, *, person="P1", mode="jump-rope", length=20, synthetic=False):
    return RoundPlan(round_id, person, mode, length, f"2026-01-{day:02}T08:00:00+00:00",
                     synthetic=synthetic)


def jump_history(round_plan, periods, *, ended_at=None):
    active = start_round(round_plan)
    elapsed = 0.0
    for index, period in enumerate(periods, 1):
        active.observe(elapsed, (Action(index, elapsed, elapsed, 0),))
        elapsed += period
    end = ended_at or round_plan.started_at[:10] + "T08:02:00+00:00"
    return active.finish_round(end, end_reason="test")


class RhythmMeasurementTests(unittest.TestCase):
    def test_jump_mask_crosses_neither_missing_index_nor_interruption(self):
        spec = plan()
        actions = [Action(i, t, t + 0.2, span) for i, t, span in
                   ((1, 0, 0), (2, 0.5, 0), (3, 1.0, 0), (4, 2.1, 1), (5, 2.6, 1), (7, 3.6, 1))]
        self.assertEqual([p.value for p in measure(spec, actions, elapsed_s=3.7, as_of=2.9)],
                         [None, 2, 2, None, 2])
        self.assertEqual([p.reason for p in measure(spec, actions, elapsed_s=3.7)][-2:],
                         ["unaligned", "missing"])

    def test_running_uses_occurrence_time_and_drops_partial_and_interrupted_windows(self):
        spec = plan(mode="running", length=22)
        times = [i * 0.4 for i in range(52)]
        actions = [Action(i + 1, t, t + (0.4 if i == 12 else 0.1), int(t >= 11)) for i, t in enumerate(times)]
        measured = measure(spec, actions, ((10.8, 11.0),), elapsed_s=21.2)
        self.assertEqual([p.x for p in measured], [5, 10, 15, 20])
        self.assertEqual(measured[2].reason, "interruption")
        self.assertAlmostEqual(measured[0].value, 150)
        before = measure(spec, actions, elapsed_s=5.1, as_of=5.1)
        self.assertAlmostEqual(before[0].coverage_s, 4.4)
        self.assertAlmostEqual(measured[0].coverage_s, 4.8)

    def test_stop_confirmation_does_not_change_an_earlier_issue_at_the_same_time(self):
        spec = plan(mode="running", length=15)
        history_plan = plan("first", 1, mode="running", length=15)
        prior = start_round(history_plan)
        events = [Action(i + 1, t, t, 0) for i, t in enumerate(np_steps(15))]
        for event in events:
            prior.observe(event.available_s, (event,))
        history = (prior.finish_round("2026-01-01T08:01:00+00:00", end_reason="test"),)
        active = start_round(spec, history)
        before = [event for event in events if event.event_s < 4.7]
        active.observe(5, before)
        late = Action(len(before) + 1, 4.9, 5, 0)
        active.observe(5, (late,), publish=False)
        future = [Action(i, event.event_s, event.available_s, 0)
                  for i, event in enumerate((event for event in events if event.event_s > 5), late.index + 1)]
        active.observe(10, [event for event in future if event.event_s <= 10])
        saved = active.finish_round("2026-01-04T08:01:00+00:00", end_reason="test")
        first = next(issues(saved, saved.baseline))
        self.assertEqual(first.published_s, 5)
        self.assertAlmostEqual(first.prefix[0].coverage_s, before[-1].event_s)
        self.assertAlmostEqual(saved.points[0].coverage_s, 4.9)

    def test_reboot_does_not_restart_the_round_clock_or_join_two_intervals(self):
        active = start_round(plan())
        capture = CaptureRhythm(active, jump_gap_s=0.2)
        capture.packet(0, 3.0, 10.0, (CountEvent(0, 3.0, 3.0, "test", 1),), detector_span=0)
        capture.packet(1, 0, 13.0, (CountEvent(1, 0, 0, "test", 2),), detector_span=1)
        self.assertEqual([event.event_s for event in active.actions], [0.0, 3.0])
        self.assertIsNone(active.points[-1].value)
        self.assertEqual(active.gaps, [(0.0, 3.0)])


def np_steps(end):
    return [0.38 * i for i in range(int(end / 0.38) + 1)]


class RhythmBaselineTests(unittest.TestCase):
    def test_exact_plan_and_history_cutoff_and_fixed_snapshot(self):
        earlier = jump_history(plan("earlier", 1), [0.5] * 20)
        same_sport_other_plan = jump_history(plan("long", 2, length=30), [0.8] * 30)
        too_late = jump_history(plan("overlap", 3), [1.0] * 20, ended_at="2026-01-04T08:01:00+00:00")
        fake = jump_history(plan("synthetic", 2, synthetic=True), [1.2] * 20)
        spec = plan()
        active = start_round(spec, [too_late, fake, same_sport_other_plan, earlier])
        self.assertEqual(active.baseline.history_round_ids, ("earlier",))
        self.assertEqual(active.baseline.values, (2.0,) * 20)
        original = active.baseline
        active.observe(0, [Action(1, 0, 0, 0)])
        prediction = active.observe(0.4, [Action(2, 0.4, 0.4, 0)])
        self.assertEqual(prediction.coordinates, tuple(range(3, 13)))
        self.assertAlmostEqual(prediction.values[-1], 2.5)
        active.observe(2, gap=(0.4, 2), current_span=1)
        self.assertIsNone(active.latest)
        self.assertIs(active.baseline, original)
        saved = active.finish_round(datetime(2026, 1, 4, 8, 1, tzinfo=timezone.utc), end_reason="test")
        with TemporaryDirectory() as tmp:
            output = Path(tmp) / ROUND_FILE
            write_round(output, saved)
            self.assertEqual(read_round(output), saved)

    def test_partial_round_only_supports_observed_nodes_and_cohort_handles_cold_start(self):
        shorter = jump_history(plan("short", 1), [0.5] * 7)
        updated = plan(person="new")
        baseline = predict_baseline(updated, [shorter])
        self.assertEqual(baseline.source, "cohort")
        self.assertEqual(baseline.node_support, (1, 1, 0, 0, 0))
        self.assertLess(baseline.unsupported_from, updated.plan_length)
        self.assertIsNone(predict_baseline(updated, [shorter], model="point-median").values[-1])
        self.assertEqual(len(predict_baseline(plan(mode="running", length=360)).coordinates), 72)


if __name__ == "__main__":
    unittest.main()
