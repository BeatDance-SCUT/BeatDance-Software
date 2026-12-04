"""Replay one capture, generate a synthetic set, or score held-out dates."""

import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
from math import isfinite, sin
from pathlib import Path
from random import Random
from statistics import median

import numpy as np

from beatdance.counting import algorithm_metadata
from beatdance.personal_rhythm import Action, RoundPlan, utc_time
from beatdance.recordings import load_raw_csv
from beatdance.rhythm_baseline import start_round
from beatdance.rhythm_capture import ROUND_FILE, load_rounds, replay_round, write_baseline, write_json, write_round
from beatdance.running_steps import MAX_GAP_SECONDS
from infra.evaluation import evaluate_events
from infra.rhythm_report import evaluate


def _day(value):
    return utc_time(f"{value}T00:00:00+00:00" if len(value) == 10 else value)


def _store(output, record):
    output.mkdir(parents=True, exist_ok=True)
    write_baseline(output, record.plan, record.baseline)
    write_round(output / ROUND_FILE, record)


def _check_events(frame, record, raw_file, annotation_path, tolerance):
    annotation = json.loads(annotation_path.read_text(encoding="utf-8"))
    raw_hash = hashlib.sha256(raw_file.read_bytes()).hexdigest()
    if annotation.get("raw_sha256") and annotation["raw_sha256"] != raw_hash:
        raise ValueError("annotation was made against a different raw capture")
    limit = MAX_GAP_SECONDS if record.plan.sport == "running" else algorithm_metadata()["max_gap"]
    predictions = [{"segment": action.segment, "time": action.device_event_s, "span": action.span}
                   for action in record.actions]
    span = 0
    metrics, cases = [], []
    for segment, part in frame.groupby("segment", sort=False):
        continuous = part.time.diff().gt(limit + 1e-9).cumsum()
        spans = [(span + int(index), float(group.time.min()), float(group.time.max()))
                 for index, group in part.groupby(continuous, sort=False)]
        span += len(spans)
        if segment != record.start_segment:
            continue
        selected = [event for event in predictions if event["segment"] == segment]
        low = record.start_device_s if record.start_device_s is not None else float(part.time.min())
        high = min(float(part.time.max()), low + record.elapsed_s)
        result, detailed = evaluate_events(selected, annotation, segment=int(segment), start=low, end=high,
                                            spans=spans, tolerance=tolerance)
        metrics.append({**result, "segment": int(segment)})
        cases.extend(detailed)
    ages = [action.available_s - action.event_s for action in record.actions]
    intervals = [abs(a["offset_seconds"] - b["offset_seconds"]) for a, b in zip(cases, cases[1:])
                 if a["kind"] == b["kind"] == "matched" and a["segment"] == b["segment"]
                 and a["region"] == b["region"]]
    return {"annotation_id": annotation.get("id"), "tolerance_s": tolerance,
            "scope": "existing development video; source annotation valid regions and detector spans",
            "per_segment": metrics, "cases": cases, "matched_interval_mae_s": float(np.mean(intervals)) if intervals else None,
            "confirmation_median_s": median(ages) if ages else None,
            "confirmation_p95_s": float(np.percentile(ages, 95)) if ages else None}


def _replay(args):
    raw = args.raw.resolve()
    output = args.output.resolve()
    if raw.parent == output:
        raise ValueError("replay output must be separate from the raw capture directory")
    if args.start_s is not None and (not isfinite(args.start_s) or args.start_s < 0):
        raise ValueError("start must be a nonnegative device time")
    if args.end_s is not None and (not isfinite(args.end_s) or args.end_s <= (args.start_s or 0.0)):
        raise ValueError("end must follow start")
    session = raw.with_name("session.json")
    metadata = json.loads(session.read_text(encoding="utf-8")) if session.is_file() else {}
    started = args.started_at or metadata.get("started_at_utc")
    ended = args.ended_at or metadata.get("ended_at_utc")
    if not started or not ended:
        raise ValueError("replay needs start and end UTC timestamps from session.json or the command line")
    if utc_time(ended) <= utc_time(started):
        raise ValueError("archive end time must follow start time")
    if args.all_segments and (args.start_s is not None or args.end_s is not None or args.annotations):
        raise ValueError("device-time bounds and annotation scoring require one selected segment")
    plan = RoundPlan(args.round_id or raw.parent.name, args.participant, args.sport, args.plan_length,
                     started, plan_known=not args.unknown_plan, synthetic=bool(metadata.get("synthetic")),
                     feedback=args.feedback or metadata.get("guidance_mode", "off"))
    frame = load_raw_csv(raw)
    if not args.all_segments:
        frame = frame[frame.segment == args.segment]
    if frame.empty:
        raise ValueError("no packets in the selected segment")
    if args.start_s is not None and not frame.time.min() <= args.start_s <= frame.time.max():
        raise ValueError("motion start is outside the selected segment")
    if args.end_s is not None and args.end_s > frame.time.max():
        raise ValueError("motion end is outside the selected segment")
    start = None if args.start_s is None else (args.segment, args.start_s)
    history = load_rounds(args.history) if args.history is not None else ()
    record = replay_round(frame, plan, ended, history=history, actual_start=start, end_s=args.end_s,
                          raw_file=str(raw))
    _store(output, record)
    if args.annotations:
        report = _check_events(frame, record, raw, args.annotations, args.tolerance)
        write_json(output / "event-check.json", report)
    return {"round_id": plan.round_id, "actions": len(record.actions),
            "valid_points": sum(p.value is not None for p in record.points),
            "baseline_source": record.baseline.source, "plan_known": plan.plan_known, "output": str(output)}


def _simulate(plan, person, day, rng, history):
    run = plan.sport == "running"
    early = day in (4, 7) and person == 1
    planned = plan.plan_length
    motion_goal = planned * (0.72 if early else 1)
    gap = (planned * 0.46, planned * 0.46 + 1.15) if run and day == 7 and person == 0 else None
    active = start_round(plan, history)
    timeline = {}
    t = 0.0
    index = 1
    motion_phase = rng.uniform(-0.3, 0.3)
    scale = 60.0 if run else 1.0
    level = (157 + 12 * person + 0.6 * day) if run else (1.95 + 0.25 * person + 0.012 * day)
    while (t <= motion_goal if run else index <= int(motion_goal)):
        if gap is None or not gap[0] < t < gap[1]:
            span = int(gap is not None and t >= gap[1])
            available = t + rng.uniform(0.055, 0.115)
            timeline[available] = ([Action(index, t, available, span)], None)
            index += 1
        phase = min(1.0, (t if run else index) / planned)
        shaped = 1.0 + 0.09 * sin(3.14 * phase + motion_phase) - (0.08 + 0.06 * (planned > (60 if run else 48))) * phase
        t += scale / (level * shaped * rng.uniform(0.983, 1.017))
    if run:
        for edge in range(5, int(motion_goal) + 1, 5):
            if gap is None or not gap[0] < edge < gap[1]:
                timeline.setdefault(float(edge), ([], None))
    if gap is not None:
        timeline[gap[1]] = ([], gap)
    for now, (events, gap_update) in sorted(timeline.items()):
        active.observe(now, events, gap=gap_update, current_span=int(gap is not None and now >= gap[1]))
    finish = motion_goal if run else active.now
    return active.finish_round(utc_time(plan.started_at) + timedelta(seconds=max(active.now, finish) + 1),
                               elapsed_s=finish, end_reason="synthetic_end",
                               detector_version="synthetic-events-v1", actual_start_at=plan.started_at)


def _demo(output):
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    records = []
    rng = Random(64)
    for day in range(9):
        for person in range(2):
            for mode, lengths in (("jump-rope", (48, 72)), ("running", (60, 90))):
                for slot, length in enumerate(lengths):
                    round_id = f"demo-{day:02}-{person}-{mode}-{length}"
                    when = start + timedelta(days=day, hours=9 + 3 * slot + person)
                    plan = RoundPlan(round_id, f"demo-person-{person}", mode, length, when.isoformat(), synthetic=True)
                    record = _simulate(plan, person, day, rng, records)
                    _store(output / when.date().isoformat() / round_id, record)
                    records.append(record)
    return {"synthetic": True, "rounds": len(records), "fit_before": "2026-01-06",
            "test_from": "2026-01-08", "output": str(output.resolve())}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    cmds = parser.add_subparsers(dest="command", required=True)
    replay = cmds.add_parser("replay", help="measure a six-axis capture with the production detector")
    replay.add_argument("raw", type=Path)
    replay.add_argument("output", type=Path)
    replay.add_argument("--participant", required=True)
    replay.add_argument("--sport", required=True, choices=("jump-rope", "running"))
    replay.add_argument("--plan-length", type=int, required=True)
    replay.add_argument("--unknown-plan", action="store_true", help="treat length as a replay horizon only")
    replay.add_argument("--round-id")
    replay.add_argument("--feedback")
    replay.add_argument("--started-at")
    replay.add_argument("--ended-at")
    replay.add_argument("--history", type=Path)
    replay.add_argument("--segment", type=int, default=0)
    replay.add_argument("--all-segments", action="store_true")
    replay.add_argument("--start-s", type=float)
    replay.add_argument("--end-s", type=float)
    replay.add_argument("--annotations", type=Path)
    replay.add_argument("--tolerance", type=float, default=0.15)
    demo = cmds.add_parser("demo", help="generate a deterministic synthetic archive")
    demo.add_argument("output", type=Path)
    score = cmds.add_parser("evaluate", help="score rolling baselines on complete held-out dates")
    score.add_argument("archive", type=Path)
    score.add_argument("output", type=Path)
    score.add_argument("--fit-before", required=True)
    score.add_argument("--test-from", required=True)
    score.add_argument("--synthetic", action="store_true")
    score.add_argument("--feedback", default="off")
    score.add_argument("--fpca", action="store_true")
    score.add_argument("--gru", action="store_true")
    score.add_argument("--epochs", type=int, default=40)
    args = parser.parse_args()
    try:
        if args.command == "replay":
            result = _replay(args)
        elif args.command == "demo":
            result = _demo(args.output)
        else:
            result = evaluate(load_rounds(args.archive), args.output, fit_before=_day(args.fit_before),
                              test_from=_day(args.test_from), synthetic=args.synthetic,
                              feedback=args.feedback, fpca=args.fpca, gru=args.gru, epochs=args.epochs)
            result = {key: result[key] for key in ("archive_rounds", "holdout_rounds", "holdout_dates",
                                                   "fit_fpca_groups", "gru_training_issues")}
            result["output"] = str(args.output.resolve())
    except (ImportError, OSError, ValueError, KeyError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
