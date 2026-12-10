"""Versioned annotations, dataset snapshots and experiment locations."""

import re

from ..capture_store import CaptureStore, digest, new_id, read_json, write_json
from ..imu_udp import utc_now
from ..paths import PROJECT_ROOT
from ..validation import integer, number


class Store(CaptureStore):
    """All paths are relative to one workspace root; ids never contain paths."""

    def __init__(self, root=PROJECT_ROOT):
        super().__init__(root)
        self.annotations = self.root / "data" / "annotations"
        self.datasets = self.root / "data" / "datasets"
        self.runs = self.root / "results" / "experiments"

    def object_path(self, category, object_id):
        if not isinstance(object_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", object_id):
            raise ValueError("invalid object id")
        base = {"annotation": self.annotations, "dataset": self.datasets, "run": self.runs}[category]
        return base / (object_id if category == "run" else f"{object_id}.json")

    def list_objects(self, category):
        base = {"annotation": self.annotations, "dataset": self.datasets, "run": self.runs}[category]
        pattern = "*/manifest.json" if category == "run" else "*.json"
        return [read_json(p) for p in sorted(base.glob(pattern), reverse=True)]

    def save_annotation(self, capture_key, events, intervals, notes="", parent=None):
        frame, _, hashes = self.capture(capture_key)
        bounds = {int(s): (float(g.time.min()), float(g.time.max())) for s, g in frame.groupby("segment")}
        def validate_time(segment, value):
            segment, value = integer(segment, "segment"), number(value, "time")
            if segment not in bounds or not bounds[segment][0] <= value <= bounds[segment][1]:
                raise ValueError("annotation time outside capture segment")
            return segment, value
        clean_events, clean_intervals = [], []
        for event in events:
            s, t = validate_time(event["segment"], event["time"])
            clean_events.append({"segment": s, "time": t})
        if len({(e["segment"], e["time"]) for e in clean_events}) != len(clean_events):
            raise ValueError("duplicate annotation event")
        for interval in intervals:
            s, start = validate_time(interval["segment"], interval["start"])
            _, end = validate_time(s, interval["end"])
            if start >= end or interval["kind"] not in ("valid", "exclude"):
                raise ValueError("expected positive interval and valid/exclude kind")
            clean_intervals.append({"segment": s, "start": start, "end": end, "kind": interval["kind"]})
        if parent:
            old = read_json(self.object_path("annotation", parent))
            if old["capture_key"] != capture_key or old["raw_sha256"] != hashes["raw_sha256"]:
                raise ValueError("annotation parent source mismatch")
        value = {"schema_version": 1, "id": new_id("annotation"), "capture_key": capture_key,
                 "created_at_utc": utc_now(), "parent": parent, "raw_sha256": hashes["raw_sha256"],
                 "events": sorted(clean_events, key=lambda e: (e["segment"], e["time"])),
                 "intervals": clean_intervals, "notes": str(notes)}
        write_json(self.object_path("annotation", value["id"]), value)
        return value

    def save_dataset(self, name, items):
        if not str(name).strip() or not items:
            raise ValueError("dataset requires a name and at least one selection")
        clean, seen = [], {}
        for item in items:
            frame, _, hashes = self.capture(item["capture_key"])
            segment = integer(item["segment"], "segment")
            start, end = number(item["start"], "start"), number(item["end"], "end")
            selected = frame[frame.segment == segment]
            if selected.empty or start > end or start < selected.time.min() or end > selected.time.max():
                raise ValueError("dataset selection outside capture")
            group = (item["capture_key"], segment)
            if any(start <= b and end >= a for a, b in seen.get(group, [])):
                raise ValueError("overlapping dataset selections would double-count events")
            seen.setdefault(group, []).append((start, end))
            annotation_id = item.get("annotation_id") or None
            annotation_hash = None
            if annotation_id:
                annotation_path = self.object_path("annotation", annotation_id)
                annotation = read_json(annotation_path)
                if annotation["capture_key"] != item["capture_key"] or annotation["raw_sha256"] != hashes["raw_sha256"]:
                    raise ValueError("annotation source mismatch")
                annotation_hash = digest(annotation_path.read_bytes())
            clean.append({"capture_key": item["capture_key"], "segment": segment, "start": start, "end": end,
                          **hashes, "annotation_id": annotation_id, "annotation_sha256": annotation_hash})
        value = {"schema_version": 1, "id": new_id("dataset"), "name": str(name).strip(),
                 "created_at_utc": utc_now(), "items": clean}
        write_json(self.object_path("dataset", value["id"]), value)
        return value
