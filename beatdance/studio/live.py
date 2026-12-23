"""Single UDP listener, explicit device claim, and causal live performance."""

from collections import deque
import csv
from dataclasses import asdict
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
from ..motion_bounds import MotionBoundsTracker
from ..packet_clock import PacketClock
from ..running_distance import DistanceCalibration, RunningDistanceEstimator, distance_in_bounds, resolve_height
from ..running_rhythm import RunningRhythmCounter
from .continuous import ContinuousGuide, MIN_LEAD_S, PARAMETERS, PROGRESSIVE_VERSION, ProgressiveGuide
from .guidance import MODE
from .journal import encode
from .jump_rope import resolve_jump_target
from .live_rhythm import LiveRhythm, freeze_prior
from .profiles import (
    PRESETS, CalibrationRun, Profiles, calibration_result, preset_beat, short_text, tone,
)
from .rhythm import TAIL, MotionSample, RhythmReplay
from .running import RUNNING_CANDIDATES, RunningLiveReplay, resolve_running_target
from .running_guide import PARAMETERS as RUN_PARAMETERS, RunningContinuousGuide
from .smart_guidance import default_personal_guidance
from .sport import SPORTS, sport_id
from .trend_baseline import running_plan, studio_jump_plan

LEASE_SECONDS = 4
RECOVERY_SECONDS = 30
SOURCE_TIMEOUT = 5
ARRIVAL_GAP_SECONDS = 0.25
FIT_FIELDS = ("initial_actions", "window", "min_period_s", "max_period_s", "fresh_s", "initial_spread")
GUIDANCE_INTENSITIES = ("follow", "match", "push")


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
    def __init__(self, journal, recordings, take_id, snapshot, owner, now, *, started_utc=None):
        self.journal = journal
        self.id = take_id
        self.snapshot = snapshot
        self.sport = snapshot.get("sport", "jump-rope")
        self.motion_bounds = MotionBoundsTracker(self.sport)
        self.running_distance = None
        self.distance_steps = []
        if self.sport == "running":
            calibration = snapshot.get("running_distance_calibration")
            self.running_distance = RunningDistanceEstimator(
                height_m=snapshot.get("height_m"),
                calibration=DistanceCalibration.from_dict(calibration) if calibration is not None else None,
            )
        self.guided = snapshot.get("mode") == MODE
        self.started_utc = started_utc or datetime.now(timezone.utc).isoformat()
        self.rhythm = (LiveRhythm(snapshot, take_id, self.started_utc, self.motion_bounds)
                       if "prior_baseline" in snapshot else None)
        self.guide = self.make_guide() if self.guided else None
        self.slow_forecasts = 0
        self.guide_cursor = 0
        self.guide_tone = .5
        self.guide_gyro = None
        self.player_ready = True
        self.last_plan = None
        self.paused_plan = None
        self.plan_interrupted = False
        self.clients = set()
        self.muted = False
        self.count = self.arm_count = 0
        self.cadence = self.swing_rate = None
        self.owner = owner
        self.started = now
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
            if self.guided:
                self.log_guidance(now)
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
            self.reason = data["reason"]

    def flush(self, now):
        if self.pending:
            self.journal.append(self.id, self.pending, max(0, now - self.started))
            self.pending.clear()
        self.last_flush = now

    def interrupt(self, now, state, reason):
        if self.guided:
            self.break_motion(now, "motion_ended")
        elif self.rhythm and state != "ended":
            self.rhythm.break_motion()
        if state == "paused" or reason in {"signal_gap", "device_restart"}:
            self.interrupt_bounds(now, reason)
        if not self.guided and self.running_distance is not None:
            self.running_distance.break_motion()
        self.replay = None
        self.cadence = self.swing_rate = None
        self.event("cutoff", now, cutoff_mono=now, reason=reason)
        metrics = {}
        if state == "ended":
            metrics["motion_bounds"] = self.motion_bounds.finish(now - self.started)
            if self.running_distance is not None:
                metrics["running_distance"] = self.distance_summary(inactive="ended", bounds=metrics["motion_bounds"])
        self.event("state", now, state=state, reason=reason, **metrics)
        self.flush(now)

    def make_replay(self):
        if self.sport == "running":
            return RunningLiveReplay(self.snapshot["preset"].removeprefix("running-"), schedule=not self.guided)
        return RhythmReplay(guard=True, max_duration_s=None)

    def make_guide(self):
        version = self.snapshot.get("guidance_version")
        intensity = self.snapshot.get("guidance_intensity", "match")
        personal_guidance = self.snapshot.get("personal_guidance")
        baseline = self.snapshot.get("prior_baseline", {})
        phases = baseline.get("phases", {})
        prior = phases.get("start") or phases.get("cruise") or baseline.get("free_level")
        if self.sport == "running":
            return RunningContinuousGuide(self.snapshot["preset"].removeprefix("running-"),
                                          prior_median=prior, intensity=intensity,
                                          personal_guidance=personal_guidance)
        if version == PROGRESSIVE_VERSION:
            return ProgressiveGuide(prior_median=prior, intensity=intensity,
                                    personal_guidance=personal_guidance)
        return ContinuousGuide()

    def guide_time(self, local):
        return max(0, self.fit.to_host(local) - self.started)

    def publish_confirmations(self, replay, before, now, *, eligible=True, axes=None, quiet=None):
        confirmations = replay.confirmations[before:]
        actions = sum(row.get("type") != "arm" for row in confirmations)
        running = self.sport == "running"
        observations = []
        for confirmation in confirmations:
            event_type = confirmation.get("type", "jump")
            self.count += event_type != "arm"
            self.arm_count += event_type == "arm"
            estimate = self.guide_time(confirmation["estimated_s"])
            evidence = {}
            current = running or confirmation["span"] == replay.spans[-1]["id"]
            if self.guided and event_type != "arm":
                evidence["guidance"] = self.guide.observe(
                    {**confirmation, "estimated_s": estimate,
                     "source": "step" if running else confirmation["source"]}, now - self.started,
                    eligible=eligible and actions == 1 and current)
            if event_type != "arm":
                observations.append((min(estimate, now - self.started), self.clock.segment,
                                     self.map_shift + confirmation["estimated_s"],
                                     confirmation.get("source", event_type), current))
            self.event("confirmation", now, confirmation=confirmation, motion=event_type,
                       estimate_s=estimate, estimate_mono=self.fit.to_host(confirmation["estimated_s"]), **evidence)
        self.update_motion(now, observations, axes=axes, quiet=quiet)

    def update_motion(self, now, actions=(), *, axes=None, quiet=None):
        elapsed = now - self.started
        self.motion_bounds.update(elapsed, ((stamp, source) for stamp, _, _, source, current in actions if current),
                                  axes=axes, quiet_motion=quiet)
        if self.rhythm:
            self.rhythm.update_motion(elapsed, actions)

    def interrupt_bounds(self, now, reason):
        self.motion_bounds.break_motion(now - self.started, reason)
        if self.rhythm:
            self.rhythm.update_motion(now - self.started)

    def break_motion(self, now, reason):
        if self.replay is not None and self.sport == "jump-rope":
            replay = self.replay
            before = len(replay.confirmations)
            replay.log_confirmations(replay.counter.finish(), settled=True)
            self.publish_confirmations(replay, before, now, eligible=False)
        if self.running_distance is not None:
            self.running_distance.break_motion()
        self.replay = None
        self.guide.break_motion(now - self.started, reason)
        if reason != "motion_ended":
            self.interrupt_bounds(now, "pause" if reason == "motion_paused" else reason)
            if self.rhythm:
                self.slow_forecasts = 0

    def advance_music(self, now):
        for beat, missed in self.guide.tick(now - self.started, gyro=self.guide_gyro, brightness=self.guide_tone):
            start = beat["target_s"]
            fields = {}
            if self.paused_plan and beat["number"] == self.paused_plan["beat"]["number"]:
                fields["supersedes"] = self.paused_plan["seq"]
                self.paused_plan = None
            if missed:
                self.event("missed", now, target_mono=self.started + start, target_s=start,
                           number=beat["number"], epoch=beat["epoch"], section=0,
                           beat=beat, reason="service_clock", **fields)
            else:
                if self.sport == "running":
                    beat = self.guide.arrange(beat, beat["notes"], beat["music"])
                else:
                    pattern = PRESETS[self.snapshot["preset"]]["tracks"][beat["beat"] - 1]
                    drums = beat["notes"][:1] + [
                        {"track": track, "velocity": velocity, "offset_beats": offset}
                        for track, velocity, offset in pattern if track != "kick"]
                    beat = (self.guide.arrange(beat, drums, beat["music"]) if isinstance(self.guide, ProgressiveGuide)
                            else {**beat, "notes": drums})
                self.plan(now, {**beat, "span": 0}, **fields)
        if self.guide.visual and self.state in {"waiting", "seeking"}:
            self.event("state", now, state="locked", reason="music_started")
        self.log_guidance(now)

    def plan(self, now, beat, **fields):
        self.event("beat", now, target_mono=self.started + beat["target_s"], beat=beat, **fields)
        self.last_plan = self.history[-1]
        self.plan_interrupted = False

    def future_plan(self, now):
        if (self.last_plan and not self.pause and not self.plan_interrupted and self.last_plan["target_mono"] > now
                and self.last_plan["beat"]["epoch"] == self.guide.epoch):
            return self.last_plan

    def reissue_plan(self, now):
        plan = self.last_plan
        if (plan and not self.pause and plan["target_mono"] >= now + MIN_LEAD_S
                and plan["beat"]["epoch"] == self.guide.epoch):
            self.plan(now, plan["beat"], supersedes=plan["seq"])

    def log_guidance(self, now):
        for decision in self.guide.decisions[self.guide_cursor:]:
            if decision.get("axis") == "phase":
                self.event("guide_phase", now, stage=decision["reason"], trigger=decision["trigger"],
                           bpm=decision["bpm"], today_offset=self.rhythm.summary["today_offset"] if self.rhythm else None)
                continue
            if decision.get("axis") == "response":
                self.event("smart_response", now, **{k: v for k, v in decision.items() if k not in {"at_s", "reason", "axis"}})
                continue
            if decision["reason"] == "entry":
                decision = {**decision, "origin_mono": self.started + decision["origin_s"]}
            self.event("guidance", now, guidance=decision)
        self.guide_cursor = len(self.guide.decisions)

    def forecast_rhythm(self, now):
        if self.pause or self.rhythm is None:
            return
        guide = self.guide
        result = self.rhythm.forecast(now - self.started)
        if result is None:
            if isinstance(guide, ProgressiveGuide) and not self.rhythm.summary["forecast_next"]:
                guide.forecast_slow = False
                self.slow_forecasts = 0
            return
        if isinstance(guide, ProgressiveGuide):
            offset = result.get("today_offset")
            prior_rate = result["observed"] - offset if offset is not None else None
            guide.update_rhythm_reference(prior_rate=prior_rate, today_offset=offset)
        if isinstance(guide, ProgressiveGuide) and guide.stage == "guiding":
            bpm = guide.bpm
            forecasts = result["forecast_next"]
            tail = (forecasts[-3:] if self.sport == "jump-rope"
                    else [point for point in forecasts if point["in_s"] >= 10])
            slow = result["observed"] < bpm * .985 and all(point["rate"] <= bpm * .95 for point in tail)
            self.slow_forecasts = self.slow_forecasts + 1 if slow else 0
            guide.forecast_slow = self.slow_forecasts >= 2
            if guide.forecast_slow:
                note = ("节律持续放缓，音乐逐步降速" if guide.goal is not None and guide.direction < 0
                        else "预计接下来节律放缓，音乐保持当前速度")
                self.rhythm.summary["trend_note"] = result["trend_note"] = note
        self.event("rhythm_forecast", now, **result)

    def player(self, now, reason, *, cutoff=False):
        self.event("transport", now, reason=reason)
        if cutoff:
            self.plan_interrupted = True
            self.event("cutoff", now, cutoff_mono=now, reason=reason)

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
        gap = self.last_sample is not None and now - self.last_sample > ARRIVAL_GAP_SECONDS
        device_gap = (self.replay is not None and self.replay.previous is not None
                      and device_s - self.replay.previous.device_s > self.replay.max_gap)
        self.last_sample = now
        if self.pause or not (sounding or self.guided):
            return
        if gap or device_gap or clock.segment != previous_segment:
            reason = "device_restart" if clock.segment != previous_segment else "signal_gap"
            if self.replay is not None or self.guided and reason == "device_restart":
                if self.guided:
                    self.break_motion(now, reason)
                else:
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
        motion = MotionSample(clock.segment, device_s, axes)
        replay.push(motion)
        delayed = now - self.fit.to_host(device_s - self.map_shift) > .10
        if self.sport == "running":
            self.swing_rate = replay.swing_rate
            steps = (item["estimated_s"] for item in replay.confirmations[previous_confirmations:]
                     if item["type"] == "step")
            strides = self.running_distance.push_imu(device_s - replay.offset, *axes, self.segment, confirmed_steps=steps)
            self.distance_steps.extend((min(self.guide_time(stamp), now - self.started), stride) for stamp, stride in strides)
        quiet = self.sport == "jump-rope" and replay.quiet_motion and not delayed
        bounds_sample = {"axes": axes if self.sport == "running" and not delayed else None,
                         "quiet": quiet if self.sport == "jump-rope" or delayed else None}
        if self.guided:
            if self.guide.activity in {"signal_gap", "device_restart"} and not delayed:
                self.guide.set_activity(now - self.started, "receiving")
            self.publish_confirmations(replay, previous_confirmations, now, eligible=not delayed, **bounds_sample)
            self.guide.motion_tick(now - self.started, quiet=quiet)
            if self.rhythm and self.guide.activity == "motion_stopped":
                self.rhythm.break_motion()
            if self.sport == "running" and not delayed and self.guide.activity == "moving":
                self.guide_gyro = min(100000, hypot(*axes[3:]))
                brightness = min(1., abs(axes[4]) / 250)
                self.guide_tone += .05 * (brightness - self.guide_tone)
            elif self.sport == "jump-rope" and replay.gyro is not None and self.guide.activity == "moving" and not delayed:
                self.guide_gyro = replay.gyro
                self.guide_tone = tone(self.snapshot, replay.gyro)
            self.log_guidance(now)
            return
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
                self.event("missed", now, target_mono=self.fit.to_host(missed["target_s"]),
                           target_s=self.guide_time(missed["target_s"]), number=missed.get("number"),
                           section=missed.get("section"), reason="device_clock")
        self.publish_confirmations(replay, previous_confirmations, now, eligible=not delayed, **bounds_sample)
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
        if beat["beat"] == 1 or self.bar == 0:
            self.bar += 1
        target = self.fit.to_host(beat["target_s"])
        if target < now + 0.018:
            self.event("missed", now, target_mono=target, target_s=target - self.started,
                       number=beat.get("number"), section=beat.get("section"), reason="arrived_late")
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

    def distance_status(self, now):
        if self.running_distance is None:
            return None
        if self.pause or self.state == "paused":
            return self.distance_summary(inactive="paused")
        if self.last_sample is not None and now - self.last_sample > ARRIVAL_GAP_SECONDS:
            return self.distance_summary(inactive="signal_gap")
        device_now = None
        if self.replay is not None and self.replay.previous is not None:
            device_now = self.replay.previous.device_s - self.replay.offset + max(0, now - self.last_sample)
        return self.distance_summary(now_s=device_now)

    def distance_summary(self, *, bounds=None, **options):
        bounds = self.motion_bounds.snapshot() if bounds is None else bounds
        return {**self.running_distance.snapshot(**options),
                "active_distance_m": distance_in_bounds(self.distance_steps, bounds)}

    def finish(self, now, status, *, include_in_baseline=None):
        self.interrupt(now, "ended", status)
        if self.guided:
            self.log_guidance(now)
            self.player(now, "end")
            self.flush(now)
        if include_in_baseline is not None:
            self.snapshot["include_in_baseline"] = include_in_baseline
        if self.rhythm and status == "saved":
            self.rhythm.finish(self.path, now - self.started, status)
        self.journal.finish(self.id, status, now - self.started + TAIL,
                            snapshot=self.snapshot if include_in_baseline is not None else None)
        self.csv.close()
        self.write_metadata("stopped")


class LiveStudio:
    def __init__(self, journal, recordings, recovery_seconds=RECOVERY_SECONDS):
        self.journal = journal
        self.recordings = recordings
        self.profiles = Profiles(journal)
        self.records = None
        self.participant_id = None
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
        self.last_clients = set()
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
        with self.lock:
            now = monotonic()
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
        self.last_clients = take.clients
        self.recent.extend(take.history)
        try:
            take.csv.close()
            take.write_metadata("stopped")
            take.journal.finish(take.id, "recoverable", max(0, take.last_flush - take.started))
        except (OSError, DatabaseError):
            pass

    def finish(self, now, status, *, include_in_baseline=None):
        take = self.take
        if take is None:
            return self.last_id
        try:
            take.finish(now, status, include_in_baseline=include_in_baseline)
        except (OSError, ValueError, DatabaseError) as error:
            self.fail_take(error)
            raise
        self.recent.extend(take.history)
        self.last_id = take.id
        self.last_clients = take.clients
        self.take = None
        return take.id

    def watch(self):
        while not self.stop.wait(0.025):
            with self.lock:
                now = monotonic()
                try:
                    if self.controller is not None and now >= self.expires:
                        self.release(self.controller, now)
                    take = self.take
                    if take:
                        if take.disconnect_at is not None and now - take.disconnect_at >= self.recovery_seconds:
                            self.finish(now, "recoverable")
                        else:
                            if take.last_sample is not None and now - take.last_sample > ARRIVAL_GAP_SECONDS:
                                if take.guided and not take.pause and take.guide.activity != "signal_gap":
                                    take.break_motion(now, "signal_gap")
                                elif not take.guided and take.replay is not None:
                                    take.interrupt(now, "lost", "signal_gap")
                            if take.guided:
                                take.advance_music(now)
                            take.update_motion(now)
                            take.forecast_rhythm(now)
                            if now - take.last_flush >= 0.25:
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
                if self.take.guided:
                    self.take.player_ready = False
                    self.take.player(now, "controller_disconnected", cutoff=True)
                    self.take.flush(now)
                else:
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
        with self.lock:
            now = monotonic()
            if action == "control":
                if self.controller not in {None, client}:
                    raise ValueError("另一标签页正在控制演奏。")
                if self.controller != client:
                    self.lease_revision += 1
                self.controller = client
                self.expires = now + LEASE_SECONDS
                if self.take:
                    self.take.clients.add(client)
                if self.take and self.take.disconnect_at is not None:
                    self.take.disconnect_at = None
                    if self.take.guided:
                        self.take.player_ready = data.get("audio_ready") is True
                        self.take.player(now, "controller_reconnected")
                        if self.take.player_ready:
                            self.take.player(now, "audio_resumed")
                            self.take.reissue_plan(now)
                    elif not self.take.pause:
                        self.take.event("state", now, state="seeking", reason="controller_reconnected")
                return self.status(client)
            if action == "receipts":
                rows = data.get("receipts")
                if not isinstance(rows, list) or len(rows) > 128:
                    raise ValueError("音频回执格式无效。")
                if any(not isinstance(row, dict) or type(row.get("seq")) is not int
                       or not 0 < row["seq"] < 1_000_000
                       or row.get("kind") not in ("scheduled", "missed", "cutoff")
                       or type(row.get("at_s")) not in (int, float)
                       or not isfinite(row["at_s"]) or abs(row["at_s"]) > 1000
                       or (row.get("output_delay_s") is not None
                           and (type(row["output_delay_s"]) not in (int, float)
                                or not 0 <= row["output_delay_s"] < 10))
                       for row in rows):
                    raise ValueError("音频回执格式无效。")
                key = identity(data.get("id"))
                allowed = (self.take.clients if self.take and self.take.id == key else
                           self.last_clients if self.last_id == key else ())
                if client not in allowed:
                    raise LookupError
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
                    if data.get("height_m") is not None or data.get("height_cm") is not None:
                        snapshot["height_m"] = resolve_height(data.get("height_m"), data.get("height_cm"))
                    if data.get("running_distance_calibration") is not None:
                        calibration = DistanceCalibration.from_dict(data["running_distance_calibration"])
                        snapshot["running_distance_calibration"] = calibration.to_dict()
                elif choice:
                    snapshot["preset"] = choice
                mode = data.get("mode", "motion")
                if mode not in ("motion", MODE):
                    raise ValueError("请选择适用于该运动的节拍模式。")
                intensity = data.get("guidance_intensity", "match")
                if intensity not in GUIDANCE_INTENSITIES:
                    raise ValueError("请选择有效的引导强度。")
                target = data.get("rhythm_target", "free")
                cutoff = datetime.now(timezone.utc).isoformat()
                plan = None
                if sport == "running":
                    duration, distance = data.get("plan_duration_s"), data.get("distance_m")
                    resolved = resolve_running_target(target, duration, distance)
                    if resolved["distance_m"] is not None and self.records is not None:
                        pace, _ = self.records.running_pace(cutoff)
                        resolved = resolve_running_target(target, duration, distance, pace_s_per_m=pace)
                    length, unit = resolved["duration_s"], "elapsed_s"
                    snapshot["running_target"] = resolved
                    plan = running_plan(key, self.participant_id or snapshot["profile"], cutoff,
                                        snapshot["wear"], resolved, mode == MODE)
                else:
                    count, duration = data.get("plan_jump_count"), data.get("plan_duration_s")
                    resolved = resolve_jump_target(target, count, duration)
                    if duration is not None and self.records is not None:
                        cadence, _ = self.records.jump_cadence(cutoff)
                        resolved = resolve_jump_target(target, count, duration, cadence_jpm=cadence)
                    snapshot["jump_target"] = resolved
                    length, unit = resolved["jump_count"], "actions"
                    plan = studio_jump_plan(key, self.participant_id or snapshot["profile"], cutoff,
                                            snapshot["wear"], resolved, mode == MODE)
                personal_guidance = (self.records.personal_guidance(sport, cutoff)
                                     if self.records is not None else default_personal_guidance())
                snapshot.update(rhythm_target=target, account_id=self.participant_id,
                                guidance_intensity=intensity,
                                personal_guidance=personal_guidance,
                                prior_baseline=freeze_prior(self.records, sport, snapshot["wear"], cutoff,
                                                            length, unit, plan=plan))
                if mode == MODE:
                    guide_class = RunningContinuousGuide if sport == "running" else ProgressiveGuide
                    parameters = RUN_PARAMETERS if sport == "running" else PARAMETERS
                    snapshot.update(mode=MODE, guidance_version=guide_class.version, guidance_parameters=asdict(parameters),
                                    entry_parameters={name: getattr(guide_class.fit, name) for name in FIT_FIELDS},
                                    clocks={"device": "accepted_imu_elapsed", "service": "monotonic",
                                            "audio": "browser_output_timestamp_with_latency_budget"})
                self.take = Take(self.journal, self.recordings, key, snapshot, self.owner, monotonic(), started_utc=cutoff)
                self.take.clients.add(client)
                self.trial = self.trial_rate = None
                self.error = None
            elif action == "end":
                key = identity(data.get("id"))
                include = data.get("include_in_baseline")
                if include is not None and type(include) is not bool:
                    raise ValueError("基线纳入标记无效。")
                if self.take and self.take.id == key:
                    self.finish(now, "saved", include_in_baseline=include)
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
                    take = self.take
                    take.pause = pause
                    if take.guided:
                        if pause:
                            take.guide.pause(now - take.started)
                            if take.guide.held and take.last_plan and take.guide.held["number"] == take.last_plan["beat"]["number"]:
                                take.paused_plan = take.last_plan
                            take.break_motion(now, "motion_paused")
                        else:
                            take.guide.resume(now - take.started)
                        take.player(now, action, cutoff=pause)
                        take.event("state", now, state="paused" if pause else "seeking", reason=action)
                        take.log_guidance(now)
                    else:
                        take.interrupt(now, "paused" if pause else "seeking", action)
            elif action in {"resync", "mute", "player"}:
                take = self.take
                if not take or take.id != identity(data.get("id")):
                    raise ValueError("演奏已经结束。")
                if action == "player":
                    ready = data.get("ready")
                    if not take.guided or type(ready) is not bool:
                        raise ValueError("音频状态无效。")
                    if take.player_ready != ready:
                        take.player_ready = ready
                        take.player(now, "audio_resumed" if ready else "audio_suspended", cutoff=not ready)
                        if ready and not take.muted:
                            take.reissue_plan(now)
                elif action == "resync":
                    if not take.guided or take.pause or not take.guide.initial:
                        raise ValueError("请在音乐开始后突出下一小节主拍。")
                    take.guide.accent(now - take.started)
                    take.log_guidance(now)
                else:
                    muted = data.get("muted")
                    if type(muted) is not bool:
                        raise ValueError("静音状态无效。")
                    if take.muted != muted:
                        take.muted = muted
                        take.event("mute", now, muted=muted)
                        if muted:
                            take.plan_interrupted = True
                            take.event("cutoff", now, cutoff_mono=now, reason="mute")
                        elif take.guided:
                            take.reissue_plan(now)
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
            "reason": take.reason if take else None,
            "packets": take.packet_count if take else 0,
            "jitter_ms": round(take.fit.jitter * 1000, 2) if take else None,
            "started_mono": take.started if take else None, "server_mono": now,
            "recovery_seconds": self.recovery_seconds,
            "instrument": ({key: value for key, value in take.snapshot.items()
                            if key not in {"prior_baseline", "account_id"}} if take else None),
            "sport": take.sport if take else None, "count": take.count if take else 0,
            "motion_bounds": take.motion_bounds.snapshot() if take else None,
            "running_distance": take.distance_status(now) if take else None,
            "cadence": (take.guide.cadence_spm if take.guide else take.cadence) if take else None,
            "guidance": take.guide.snapshot() if take and take.guided else None,
            "personal_rhythm": ({**take.rhythm.summary, "stage": getattr(take.guide, "stage", None),
                                 "guidance_intensity": take.snapshot.get("guidance_intensity", "match"),
                                 "response_quadrant": (getattr(take.guide, "last_response", None) or {}).get("quadrant"),
                                 "personal_guidance": take.snapshot.get("personal_guidance")}
                                if take and take.rhythm else None),
            "player_ready": bool(take and take.player_ready),
            "pending_beat": take.future_plan(now) if take and take.guided and self.controller == client and client else None,
            "muted": bool(take and take.muted),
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
