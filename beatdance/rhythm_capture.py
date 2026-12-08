"""Reuse the production detectors for live captures and offline round replay."""

from dataclasses import asdict
from datetime import datetime, timezone
import json
from pathlib import Path
from uuid import uuid4

from .counting import ALGORITHM_ID as JUMP_DETECTOR, AXES, new_counter
from .motion_bounds import PAUSED, MotionBoundsTracker
from .personal_rhythm import Action, ActiveRound, Baseline, DecisionTime, EPS, Point, Prediction, RoundPlan, RoundRecord, utc_time
from .rhythm_baseline import start_round
from .running_rhythm import ALGORITHM_ID as RUN_DETECTOR, MAX_GAP_SECONDS, RunningRhythmCounter


BASELINE_FILE = "rhythm_baseline.json"
ROUND_FILE = "rhythm_round.json"
SCHEMA_VERSION = 1


def write_json(path, payload):
    path = Path(path)
    temp = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        temp.write_text(json.dumps(payload, ensure_ascii=False, allow_nan=False, indent=2) + "\n",
                        encoding="utf-8")
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def write_baseline(directory, plan, baseline):
    write_json(Path(directory) / BASELINE_FILE,
               {"schema_version": SCHEMA_VERSION, "plan": asdict(plan), "baseline": asdict(baseline)})


def write_round(path, record, *, omit_default_source=False):
    payload = asdict(record)
    if omit_default_source and not record.plan.synthetic:
        payload["plan"].pop("synthetic")
    write_json(path, {"schema_version": SCHEMA_VERSION, **payload})


def _tuple_fields(values, *keys):
    return {key: tuple(value) if key in keys else value for key, value in values.items()}


def read_round(path):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if data.pop("schema_version") != SCHEMA_VERSION:
        raise ValueError(f"unsupported rhythm round schema: {path}")
    data["plan"] = RoundPlan(**data["plan"])
    data["baseline"] = Baseline(**_tuple_fields(
        data["baseline"], "coordinates", "values", "history_round_ids", "coefficients", "node_support",
        "tuning_round_ids"))
    data["points"] = tuple(Point(**point) for point in data["points"])
    data["actions"] = tuple(Action(**event) for event in data["actions"])
    data["gaps"] = tuple(tuple(gap) for gap in data["gaps"])
    data["predictions"] = tuple(Prediction(**_tuple_fields(p, "coordinates", "values"))
                                for p in data["predictions"])
    data["decisions"] = tuple(DecisionTime(**decision) for decision in data.get("decisions", ()))
    return RoundRecord(**data)


def load_rounds(path, *, strict=True):
    path = Path(path)
    if path.is_file():
        return [read_round(path)]
    records = []
    for item in sorted(path.rglob(ROUND_FILE)):
        try:
            records.append(read_round(item))
        except (OSError, KeyError, TypeError, ValueError):
            if strict:
                raise
    return records


class CaptureRhythm:
    def __init__(self, active, *, jump_gap_s, actual_start=None, raw_file="imu_raw.csv"):
        self.round = active
        self.jump_gap_s = jump_gap_s
        self.raw_file = raw_file
        self.actual_start = actual_start
        self.running = active.plan.sport == "running"
        self.detector = RUN_DETECTOR if self.running else JUMP_DETECTOR
        self.motion_bounds = MotionBoundsTracker(active.plan.sport)
        self.pending = []
        self.origin_s = None
        self.origin_at = None
        self.origin_info = None
        self.last = None
        self.offset = 0.0
        self.span = 0
        self.gaps = []

    def _set_origin(self, time, segment, host_s, device_s, now):
        self.origin_s = time
        self.origin_info = segment, device_s
        self.origin_at = (datetime.fromtimestamp(host_s + time - now, timezone.utc).isoformat()
                          if host_s is not None else None)
        self.round.gaps.extend((max(0.0, a-time), b-time) for a, b in self.gaps if b > time)

    def packet(self, segment, device_s, host_s, detected, *, detector_span=None, axes=None):
        threshold = MAX_GAP_SECONDS if self.running else self.jump_gap_s
        previous = self.last
        broken = False
        if previous is not None:
            last_segment, last_device, last_host, last_elapsed = previous
            if last_segment != segment:
                if host_s is None or last_host is None:
                    raise ValueError("packet arrival timestamps required across device resets")
                self.offset = last_elapsed + max(0.0, host_s - last_host) - device_s
                broken = True
            else:
                broken = device_s - last_device > threshold + EPS
        now = self.offset + device_s
        self.last = segment, device_s, host_s, now
        if broken:
            self.span += 1
            self.gaps.append((last_elapsed, now))
            self.motion_bounds.break_motion(last_elapsed, "device_restart" if segment != last_segment else "signal_gap")
        if self.origin_s is None and self.actual_start is not None:
            start_segment, start_s = self.actual_start
            if segment == start_segment and device_s + EPS >= start_s:
                self.motion_bounds.start(self.offset + start_s)
                self._set_origin(self.offset + start_s, segment, host_s, start_s, now)
                broken = False  # _set_origin copied any visible gap crossing the origin.
        return self._actions(detected, detector_span, gap=broken, axes=axes)

    def _actions(self, detected, detector_span, *, gap=False, publish=True, axes=None):
        if self.last is None:
            return None
        segment, device_s, host_s, now = self.last
        if self.running:
            events = [(t, self.span, "step") for t in detected.steps]
            current_span = self.span
        else:
            events = [(event.time_s, event.span, event.source) for event in detected]
            current_span = detector_span
        events = [(self.offset + t, now, span, segment, t, source, host_s) for t, span, source in events]
        if self.origin_s is None and self.actual_start is not None:
            return None
        if self.origin_s is None and events and all(event[5] == "test" for event in events):
            # Detector stubs used by short clock/measurement tests supply their own origin.
            stamp, _, _, segment, device, _, host = events[0]
            self.motion_bounds.start(stamp)
            self._set_origin(stamp, segment, host, device, now)
        pauses_before = len(self.motion_bounds.pauses)
        self.motion_bounds.update(now, ((event[0], event[5]) for event in events), axes=axes)
        self._sync_origin(events)
        if self.origin_s is None:
            self.pending.extend(events)
            first = self.motion_bounds.candidate_start_s
            self.pending = [event for event in self.pending if first is not None and event[0] >= first - EPS]
            return None
        if self.pending:
            events = [*self.pending, *events]
            self.pending.clear()
            gap = False  # _set_origin already recovered gaps after the origin.
        elapsed = max(0.0, now - self.origin_s)
        start_index = self.round.actions[-1].index + 1 if self.round.actions else 1
        actions = []
        for stamp, available, span, segment, t, source, _ in events:
            relative = stamp - self.origin_s
            if relative >= -EPS:
                actions.append(Action(start_index + len(actions), max(0.0, relative), available - self.origin_s,
                                      span, segment, t, source))
        self.round.gaps.extend((pause["start_s"] - self.origin_s, pause["end_s"] - self.origin_s)
                               for pause in self.motion_bounds.pauses[pauses_before:]
                               if pause["reason"] == "inactivity")
        interval = ((max(0.0, self.gaps[-1][0] - self.origin_s), elapsed) if gap else None)
        result = self.round.observe(elapsed, actions, gap=interval, current_span=current_span,
                                    publish=publish and self.motion_bounds.state != PAUSED)
        if self.motion_bounds.state == PAUSED:
            self.round.latest = None
            self.round.signal_valid = False
        return result

    def _sync_origin(self, events=()):
        origin = self.motion_bounds.effective_start_s
        if origin == self.origin_s:
            return
        if self.origin_s is not None:
            active = self.round
            self.round = ActiveRound(active.plan, active.baseline, active.online_model)
            self.origin_s = self.origin_at = self.origin_info = None
        if origin is not None:
            for stamp, available, _, segment, device, _, host in (*self.pending, *events):
                if abs(stamp - origin) <= EPS:
                    self._set_origin(origin, segment, host, device, available)
                    return

    def settle_jump(self, events, detector_span):
        if events:
            self._actions(events, detector_span, publish=False)

    def finish(self, ended_at, end_reason, *, elapsed_s=None):
        if self.round.finished is not None:
            return self.round.finished
        bounds = self.motion_bounds.finish(self.last[3] if self.last is not None else 0.)
        self._sync_origin()
        if elapsed_s is None and self.origin_s is not None:
            end = bounds["effective_end_s"]
            elapsed_s = max(0., end - self.origin_s) if end is not None else 0.
        segment, device_s = self.origin_info or (None, None)
        return self.round.finish_round(
            ended_at, end_reason=end_reason if self.origin_s is not None else "no_motion",
            elapsed_s=elapsed_s if self.origin_s is not None else 0.0,
            actual_start_source=("manual-device-clock" if self.actual_start is not None else
                                 "first-detected-action" if self.origin_info is not None else "unobserved"),
            actual_start_at=self.origin_at, start_segment=segment, start_device_s=device_s,
            detector_version=self.detector, raw_file=self.raw_file,
        )

    def snapshot(self, *, fresh=True):
        active = self.round
        point = active.points[-1] if active.points else None
        return {
            "baseline": asdict(active.baseline),
            "position": active.position,
            "observed": asdict(point) if point is not None else None,
            "latest": asdict(active.latest) if fresh and active.latest is not None else None,
            "signal_valid": fresh and active.signal_valid,
            "finished": active.finished is not None,
            "motion_bounds": self.motion_bounds.snapshot(),
        }


def replay_round(frame, plan, ended_at, *, history=(), actual_start=None, end_s=None,
                 end_reason="replay_end", raw_file="imu_raw.csv", baseline_model="nodes", online_model=None):
    running = plan.sport == "running"
    counter = RunningRhythmCounter() if running else new_counter()
    active = start_round(plan, history, baseline_model=baseline_model, online_model=online_model)
    adapter = CaptureRhythm(active, jump_gap_s=0.0 if running else counter.landings.config.max_gap_s,
                            actual_start=actual_start, raw_file=raw_file)
    host_column = next((column for column in ("host_s", "pc_time") if column in frame), None)
    columns = ["segment", "time", *AXES, *([host_column] if host_column else [])]
    for segment, device_s, *rest in frame[columns].itertuples(index=False, name=None):
        if end_s is not None and device_s > end_s + EPS:
            break
        update = counter.push(device_s, *rest[:6], segment=segment)
        span = None if running else counter.waveform.span
        adapter.packet(segment, device_s, rest[6] if host_column else None, update, detector_span=span, axes=rest[:6])
    if not running:
        adapter.settle_jump(counter.finish(), counter.waveform.span)
    elapsed_s = None
    if end_s is not None and adapter.origin_info is not None:
        elapsed_s = end_s - adapter.origin_info[1]
    return adapter.finish(utc_time(ended_at), end_reason, elapsed_s=elapsed_s)
