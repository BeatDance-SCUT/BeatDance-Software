"""Run the firmware's ESP-independent wire code on the host."""

import argparse
import ctypes as C
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import urlencode

ANDROID = Path(__file__).resolve().parents[1]
SOURCE = ANDROID / "firmware" / "BeatDanceWristbandIdf" / "main"
sys.path.insert(0, str(ANDROID.parent))

from beatdance.imu_udp import parse_packet
from beatdance.packet_clock import PacketClock
from beatdance.studio.journal import Journal
from beatdance.studio.live import Take
from beatdance.studio.materials import demo_samples
from beatdance.studio.profiles import DEFAULT_SNAPSHOT

PROBE = b"BEATDANCE_DISCOVER_V1 "
REPLY = b"BEATDANCE_RECEIVER_V1 "
DEVICE = b"beatdance-50084772da90"


class Reading(C.Structure):
    _fields_ = [(axis, C.c_int16) for axis in ("ax", "ay", "az", "temperature", "gx", "gy", "gz")]


class Lease(C.Structure):
    _fields_ = [("ip", C.c_uint32), ("port", C.c_uint16), ("deadline", C.c_int64),
                ("probe_at", C.c_int64), ("expected", C.c_char * (len(REPLY) + 9))]


class Profile(C.Structure):
    _fields_ = [("ssid", C.c_char * 33), ("password", C.c_char * 64)]


def build_codec():
    destination = ANDROID / ".tools" / ("firmware-host.dll" if os.name == "nt" else "firmware-host.so")
    destination.parent.mkdir(exist_ok=True)
    subprocess.run([os.environ.get("CC", "gcc"), "-std=c11", "-Wall", "-Wextra", "-Werror",
                    "-shared", *([] if os.name == "nt" else ["-fPIC"]),
                    str(SOURCE / "protocol.c"), str(SOURCE / "form.c"), str(SOURCE / "haptic.c"),
                    "-o", str(destination)], check=True)
    return destination


def test_provisioning_io():
    tests = Path(__file__).resolve().parent
    build = ANDROID / ".tools" / "provision-sim"
    build.mkdir(parents=True, exist_ok=True)
    for header in ("esp_err.h", "esp_http_server.h", "esp_timer.h", "nvs.h"):
        (build / header).write_text('#include "firmware_provision_io.h"\n', encoding="utf-8")
    executable = build / ("provision-sim.exe" if os.name == "nt" else "provision-sim")
    subprocess.run([os.environ.get("CC", "gcc"), "-std=c11", "-Wall", "-Wextra", "-Werror",
                    "-I", str(build), "-I", str(tests), "-I", str(SOURCE),
                    str(tests / "firmware_provision_sim.c"), str(SOURCE / "provision.c"),
                    str(SOURCE / "form.c"), "-o", str(executable)], check=True)
    subprocess.run([str(executable)], check=True)


class FirmwareCodec:
    def __init__(self, library):
        self.lib = C.CDLL(str(library))
        self.lib.bd_names.argtypes = [C.POINTER(C.c_uint8), C.c_char_p, C.c_char_p]
        self.lib.bd_names.restype = None
        self.lib.bd_probe.argtypes = [C.POINTER(Lease), C.c_int64, C.c_uint32, C.c_char_p]
        self.lib.bd_probe.restype = None
        self.lib.bd_reply.argtypes = [C.POINTER(Lease), C.c_int64, C.c_uint32, C.c_uint16,
                                      C.c_char_p, C.c_size_t]
        self.lib.bd_reply.restype = C.c_bool
        self.lib.bd_expire.argtypes = [C.POINTER(Lease), C.c_int64]
        self.lib.bd_expire.restype = C.c_bool
        self.lib.bd_json.argtypes = [C.c_char_p, C.c_size_t, C.c_char_p, C.c_uint8, C.c_uint32,
                                     C.c_uint32, Reading]
        self.lib.bd_json.restype = C.c_int
        self.lib.bd_parse_profile.argtypes = [C.c_char_p, C.POINTER(Profile)]
        self.lib.bd_parse_profile.restype = C.c_bool
        self.lease = Lease()

    def probe(self, now, nonce):
        payload = C.create_string_buffer(len(PROBE) + 9)
        self.lib.bd_probe(C.byref(self.lease), now, nonce, payload)
        return payload.value

    def reply(self, now, payload, ip=1, port=5005):
        return self.lib.bd_reply(C.byref(self.lease), now, ip, port, payload, len(payload))

    def expire(self, now):
        return self.lib.bd_expire(C.byref(self.lease), now)

    def sample(self, seq, milliseconds, reading):
        payload = C.create_string_buffer(256)
        size = self.lib.bd_json(payload, len(payload), DEVICE, 0x70, seq, milliseconds, reading)
        assert size == len(payload.value), size
        return payload.value

    def motion(self, seq, axes):
        return self.sample(seq, seq * 20, motion_reading(axes))


def motion_reading(axes):
    scale = (8192, 8192, 8192, 65.5, 65.5, 65.5)
    raw = [max(-32768, min(32767, round(axis * factor))) for axis, factor in zip(axes, scale)]
    return Reading(*raw[:3], 0, *raw[3:])


def verify_training_replay(codec):
    def legacy_round(raw, scale, decimals):
        return float(f"{C.c_float(raw / scale).value:.{decimals}f}")

    def legacy(seq, raw):
        return json.dumps({"v": 1, "seq": seq, "t_ms": seq * 20,
                           "acc_g": [legacy_round(axis, 8192, 4) for axis in (raw.ax, raw.ay, raw.az)],
                           "gyro_dps": [legacy_round(axis, 65.5, 3) for axis in (raw.gx, raw.gy, raw.gz)]}).encode()

    inputs = [motion_reading(record.axes) for record in demo_samples()]
    key = "fa39308d0e9245a587b5f2e66163c33b"

    def replay(root, encode):
        journal = Journal(root / "studio")
        take = Take(journal, root / "recordings", key, DEFAULT_SNAPSHOT, "127.0.0.1", 1000,
                    started_utc="2026-12-11T00:00:00+00:00")
        with patch("beatdance.studio.live.time", return_value=1796947200):
            for seq, raw in enumerate(inputs):
                take.push(parse_packet(encode(seq, raw)), 1000 + seq * .02, True)
        take.finish(1000 + len(inputs) * .02, "saved")
        detail = journal.take(key)
        beats = [(event["at_s"], event["target_mono"], event["beat"])
                 for event in detail["events"] if event["kind"] == "beat"]
        return (take.path / "imu_raw.csv").read_bytes(), take.count, beats

    with TemporaryDirectory(dir=ANDROID / ".tools") as temporary:
        root = Path(temporary)
        old = replay(root / "arduino", legacy)
        new = replay(root / "idf", lambda seq, raw: codec.sample(seq, seq * 20, raw))
        assert old == new and old[1] > 0 and old[2], (old[1], new[1], len(old[2]), len(new[2]))
    print(f"Replay matched: {len(inputs)} raw samples, {new[1]} counts and {len(new[2])} beat events.")


def verify(codec):
    device, hotspot = C.create_string_buffer(23), C.create_string_buffer(17)
    codec.lib.bd_names((C.c_uint8 * 6)(0x90, 0xda, 0x72, 0x47, 0x08, 0x50), device, hotspot)
    assert device.value == DEVICE and hotspot.value == b"BeatDance-72da90"

    assert codec.probe(0, 0xabcd) == PROBE + b"0000abcd"
    assert not codec.reply(1, REPLY + b"0000abcd!")
    assert not codec.reply(2_000_000, REPLY + b"0000abcd")
    assert not codec.lease.port
    codec.probe(2_000_000, 0x1234)
    assert codec.reply(2_010_000, REPLY + b"00001234")
    codec.probe(4_000_000, 0x5678)
    assert not codec.reply(4_010_000, REPLY + b"00005678", ip=2)
    assert not codec.reply(4_010_000, REPLY + b"00005678", port=5004)
    assert codec.reply(4_020_000, REPLY + b"00005678")
    assert not codec.reply(4_030_000, REPLY + b"00005678")
    assert not codec.expire(10_019_999)
    assert codec.expire(10_020_000) and not codec.lease.port
    codec.probe(10_020_000, 0x9012)
    assert codec.reply(10_030_000, REPLY + b"00009012", ip=2)

    reading = Reading(8192, -4096, 16, 0, -655, 131, 0)
    text = codec.sample(2**32 - 1, 2**32 - 10, reading)
    packet = json.loads(text)
    assert packet["temp_c"] == 21.0 and packet["imu_id"] == "0x70" and packet["device"] == DEVICE.decode()
    decoded = parse_packet(text)
    assert (decoded.ax, decoded.ay, decoded.az, decoded.gx, decoded.gy) == (1, -.5, .002, -10, 2)
    clock = PacketClock()
    assert clock.accept(decoded, 0) == 0
    assert clock.accept(parse_packet(codec.sample(0, 10, reading)), .02) == 0
    assert clock.accept(parse_packet(codec.sample(2, 50, reading)), .06) == 1
    assert clock.accept(parse_packet(codec.sample(1, 30, reading)), .07) is None
    assert clock.elapsed_us == 60000

    profile = Profile()
    for ssid, password in [("Studio Wi-Fi", "a+&exact=?"), ("手机热点", "test1234"), ("open", "")]:
        form = urlencode({"ssid": ssid, "password": password}).encode()
        assert codec.lib.bd_parse_profile(form, C.byref(profile))
        assert profile.ssid == ssid.encode() and profile.password == password.encode()
    for invalid in [b"ssid=&password=12345678", b"ssid=x&password=1234567", b"ssid=x&ssid=y&password=",
                    b"ssid=x%00y&password=", b"ssid=x%zz&password=", b"ssid=x",
                    b"ssid=" + b"s" * 33 + b"&password=", b"ssid=x&password=" + b"p" * 64]:
        assert not codec.lib.bd_parse_profile(invalid, C.byref(profile)), invalid

    print("Firmware host checks passed: legacy names, provision forms, receiver lease, v1 samples and counter wrap.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--library", type=Path)
    args = parser.parse_args()
    firmware = FirmwareCodec(args.library or build_codec())
    verify(firmware)
    test_provisioning_io()
    verify_training_replay(firmware)
