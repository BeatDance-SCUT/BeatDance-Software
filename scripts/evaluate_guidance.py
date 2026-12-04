"""Reproduce the paired offline evaluation using annotated recorded IMU."""

import argparse
import json
from collections import Counter
from hashlib import sha256
from pathlib import Path
from statistics import median

from numpy import percentile

from beatdance.paths import PROJECT_ROOT
from beatdance.recordings import load_raw_csv
from beatdance.studio.guidance import MODE, PARAMETERS, VERSION
from beatdance.studio.guidance_review import pair_times, recoveries
from beatdance.studio.materials import Materials


TOLERANCES = (.100, .200)


def timing(predictions, reference, tolerance):
    cases = pair_times(predictions, reference, tolerance)
    counts = Counter(row["kind"] for row in cases)
    errors = [row["offset_seconds"] * 1000 for row in cases if row["offset_seconds"] is not None]
    return {"matched": counts["matched"], "extra": counts["false_positive"], "unmatched": counts["false_negative"],
            "signed_median_ms": round(median(errors), 2) if errors else None,
            "absolute_median_ms": round(median(map(abs, errors)), 2) if errors else None,
            "absolute_p95_ms": round(float(percentile(list(map(abs, errors)), 95)), 2) if errors else None}


def fixed_changes(actions):
    """Fixed 120 BPM comparator, with the same count and band as the personal detector."""
    previous, direction = None, 0
    evidence, notices = [], []
    for action in actions:
        if action["section"] != previous:
            previous, direction, evidence = action["section"], 0, []
        if action["quality"] != "fresh":
            continue
        interval = action["interval_s"] if action["valid_interval"] else None
        sign = 0 if interval is None or abs(interval - .5) < .5 * PARAMETERS.change_enter else (1 if interval > .5 else -1)
        if evidence and evidence[-1] != sign:
            evidence.clear()
        evidence.append(sign)
        if len(evidence) >= PARAMETERS.change_actions and sign != direction:
            if sign:
                notices.append({"at_s": action["available_s"], "direction": "slower" if sign > 0 else "faster"})
            direction = sign
    return notices


def score_deviations(notices, segments):
    labels = [section for section in segments if section["kind"] == "speed-up"]
    covered = [notice for notice in notices if any(section["start_s"] <= notice["at_s"] <= section["end_s"]
                                                  for section in segments)]
    onsets = [section["marks_s"][0] for section in labels]
    matched = []
    for section, onset in zip(labels, onsets):
        hits = [notice for notice in covered if section["start_s"] <= notice["at_s"] <= section["end_s"]
                and notice["direction"] == "faster"]
        if hits:
            matched.append({"onset_s": onset, "delay_ms": round((hits[0]["at_s"] - onset) * 1000), "at_s": hits[0]["at_s"]})
    matched_times = {item["at_s"] for item in matched}
    return {"matched": matched, "false_positive": [notice for notice in covered if notice["at_s"] not in matched_times],
            "unmatched": [onset for onset in onsets if not any(item["onset_s"] == onset for item in matched)],
            "outside_marked_support": [notice for notice in notices if notice not in covered]}


def clip_beats(beats, start, end):
    # Use the same kick and hat palette in both clips to isolate the timing policies.
    return [{**beat, "target_s": beat["target_s"] - start, "brightness": .5, "music": None,
             "notes": [{"track": "kick", "velocity": .80}, {"track": "hat", "velocity": .38}],
             "cutoff_s": beat["cutoff_s"] - start if beat.get("cutoff_s") is not None else None}
            for beat in beats if start <= beat["target_s"] < end and beat.get("cancelled_s") is None]


def convergence(beats, start, end, period):
    """Time to three consecutive planned intervals within 10% of the new pace."""
    times = [beat["target_s"] for beat in beats if start <= beat["target_s"] <= end and beat.get("cancelled_s") is None]
    streak = 0
    for a, b in zip(times, times[1:]):
        streak = streak + 1 if abs(b - a - period) <= period * .10 else 0
        if streak == 3:
            return round((b - start) * 1000)
    return None


def evaluate(root, labels, clip_folder=None):
    material = Materials(root)
    rows = []
    for case in labels["cases"]:
        key = case["capture"]
        source = root / "data" / "recordings" / key
        metadata = json.loads((source / "session.json").read_text(encoding="utf-8"))
        if metadata["labels"]["participant"] != case["participant"]:
            raise ValueError(f"participant does not match capture {key}")
        data = material.composition(key, VERSION)
        frame = load_raw_csv(source / "imu_raw.csv")
        if frame.segment.nunique() != 1 or any(span["reason"] == "restart" for span in data["spans"]):
            raise ValueError(f"marks need a clock mapping for {key}")
        guide = data["guidance"]
        actions = guide["actions"]
        predicted = [item["estimated_s"] for item in actions]
        changes = [{"at_s": item["at_s"], "direction": "faster"
                    if item["target_period_s"] < item["output_period_s"] else "slower"}
                   for item in guide["decisions"] if item["reason"] == "change_start"]
        start, end = case["clip_s"]
        segments = case["segments"]
        sample_support = sum(section["end_s"] - section["start_s"] for section in segments)
        report = {"case": case, "raw_sha256": data["raw_sha256"], "reference": guide["initial"],
                  "finished_count": len(predicted), "count_error": len(predicted) - case["trial_count"] if "trial_count" in case else None,
                  "coverage": round(sample_support / (end - start), 4),
                  "deviations": {"fixed_120": score_deviations(fixed_changes(actions), segments),
                                 "personal": score_deviations(changes, segments)},
                  "section_metrics": [], "modes": {}, "pending_or_missed": {},
                  "user_response": {"study": "not observed", "self_ratings": None, "acoustic_output": None,
                                    "fixed_reference_kinematic_episodes": []}}
        for index, section in enumerate(segments):
            lo, hi = section["start_s"], section["end_s"]
            marks = section["marks_s"]
            select = lambda stamps: [stamp for stamp in stamps if lo <= stamp <= hi]
            intervals = [b - a for a, b in zip(marks, marks[1:])]
            periods = [item["motion_period_s"] for item in actions
                       if lo <= item["estimated_s"] <= hi and item["motion_period_s"] is not None and item["eligible"]]
            report["section_metrics"].append({
                "kind": section["kind"], "start_s": lo, "end_s": hi,
                "proxy_period_ms": round(median(intervals) * 1000, 1) if intervals else None,
                "estimated_period_ms": round(median(periods) * 1000, 1) if periods else None,
                "detector": {str(round(tolerance * 1000)): timing(select(predicted), marks, tolerance)
                             for tolerance in TOLERANCES},
                "planned": {mode: {str(round(tolerance * 1000)): timing(select(
                    beat["target_s"] for beat in data["variants"][mode] if beat.get("cancelled_s") is None), marks, tolerance)
                                   for tolerance in TOLERANCES} for mode in ("motion", MODE)},
            })
            if section["kind"] == "steady":
                report["user_response"]["fixed_reference_kinematic_episodes"].extend(recoveries(marks))
            if section["kind"] == "speed-up" and index + 1 < len(segments):
                following = segments[index + 1]
                steady = following["marks_s"]
                if following["kind"] == "steady" and len(steady) >= 4:
                    new_period = median(b - a for a, b in zip(steady, steady[1:]))
                    report["section_metrics"][-1]["convergence_ms"] = {
                        mode: convergence(data["variants"][mode], marks[0], following["end_s"], new_period)
                        for mode in ("motion", MODE)}
        report["guide_decisions_in_clip"] = [d for d in guide["decisions"] if start <= d["at_s"] <= end
                                             and d["reason"] != "hold_variation"]
        for mode in ("motion", MODE):
            beats = data["variants"][mode]
            selected = clip_beats(beats, start, end)
            duration = end - start
            report["modes"][mode] = {"planned_main_beats": len(selected),
                                     "plan_coverage": round(sum(min(60 / b["drum_bpm"], duration - b["target_s"])
                                                               for b in selected) / duration, 4)}
            report["pending_or_missed"][mode] = {"cancelled": [b["target_s"] for b in beats
                                                                 if start <= b["target_s"] < end and b.get("cancelled_s") is not None],
                                                  "missed": [b for b in data["missed"].get(mode, []) if start <= b["target_s"] < end]}
            if clip_folder:
                clip_folder.mkdir(parents=True, exist_ok=True)
                path = clip_folder / f"{case['participant']}-{mode}.json"
                path.write_text(json.dumps({"beats": selected, "duration": duration}), encoding="utf-8")
        rows.append(report)
    return {"version": VERSION, "label_source": labels["source"], "parameters": guide["parameters"],
            "marks_sha256": sha256(json.dumps(labels, sort_keys=True).encode()).hexdigest(), "cases": rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=PROJECT_ROOT)
    parser.add_argument("--output", type=Path, required=True, help="JSON evaluation report")
    parser.add_argument("--holdout", action="store_true", help="evaluate the frozen holdout recordings")
    parser.add_argument("--clips", type=Path, help="optionally export plans for renderWav in the browser")
    args = parser.parse_args()
    name = "recorded-holdout.json" if args.holdout else "recorded-marks.json"
    labels = json.loads((PROJECT_ROOT / "data/examples/rope_guidance" / name).read_text(encoding="utf-8"))
    report = evaluate(args.root, labels, args.clips)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
