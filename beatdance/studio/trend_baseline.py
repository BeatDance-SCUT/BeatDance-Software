"""Studio's descriptive, effective-progress reference for completed motion records."""

from bisect import bisect_left
from functools import lru_cache
from itertools import groupby
from pathlib import Path
from statistics import median, quantiles

import numpy as np

from ..personal_rhythm import utc_time
from ..rhythm_fpca import FunctionalBaseline

GRID = tuple(i / 20 for i in range(21))
MIN_EFFECTIVE = {"running": 25., "jump-rope": 15.}
PHASES = {"start": slice(0, 5), "cruise": slice(5, 16), "finish": slice(16, 21)}
MODEL_DIR = Path(__file__).resolve().parents[2] / "models" / "running_400m_fpca_gru"


def eligible(sport, summary):
    return summary["effective"] >= MIN_EFFECTIVE[sport] and summary["count"] >= 30


def length_of(summary, unit):
    return summary["count"] if unit == "actions" else summary["effective"]


def project(summary, unit="effective_s"):
    """Remove inactive time and leave seams between otherwise adjacent runs unconnected."""
    intervals = summary["intervals"]
    inactive = [(start, end) for start, end, state in summary["timeline"] if state != "active"]
    breaks = [end for _, end in inactive]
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
        length = target["effective"]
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
