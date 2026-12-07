"""One record per motion source, with versioned summaries independent of music."""

from base64 import b64decode
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from hashlib import file_digest, sha256
from io import BytesIO, StringIO
from itertools import pairwise
import csv
import json
from statistics import median, quantiles
from uuid import uuid4

import numpy as np

from ..counting import AXES
from ..imu_udp import utc_now
from ..recordings import load_raw_csv
from ..running_rhythm import RunningRhythmCounter
from ..running_steps import MAX_GAP_SECONDS, MAX_STEP_PERIOD, MIN_STEP_PERIOD
from ..waveform import MAX_PERIOD, MIN_PERIOD
from .journal import encode
from .rhythm import MAX_DURATION, RhythmReplay, samples_from_frame
from .profiles import short_text
from .sport import SPORTS, legacy_sport, sport_id
from .trend_baseline import eligible, trend_baseline

METRIC_VERSION = 1
PERIOD = {"jump-rope": (MIN_PERIOD, MAX_PERIOD), "running": (MIN_STEP_PERIOD, MAX_STEP_PERIOD)}


def summarize(sport, events, duration, breaks=()):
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
    return {"duration": duration, "effective": effective, "coverage": coverage, "count": len(times),
            "frequency": 60 / typical if typical else None,
            "variation": 100 * median(abs(x - typical) for x in values) / typical if typical else None,
            "interval_count": len(values), "intervals": intervals, "timeline": timeline,
            "first": times[0][0] if times else 0, "last": times[-1][0] if times else 0,
            "runs": list(lengths.values()), "arm_count": sum(map(len, arm_times.values())),
            "arm_frequency": 60 / median(arms) if arms else None}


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


def source_events(frame, sport):
    if frame.empty:
        return [], 0, []
    samples = samples_from_frame(frame)
    if sport == "jump-rope":
        replay = RhythmReplay()
        for sample in samples:
            replay.push(sample)
        result = replay.finish()
        events = [("jump", item["estimated_s"], item["span"]) for item in result["confirmations"]]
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
                breaks.append((now, "gap"))
                now += (sample.device_s - previous.device_s if sample.segment == previous.segment else MAX_GAP_SECONDS)
                breaks.append((now, "uncertain"))
            offset = now - sample.device_s
        now = sample.device_s + offset
        if now > MAX_DURATION:
            raise ValueError("记录超过 10 分钟。")
        update = counter.push(sample.device_s, *sample.axes, segment=sample.segment)
        events.extend(("step", t + offset, span) for t in update.steps)
        events.extend(("arm", t + offset, span)
                      for t in update.arm_turns[len(update.arm_turns) - update.arm_cycles:])
        previous = sample
    return events, now, breaks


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
                    db.execute("""INSERT INTO motion_records(id,capture,take_id,source_key,started,sport,wear,origin,stamp)
                                  VALUES (?,?,?,?,?,?,?,?,?)""",
                               (take_id or uuid4().hex, capture, take_id, meta.get("studio_import"), started,
                                sport, wear, origin, stamp))

    def import_csv(self, data, sport, started=None, wear="未知佩戴", *, synthetic=False):
        sport = sport_id(sport)
        wear = short_text(wear or "未知佩戴", "佩戴配置")
        frame = load_raw_csv(BytesIO(data))
        if frame.empty:
            raise ValueError("只有表头，没有样本。")
        if len(frame) > 600_000:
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
        events, duration, breaks = [], 0, []
        if row["take_id"] and row["origin"] == "live":
            take = self.journal.take(row["take_id"])
            duration = take["duration"]
            for item in take["events"]:
                if item["kind"] == "confirmation":
                    confirmation = item["confirmation"]
                    kind = item.get("motion", "jump")
                    at = item.get("estimate_s", max(0, item["at_s"] - (
                        confirmation["available_s"] - confirmation["estimated_s"])))
                    events.append((kind, at, item["segment"]))
                elif item["kind"] == "state":
                    if item["state"] == "ended":
                        duration = item["at_s"]
                    reason = item.get("reason")
                    state = ("pause" if item["state"] == "paused" else
                             "gap" if reason in {"device_restart", "signal_gap"} else "uncertain")
                    breaks.append((item["at_s"], state))
                elif item["kind"] == "guidance" and item["guidance"].get("axis") == "motion":
                    reason = item["guidance"]["reason"]
                    state = {"signal_gap": "gap", "device_restart": "gap", "motion_paused": "pause"}.get(reason, "uncertain")
                    breaks.append((item["at_s"], state))
        if not events and row["capture"] and row["origin"] != "live":
            try:
                path = self.materials.store.capture_path(row["capture"]) / "imu_raw.csv"
                events, duration, breaks = source_events(load_raw_csv(path), sport)
            except (ValueError, OSError, ArithmeticError):
                pass
        summary = summarize(sport, events, duration, breaks)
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
                "detector": SPORTS.get(row["sport"], {}).get("detector")}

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
            AND origin<>'synthetic' AND deleted=0 ORDER BY started DESC,id""", (sport, cutoff))
        for row in rows:
            yield row, self.summary(db, row)

    def preexercise(self, sport, wear, cutoff, length, unit):
        self.sync()
        with self.journal.connect() as db:
            history = self.trend_history(db, sport, cutoff)
            usual = []
            if length is None:
                recent = []
                for row, summary in history:
                    if eligible(sport, summary):
                        recent.append((row, summary))
                    if len(recent) == 10:
                        break
                same = [(row, summary) for row, summary in recent if row["wear"] == wear]
                usual = same if len(same) >= 3 else recent
                length = median(item["effective"] for _, item in usual) if usual else None
                history = self.trend_history(db, sport, cutoff)
            trend = trend_baseline(sport, wear, cutoff, history, length=length, unit=unit)
            if usual and trend["phases"]["cruise"] is None:
                trend["free_level"] = median(item["frequency"] for _, item in usual)
                trend["level_history_ids"] = [row["id"] for row, _ in usual]
            return trend

    def baseline(self, key):
        with self.journal.connect() as db:
            row = self.row(db, key)
            if not row["sport"]:
                return {"rows": [], "band": None, "broadened": False, "previous": None, "trend": None}
            candidates = db.execute("""SELECT * FROM motion_records WHERE sport=? AND started<?
                AND origin<>'synthetic' AND deleted=0 ORDER BY started DESC""", (row["sport"], row["started"]))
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
