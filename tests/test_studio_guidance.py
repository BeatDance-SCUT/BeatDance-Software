import unittest
from collections import Counter
from pathlib import Path

from beatdance.studio.guidance import MODE, PersonalGuide, VERSION
from beatdance.studio.guidance_review import pair_times, recoveries, take_review
from beatdance.studio.materials import Materials, guidance_demo_samples
from beatdance.studio.rhythm import BeatClock, RhythmReplay, arrange


def action(guide, at, now=None, **flags):
    guide.observe({"estimated_s": at, "source": "waveform"}, at + .10 if now is None else now, **flags)


def perform(times, end, batch=(), stops=()):
    guide = PersonalGuide(BeatClock())
    actions = iter(times)
    at = next(actions, None)
    for ms in range(0, round(end * 1000) + 1, 10):
        now = ms / 1000
        while at is not None and at + .10 <= now + 1e-9:
            action(guide, at, now, batch=at in batch)
            at = next(actions, None)
        guide.tick(now, 0, 200, .5, quiet=any(start <= now < end for start, end in stops))
    return guide


class GuidanceTests(unittest.TestCase):
    def test_late_and_early_pair_keeps_the_precommitted_grid(self):
        guide = perform([n / 2 for n in range(1, 15)] + [7.55, 8, 8.5, 9, 9.5], 9.8)
        self.assertEqual(guide.initial["intervals"], 9)
        self.assertEqual(guide.initial["period_s"], .5)
        self.assertEqual([b["target_s"] for b in guide.clock.beats if 7 <= b["target_s"] <= 9.5],
                         [7, 7.5, 8, 8.5, 9, 9.5])
        self.assertIn("hold_variation", [d["reason"] for d in guide.decisions])
        self.assertTrue(all(b["decided_s"] <= b["target_s"] - .039 for b in guide.clock.beats))

    def test_constant_phase_error_moves_future_phase_without_changing_period(self):
        guide = perform([n / 2 for n in range(1, 15)] + [n / 2 + .08 for n in range(15, 36)], 18)
        shifts = [d["correction_s"] for d in guide.decisions if d["reason"] == "phase"]
        self.assertTrue(shifts and all(0 < change <= .01200001 for change in shifts))
        self.assertTrue(all(b["drum_bpm"] == 120 for b in guide.clock.beats))
        self.assertGreaterEqual(guide.clock.beats[-1]["target_s"] % .5, .024)

    def test_sustained_speed_change_limits_each_step_and_keeps_reference(self):
        guide = perform([n / 2 for n in range(1, 15)] + [7 + .45 * n for n in range(1, 28)], 19.4)
        reasons = [d["reason"] for d in guide.decisions]
        self.assertEqual(reasons.count("change_start"), 1)
        self.assertIn("change_settled", reasons)
        self.assertAlmostEqual(guide.output, .45, delta=.008)
        self.assertEqual(guide.initial["period_s"], .5)
        for one, two in zip(guide.clock.beats, guide.clock.beats[1:]):
            self.assertLessEqual(abs(one["drum_bpm"] / two["drum_bpm"] - 1), .024001)

    def test_single_missing_confirmation_does_not_stop_but_quiet_cancels(self):
        times = [n / 2 for n in range(1, 20) if n != 15] + [13 + n * .55 for n in range(16)]
        guide = perform(times, 19, stops=[(9.72, 13)])
        self.assertTrue(any(b["target_s"] == 7.5 for b in guide.clock.beats))
        self.assertTrue(any(b["target_s"] == 10 and b["cancelled_s"] is not None for b in guide.clock.beats))
        reasons = [row["reason"] for row in guide.decisions]
        self.assertIn("motion_stopped", reasons)
        self.assertIn("reentry", reasons)
        self.assertEqual(guide.initial["period_s"], .5)
        self.assertAlmostEqual(guide.output, .55)

    def test_batch_arrivals_and_old_segment_are_logged_without_changing_music(self):
        guide = perform([n / 2 for n in range(1, 14)], 6.8)
        target = guide.clock.target
        action(guide, 6.66, batch=True)
        action(guide, 6.7, current=False)
        action(guide, 6.75, 7.1, delayed=True)
        self.assertEqual(guide.clock.target, target)
        self.assertEqual([a["quality"] for a in guide.actions[-3:]], ["batch", "previous_section", "late"])
        guide.stop(7.2, "gap")
        action(guide, 7.9)
        self.assertIsNone(guide.actions[-1]["interval_s"])

    def test_marked_demo_replay_is_deterministic_across_chunks_and_audio_is_causal(self):
        samples = list(guidance_demo_samples())
        expected = arrange(samples, guidance=True)
        streamed = RhythmReplay(guidance=True)
        for start in range(0, len(samples), 73):
            for sample in samples[start:start + 73]:
                streamed.push(sample)
        streamed.finish()
        self.assertEqual(streamed.guide.decisions, expected["guidance"]["decisions"])
        self.assertEqual(streamed.guide.actions, expected["guidance"]["actions"])
        result = Materials(Path.cwd()).composition("demo-guidance", VERSION)
        decisions = Counter(d["reason"] for d in result["guidance"]["decisions"])
        self.assertEqual({name for name in ("entry", "reentry", "change_settled", "motion_stopped") if decisions[name]},
                         {"entry", "reentry", "change_settled", "motion_stopped"})
        self.assertNotEqual(result["variants"][MODE], result["variants"]["motion"])
        self.assertEqual(result["annotations"]["segments"][1]["landings_ms"], [7090, 7500, 8000, 8500])
        self.assertFalse(any(abs(e["estimated_s"] - 15.395) < .10 for e in result["confirmations"]))
        self.assertTrue(any(e["reason"] == "hold_missing" for e in result["guidance"]["decisions"]))
        for beat in result["variants"][MODE]:
            self.assertTrue(any(n["track"] == "kick" and not n.get("offset_beats") for n in beat["notes"]))
            self.assertLess(beat["decided_s"], beat["target_s"])

    def test_scoring_preserves_signed_error_and_uses_pre_deviation_grid(self):
        matching = pair_times([1.05, 1.07, 2.0], [1., 2.15])
        self.assertEqual([m["kind"] for m in matching], ["matched", "false_positive", "false_positive", "false_negative"])
        self.assertAlmostEqual(matching[0]["offset_seconds"], .05)
        result, = recoveries([.5, 1, 1.5, 2, 2.61, 3, 3.5, 4])
        self.assertEqual(result["anchor_s"], 2)
        self.assertEqual(result["actions_to_return"], 3)
        self.assertIsNone(take_review({"status": "saved", "snapshot": {}}))

    def test_return_claim_requires_three_consecutive_playback_matches(self):
        actions = [.5, 1, 1.5, 2, 2.61, 3, 3.5, 4]
        take = {"status": "saved", "snapshot": {"guidance_version": VERSION},
                "events": [{"kind": "confirmation", "seq": i, "estimate_s": time, "at_s": time + .1,
                            "guidance": {"section": 0}, "segment": 0} for i, time in enumerate(actions, 1)],
                "receipts": []}
        for number, time in enumerate([2, 3, 3.5, 4], 20):
            take["events"].append({"kind": "beat", "seq": number, "segment": 0,
                                   "beat": {"target_s": time, "drum_bpm": 120, "section": 0, "number": number}})
            if time != 3.5:
                take["receipts"].append({"seq": number, "kind": "scheduled"})
        episode, = take_review(take)["recoveries"]
        self.assertEqual(episode["actions_to_return"], 3)
        self.assertFalse(episode["verified"])
        take["receipts"].append({"seq": 22, "kind": "scheduled"})
        self.assertTrue(take_review(take)["recoveries"][0]["verified"])
