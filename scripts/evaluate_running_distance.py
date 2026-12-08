"""Benchmark full 400 m archive rounds and smoke-test the two raw captures."""

from argparse import ArgumentParser
from collections import defaultdict
import csv
from datetime import datetime, timedelta
import json
from pathlib import Path
from statistics import mean

from beatdance.counting import AXES
from beatdance.recordings import load_raw_csv
from beatdance.running_distance import RunningDistanceEstimator, StepEvent, fit_calibration, replay_imu, replay_steps
from beatdance.running_steps import RunningCounter


DATA = Path(__file__).resolve().parents[1] / "data"
CAPTURES = ("2026-11-16/100706_068655_e52fae57", "2026-12-04/36c157f636af4557b02c43b59275c7eb")


def csv_rows(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def score(rows, methods):
    return {method: {
        "mae_m": mean(abs(row[method] - row["known_m"]) for row in rows) if rows else None,
        "mape_percent": 100 * mean(abs(row[method] / row["known_m"] - 1) for row in rows) if rows else None,
        "rounds": len(rows),
    } for method in methods}


def benchmark(directory):
    events = defaultdict(list)
    for row in csv_rows(directory / "steps.csv"):
        events[row["round_id"]].append(StepEvent(
            float(row["event_s"]), float(row["available_s"]), (int(row["segment"]), int(row["span"]))
        ))
    history, estimates = defaultdict(list), []
    for row in sorted(csv_rows(directory / "rounds.csv"), key=lambda r: datetime.fromisoformat(r["started_at"])):
        key, participant = row["round_id"], row["participant_id"]
        start = datetime.fromisoformat(row["started_at"])
        steps = events[key]
        known = float(row["distance_m"])
        prior = replay_steps(steps)
        if prior["step_count"] != int(row["step_events"]) or prior["step_count"] != len(steps):
            raise ValueError(f"Step count mismatch in {key}.")
        completed = [item for end, item in history[participant] if end <= start]
        estimate = {"round_id": key, "participant_id": participant, "known_m": known,
                    "uncalibrated": prior["distance_m"], "earlier_rounds": len(completed)}
        if completed:
            estimate["first_round"] = replay_steps(steps, calibration=fit_calibration(completed[:1]))["distance_m"]
            estimate["all_prior_rounds"] = replay_steps(steps, calibration=fit_calibration(completed))["distance_m"]
        estimates.append(estimate)
        observed_s = max(float(row["duration_s"]), max(step.available_s for step in steps))
        history[participant].append((start + timedelta(seconds=observed_s), (known, prior)))
    paired = [row for row in estimates if row["earlier_rounds"]]
    multi = [row for row in paired if row["earlier_rounds"] >= 2]
    methods = ("uncalibrated", "first_round", "all_prior_rounds")
    return {
        "all_rounds": score(estimates, methods[:1]),
        "paired": score(paired, methods),
        "paired_at_least_two_prior": score(multi, methods),
        "per_participant_paired": {key: score([row for row in paired if row["participant_id"] == key], methods)
                                   for key in sorted(history)},
        "estimates": estimates,
    }


def smoke(path):
    frame = load_raw_csv(path)
    samples = list(frame[["time", *AXES, "segment"]].itertuples(index=False, name=None))
    estimator, detector = RunningDistanceEstimator(), RunningCounter()
    step_count, previous = 0, 0.0
    for sample in samples:
        t, ax, ay, az, _, _, _, segment = sample
        step_count += len(detector.push(t, ax, ay, az, segment))
        estimator.push_imu(*sample)
        if estimator.distance_m < previous or estimator.step_count != step_count:
            raise ValueError(f"Streaming mismatch at {t} s in {path}.")
        previous = estimator.distance_m
    snapshot = estimator.snapshot()
    if not step_count or snapshot != replay_imu(samples):
        raise ValueError(f"Invalid raw replay in {path}.")
    return {"path": str(path), "samples": len(samples), "segments": int(frame["segment"].nunique()), **snapshot}


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, default=DATA / "running_400m")
    parser.add_argument("--raw", type=Path, action="append", help="Override the default captures. Repeat for each CSV.")
    args = parser.parse_args()
    captures = args.raw or [DATA / "recordings" / key / "imu_raw.csv" for key in CAPTURES]
    print(json.dumps({"archive": benchmark(args.archive), "raw_smoke": [smoke(path) for path in captures]},
                     indent=2, ensure_ascii=False, allow_nan=False))


if __name__ == "__main__":
    main()
