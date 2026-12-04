"""Single UDP listener, explicit device claim, and causal live performance."""

from collections import deque
import csv
from datetime import datetime, timezone
from ipaddress import IPv4Address
from math import hypot, isfinite
from select import select
from sqlite3 import Error as DatabaseError
from statistics import median
from threading import Event, RLock, Thread
from time import monotonic, time
from uuid import UUID

from ..imu_udp import (
    DISCOVERY_PORT, DISCOVERY_PROBE, DISCOVERY_REPLY, FLAT_AXES, RAW_COLUMNS,
    bind_udp_socket, parse_packet,
)
from ..packet_clock import PacketClock
from ..running_rhythm import RunningRhythmCounter
from .journal import encode
from .profiles import (
    PRESETS, CalibrationRun, Profiles, calibration_result, preset_beat, short_text,
)
from .rhythm import MAX_DURATION, TAIL, MotionSample, RhythmReplay
from .running import RUNNING_CANDIDATES, RunningLiveReplay
from .sport import SPORTS, sport_id

LEASE_SECONDS = 4
RECOVERY_SECONDS = 30
SOURCE_TIMEOUT = 5


def identity(value):
    try:
        return UUID(str(value)).hex
    except ValueError:
        raise ValueError("会话标识无效。") from None


class DeviceClockFit:
    """Fit drift from recent arrivals and use a low offset quantile for jitter."""

    def __init__(self):
        self.points = deque(maxlen=80)
        self.latest = None
        self.slope = 1.0
        self.offset = 0.0
        self.jitter = 0.0

    def push(self, device_s, host_s):
        if self.latest is not None and device_s - self.latest < 0.10:
            return
        self.latest = device_s
        self.points.append((device_s, host_s))
        first, last = self.points[0], self.points[-1]
        if last[0] - first[0] >= 2:
            midpoint = len(self.points) // 2
            points = list(self.points)
            def middle(group):
                return median(p[0] for p in group), median(p[1] for p in group)
            a, b = middle(points[:midpoint]), middle(points[midpoint:])
            self.slope = min(1.003, max(0.997, (b[1] - a[1]) / (b[0] - a[0])))
        offsets = sorted(host - device * self.slope for device, host in self.points)
        self.offset = offsets[len(offsets) // 10]
        self.jitter = offsets[len(offsets) * 9 // 10] - self.offset

    def to_host(self, device_s):
        return device_s * self.slope + self.offset


class Take:
    def __init__(self, journal, recordings, take_id, snapshot, owner, now):
        self.journal = journal
        self.id = take_id
        self.snapshot = snapshot
        self.sport = snapshot.get("sport", "jump-rope")
        self.count = self.arm_count = 0
        self.cadence = self.swing_rate = None
        self.owner = owner
        self.started = now
        self.started_utc = datetime.now(timezone.utc).isoformat()
        day = self.started_utc[:10]
        self.path = recordings / day / take_id
        self.path.mkdir(parents=True, exist_ok=False)
        self.csv = (self.path / "imu_raw.csv").open("x", encoding="utf-8", newline="", buffering=1)
        try:
            self.writer = csv.DictWriter(self.csv, fieldnames=RAW_COLUMNS)
            self.writer.writeheader()
            self.clock = PacketClock()
            self.last_sample = None
            self.fit = DeviceClockFit()
            self.replay = None
            self.packet_count = 0
            self.seq = 0
            self.segment = 0
            self.bar = 0
            self.pending = []
            self.history = deque(maxlen=2048)
            self.last_flush = now
            self.state = "waiting"
            self.pause = False
            self.map_shift = 0.0
            self.disconnect_at = None
            self.write_metadata("recording")
            journal.start(take_id, self.started_utc, snapshot, f"{day}/{take_id}")
            self.event("state", now, state="waiting", reason="start")
            self.flush(now)
        except BaseException:
            self.csv.close()
            raise

    def write_metadata(self, status):
        path = self.path / "session.json"
        temp = path.with_suffix(".tmp")
        temp.write_text(encode({
            "schema_version": 1, "capture_id": self.id, "capture_mode": self.sport,
            "detector": SPORTS[self.sport]["detector"],
            "started_at_utc": self.started_utc, "status": status, "raw_file": "imu_raw.csv",
            "owner": self.owner, "wear": self.snapshot.get("wear"),
            "labels": {"participant": self.snapshot["profile"], "activity": SPORTS[self.sport]["name"]},
        }), encoding="utf-8")
        temp.replace(path)

    def event(self, kind, now, **data):
        self.seq += 1
        event = {"version": 1, "performance_id": self.id, "segment": self.segment, "seq": self.seq,
                 "kind": kind, "at_s": max(0, now - self.started), **data}
        self.history.append(event)
        self.pending.append(event)
        if kind == "state":
            self.state = data["state"]

    def flush(self, now):
        if self.pending:
            self.journal.append(self.id, self.pending, max(0, now - self.started))
            self.pending.clear()
        self.last_flush = now

    def interrupt(self, now, state, reason):
        self.replay = None
        self.cadence = self.swing_rate = None
        self.event("cutoff", now, cutoff_mono=now, reason=reason)
        self.event("state", now, state=state, reason=reason)
        self.flush(now)

    def make_replay(self):
        if self.sport == "running":
            return RunningLiveReplay(self.snapshot["preset"].removeprefix("running-"))
        return RhythmReplay(guard=True)

    def push(self, sample, now, sounding):
        clock = self.clock
        previous_segment = clock.segment
        if clock.accept(sample, now) is None:
            return
        device_s = clock.elapsed_us / 1e6
        axes = tuple(getattr(sample, key) for key in FLAT_AXES)
        self.writer.writerow(dict(host_s=time(), seg=clock.segment, time=device_s, seq=sample.seq,
                                  t_us=sample.t_us, t_ms=sample.t_us // 1000, **dict(zip(FLAT_AXES, axes))))
        self.packet_count += 1
        gap = self.last_sample is not None and now - self.last_sample > 0.25
        device_gap = (self.replay is not None and self.replay.previous is not None
                      and device_s - self.replay.previous.device_s > self.replay.max_gap)
        self.last_sample = now
        if not sounding or self.pause:
            return
        if gap or device_gap or clock.segment != previous_segment:
            if self.replay is not None:
                reason = "device_restart" if clock.segment != previous_segment else "signal_gap"
                self.interrupt(now, "lost", reason)
        if self.replay is None:
            self.segment += 1
            self.replay = self.make_replay()
            self.fit = DeviceClockFit()
            self.map_shift = device_s
            self.preset_index = 0
        self.fit.push(device_s - self.map_shift, now)
        replay = self.replay
        beat_clock = replay.clocks["motion"]
        previous_beat = len(beat_clock.beats)
        previous_confirmations = len(replay.confirmations)
        previous_missed = len(beat_clock.missed)
        before = len(replay.states)
        replay.push(MotionSample(clock.segment, device_s, axes))
        for state in replay.states[before:]:
            if state["state"] == "locked" and self.state != "locked":
                self.preset_index = 0
            if state["state"] in {"lost", "seeking"} and self.state == "locked":
                self.event("cutoff", now, cutoff_mono=now, reason=state["reason"])
                self.cadence = self.swing_rate = None
            elif state["state"] == "waiting":
                continue
            self.event("state", now, state=state["state"], reason=state["reason"])
        if len(beat_clock.missed) > previous_missed:
            for missed in beat_clock.missed[previous_missed:]:
                self.event("missed", now, target_mono=self.fit.to_host(missed["target_s"]), reason="device_clock")
        if len(replay.confirmations) > previous_confirmations:
            for confirmation in replay.confirmations[previous_confirmations:]:
                event_type = confirmation.get("type", "jump")
                self.count += event_type != "arm"
                self.arm_count += event_type == "arm"
                self.event("confirmation", now, confirmation=confirmation,
                           motion=event_type,
                           estimate_s=max(0, self.fit.to_host(confirmation["estimated_s"]) - self.started),
                           estimate_mono=self.fit.to_host(confirmation["estimated_s"]))
        if self.sport == "running":
            self.swing_rate = replay.swing_rate
        if len(beat_clock.beats) > previous_beat:
            for beat in beat_clock.beats[previous_beat:]:
                self.publish_beat(beat, now)

    def publish_beat(self, beat, now):
        self.cadence = beat.get("step_spm", beat.get("jump_spm"))
        if self.sport == "jump-rope":
            beat = preset_beat(self.snapshot, beat, self.preset_index)
        self.preset_index += 1
        if beat is None:
            return
        if beat["beat"] == 1:
            self.bar += 1
        target = self.fit.to_host(beat["target_s"])
        if target < now + 0.018:
            self.event("missed", now, target_mono=target, reason="arrived_late")
            return
        # Preserve the note offsets on the take's timeline for exact replay.
        start = target - self.started
        if music := beat.get("music"):
            shift = start - beat["target_s"]
            beat = {**beat, "music": {**music, "notes": [
                {**note, "start_s": note["start_s"] + shift, "end_s": note["end_s"] + shift}
                for note in music["notes"]]}}
        self.event("beat", now, target_mono=target,
                   beat={**beat, "span": self.segment, "bar": self.bar, "target_s": start})

    def finish(self, now, status):
        self.interrupt(now, "ended", status)
        self.journal.finish(self.id, status, now - self.started + TAIL)
        self.csv.close()
        self.write_metadata("stopped")


class LiveStudio:
    def __init__(self, journal, recordings, recovery_seconds=RECOVERY_SECONDS):
        self.journal = journal
        self.recordings = recordings
        self.profiles = Profiles(journal)
        self.calibration = None
        self.calibrated = {}
        self.trial = self.trial_rate = None
        self.recovery_seconds = recovery_seconds
        self.lock = RLock()
        self.stop = Event()
        self.sockets = []
        self.worker = None
        self.sources = {}
        self.owner = None
        self.controller = None
        self.lease_revision = 0
        self.expires = 0
        self.take = None
        self.last_id = None
        self.error = None
        self.recent = deque(maxlen=2048)
        self.guard = Thread(target=self.watch, daemon=True)
        self.guard.start()

    def listen(self, bind, port):
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError("UDP 端口必须在 1–65535 之间。")
        address = str(IPv4Address(bind))
        if IPv4Address(address).is_multicast or address == "255.255.255.255":
            raise ValueError("请选择本机网卡的 IPv4 地址。")
        with self.lock:
            if self.take:
                raise ValueError("请先结束演奏，再更改监听。")
            if self.sockets and self.sockets[0].getsockname() == (address, port):
                return
            self.close_listener()
            try:
                self.sockets = [bind_udp_socket(address, port)]
                if port == 5005:
                    self.sockets.append(bind_udp_socket(address, DISCOVERY_PORT))
            except OSError as error:
                self.close_listener()
                raise ValueError(f"无法绑定 {address}:{port}，请检查网卡或关闭占用端口的采集程序。") from error
            self.error = None
            sockets = self.sockets[:]
            self.worker = Thread(target=self.receive, args=(sockets,), daemon=True)
            self.worker.start()

    def close_listener(self):
        for sock in self.sockets:
            sock.close()
        self.sockets.clear()
        self.sources.clear()
        self.owner = None
        self.calibration = None
        self.calibrated.clear()
        self.trial = self.trial_rate = None

    def receive(self, sockets):
        while not self.stop.is_set():
            try:
                ready, _, _ = select(sockets, [], [], 0.1)
                for sock in ready:
                    try:
                        packet, addr = sock.recvfrom(4096)
                    except (BlockingIOError, ConnectionResetError):
                        continue
                    probe = DISCOVERY_PROBE.fullmatch(packet)
                    if probe:
                        sockets[0].sendto(DISCOVERY_REPLY + probe[1], addr)
                    elif sock is sockets[0]:
                        try:
                            sample = parse_packet(packet)
                        except ValueError:
                            continue
                        self.accept(sample, addr[0], sockets[0])
            except OSError:
                with self.lock:
                    if self.sockets and self.sockets[0] is sockets[0]:
                        self.error = "UDP 监听中断，请检查网卡并重新监听。"
                        self.close_listener()
                break

    def accept(self, sample, ip, sock):
        now = monotonic()
        with self.lock:
            if not self.sockets or self.sockets[0] is not sock:
                return
            self.expire_sources(now)
            if ip in self.sources or len(self.sources) < 32:
                self.sources[ip] = {"ip": ip, "seen": now, "gyro_dps": min(100000, hypot(sample.gx, sample.gy, sample.gz))}
            if self.calibration and ip == self.calibration.owner:
                try:
                    self.calibration.push(sample, now)
                except (ValueError, ArithmeticError):
                    self.calibration = None
                    self.error = "校准采样异常，请重新尝试。"
            if self.trial is not None and ip == self.owner:
                update = self.trial.push(now, *(getattr(sample, key) for key in FLAT_AXES))
                self.trial_rate = update.steps_per_min
            if self.take and ip == self.take.owner:
                try:
                    self.take.push(sample, now, self.controller is not None)
                except (ValueError, ArithmeticError, OSError, DatabaseError) as error:
                    self.fail_take(error)

    def expire_sources(self, now):
        for ip in [ip for ip, source in self.sources.items() if now - source["seen"] > SOURCE_TIMEOUT]:
            del self.sources[ip]

    def fail_take(self, error):
        self.error = f"演奏中断：{error}"
        take, self.take = self.take, None
        if take is None:
            return
        self.last_id = take.id
        self.recent.extend(take.history)
        try:
            take.csv.close()
            take.write_metadata("stopped")
            take.journal.finish(take.id, "recoverable", max(0, take.last_flush - take.started))
        except (OSError, DatabaseError):
            pass

    def finish(self, now, status):
        take = self.take
        if take is None:
            return self.last_id
        try:
            take.finish(now, status)
        except (OSError, ValueError, DatabaseError) as error:
            self.fail_take(error)
            raise
        self.recent.extend(take.history)
        self.last_id = take.id
        self.take = None
        return take.id

    def watch(self):
        while not self.stop.wait(0.05):
            now = monotonic()
            with self.lock:
                try:
                    if self.controller is not None and now >= self.expires:
                        self.release(self.controller, now)
                    take = self.take
                    if take:
                        if take.disconnect_at is not None and now - take.disconnect_at >= self.recovery_seconds:
                            self.finish(now, "recoverable")
                        elif now - take.started >= MAX_DURATION:
                            self.finish(now, "saved")
                        elif (take.replay is not None and take.last_sample is not None
                              and now - take.last_sample > 0.25):
                            take.interrupt(now, "lost", "signal_gap")
                        elif now - take.last_flush >= 0.25:
                            take.flush(now)
                except (OSError, ValueError, DatabaseError) as error:
                    self.fail_take(error)

    def release(self, client, now):
        if self.controller == client:
            self.controller = None
            self.lease_revision += 1
            self.calibration = None
            self.calibrated.clear()
            self.trial = self.trial_rate = None
            if self.take:
                self.take.disconnect_at = now
                self.take.interrupt(now, "paused", "controller_disconnected")

    def close(self):
        self.stop.set()
        with self.lock:
            try:
                self.finish(monotonic(), "recoverable")
            finally:
                self.close_listener()
        self.guard.join(timeout=1)

    def command(self, action, data):
        client = identity(data.get("client"))
        now = monotonic()
        with self.lock:
            if action == "control":
                if self.controller not in {None, client}:
                    raise ValueError("另一标签页正在控制演奏。")
                if self.controller != client:
                    self.lease_revision += 1
                self.controller = client
                self.expires = now + LEASE_SECONDS
                if self.take and self.take.disconnect_at is not None:
                    self.take.disconnect_at = None
                    if not self.take.pause:
                        self.take.event("state", now, state="seeking", reason="controller_reconnected")
                return self.status(client)
            if action == "receipts":
                # A final batch from the prior tab can arrive after the take ends.
                if self.controller not in {None, client}:
                    raise ValueError("演奏控制已交接。")
                rows = data.get("receipts")
                if not isinstance(rows, list) or len(rows) > 128:
                    raise ValueError("音频回执格式无效。")
                if any(not isinstance(row, dict) or type(row.get("seq")) is not int
                       or not 0 < row["seq"] < 1_000_000
                       or row.get("kind") not in ("scheduled", "missed", "cutoff")
                       or type(row.get("at_s")) not in (int, float)
                       or not isfinite(row["at_s"]) or abs(row["at_s"]) > 1000
                       for row in rows):
                    raise ValueError("音频回执格式无效。")
                key = identity(data.get("id"))
                self.journal.take(key)
                if self.take and self.take.id == key:
                    self.take.flush(now)
                self.journal.acknowledge(key, rows)
                return {"acknowledged": len(rows)}
            if self.controller != client:
                raise ValueError("请先取得演奏控制。")
            if action == "listen":
                self.listen(data.get("bind", "127.0.0.1"), data.get("port", 5005))
            elif action == "claim":
                if self.take:
                    raise ValueError("请先结束本次演奏。")
                ip = str(IPv4Address(data.get("ip")))
                self.expire_sources(now)
                if ip not in self.sources:
                    raise ValueError("该设备暂不可用，请先挥动腕带。")
                self.owner = ip
                self.trial = self.trial_rate = None
            elif action == "handoff":
                if self.take:
                    raise ValueError("请先结束本人的演奏。")
                self.owner = None
                self.calibration = None
                self.calibrated.clear()
                self.trial = self.trial_rate = None
            elif action in {"trial-start", "trial-stop"}:
                self.expire_sources(now)
                if self.take or self.owner not in self.sources or self.calibration:
                    raise ValueError("试跑前请完成当前操作并认领在线腕带。")
                self.trial = RunningRhythmCounter() if action == "trial-start" else None
                self.trial_rate = None
            elif action.startswith("calibrate-"):
                if self.take:
                    raise ValueError("请先结束演奏，再校准档案。")
                self.expire_sources(now)
                profile_id = identity(data.get("profile_id"))
                profile = self.profiles.snapshot(profile_id)
                wear = short_text(data.get("wear", profile["wear"]), "佩戴配置")
                if action == "calibrate-start":
                    kind = data.get("kind")
                    if kind not in ("light", "strong") or self.owner not in self.sources:
                        raise ValueError("请先认领在线腕带并选择校准组。")
                    self.error = None
                    self.calibration = CalibrationRun(self.owner, profile_id, kind, now, wear)
                elif action == "calibrate-stop":
                    run = self.calibration
                    if run is None or run.profile_id != profile_id:
                        raise ValueError("请先开始校准。")
                    result = run.result()
                    self.calibrated[profile_id, run.wear, run.kind] = result
                    self.calibration = None
                elif action == "calibrate-cancel":
                    self.calibration = None
                elif action == "calibrate-save":
                    combined = calibration_result(self.calibrated.get((profile_id, wear, "light")),
                                                  self.calibrated.get((profile_id, wear, "strong")))
                    self.profiles.change(profile_id, data, combined)
                    self.calibrated.clear()
                else:
                    raise LookupError("未知校准操作。")
            elif action == "start":
                key = identity(data.get("id"))
                if self.take and self.take.id == key:
                    return self.status(client)
                if self.take:
                    raise ValueError("已有演奏进行中。")
                try:
                    self.journal.take(key)
                except LookupError:
                    pass
                else:
                    return {**self.status(client), "saved": key}
                self.expire_sources(now)
                if self.owner not in self.sources:
                    raise ValueError("请先认领正在发送数据的腕带。")
                if self.calibration is not None:
                    raise ValueError("请先采完校准组。")
                profile = data.get("profile_id")
                sport = sport_id(data.get("sport", "jump-rope"))
                choice = data.get("preset")
                if sport == "jump-rope" and choice is not None and (not isinstance(choice, str) or choice not in PRESETS):
                    raise ValueError("请选择跳绳编曲。")
                snapshot = self.profiles.snapshot(identity(profile) if profile else None)
                snapshot = {**snapshot, "sport": sport}
                if sport == "running":
                    algorithm = "running-dnb" if choice is None else choice
                    if not isinstance(algorithm, str) or algorithm not in RUNNING_CANDIDATES:
                        raise ValueError("请选择跑步编曲。")
                    snapshot.update(preset=algorithm, wear="右腕 · 跑步预设", calibration=None)
                elif choice:
                    snapshot["preset"] = choice
                self.take = Take(self.journal, self.recordings, key, snapshot, self.owner, now)
                self.trial = self.trial_rate = None
                self.error = None
            elif action == "end":
                key = identity(data.get("id"))
                if self.take and self.take.id == key:
                    self.finish(now, "saved")
                self.journal.take(key)
                return {**self.status(client), "saved": key}
            elif action == "mark":
                if not self.take or self.take.id != identity(data.get("id")):
                    raise ValueError("演奏已经结束。")
                self.take.event("mark", now, label=short_text(data.get("label"), "标记", 80))
                self.take.flush(now)
            elif action in {"pause", "resume"}:
                if not self.take or self.take.id != identity(data.get("id")):
                    raise ValueError("演奏已经结束。")
                pause = action == "pause"
                if self.take.pause != pause:
                    self.take.pause = pause
                    self.take.interrupt(now, "paused" if pause else "seeking", action)
            elif action == "release":
                self.release(client, now)
            else:
                raise LookupError("未知操作。")
            return self.status(client)

    def status(self, client=None):
        take = self.take
        now = monotonic()
        self.expire_sources(now)
        return {
            "controller": self.controller is not None and self.controller == client,
            "controller_busy": self.controller is not None,
            "listen": self.sockets[0].getsockname() if self.sockets else None,
            "sources": list(self.sources.values()), "owner": self.owner, "error": self.error,
            "id": take.id if take else None, "last_id": self.last_id,
            "state": take.state if take else "waiting", "paused": bool(take and take.pause),
            "packets": take.packet_count if take else 0,
            "jitter_ms": round(take.fit.jitter * 1000, 2) if take else None,
            "started_mono": take.started if take else None, "server_mono": now,
            "recovery_seconds": self.recovery_seconds,
            "instrument": take.snapshot if take else None,
            "sport": take.sport if take else None, "count": take.count if take else 0,
            "cadence": take.cadence if take else None,
            "arm_count": take.arm_count if take else 0, "swing_rate": take.swing_rate if take else None,
            "trial": ({"count": self.trial.step_count,
                       "cadence": self.trial_rate if self.trial.last and now - self.trial.last < .25 else None}
                      if self.trial is not None else None),
            "calibrating": ({"profile_id": self.calibration.profile_id, "kind": self.calibration.kind,
                             "cycles": len(self.calibration.cycles)} if self.calibration else None),
            "calibrated": [{"profile_id": profile, "wear": wear, "kind": kind, **result}
                           for (profile, wear, kind), result in self.calibrated.items()],
        }

    def poll(self, client, key, since):
        with self.lock:
            status = self.status(client)
            if status["controller"]:
                self.expires = status["server_mono"] + LEASE_SECONDS
            take = self.take
            if take:
                current = take.id
                rows = take.history
            else:
                current = self.last_id
                rows = self.recent
            if current != key:
                since = 0
            events = [event for event in rows
                      if event["performance_id"] == current and event["seq"] > since]
            return status, current, events
