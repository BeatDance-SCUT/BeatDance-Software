"""BeatDance UDP v1 receiver, adapted from Hardware-UDP-Code/imu_udp_plot.py.

The worker never calls Streamlit. Each dashboard session owns its receiver,
which releases the port on stop or after the dashboard stops polling for 60 s.
"""

from collections import deque
import csv
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import re
import select
import socket
import threading
import time
from uuid import uuid4

from .paths import DEFAULT_RECORDINGS
from .counting import new_counter
from .jump_guidance import RhythmGuidance
from .personal_rhythm import RoundPlan
from .rhythm_baseline import start_round
from .rhythm_capture import CaptureRhythm, ROUND_FILE, load_rounds, write_baseline, write_round
from .running_rhythm import MAX_GAP_SECONDS, RunningRhythmCounter

UINT32 = 2**32
REBOOT_THRESHOLD = 2**31
DISCOVERY_PORT = 5006
DISCOVERY_PROBE = re.compile(rb"BEATDANCE_DISCOVER_V1 ([0-9a-f]{8})")
DISCOVERY_REPLY = b"BEATDANCE_RECEIVER_V1 "
RAW_COLUMNS = [
    "host_s", "seg", "time", "seq", "t_us", "t_ms",
    "ax", "ay", "az", "gx", "gy", "gz",
]


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def bind_udp_socket(bind, port):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        sock.bind((bind, port))
        sock.setblocking(False)
        return sock
    except OSError:
        sock.close()
        raise

def read_capture_rows(path, max_rows=30000):
    """Read complete rows from the CSV tail without scanning a long recording.

    All v1 fields are single-line (device IDs are restricted accordingly).
    A concurrent partial final row is left for the next refresh.
    """
    if max_rows < 1:
        raise ValueError("max_rows must be positive")
    with Path(path).open("rb") as stream:
        header = stream.readline().decode("utf-8")
        start = stream.tell()
        stream.seek(0, 2)
        end = stream.tell()
        chunks = []
        newline_count = 0
        while end > start and newline_count <= max_rows:
            size = min(65536, end - start)
            end -= size
            stream.seek(end)
            chunk = stream.read(size)
            chunks.append(chunk)
            newline_count += chunk.count(b"\n")
    data = b"".join(reversed(chunks))
    if end > start:
        data = data.partition(b"\n")[2]  # discard the first partial line
    lines = data.splitlines(keepends=True)
    if lines and not lines[-1].endswith(b"\n"):
        lines.pop()
    return list(csv.DictReader([header, *(line.decode("utf-8") for line in lines[-max_rows:])]))


@dataclass(frozen=True)
class IMUSample:
    seq: int
    t_us: int
    ax: float
    ay: float
    az: float
    gx: float
    gy: float
    gz: float


FLAT_AXES = ("ax", "ay", "az", "gx", "gy", "gz")


def parse_packet(packet):
    """Validate one UDP v1 JSON datagram from the ESP32.

    同时接受两代固件报文，避免重烧旧版固件后整包被判为无效：
      扁平：{"v":1,"seq":n,"t_us":n,"ax":..,"ay":..,"az":..,"gx":..,"gy":..,"gz":..}
      嵌套：{"v":1,"seq":n,"t_ms":n,"acc_g":[x,y,z],"gyro_dps":[x,y,z],...}
    """
    try:
        obj = json.loads(packet.decode("utf-8"))

        if not isinstance(obj, dict) or type(obj.get("v")) is not int or obj["v"] != 1:
            raise ValueError("unsupported protocol version")

        # seq 是固件的 uint32 递增计数；长时间运行会超过 65535，
        # 因此不能再按 uint16 校验，否则设备跑满约 11 分钟后整包被丢弃。
        if type(obj.get("seq")) is not int or not 0 <= obj["seq"] < UINT32:
            raise ValueError("seq must be uint32")

        if "ax" in obj:
            values = [obj.get(key) for key in FLAT_AXES]
            t_us = obj.get("t_us")
            if type(t_us) is not int or not 0 <= t_us < UINT32:
                raise ValueError("t_us must be uint32")
        else:
            acc, gyro = obj.get("acc_g"), obj.get("gyro_dps")
            if (not isinstance(acc, list) or not isinstance(gyro, list)
                    or len(acc) != 3 or len(gyro) != 3):
                raise ValueError("acc_g/gyro_dps must be 3-element arrays")
            values = [*acc, *gyro]
            t_ms = obj.get("t_ms")
            if type(t_ms) is not int or not 0 <= t_ms < UINT32:
                raise ValueError("t_ms must be uint32")
            t_us = t_ms * 1000 % UINT32

        for value in values:
            if type(value) not in (int, float) or not math.isfinite(value):
                raise ValueError("axes must be finite numbers")

        return IMUSample(obj["seq"], t_us, *(float(value) for value in values))

    except (KeyError, TypeError, UnicodeDecodeError, OverflowError, RecursionError) as exc:
        raise ValueError("invalid IMU packet") from exc


class UDPReceiver:
    """One device per capture; persist every accepted sample before displaying it."""

    def __init__(self, bind="0.0.0.0", port=5005, output_dir=DEFAULT_RECORDINGS, idle_timeout=60,
                 *, capture_mode="jump-rope", guidance_mode=None, rhythm_plan_length=None,
                 rhythm_participant="", rhythm_placement="", rhythm_venue=""):
        if not 0 <= port <= 65535 or idle_timeout <= 0:
            raise ValueError("invalid receiver configuration")
        if capture_mode not in ("jump-rope", "running"):
            raise ValueError("invalid capture mode")
        if guidance_mode not in (None, "maintain", "challenge"):
            raise ValueError("invalid guidance mode")
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._arrivals = deque(maxlen=10000)
        self._owner = None
        self._previous = None
        self._elapsed_us = 0
        self._segment = 0
        self._last_receive = None
        self._heartbeat = time.monotonic()
        self._idle_timeout = idle_timeout
        self._counts = dict(packets=0, invalid=0, ignored_device=0,
                            out_of_order=0, gaps=0, restarts=0)
        self._error = None
        self._capture_mode = capture_mode
        self._counter = RunningRhythmCounter() if capture_mode == "running" else new_counter()
        self._guidance = RhythmGuidance(guidance_mode, running=capture_mode == "running") if guidance_mode else None
        self._running_span = 0
        self._rhythm = None
        self._counting_error = None
        self._rhythm_capture = None
        self._rhythm_error = None
        self._end_reason = "stopped_early"
        self._finished = False
        self._csv_file = None
        self._thread = None
        self._discovery_sock = None
        self._sock = bind_udp_socket(bind, port)
        try:
            stamp = datetime.now(timezone.utc)
            self.capture_id = stamp.strftime("%H%M%S_%f") + "_" + uuid4().hex[:8]
            root = Path(output_dir).resolve()
            if rhythm_plan_length is not None:
                history = load_rounds(root)
                participant = rhythm_participant.strip()
                earlier = [r for r in history if r.plan.participant_id == participant and not r.plan.synthetic
                           and datetime.fromisoformat(r.ended_at) <= stamp]
                today = sum(r.plan.started_at[:10] == stamp.date().isoformat() for r in earlier)
                last_end = max((datetime.fromisoformat(r.ended_at) for r in earlier), default=None)
                rest = (stamp - last_end).total_seconds() if last_end is not None else None
                plan = RoundPlan(self.capture_id, participant, capture_mode, rhythm_plan_length,
                                 stamp.isoformat(), feedback=guidance_mode or "off", placement=rhythm_placement,
                                 venue=rhythm_venue, day_order=today + 1, rest_s=rest)
                active = start_round(plan, history)
                jump_gap = 0.0 if capture_mode == "running" else self._counter.landings.config.max_gap_s
                self._rhythm_capture = CaptureRhythm(active, jump_gap_s=jump_gap)
            self.directory = root / stamp.strftime("%Y-%m-%d") / self.capture_id
            self.directory.mkdir(parents=True)
            self.csv_path = self.directory / "imu_raw.csv"
            self._csv_file = self.csv_path.open("x", encoding="utf-8", newline="", buffering=1)
            self._writer = csv.DictWriter(self._csv_file, fieldnames=RAW_COLUMNS)
            self._writer.writeheader()
            self._metadata = {
                "schema_version": 1, "protocol_version": 1, "capture_id": self.capture_id,
                "started_at_utc": stamp.isoformat(), "ended_at_utc": None,
                "status": "recording", "bind": bind, "port": self._sock.getsockname()[1],
                "raw_file": "imu_raw.csv", "columns": RAW_COLUMNS, "capture_mode": capture_mode,
                "units": {"pc_time": "Unix seconds (PC wall clock)", "t_ms": "device uint32 milliseconds",
                          "time": "seconds since first accepted sample in each segment",
                          "acceleration": "g (includes gravity)", "angular_velocity": "deg/s", "temp_c": "deg C"},
                "target_sample_rate_hz": 100,
                "owner": None, "labels": {"participant": "", "activity": "", "notes": ""},
                "sequence_policy": "First device+sender IP only; duplicates/reordering excluded. "
                                   "Backward counters after 2 s silence start a new segment.",
                "data_validation": "Software capture only; motion/labels require experiment validation.",
            }
            if self._guidance is not None:
                self._metadata["guidance_mode"] = guidance_mode
            if self._rhythm_capture is not None:
                active = self._rhythm_capture.round
                write_baseline(self.directory, active.plan, active.baseline)
                self._metadata["rhythm_plan"] = {"plan_length": rhythm_plan_length,
                    "unit": "seconds" if capture_mode == "running" else "jumps", "known": True}
            self._write_metadata()
        except (OSError, ValueError, TypeError, KeyError):
            self._sock.close()
            if self._csv_file is not None:
                self._csv_file.close()
            raise
        self.address = self._sock.getsockname()

    def start(self):
        if self._thread is not None or self._stop.is_set():
            raise RuntimeError("create a new receiver for a new capture")
        bind, port = self.address
        if port != DISCOVERY_PORT:
            self._discovery_sock = bind_udp_socket(bind, DISCOVERY_PORT)
        self._thread = threading.Thread(target=self._run, name="beatdance-udp", daemon=True)
        try:
            self._thread.start()
        except RuntimeError:
            self._thread = None
            if self._discovery_sock is not None:
                self._discovery_sock.close()
                self._discovery_sock = None
            raise
        return self

    def stop(self):
        """Stop the worker and release the UDP port.

        工作线程每 0.2 s 检查停止标志并自行关闭套接字，以便立即重新开始采集。
        """
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2)
            if self._thread.is_alive():
                self._sock.close()
                if self._discovery_sock is not None:
                    self._discovery_sock.close()
                self._thread.join(timeout=1)
        else:
            self._sock.close()
            if self._csv_file is not None:
                self._finish()

    def set_labels(self, participant="", activity="", notes=""):
        with self._lock:
            self._metadata["labels"] = dict(participant=participant, activity=activity, notes=notes)
            self._write_metadata()

    def _write_metadata(self):
        metadata = {**self._metadata, "counts": dict(self._counts),
                    "owner": self._owner, "error": self._error}
        path = self.directory / "session.json"
        temp = path.with_suffix(".json.tmp")
        temp.write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temp.replace(path)

    def _finish(self):
        with self._lock:
            if self._finished:
                return
            self._finished = True
            if self._guidance is not None:
                self._guidance.stop()
            if self._counting_error is None and self._capture_mode == "jump-rope":
                try:
                    events = self._counter.finish()
                except (ValueError, ArithmeticError) as exc:
                    self._counting_error = f"Loss Longer: {exc}"
                else:
                    if self._rhythm_capture is not None and self._rhythm_error is None:
                        try:
                            self._rhythm_capture.settle_jump(events, self._counter.waveform.span)
                        except (ValueError, ArithmeticError) as exc:
                            self._rhythm_error = str(exc)
            if self._csv_file is not None and not self._csv_file.closed:
                self._csv_file.close()
            self._metadata.update(status="error" if self._error else "stopped", ended_at_utc=utc_now())
            if self._rhythm_capture is not None and self._rhythm_error is None:
                try:
                    reason = ("capture_error" if self._error else
                              "detector_error" if self._counting_error else self._end_reason)
                    record = self._rhythm_capture.finish(self._metadata["ended_at_utc"], reason)
                    write_round(self.directory / ROUND_FILE, record)
                    self._metadata["rhythm_round_file"] = ROUND_FILE
                except (OSError, ValueError, ArithmeticError) as exc:
                    self._rhythm_error = str(exc)
            try:
                self._write_metadata()
            except OSError as exc:
                self._error = f"Could not finalize session metadata: {exc}"

    def _run(self):
        sockets = [self._sock]
        if self._discovery_sock is not None:
            sockets.append(self._discovery_sock)
        try:
            while not self._stop.is_set():
                with self._lock:
                    expired = time.monotonic() - self._heartbeat > self._idle_timeout
                if expired:
                    self._end_reason = "capture_timeout"
                    break
                readable, _, _ = select.select(sockets, [], [], 0.2)
                for source in readable:
                    try:
                        packet, addr = source.recvfrom(65535)
                    except (BlockingIOError, ConnectionResetError):
                        # Windows can report an ICMP error if a probe sender has left.
                        continue
                    probe = DISCOVERY_PROBE.fullmatch(packet)
                    if probe:
                        try:
                            # The reply source IP and port are the data endpoint.
                            self._sock.sendto(DISCOVERY_REPLY + probe[1], addr)
                        except OSError:
                            pass  # Discovery is retried by the device.
                        continue
                    if source is self._discovery_sock:
                        continue
                    try:
                        sample = parse_packet(packet)
                    except ValueError:
                        with self._lock:
                            self._counts["invalid"] += 1
                        continue
                    try:
                        self._accept(sample, addr[0], time.monotonic(), time.time())
                    except (OSError, ValueError) as exc:
                        with self._lock:
                            self._error = f"CSV write failed: {exc}"
                        return
        except OSError as exc:
            if not self._stop.is_set():
                with self._lock:
                    self._error = str(exc)
        finally:
            self._stop.set()
            self._sock.close()
            if self._discovery_sock is not None:
                self._discovery_sock.close()
            self._finish()

    def _accept(self, sample, sender_ip, now, pc_time):
        # 整个判定 + 落盘过程持锁，保证 snapshot() 读到的行与计数属于同一状态。
        with self._lock:
            if self._owner is not None and sender_ip != self._owner:
                self._counts["ignored_device"] += 1
                return

            gap = 0

            if self._previous is not None:
                previous = self._previous

                delta_seq = (sample.seq - previous.seq) % UINT32
                delta_us = (sample.t_us - previous.t_us) % UINT32

                # 两个计数器同时大幅倒退，且中间至少静默 2 秒，判为设备重启。
                reboot = (
                    sample.seq < previous.seq
                    and sample.t_us < previous.t_us
                    and delta_seq >= REBOOT_THRESHOLD
                    and delta_us >= REBOOT_THRESHOLD
                    and now - self._last_receive >= 2
                )

                if reboot:
                    self._segment += 1
                    self._running_span += 1
                    self._elapsed_us = 0
                    self._counts["restarts"] += 1

                elif delta_seq == 0 or delta_seq >= REBOOT_THRESHOLD or not 0 < delta_us < REBOOT_THRESHOLD:
                    self._counts["out_of_order"] += 1
                    return

                else:
                    self._elapsed_us += delta_us
                    if delta_us > round(MAX_GAP_SECONDS * 1e6):
                        self._running_span += 1
                    gap = delta_seq - 1

            record = {
                "host_s": pc_time,
                "seg": self._segment,
                "time": self._elapsed_us / 1e6,
                "seq": sample.seq,
                "t_us": sample.t_us,
                "t_ms": sample.t_us // 1000,
                "ax": sample.ax,
                "ay": sample.ay,
                "az": sample.az,
                "gx": sample.gx,
                "gy": sample.gy,
                "gz": sample.gz,
            }

            self._writer.writerow(record)
            self._csv_file.flush()

            self._owner = sender_ip
            self._previous = sample
            self._last_receive = now
            self._counts["packets"] += 1
            self._counts["gaps"] += gap
            self._arrivals.append(now)
            if self._counting_error is None:
                try:
                    update = self._counter.push(record["time"], sample.ax, sample.ay, sample.az,
                                                sample.gx, sample.gy, sample.gz, segment=self._segment)
                    if self._capture_mode == "running":
                        self._rhythm = update
                        if self._guidance is not None:
                            self._guidance.observe(update.steps, self._running_span, record["time"], now)
                    elif self._guidance is not None:
                        span = self._counter.waveform.span
                        landings = (event.time_s for event in update if event.span == span)
                        self._guidance.observe(landings, span, record["time"], now)
                except (ValueError, ArithmeticError) as exc:
                    algorithm = "Running Rhythm" if self._capture_mode == "running" else "Loss Longer"
                    self._counting_error = f"{algorithm}: {exc}"
                else:
                    if self._rhythm_capture is not None and self._rhythm_error is None:
                        try:
                            span = None if self._capture_mode == "running" else self._counter.waveform.span
                            self._rhythm_capture.packet(self._segment, record["time"], pc_time, update,
                                                        detector_span=span)
                        except (ValueError, ArithmeticError) as exc:
                            self._rhythm_error = str(exc)

    def snapshot(self, read_rows=True):
        """Read persisted rows and counters; renew the browser's lease."""
        now = time.monotonic()
        with self._lock:
            self._heartbeat = now
            while self._arrivals and now - self._arrivals[0] > 1:
                self._arrivals.popleft()
            # Hold the writer lock so rows and counters describe one CSV snapshot.
            rows = read_capture_rows(self.csv_path) if read_rows else []
            age = None if self._last_receive is None else now - self._last_receive
            running = not self._stop.is_set()
            if self._capture_mode == "running":
                rhythm = self._rhythm if (running and self._counting_error is None and
                                          age is not None and age <= MAX_GAP_SECONDS) else None
                metrics = {
                    "step_count": self._counter.step_count,
                    "arm_cycle_count": self._counter.arm_cycle_count,
                    "steps_per_min": rhythm.steps_per_min if rhythm else None,
                    "swings_per_min": rhythm.swings_per_min if rhythm else None,
                }
            else:
                metrics = {"jump_count": self._counter.count}
            if self._guidance is not None:
                metrics.update(self._guidance.snapshot())
            if self._rhythm_capture is not None and read_rows:
                threshold = (MAX_GAP_SECONDS if self._capture_mode == "running"
                             else self._rhythm_capture.jump_gap_s)
                fresh = running and age is not None and age <= threshold and self._rhythm_error is None
                metrics["personal_rhythm"] = self._rhythm_capture.snapshot(fresh=fresh)
                metrics["personal_rhythm_error"] = self._rhythm_error
            return rows, {
                **self._counts, **metrics, "running": running, "age": age,
                "capture_mode": self._capture_mode,
                "packet_rate": len(self._arrivals), "owner": self._owner,
                "error": self._error,
                "counting_error": self._counting_error,
            }
