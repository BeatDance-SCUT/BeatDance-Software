"""Studio's descriptive, effective-progress reference for completed motion records."""

from bisect import bisect_left
from dataclasses import asdict
from functools import lru_cache
from itertools import groupby
from math import ceil
from pathlib import Path
from statistics import median, quantiles

import numpy as np

from ..personal_rhythm import HORIZONS, JUMP_START, JUMP_WINDOW, RoundPlan, WINDOW_S, jump_baseline_at, utc_time
from ..rhythm_fpca import FunctionalBaseline, JumpFPCA, RunningFPCA, fit_jump_fpca, fit_running_fpca, jump_plan
from ..rhythm_online import GRUForecast, JumpEWMA, JumpGRUForecast, RunningEWMA, RunningGRUForecast
from .rhythm import MAX_DURATION

GRID = tuple(i / 20 for i in range(21))
MIN_EFFECTIVE = {"running": 25., "jump-rope": 15.}
PHASES = {"start": slice(0, 5), "cruise": slice(5, 16), "finish": slice(16, 21)}
MODEL_DIR = Path(__file__).resolve().parents[2] / "models" / "running_400m_fpca_gru"
RUNNING_MODEL_DIR = MODEL_DIR.with_name("running_twostage_gru")
JUMP_MODEL_DIR = MODEL_DIR.with_name("jumprope_twostage_gru")


def studio_jump_plan(round_id, participant_id, started, wear, target, guided):
    return jump_plan(round_id, participant_id, target["jump_count"], started,
                     feedback="studio-guide" if guided else "studio-motion", placement=wear)


@lru_cache(maxsize=2)
def jump_artifacts(feedback):
    if feedback not in ("studio-guide", "studio-motion"):
        return None, None
    directory = JUMP_MODEL_DIR / feedback
    try:
        shape = JumpFPCA.load(directory / "fpca.json")
        gru = GRUForecast.load(directory / "gru.json")
        if (isinstance(gru, JumpGRUForecast) and gru.artifact["feedback"] == feedback
                and any(group.key == (False, feedback) for group in shape.groups)
                and utc_time(shape.frozen_at) == utc_time(gru.artifact["frozen_at"])):
            return shape, gru
    except (OSError, KeyError, TypeError, ValueError):
        pass
    return None, None


def jump_prior(plan, history=()):
    shape, _ = jump_artifacts(plan.feedback)
    if shape is None or utc_time(shape.frozen_at) > utc_time(plan.started_at):
        shape = fit_jump_fpca(history, plan.started_at)
    baseline = shape.predict(plan, history)
    target = plan.plan_length if plan.plan_known else None
    terminal = ceil(target / JUMP_WINDOW) * JUMP_WINDOW if target else None
    return {
        "status": "ready" if baseline.personal_round_count >= 3 else "warming" if baseline.personal_round_count else "cold",
        "axis": "jumps", "length_unit": "actions", "target_length": target, "plan_known": plan.plan_known,
        "history_count": baseline.personal_round_count, "history_ids": baseline.history_round_ids,
        "generated_at": baseline.cutoff_at,
        "phases": {"start": median(baseline.values[:JUMP_START // JUMP_WINDOW]), "cruise": baseline.cruise_level,
                   "finish": jump_baseline_at(baseline, terminal) if terminal else None},
        "jump_baseline": asdict(baseline),
    }


def jump_online_model(plan, baseline):
    _, gru = jump_artifacts(plan.feedback)
    return gru if gru is not None and gru.supports(plan, baseline) and gru.reliability(plan, baseline) > 0 else JumpEWMA()


def running_plan(round_id, participant_id, started, wear, target, guided):
    return RoundPlan(round_id, participant_id, "running", target["duration_s"], started,
                     plan_known=target["plan_known"], feedback="studio-guide" if guided else "studio-motion",
                     placement=wear, observation_length=MAX_DURATION + WINDOW_S * HORIZONS["running"])


@lru_cache(maxsize=2)
def running_artifacts(feedback):
    # Studio protocol artifacts are optional and paired so coefficient context shares the fitted basis.
    if feedback not in ("studio-guide", "studio-motion"):
        return None, None
    try:
        directory = RUNNING_MODEL_DIR / feedback
        shape = RunningFPCA.load(directory / "fpca.json")
        gru = GRUForecast.load(directory / "gru.json")
        if (not isinstance(gru, RunningGRUForecast) or gru.artifact["feedback"] != feedback
                or not any(group.key == (False, feedback) for group in shape.groups)
                or utc_time(shape.frozen_at) != utc_time(gru.artifact["frozen_at"])):
            return None, None
        return shape, gru
    except (OSError, KeyError, TypeError, ValueError):
        return None, None


def running_prior(plan, history=()):
    shape, _ = running_artifacts(plan.feedback)
    if shape is None or utc_time(shape.frozen_at) > utc_time(plan.started_at):
        shape = fit_running_fpca(history, plan.started_at)
    baseline = shape.predict(plan, history)
    start = shape.start_s // WINDOW_S
    cruise = baseline.cruise_level
    length = plan.plan_length if plan.plan_known else None
    return {
        "status": "ready" if baseline.personal_round_count >= 3 else "warming" if baseline.personal_round_count else "cold",
        "axis": "elapsed_s", "length_unit": "elapsed_s", "target_length": length,
        "plan_known": plan.plan_known, "history_count": baseline.personal_round_count,
        "history_ids": baseline.history_round_ids, "generated_at": baseline.cutoff_at,
        "phases": {"start": median(baseline.values[:start]), "cruise": cruise,
                   "finish": baseline.values[ceil(length / WINDOW_S) - 1] if length else None},
        "running_baseline": asdict(baseline),
    }


def running_online_model(plan, baseline):
    _, gru = running_artifacts(plan.feedback)
    return gru if gru is not None and gru.supports(plan, baseline) else RunningEWMA()


def eligible(sport, summary):
    if (bounds := summary.get("motion_bounds")) is not None:
        return bounds["baseline_eligible"]
    return summary["effective"] >= MIN_EFFECTIVE[sport] and summary["count"] >= 30


def length_of(summary, unit):
    if (bounds := summary.get("motion_bounds")) is not None:
        return bounds["active_event_count"] if unit == "actions" else bounds["active_duration_s"]
    return summary["count"] if unit == "actions" else summary["effective"]


def project(summary, unit="effective_s"):
    """Remove inactive time and leave seams between otherwise adjacent runs unconnected."""
    intervals = summary["intervals"]
    inactive = [(start, end) for start, end, state in summary["timeline"] if state != "active"]
    if bounds := summary.get("motion_bounds"):
        start, end = bounds["effective_start_s"], bounds["effective_end_s"]
        if start is not None and end is not None:
            pauses = bounds["pauses"]
            intervals = [row for row in intervals if start - 1e-8 <= row["start"] and row["end"] <= end + 1e-8
                         and not any(p["start_s"] < row["end"] - 1e-8 and p["end_s"] > row["start"] + 1e-8
                                     for p in pauses)]
            inactive.extend((p["start_s"], p["end_s"]) for p in pauses)
    breaks = sorted(end for _, end in inactive)
    segments = []
    covered = 0.
    for _, rows in groupby(intervals, key=lambda row: (row["run"], bisect_left(breaks, row["end"]))):
        midpoints, edges, times, rates = [], [covered], [], []
        for row in rows:
            length = 1. if unit == "actions" else row["dt"]
            midpoints.append(covered + length / 2)
            covered += length
            edges.append(covered)
            if not times:
                times.append(row["start"])
            times.append(row["end"])
            rates.append(row["rate"])
        segments.append((edges, midpoints, times, rates))
    values, timepoints, runs = [], [], []
    for progress in GRID:
        at = progress * covered
        for index, (edges, midpoints, times, rates) in enumerate(segments):
            # A removed gap has zero width in effective progress and is represented by its seam.
            if (at < edges[0] - 1e-8 or at > edges[-1] + 1e-8
                    or index and abs(at - edges[0]) <= 1e-8
                    or index + 1 < len(segments) and abs(at - edges[-1]) <= 1e-8):
                continue
            values.append(float(np.interp(at, midpoints, rates)))
            timepoints.append(float(np.interp(at, edges, times)))
            runs.append(index)
            break
        else:
            values.append(None)
            timepoints.append(None)
            runs.append(None)
    return values, timepoints, runs


@lru_cache(maxsize=1)
def running_shape():
    try:
        return FunctionalBaseline.load(MODEL_DIR / "fpca.json")
    except (OSError, KeyError, TypeError, ValueError):
        return None


def cohort_reference(length, cutoff):
    model = running_shape() if 70 <= length <= 130 else None
    if model is None or utc_time(cutoff) < utc_time(model.frozen_at):
        return None
    group = next((group for group in model.groups if group.key[:2] == ("running", 90)), None)
    if group is None:
        return None
    values = [float(np.interp(p * length, group.coordinates, group.reference))
              if group.coordinates[0] <= p * length <= group.coordinates[-1] else None for p in GRID]
    return {"label": "400 米人群参考", "reference": values, "frozen_at": model.frozen_at}


def trend_baseline(sport, wear, cutoff, history, *, target=None, length=None, unit="effective_s"):
    if target is not None:
        length = length_of(target, unit)
    bounds = [length * .70, length * 1.35] if length else None
    usable = bounds is not None and (target is None or eligible(sport, target))
    same, nearby = [], []
    if usable:
        for row, summary in history:
            if not eligible(sport, summary) or not bounds[0] <= length_of(summary, unit) <= bounds[1]:
                continue
            if len(nearby) < 10:
                nearby.append((row, summary))
            if row["wear"] == wear:
                same.append((row, summary))
                if len(same) == 10:
                    break
    chosen = same if len(same) >= 3 else nearby
    current, times, runs = project(target) if target is not None else ([None] * len(GRID),) * 3
    low, middle, high, support = [], [], [], []
    curves = [project(summary, unit)[0] for _, summary in chosen]
    for index in range(len(GRID)):
        values = [curve[index] for curve in curves if curve[index] is not None]
        support.append(len(values))
        q1, mid, q3 = quantiles(values, n=4, method="inclusive") if len(values) >= 3 else (
            None, median(values) if values else None, None)
        low.append(q1)
        middle.append(mid)
        high.append(q3)
    phases = {}
    for name, indices in PHASES.items():
        levels = [value for value in middle[indices] if value is not None]
        deltas = [a - b for a, b in zip(current[indices], middle[indices]) if a is not None and b is not None]
        phases[name] = median(levels) if levels else None
        phases[name + "_delta"] = median(deltas) if deltas else None
    status = "ready" if len(chosen) >= 3 else "warming" if chosen else "cold"
    return {
        "status": status, "axis": "effective_progress", "length_unit": unit,
        "target_length": length, "target_eligible": usable, "range": bounds,
        "history_count": len(chosen), "broadened": bool(chosen) and len(same) < 3,
        "history_ids": [row["id"] for row, _ in chosen], "generated_at": cutoff,
        "grid": GRID, "band": {"low": low, "median": middle, "high": high},
        "support": support, "current": current, "current_times": times, "current_runs": runs,
        "phases": phases,
        "cohort": (cohort_reference(length, cutoff)
                   if target is not None and usable and sport == "running" and not chosen else None),
    }


def reference_at(trend, progress):
    """Sample an adjacent pair on the frozen reference grid, preserving missing points."""
    position = min(1., max(0., progress)) * (len(GRID) - 1)
    index = int(position)
    line = trend["band"]["median"]
    first = line[index]
    if position == index or first is None:
        return first
    following = line[index + 1]
    return first + (following - first) * (position - index) if following is not None else None
