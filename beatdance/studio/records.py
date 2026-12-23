"""One record per motion source, with versioned summaries independent of music."""

from base64 import b64decode
from bisect import bisect_right
from collections import defaultdict
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from hashlib import file_digest, sha256
from io import BytesIO, StringIO
from itertools import groupby, pairwise
import csv
import json
from statistics import median, quantiles
from uuid import uuid4

import numpy as np

from ..counting import AXES
from ..imu_udp import utc_now
from ..motion_bounds import MotionBoundsTracker, compute_motion_bounds
from ..personal_rhythm import Action, ActiveRound, Baseline, JUMP_UNIT, RoundPlan, RoundRecord, WINDOW_S, measure, utc_time
from ..recordings import load_raw_csv
from ..rhythm_capture import ROUND_FILE, read_round
from ..rhythm_online import JumpEWMA
from ..running_distance import DistanceCalibration, RunningDistanceEstimator, distance_in_bounds
from ..running_rhythm import RunningRhythmCounter
from ..running_steps import MAX_GAP_SECONDS, MAX_STEP_PERIOD, MIN_STEP_PERIOD
from ..waveform import MAX_PERIOD, MIN_PERIOD
from .journal import encode
from .jump_rope import JUMP_DEFAULT_CRUISE, TIME_PRESETS, estimate_jump_count, resolve_jump_target
from .rhythm import MAX_DURATION, RhythmReplay, samples_from_frame
from .running import DEFAULT_PACE_S_PER_M, RUN_DISTANCE_PRESETS, estimate_running_duration
from .profiles import short_text
from .smart_guidance import aggregate_personal_guidance
from .sport import SPORTS, legacy_sport, sport_id
from .trend_baseline import eligible, jump_prior, length_of, running_plan, running_prior, studio_jump_plan, trend_baseline

METRIC_VERSION = 4
MAX_RHYTHM_IMPORT_BYTES = 100_000_000
MAX_IMPORT_SAMPLES = MAX_DURATION * 250
PERIOD = {"jump-rope": (MIN_PERIOD, MAX_PERIOD), "running": (MIN_STEP_PERIOD, MAX_STEP_PERIOD)}
BREAK_REASONS = {"pause": "pause", "motion_paused": "pause", "controller_disconnected": "pause",
                 "gap": "signal_gap", "signal_gap": "signal_gap", "device_restart": "device_restart"}


def summarize(sport, events, duration, breaks=(), *, running_distance=None, motion_bounds=None):
    event = SPORTS[sport]["event"]
    low, high = PERIOD[sport]
    times = sorted({(at, span) for kind, at, span in events if kind == event and 0 <= at <= duration})
    intervals, arms = [], []
    run = 0
    spans = defaultdict(list)
    for at, span in times:
        spans[span].append(at)
    for points in spans.values():
        for a, b in pairwise(points):
            if low - 1e-8 <= b - a <= high + 1e-8 and not any(a < t <= b for t, _ in breaks):
                intervals.append({"start": a, "end": b, "dt": b - a, "rate": 60 / (b - a), "run": run})
            else:
                run += 1
        run += 1
    intervals.sort(key=lambda row: row["start"])
    arm_times = defaultdict(set)
    for kind, at, span in events:
        if kind == "arm":
            arm_times[span].add(at)
    for points in arm_times.values():
        arms.extend(b - a for a, b in pairwise(sorted(points))
                    if .46 <= b - a <= 1.16 and not any(a < t <= b for t, _ in breaks))
    values = [item["dt"] for item in intervals]
    typical = median(values) if values else None
    effective = sum(values)
    coverage = effective / duration if duration else 0
    lengths = defaultdict(float)
    for item in intervals:
        lengths[item["run"]] += item["dt"]
    timeline = []
    last = 0.0
    for item in intervals:
        a, b = item["start"], item["end"]
        if a > last + 1e-8:
            timeline.extend(gap_parts(last, a, breaks))
        if timeline and timeline[-1][2] == "active" and abs(a - timeline[-1][1]) < 1e-8:
            timeline[-1][1] = b
        else:
            timeline.append([a, b, "active"])
        last = b
    if duration > last:
        timeline.extend(gap_parts(last, duration, breaks))
    if motion_bounds is None:
        def updates():
            span = None
            changes = [(at, 0, reason) for at, reason in breaks if reason in BREAK_REASONS]
            changes.extend((at, 1, event_span) for at, event_span in times)
            for at, is_event, value in sorted(changes):
                if is_event:
                    reason = "signal_gap" if span is not None and span != value else None
                    span = value
                    yield at, ((at, "step" if sport == "running" else "jump"),), {"break_reason": reason}
                else:
                    span = None
                    yield at, (), {"break_reason": BREAK_REASONS[value]}

        motion_bounds = compute_motion_bounds(sport, updates(), duration)
    if sport == "running" and running_distance is None:
        boundaries = sorted(at for at, _ in breaks)
        estimator = RunningDistanceEstimator(source="steps")
        distance_steps = []
        for at, span in times:
            stride = estimator.push_step(at, segment=(span, bisect_right(boundaries, at)))
            if stride is not None:
                distance_steps.append((at, stride))
        running_distance = estimator.snapshot(inactive="ended")
        running_distance["active_distance_m"] = distance_in_bounds(distance_steps, motion_bounds)
    return {"duration": duration, "effective": effective, "coverage": coverage, "count": len(times),
            "frequency": 60 / typical if typical else None,
            "variation": 100 * median(abs(x - typical) for x in values) / typical if typical else None,
            "interval_count": len(values), "intervals": intervals, "timeline": timeline,
            "first": times[0][0] if times else 0, "last": times[-1][0] if times else 0,
            "runs": list(lengths.values()), "arm_count": sum(map(len, arm_times.values())),
            "arm_frequency": 60 / median(arms) if arms else None,
            "running_distance": running_distance if sport == "running" else None,
            "motion_bounds": motion_bounds}


def gap_parts(start, end, breaks):
    cause = "uncertain"
    for at, state in breaks:
        if at >= end:
            break
        if at > start:
            yield [start, at, cause]
            start = at
        cause = state
    if end > start:
        yield [start, end, cause]


def source_events(frame, sport, *, distance=None, bounds=None, distance_steps=None, jump_confirmations=None):
    if frame.empty:
        return [], 0, []
    samples = samples_from_frame(frame)
    if sport == "jump-rope":
        replay = RhythmReplay(guard=bounds is not None, max_duration_s=None)
        for sample in samples:
            before = len(replay.confirmations)
            previous = replay.previous
            if bounds is not None and previous is not None:
                if sample.segment != previous.segment:
                    bounds.break_motion(replay.now, "device_restart")
                elif sample.device_s - previous.device_s > replay.max_gap + 1e-8:
                    bounds.break_motion(replay.now, "signal_gap")
            replay.push(sample)
            if bounds is not None:
                bounds.update(replay.now, ((item["estimated_s"], item["source"])
                                           for item in replay.confirmations[before:]), quiet_motion=replay.quiet_motion)
        before = len(replay.confirmations)
        result = replay.finish()
        if bounds is not None:
            bounds.update(replay.now, ((item["estimated_s"], item["source"])
                                       for item in replay.confirmations[before:]))
        events = [("jump", item["estimated_s"], item["span"]) for item in result["confirmations"]]
        if jump_confirmations is not None:
            jump_confirmations.extend(result["confirmations"])
        breaks = []
        for span in result["spans"][1:]:
            breaks.append((result["spans"][span["id"] - 1]["end_s"], "gap"))
            breaks.append((span["start_s"], "uncertain"))
        return events, replay.now, sorted(breaks, key=lambda item: item[0])
    counter = RunningRhythmCounter()
    events, breaks = [], []
    span, previous, now = -1, None, 0
    for sample in samples:
        if previous is None or sample.segment != previous.segment or sample.device_s - previous.device_s > MAX_GAP_SECONDS:
            span += 1
            if previous is not None:
                restarted = sample.segment != previous.segment
                if bounds is not None:
                    bounds.break_motion(now, "device_restart" if restarted else "signal_gap")
                breaks.append((now, "gap"))
                now += MAX_GAP_SECONDS if restarted else sample.device_s - previous.device_s
                breaks.append((now, "uncertain"))
            offset = now - sample.device_s
        now = sample.device_s + offset
        update = counter.push(sample.device_s, *sample.axes, segment=sample.segment)
        if bounds is not None:
            bounds.update(now, ((t + offset, "step") for t in update.steps), axes=sample.axes)
        if distance is not None:
            strides = distance.push_imu(sample.device_s, *sample.axes, sample.segment, confirmed_steps=update.steps)
            if distance_steps is not None:
                distance_steps.extend((t + offset, stride) for t, stride in strides)
        events.extend(("step", t + offset, span) for t in update.steps)
        events.extend(("arm", t + offset, span)
                      for t in update.arm_turns[len(update.arm_turns) - update.arm_cycles:])
        previous = sample
    return events, now, breaks


def recorded_jump_round(plan, confirmations, bounds, duration, *, replay=False):
    """Rebuild the bounded jump stream with its original confirmation availability."""
    start, end = bounds["effective_start_s"], bounds["effective_end_s"]
    if not bounds["baseline_eligible"] or start is None or end is None:
        return None
    elapsed = end - start
    gaps = tuple((max(start, row["start_s"]) - start, min(end, row["end_s"]) - start)
                 for row in bounds["pauses"] if row["start_s"] < end and row["end_s"] > start)
    rows = [row for row in confirmations if start <= row["estimated_s"] <= end]
    rows.sort(key=lambda row: row["estimated_s"])
    actions = tuple(Action(i, row["estimated_s"] - start, max(row["available_s"], row["estimated_s"]) - start,
                           row["span"], source=row["source"]) for i, row in enumerate(rows, 1))
    baseline = Baseline(plan.coordinates, (JUMP_DEFAULT_CRUISE,) * len(plan.coordinates), JUMP_UNIT,
                        "recorded", "recorded", plan.started_at)
    ended_at = (utc_time(plan.started_at) + timedelta(seconds=duration)).isoformat()
    if replay:
        active = ActiveRound(plan, baseline, JumpEWMA())
        remaining = iter(gaps)
        gap = next(remaining, None)
        for now, group in groupby(actions, key=lambda action: action.available_s):
            batch = tuple(group)
            visible_gap = None
            while gap is not None and gap[1] <= batch[-1].event_s:
                if visible_gap is not None:
                    active.gaps.append(visible_gap)
                visible_gap, gap = gap, next(remaining, None)
            active.observe(now, batch, current_span=batch[-1].span, gap=visible_gap)
        return active.finish_round(ended_at, end_reason="recorded", elapsed_s=elapsed)
    return RoundRecord(plan, baseline, ended_at, elapsed, "recorded",
                       measure(plan, actions, gaps, elapsed_s=elapsed), actions, gaps)


class Records:
    def __init__(self, journal, materials, works):
        self.journal, self.materials, self.works = journal, materials, works

    def sync(self):
        with self.journal.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            takes = {row["capture"] or row["id"]: row for row in db.execute(
                "SELECT * FROM takes WHERE status<>'recording'")}
            items = {item["key"]: item["metadata"] for item in self.materials.captures()
                     if item["metadata"].get("status") != "recording"}
            for key in sorted(items.keys() | takes.keys()):
                meta, take = items.get(key, {}), takes.get(key)
                snapshot = json.loads(take["snapshot"]) if take else {}
                sport = legacy_sport(meta) if meta else snapshot.get("sport")
                capture = key if key in items or (take and take["capture"]) else None
                take_id = take["id"] if take else None
                started = take["started"] if take else meta.get("started_at_utc") or (key[:10] + "T00:00:00+00:00")
                try:
                    started = datetime.fromisoformat(started).astimezone(timezone.utc).isoformat()
                except (TypeError, ValueError):
                    started = "1970-01-01T00:00:00+00:00"
                activity = str((meta.get("labels") or {}).get("activity", "")).lower()
                origin = ("synthetic" if meta.get("synthetic") or activity.startswith(("synthetic", "合成"))
                          else "live" if take else "import" if meta.get("studio_import") else "capture")
                wear = str(snapshot.get("wear") or meta.get("wear") or "未知佩戴")
                stamp = ""
                if capture:
                    try:
                        stat = (self.materials.store.capture_path(capture) / "imu_raw.csv").stat()
                        stamp = f"{stat.st_size}:{stat.st_mtime_ns}"
                    except (ValueError, OSError):
                        pass
                existing = db.execute("SELECT * FROM motion_records WHERE capture=? OR take_id=?", (capture, take_id)).fetchone()
                if existing:
                    if (existing["sport"], existing["stamp"], existing["take_id"]) != (sport, stamp, take_id):
                        db.execute("UPDATE motion_records SET sport=?,stamp=?,take_id=? WHERE id=?",
                                   (sport, stamp, take_id, existing["id"]))
                        db.execute("DELETE FROM motion_summaries WHERE record_id=?", (existing["id"],))
                else:
                    included = int(bool(snapshot.get("include_in_baseline", True)))
                    db.execute("""INSERT INTO motion_records(id,capture,take_id,source_key,started,sport,wear,origin,stamp,include_in_baseline)
                                  VALUES (?,?,?,?,?,?,?,?,?,?)""",
                               (take_id or uuid4().hex, capture, take_id, meta.get("studio_import"), started,
                                sport, wear, origin, stamp, included))

    def import_csv(self, data, sport, started=None, wear="未知佩戴", *, synthetic=False):
        sport = sport_id(sport)
        wear = short_text(wear or "未知佩戴", "佩戴配置")
        frame = load_raw_csv(BytesIO(data))
        if frame.empty:
            raise ValueError("只有表头，没有样本。")
        if len(frame) > MAX_IMPORT_SAMPLES:
            raise ValueError("记录样本过多。")
        if (not np.isfinite(frame[["segment", "time", *AXES]].to_numpy(dtype=float)).all()
                or (frame[["segment", "time"]] < 0).any().any()
                or (frame["segment"] % 1 != 0).any()
                or frame.duplicated(["segment", "time"]).any()):
            raise ValueError("CSV 中包含无效的采样值或时间戳。")
        if started:
            try:
                timestamp = datetime.fromisoformat(started)
                if timestamp.tzinfo is None:
                    raise ValueError
                started = timestamp.astimezone(timezone.utc).isoformat()
            except (TypeError, ValueError) as error:
                raise ValueError("请选择有效的记录日期。") from error
        source = sha256(data).hexdigest()
        self.sync()
        with self.journal.connect() as db:
            known = db.execute("SELECT id,capture,sport,deleted FROM motion_records WHERE source_key=?", (source,)).fetchone()
            if not known:
                files = db.execute("SELECT id,capture,sport,origin,deleted FROM motion_records WHERE stamp LIKE ?",
                                   (f"{len(data)}:%",)).fetchall()
                for row in files:
                    path = self.materials.store.capture_path(row["capture"]) / "imu_raw.csv"
                    try:
                        with path.open("rb") as stream:
                            identical = file_digest(stream, "sha256").hexdigest() == source
                    except FileNotFoundError:
                        continue
                    if identical:
                        known = row
                        db.execute("UPDATE motion_records SET source_key=? WHERE id=?", (source, row["id"]))
                        break
        if known:
            if known["deleted"] or known["sport"] != sport:
                raise ValueError("该原始记录已导入，请在现有记录中管理分类。")
            return dict(known)
        started = started or utc_now()
        key = f"{started[:10]}/{uuid4().hex}"
        path = self.materials.store.capture_path(key)
        path.mkdir(parents=True)
        self.works.atomic_bytes(path / "imu_raw.csv", data)
        self.works.atomic_bytes(path / "session.json", encode({
            "capture_id": path.name, "schema_version": 1, "capture_mode": sport, "studio_import": source,
            "detector": SPORTS[sport]["detector"],
            "status": "stopped", "started_at_utc": started, "wear": wear,
            "synthetic": synthetic, "labels": {"activity": SPORTS[sport]["name"]},
        }).encode())
        self.sync()
        with self.journal.connect() as db:
            return dict(db.execute("SELECT id,capture,sport FROM motion_records WHERE source_key=?", (source,)).fetchone())

    def row(self, db, key):
        row = db.execute("SELECT * FROM motion_records WHERE id=? AND deleted=0", (key,)).fetchone()
        if not row:
            raise LookupError
        return dict(row)

    def summary(self, db, row):
        key, sport = row["id"], row["sport"]
        result = db.execute("SELECT payload FROM motion_summaries WHERE record_id=? AND version=?",
                            (key, METRIC_VERSION)).fetchone()
        if result:
            return json.loads(result[0])
        if not row["take_id"] and not row["capture"]:
            # Some older records only retain the derived metrics.
            legacy = db.execute("""SELECT payload FROM motion_summaries WHERE record_id=? AND version<?
                                   ORDER BY version DESC LIMIT 1""", (key, METRIC_VERSION)).fetchone()
            if legacy:
                summary = json.loads(legacy[0])
                summary.setdefault("running_distance", None)
                summary.setdefault("motion_bounds", None)
                db.execute("INSERT OR REPLACE INTO motion_summaries VALUES (?,?,?)",
                           (key, METRIC_VERSION, encode(summary)))
                return summary
        events, duration, breaks = [], 0, []
        distance = motion_bounds = None
        if row["take_id"] and row["origin"] == "live":
            take = self.journal.take(row["take_id"])
            duration = take["duration"]
            steps = []
            updates = []
            span = None
            for item in take["events"]:
                if item["kind"] == "confirmation":
                    confirmation = item["confirmation"]
                    kind = item.get("motion", confirmation.get("type", "jump"))
                    at = item.get("estimate_s", max(0, item["at_s"] - (
                        confirmation["available_s"] - confirmation["estimated_s"])))
                    events.append((kind, at, item["segment"]))
                    if kind == SPORTS[sport]["event"]:
                        available = item["at_s"]
                        if span is not None and span != item["segment"]:
                            updates.append((updates[-1][0], [], {"break_reason": "signal_gap"}))
                        span = item["segment"]
                        if not updates or updates[-1][0] != available or updates[-1][2]:
                            updates.append((available, [], {}))
                        updates[-1][1].append((min(at, available), confirmation.get("source", kind)))
                    if sport == "running" and kind == "step":
                        steps.append((at, confirmation, item["segment"]))
                elif item["kind"] == "state":
                    if item["state"] == "ended":
                        duration = item["at_s"]
                        distance = item.get("running_distance")
                        motion_bounds = item.get("motion_bounds")
                    reason = item.get("reason")
                    state = ("pause" if item["state"] == "paused" else
                             "gap" if reason in {"device_restart", "signal_gap"} else "uncertain")
                    breaks.append((item["at_s"], state))
                    if state in {"pause", "gap"}:
                        updates.append((item["at_s"], [], {"break_reason": BREAK_REASONS.get(reason, state)}))
                        span = None
                elif item["kind"] == "guidance" and item["guidance"].get("axis") == "motion":
                    reason = item["guidance"]["reason"]
                    state = {"signal_gap": "gap", "device_restart": "gap", "motion_paused": "pause"}.get(reason, "uncertain")
                    breaks.append((item["at_s"], state))
                    if reason in BREAK_REASONS:
                        updates.append((item["at_s"], [], {"break_reason": BREAK_REASONS[reason]}))
                        span = None
            if motion_bounds is None:
                motion_bounds = compute_motion_bounds(sport, updates, duration)
            if sport == "running" and distance is None:
                snapshot = take["snapshot"]
                saved_calibration = snapshot.get("running_distance_calibration")
                estimator = RunningDistanceEstimator(
                    source="steps", height_m=snapshot.get("height_m"),
                    calibration=DistanceCalibration.from_dict(saved_calibration) if saved_calibration is not None else None,
                )
                distance_steps = []
                for at, confirmation, segment in steps:
                    stride = estimator.push_step(confirmation["estimated_s"], available_s=confirmation["available_s"],
                                                 segment=segment)
                    if stride is not None:
                        distance_steps.append((at, stride))
                distance = estimator.snapshot(inactive="ended")
                distance["active_distance_m"] = distance_in_bounds(distance_steps, motion_bounds)
        if not events and row["capture"] and row["origin"] != "live":
            try:
                path = self.materials.store.capture_path(row["capture"]) / "imu_raw.csv"
                estimator = RunningDistanceEstimator() if sport == "running" else None
                tracker = MotionBoundsTracker(sport)
                distance_steps = []
                events, duration, breaks = source_events(load_raw_csv(path), sport, distance=estimator, bounds=tracker,
                                                         distance_steps=distance_steps)
                motion_bounds = tracker.finish(duration)
                if estimator is not None:
                    distance = estimator.snapshot(inactive="ended")
                    distance["active_distance_m"] = distance_in_bounds(distance_steps, motion_bounds)
            except (ValueError, OSError, ArithmeticError):
                pass
        summary = summarize(sport, events, duration, breaks, running_distance=distance, motion_bounds=motion_bounds)
        db.execute("INSERT OR REPLACE INTO motion_summaries VALUES (?,?,?)", (key, METRIC_VERSION, encode(summary)))
        return summary

    def link(self, capture):
        item = self.reference(capture)
        return item["id"] if item else None

    def reference(self, capture):
        if not capture:
            return None
        self.sync()
        with self.journal.connect() as db:
            row = db.execute("SELECT id,started,wear,origin FROM motion_records WHERE capture=? AND deleted=0",
                             (capture,)).fetchone()
        return dict(row) if row else None

    def detail(self, key, *, take_alias=False):
        self.sync()
        with self.journal.connect() as db:
            try:
                row = self.row(db, key)
            except LookupError:
                if not take_alias:
                    raise
                match = db.execute("SELECT * FROM motion_records WHERE take_id=? AND deleted=0", (key,)).fetchone()
                if not match:
                    raise
                row = dict(match)
            summary = self.summary(db, row) if row["sport"] and row["origin"] != "synthetic" else None
            related = [] if not row["capture"] else [dict(version) for version in db.execute("""
                SELECT w.id, w.title, r.id AS revision, COALESCE(json_extract(r.body,'$.motion_offset'),0) AS offset,
                    json_extract(r.body,'$.duration') AS duration
                FROM revisions r JOIN works w ON w.id=r.work_id WHERE json_extract(r.body,'$.capture')=?
                ORDER BY w.favorite DESC,w.updated DESC,r.created DESC
                """, (row["capture"],))]
            snapshot = db.execute("SELECT snapshot FROM takes WHERE id=?", (row["take_id"],)).fetchone()
            guidance = json.loads(snapshot[0]).get("guidance_version") if snapshot else None
        return {**row, "metrics": summary, "works": related, "guidance": guidance,
                "include_in_baseline": bool(row.get("include_in_baseline", 1)),
                "detector": SPORTS.get(row["sport"], {}).get("detector")}

    def set_baseline_inclusion(self, key, included):
        self.sync()
        with self.journal.connect() as db:
            row = self.row(db, key)
            db.execute("UPDATE motion_records SET include_in_baseline=? WHERE id=?", (int(bool(included)), row["id"]))

    def raw(self, key):
        with self.journal.connect() as db:
            row = self.row(db, key)
        if not row["capture"]:
            raise LookupError
        try:
            return (self.materials.store.capture_path(row["capture"]) / "imu_raw.csv").read_bytes()
        except FileNotFoundError as error:
            raise LookupError from error

    def change(self, key, sport=None):
        self.sync()
        with self.journal.connect() as db:
            row = self.row(db, key)
            if sport is None:
                db.execute("UPDATE motion_records SET deleted=1 WHERE id=?", (key,))
            else:
                sport = sport_id(sport)
                if row["sport"]:
                    raise ValueError("只能为待分类记录确认运动。")
                if not row["capture"]:
                    raise ValueError("该记录缺少原始采集。")
                path = self.materials.store.capture_path(row["capture"]) / "studio-sport.json"
                self.works.atomic_bytes(path, encode({"studio_sport": sport}).encode())
                db.execute("UPDATE motion_records SET sport=? WHERE id=?", (sport, key))
            db.execute("DELETE FROM motion_summaries WHERE record_id=?", (key,))

    def list(self, sport, start, end, tz=0, limit=None, *, history=False):
        if sport not in {"all", "unclassified", *SPORTS} and not (history and sport == "any"):
            raise ValueError("运动筛选无效。")
        low, high = date.fromisoformat(start), date.fromisoformat(end)
        if high < low or high == date.max or not -840 <= tz <= 840:
            raise ValueError("请选择有效的日期范围。")
        zone = timezone(timedelta(minutes=tz))
        def bound(day):
            return datetime.combine(day, datetime.min.time(), zone).astimezone(timezone.utc).isoformat()
        self.sync()
        with self.journal.connect() as db:
            rows = db.execute("""SELECT m.*, t.status AS take_status FROM motion_records AS m
                LEFT JOIN takes AS t ON m.take_id=t.id WHERE m.deleted=0 AND m.started>=? AND m.started<?
                AND m.origin<>'synthetic' AND (?='any' OR ?='all' AND m.sport IS NOT NULL
                    OR ?='unclassified' AND m.sport IS NULL OR m.sport=?)
                ORDER BY m.started DESC,m.id LIMIT ?""",
                (bound(low), bound(high + timedelta(days=1)), sport, sport, sport, sport, limit or -1)).fetchall()
            result = []
            for row in rows:
                summary = self.summary(db, row) if row["sport"] else {}
                row = {**dict(row), "day": datetime.fromisoformat(row["started"]).astimezone(zone).date().isoformat(),
                       **{key: value for key, value in summary.items() if key not in {"intervals", "timeline", "runs"}}}
                if sport == "all" and not history:
                    if not row["count"]:
                        continue
                    row = {key: row[key] for key in ("id", "day", "sport", "effective")}
                result.append(row)
        return result

    def trend_history(self, db, sport, cutoff):
        rows = db.execute("""SELECT * FROM motion_records WHERE sport=? AND started<?
            AND origin<>'synthetic' AND deleted=0 AND include_in_baseline=1 ORDER BY started DESC,id""", (sport, cutoff))
        for row in rows:
            yield row, self.summary(db, row)

    def running_pace(self, cutoff):
        self.sync()
        origin = utc_time(cutoff)
        paces = []
        with self.journal.connect() as db:
            for row, summary in self.trend_history(db, "running", cutoff):
                if utc_time(row["started"]) + timedelta(seconds=summary["duration"]) > origin:
                    continue
                distance = (summary.get("running_distance") or {}).get("active_distance_m")
                active_s = length_of(summary, "effective_s")
                if distance and distance >= 100 and eligible("running", summary):
                    paces.append(active_s / distance)
                if len(paces) == 10:
                    break
        return median(paces) if paces else DEFAULT_PACE_S_PER_M, "personal" if paces else "default"

    def running_target_estimates(self, cutoff):
        pace, source = self.running_pace(cutoff)
        return {"estimates": {str(distance): estimate_running_duration(distance, pace)
                              for distance in RUN_DISTANCE_PRESETS},
                "source": source}

    def jump_cadence(self, cutoff):
        self.sync()
        origin = utc_time(cutoff)
        rates = []
        with self.journal.connect() as db:
            for row, summary in self.trend_history(db, "jump-rope", cutoff):
                if utc_time(row["started"]) + timedelta(seconds=summary["duration"]) > origin:
                    continue
                bounds = summary.get("motion_bounds") or {}
                active_s = bounds.get("active_duration_s")
                rate = (60 * (bounds["active_event_count"] - 1 - len(bounds["pauses"])) / active_s
                        if active_s else summary["frequency"])
                if eligible("jump-rope", summary) and rate is not None and rate > 0:
                    rates.append(rate)
                if len(rates) == 10:
                    break
        return median(rates) if rates else JUMP_DEFAULT_CRUISE, "personal" if rates else "default"

    def jump_target_estimates(self, cutoff):
        cadence, source = self.jump_cadence(cutoff)
        return {"cadence_jpm": cadence, "source": source,
                "estimates": {str(seconds): estimate_jump_count(seconds, cadence) for seconds in TIME_PRESETS}}

    def jump_history(self, plan):
        self.sync()
        with self.journal.connect() as db:
            rows = db.execute("""SELECT m.*, t.snapshot AS take_snapshot FROM motion_records AS m
                LEFT JOIN takes AS t ON m.take_id=t.id
                WHERE m.sport='jump-rope' AND m.started<? AND m.deleted=0 AND m.origin<>'synthetic'
                AND m.include_in_baseline=1
                ORDER BY m.started,m.id""", (plan.started_at,)).fetchall()
            for row in rows:
                snapshot = json.loads(row["take_snapshot"]) if row["take_snapshot"] else None
                if snapshot is None and plan.feedback != "off":
                    continue
                record = None
                if row["capture"]:
                    try:
                        record = read_round(self.materials.store.capture_path(row["capture"]) / ROUND_FILE)
                    except (OSError, KeyError, TypeError, ValueError):
                        pass
                if snapshot is not None and (record is None or not record.plan.windowed_jumps):
                    record = self._legacy_jump_record(db, row, snapshot, plan.participant_id) or record
                if (record is None or record.plan.sport != "jump-rope" or record.plan.synthetic
                        or record.plan.feedback != plan.feedback or record.plan.participant_id != plan.participant_id
                        or utc_time(record.ended_at) > utc_time(plan.started_at)):
                    continue
                if eligible("jump-rope", self.summary(db, row)):
                    yield record

    def _legacy_jump_record(self, db, row, snapshot, participant_id):
        summary = self.summary(db, row)
        bounds = summary.get("motion_bounds")
        if bounds is None or not bounds["baseline_eligible"]:
            return None
        target = snapshot.get("jump_target")
        if target is None:
            try:
                target = resolve_jump_target(snapshot.get("rhythm_target", "free"))
            except ValueError:
                return None
        plan = studio_jump_plan(row["id"], snapshot.get("account_id") or participant_id, row["started"], row["wear"],
                                target, bool(snapshot.get("guidance_version")))
        take = self.journal.take(row["take_id"])
        confirmations = [{"estimated_s": item.get("estimate_s", item["at_s"]), "available_s": item["at_s"],
                          "span": item["segment"], "source": item["confirmation"].get("source", "detected")}
                         for item in take["events"] if item["kind"] == "confirmation"
                         and item.get("motion", item["confirmation"].get("type", "jump")) == "jump"]
        return recorded_jump_round(plan, confirmations, bounds, summary["duration"])

    def running_history(self, plan):
        self.sync()
        with self.journal.connect() as db:
            rows = db.execute("""SELECT m.*, t.snapshot AS take_snapshot FROM motion_records AS m
                LEFT JOIN takes AS t ON m.take_id=t.id
                WHERE m.sport='running' AND m.started<? AND m.deleted=0 AND m.origin<>'synthetic'
                AND m.include_in_baseline=1
                ORDER BY m.started,m.id""", (plan.started_at,)).fetchall()
            for row in rows:
                record = None
                if row["capture"]:
                    try:
                        record = read_round(self.materials.store.capture_path(row["capture"]) / ROUND_FILE)
                    except (OSError, KeyError, TypeError, ValueError):
                        pass
                snapshot = json.loads(row["take_snapshot"]) if row["take_snapshot"] else None
                if record is None and snapshot is not None:
                    record = self._legacy_running_record(db, row, snapshot, plan.participant_id)
                if (record is None or record.plan.sport != "running" or record.plan.synthetic
                        or record.plan.feedback != plan.feedback or record.plan.participant_id != plan.participant_id
                        or utc_time(record.ended_at) > utc_time(plan.started_at)):
                    continue
                if snapshot and snapshot.get("rhythm_target") == "400m" and "running_target" not in snapshot:
                    # The 90-second window on old 400 m exports was a study crop.
                    record = replace(record, plan=replace(record.plan, plan_known=False, plan_length=None,
                                                          observation_length=record.plan.window_length))
                yield record

    def _legacy_running_record(self, db, row, snapshot, participant_id):
        summary = self.summary(db, row)
        if not eligible("running", summary) or not summary["intervals"]:
            return None
        origin = (summary.get("motion_bounds") or {}).get("effective_start_s")
        intervals = summary["intervals"]
        start_s = intervals[0]["start"] if origin is None else origin
        end = (summary.get("motion_bounds") or {}).get("effective_end_s")
        end_s = intervals[-1]["end"] if end is None else end
        elapsed = min(MAX_DURATION, end_s - start_s)
        if elapsed < WINDOW_S:
            return None
        plan = RoundPlan(row["id"], snapshot.get("account_id") or participant_id, "running",
                         None, row["started"], plan_known=False,
                         feedback="studio-guide" if snapshot.get("guidance_version") else "studio-motion",
                         placement=row["wear"], observation_length=int(np.ceil(elapsed / WINDOW_S)) * WINDOW_S)
        events = sorted({(time - start_s, item["run"]) for item in intervals
                         for time in (item["start"], item["end"]) if start_s <= time <= start_s + elapsed})
        actions = tuple(Action(i, time, time, span) for i, (time, span) in enumerate(events, 1))
        gaps = tuple((max(0.0, a - start_s), min(elapsed, b - start_s))
                     for a, b, state in summary["timeline"] if state != "active" and a < end_s and b > start_s)
        ended = utc_time(row["started"]) + timedelta(seconds=summary["duration"])
        baseline = Baseline(plan.coordinates, (None,) * len(plan.coordinates), "steps/min",
                            "legacy-studio", "studio-trend-v1", row["started"])
        return RoundRecord(plan, baseline, ended.isoformat(), elapsed, "legacy-studio",
                           measure(plan, actions, gaps, elapsed_s=elapsed))

    def preexercise(self, sport, wear, cutoff, length, unit, *, plan=None):
        if sport == "running":
            if plan is None:
                target = {"duration_s": length, "plan_known": length is not None}
                plan = running_plan("studio-preexercise", "studio-default", cutoff, wear, target, False)
            return running_prior(plan, tuple(self.running_history(plan)))
        if plan is None:
            plan = studio_jump_plan("studio-preexercise", "studio-default", cutoff, wear, {"jump_count": length}, False)
        return jump_prior(plan, tuple(self.jump_history(plan)))

    def baseline(self, key):
        with self.journal.connect() as db:
            row = self.row(db, key)
            if not row["sport"]:
                return {"rows": [], "band": None, "broadened": False, "previous": None, "trend": None}
            candidates = db.execute("""SELECT * FROM motion_records WHERE sport=? AND started<?
                AND origin<>'synthetic' AND deleted=0 AND include_in_baseline=1 ORDER BY started DESC""", (row["sport"], row["started"]))
            same, broader = [], []
            previous = None
            for item in candidates:
                summary = self.summary(db, item)
                if summary["frequency"] is None:
                    continue
                if previous is None:
                    previous = {"id": item["id"], "day": item["started"][:10]}
                value = {"day": item["started"][:10], "frequency": summary["frequency"], "variation": summary["variation"]}
                if len(broader) < 10:
                    broader.append(value)
                if item["wear"] == row["wear"]:
                    same.append(value)
                if len(same) == 10:
                    break
            trend = None if row["origin"] == "synthetic" else trend_baseline(
                row["sport"], row["wear"], row["started"],
                self.trend_history(db, row["sport"], row["started"]), target=self.summary(db, row))
        chosen = same if len(same) >= 3 else broader
        band = None
        if len(chosen) >= 3:
            q1, mid, q3 = quantiles([item["frequency"] for item in chosen], n=4, method="inclusive")
            band = {"low": q1, "median": mid, "high": q3}
        return {"rows": chosen, "band": band, "previous": previous, "trend": trend,
                "broadened": len(same) < 3 and len(chosen) > len(same)}

    def baseline_overview(self, sport, cutoff, participant_id="studio-default"):
        sport = sport_id(sport)
        self.sync()
        total_count = included_count = excluded_count = eligible_count = 0
        eligible_summaries = []
        with self.journal.connect() as db:
            rows = db.execute("""SELECT * FROM motion_records WHERE sport=? AND deleted=0 AND origin<>'synthetic'
                ORDER BY started DESC, id""", (sport,)).fetchall()
            for row in rows:
                total_count += 1
                if not row["include_in_baseline"]:
                    excluded_count += 1
                    continue
                included_count += 1
                summary = self.summary(db, row)
                if eligible(sport, summary):
                    eligible_count += 1
                    if len(eligible_summaries) < 10:
                        eligible_summaries.append(summary)
        if sport == "running":
            plan = running_plan("studio-overview", participant_id, cutoff, "右腕 · 跑步预设",
                                {"duration_s": None, "plan_known": False}, True)
            prior = running_prior(plan, tuple(self.running_history(plan)))
            prior_source = prior["running_baseline"]["source"]
        else:
            plan = studio_jump_plan("studio-overview", participant_id, cutoff, "默认佩戴",
                                    {"jump_count": None}, True)
            prior = jump_prior(plan, tuple(self.jump_history(plan)))
            prior_source = prior["jump_baseline"]["source"]
        freqs = [s["frequency"] for s in eligible_summaries if s.get("frequency") is not None]
        band = None
        if len(freqs) >= 3:
            q1, mid, q3 = quantiles(freqs, n=4, method="inclusive")
            band = {"low": round(q1, 2), "median": round(mid, 2), "high": round(q3, 2)}
        recent_delta = round(median(freqs[:3]) - median(freqs[3:]), 2) if len(freqs) >= 4 else None
        status = "ready" if eligible_count >= 3 else "warming" if eligible_count >= 1 else "cold"
        return {
            "sport": sport, "generated_at": cutoff, "status": status,
            "total_count": total_count, "included_count": included_count, "excluded_count": excluded_count,
            "eligible_count": eligible_count,
            "cruise_median": round(prior["phases"]["cruise"], 2) if prior["phases"].get("cruise") is not None else None,
            "band": band, "recent_delta": recent_delta, "prior_source": prior_source, "phases": prior["phases"],
        }

    def personal_guidance(self, sport, cutoff):
        sport = sport_id(sport)
        history = []
        with self.journal.connect() as db:
            rows = db.execute("""SELECT t.id, t.started, t.snapshot
                FROM takes t
                LEFT JOIN motion_records m ON m.take_id = t.id
                WHERE t.status = 'saved'
                  AND t.started < ?
                  AND (m.id IS NULL OR (m.deleted = 0 AND m.include_in_baseline = 1))
                ORDER BY t.started DESC, t.id DESC""", (cutoff,)).fetchall()
            for row in rows:
                snapshot = json.loads(row["snapshot"])
                if snapshot.get("sport", "jump-rope") != sport or not snapshot.get("guidance_version"):
                    continue
                feel = (snapshot.get("assessment") or {}).get("pace_feel")
                if feel not in ("slow", "just_right", "fast"):
                    feel = None
                events = db.execute(
                    "SELECT payload FROM take_events WHERE take_id=? AND kind='smart_response' ORDER BY seq",
                    (row["id"],),
                ).fetchall()
                phase_values = []
                compliance_values = []
                for event_row in events:
                    payload = json.loads(event_row["payload"])
                    count = payload.get("count") or 0
                    lock_r = payload.get("lock_r")
                    mean_phase = payload.get("mean_phase_s")
                    if (isinstance(lock_r, (int, float)) and lock_r >= 0.65
                            and count >= 4 and isinstance(mean_phase, (int, float))):
                        phase_values.append(float(mean_phase))
                    compliance = payload.get("compliance")
                    if isinstance(compliance, (int, float)):
                        compliance_values.append(float(compliance))
                history.append({
                    "pace_feel": feel,
                    "phase_values": phase_values,
                    "compliance_values": compliance_values,
                })
                if len(history) >= 10:
                    break
        return aggregate_personal_guidance(history)


def records_csv(rows, sport):
    output = StringIO()
    writer = csv.writer(output)
    if sport in SPORTS:
        labels = SPORTS[sport]
        writer.writerow(["record_id", "日期", "总时长_s", "有效时长_s", labels["count"],
                         f"典型{labels['unit']}", "间隔MAD_%", "有效间隔数", "覆盖率_%", "计入统计"])
        writer.writerows([row["id"], row["day"], row["duration"], row["effective"], row["count"], row["frequency"],
                          row["variation"], row["interval_count"], row["coverage"] * 100, int(bool(row["count"]))]
                         for row in rows)
    else:
        writer.writerow(["record_id", "日期", "运动", "有效时长_s"])
        writer.writerows([row["id"], row["day"], row["sport"], row.get("effective")] for row in rows)
    return ("\ufeff" + output.getvalue()).encode()
