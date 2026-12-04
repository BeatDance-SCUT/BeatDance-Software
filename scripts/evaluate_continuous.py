"""Generate the 1.2.2 paired listening plans and report from existing recordings."""

import argparse
import json
from pathlib import Path

from beatdance.paths import PROJECT_ROOT
from beatdance.studio.continuous import VERSION
from beatdance.studio.guidance import MODE
from beatdance.studio.guidance_review import nearest_beats, rejoin
from beatdance.studio.materials import Materials


SLOW_CAPTURE = "2026-11-16/092154_775033_74223688"
MODES = ((MODE, "adaptive"), ("fixed-tempo", "fixed"))


def grid(composition, mode):
    return [{"time_s": beat["target_s"], "bpm": beat["drum_bpm"], "number": beat["number"]}
            for beat in composition["variants"][mode] if beat["cancelled_s"] is None]


def clip(composition, name, bounds, folder):
    start, end = bounds
    for mode, suffix in MODES:
        beats = []
        for beat in composition["variants"][mode]:
            if not start <= beat["target_s"] < end or beat["cancelled_s"] is not None:
                continue
            music = beat["music"]
            notes = [{**note, "start_s": note["start_s"] - start, "end_s": note["end_s"] - start}
                     for note in music["notes"]]
            shifted = {**beat, "target_s": beat["target_s"] - start, "music": {**music, "notes": notes}}
            if beat.get("cutoff_s") is not None:
                shifted["cutoff_s"] = beat["cutoff_s"] - start
                shifted["music"]["cutoff_s"] = music["cutoff_s"] - start
            beats.append(shifted)
        write(folder / f"{name}-{suffix}.json", {"beats": beats, "duration": end - start, "song": True})


def report_case(composition, case):
    start, end = case["clip_s"]
    rows = {}
    for mode, name in MODES:
        beats = grid(composition, mode)
        rows[name] = {
            "pulses": sum(start <= beat["time_s"] < end for beat in beats),
            "sections": [{
                "kind": section["kind"], "bounds_s": [section["start_s"], section["end_s"]],
                "marked_wrist_proxies": len(section["marks_s"]),
                "pulses": sum(section["start_s"] <= beat["time_s"] < section["end_s"] for beat in beats),
            } for section in case["segments"]],
            "rejoins": [{
                **rejoin(nearest_beats(section["marks_s"], beats), section["marks_s"], section["start_s"], section["end_s"]),
                "basis": "wrist proxy vs offline plan",
            } for section in case["segments"] if section["kind"] == "reentry"],
        }
    return {"participant": case["participant"], "capture": case["capture"],
            "raw_sha256": composition["raw_sha256"], "window_s": [start, end],
            "initial": composition["guidance"]["initial"], "versions": rows}


def change_report(composition):
    guide = composition["guidance"]
    changes = [row for row in guide["decisions"] if row["reason"] == "change_start"]
    beats = {beat["number"]: beat for beat in grid(composition, MODE)}
    rows = []
    for change in changes:
        last = beats.get(change["last_number"])
        outcome = next((row for row in guide["decisions"] if row["at_s"] > change["at_s"]
                        and row["reason"] in {"change_hold", "change_settled"}), None)
        rows.append({
            **change, "elapsed_from_first_evidence_s": change["start_s"] - change["evidence"][0]["start_s"],
            "planned_target_at_s": (last["time_s"] if last and abs(last["bpm"] - change["to_bpm"]) < 1e-6 else None),
            "outcome": outcome,
        })
    return rows


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plans", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    materials = Materials(PROJECT_ROOT)
    cases = json.loads((PROJECT_ROOT / "data/examples/rope_guidance/recorded-holdout.json").read_text(encoding="utf-8"))
    rows = []
    for case in cases["cases"]:
        result = materials.composition(case["capture"], VERSION)
        rows.append(report_case(result, case))
        if case["participant"] == "xcy":
            clip(result, "recorded-rejoin", (19.8, 29.7), args.plans)

    slow = materials.composition(SLOW_CAPTURE, VERSION)
    clip(slow, "recorded-slowdown", (79., 116.), args.plans)
    demo = materials.composition("demo-continuous", VERSION)
    clip(demo, "demo-120-to-110", (6.8, 55.), args.plans)
    write(args.output, {
        "version": VERSION, "parameters": demo["guidance"]["parameters"],
        "source": cases["source"], "participants": rows,
        "historical_slowdown": {"capture": SLOW_CAPTURE, "raw_sha256": slow["raw_sha256"],
                                "changes": change_report(slow)},
        "synthetic_demo": {"changes": change_report(demo)},
        "observations": {"subjective_difficulty": None, "synchronized_acoustic_output": None},
    })


if __name__ == "__main__":
    main()
