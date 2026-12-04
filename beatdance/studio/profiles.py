"""Local profiles, immutable settings versions and drum-kit definitions."""

import json
from sqlite3 import IntegrityError
from math import isfinite
from statistics import median
from uuid import uuid4

from ..imu_udp import FLAT_AXES, utc_now
from ..packet_clock import PacketClock
from .journal import encode
from .rhythm import FIXED_BRIGHTNESS, GYRO_ANCHORS, MotionSample, RhythmReplay

PROFILE_SCHEMA = """
CREATE TABLE IF NOT EXISTS profiles (
    id TEXT PRIMARY KEY, name TEXT NOT NULL COLLATE NOCASE UNIQUE, head INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS profile_versions (
    profile_id TEXT NOT NULL REFERENCES profiles(id), version INTEGER NOT NULL,
    parent INTEGER, created TEXT NOT NULL, settings TEXT NOT NULL,
    PRIMARY KEY(profile_id, version)
);
"""

PRESETS = {
    "minimal-duo-v1": {"name": "原声双轨", "ratio": 1, "tracks": [
        [("kick", .90, 0), ("hat", .56, 0)], [("kick", .69, 0), ("hat", .47, 0)],
        [("kick", .69, 0), ("hat", .56, 0)], [("kick", .69, 0), ("hat", .47, 0)],
    ]},
    "room-break-v1": {"name": "切分鼓房", "ratio": 1, "curve": .7, "tracks": [
        [("kick", .83, 0), ("hat", .56, 0), ("rim", .34, .5)],
        [("clap", .58, 0), ("hat", .48, .5)],
        [("kick", .75, 0), ("hat", .57, .5)],
        [("snare", .62, 0), ("hat", .53, 0), ("rim", .30, .5)],
    ]},
    "half-time-v1": {"name": "半速木鼓", "ratio": 2, "curve": 1.25, "tracks": [
        [("kick", .83, 0), ("wood", .54, .5), ("hat", .50, .5)],
        [("rim", .40, 0), ("hat", .54, 0)],
        [("wood", .61, 0), ("kick", .74, 0), ("hat", .47, .5)],
        [("clap", .43, 0), ("hat", .56, .5)],
    ]},
}

DEFAULT_SETTINGS = {
    "preset": "minimal-duo-v1", "wear": "默认佩戴", "calibration": None, "sensitivity": 1,
}
DEFAULT_SNAPSHOT = {"profile_id": None, "profile": "访客", "profile_version": None, **DEFAULT_SETTINGS,
                    "sound_version": "drums-v1", "noise_seed": 20261130}


def short_text(value, label, maximum=48):
    if not isinstance(value, str) or not 0 < len(value.strip()) <= maximum:
        raise ValueError(f"请填写{label}，最多 {maximum} 字。")
    return value.strip()


def finite(value, low, high):
    return type(value) in (int, float) and isfinite(value) and low <= value <= high


def tone(snapshot, gyro):
    calibration = snapshot.get("calibration")
    low, high = GYRO_ANCHORS if calibration is None else (calibration["low"], calibration["high"])
    if gyro is None or high - low < 20:
        return FIXED_BRIGHTNESS
    normalized = (gyro - low) / (high - low)
    value = .5 + (normalized - .5) * snapshot.get("sensitivity", 1)
    curve = PRESETS[snapshot["preset"]].get("curve", 1)
    return min(1, max(0, value)) ** curve


def preset_beat(snapshot, beat, index):
    preset = PRESETS[snapshot["preset"]]
    ratio = preset["ratio"]
    if index % ratio:
        return None
    slot = index // ratio
    pattern = preset["tracks"][slot % 4]
    return {**beat, "beat": slot % 4 + 1, "bar": slot // 4 + 1,
            "drum_bpm": beat["drum_bpm"] / ratio,
            "brightness": tone(snapshot, beat["gyro_dps"]),
            "music": None,
            "notes": [{"track": track, "velocity": velocity, "offset_beats": offset}
                      for track, velocity, offset in pattern]}


class Profiles:
    def __init__(self, journal):
        self.journal = journal
        with journal.connect() as db:
            db.executescript(PROFILE_SCHEMA)

    def list(self):
        with self.journal.connect() as db:
            rows = db.execute("""SELECT p.id,p.name,p.head,v.parent,v.settings FROM profiles p
                                JOIN profile_versions v ON p.id=v.profile_id AND p.head=v.version
                                ORDER BY p.name""")
            return [{**dict(row), "settings": json.loads(row["settings"])} for row in rows]

    def history(self, key):
        with self.journal.connect() as db:
            return [{**dict(row), "settings": json.loads(row["settings"])} for row in db.execute(
                """SELECT version,parent,created,settings FROM profile_versions
                   WHERE profile_id=? ORDER BY version DESC""", (key,))]

    def create(self, name):
        name = short_text(name, "档案名")
        key = uuid4().hex
        try:
            with self.journal.connect() as db:
                db.execute("INSERT INTO profiles VALUES (?,?,1)", (key, name))
                db.execute("INSERT INTO profile_versions VALUES (?,1,NULL,?,?)",
                           (key, utc_now(), encode(DEFAULT_SETTINGS)))
        except IntegrityError:
            raise ValueError("档案名已存在。") from None
        return key

    def change(self, key, body, calibration=None, undo=False):
        with self.journal.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""SELECT p.head,v.parent,v.settings FROM profiles p JOIN profile_versions v
                ON p.id=v.profile_id AND p.head=v.version WHERE p.id=?""", (key,)).fetchone()
            if row is None:
                raise LookupError("找不到该档案。")
            if body.get("parent") != row["head"]:
                raise ValueError("档案已经更新，请重新载入。")
            if undo:
                if row["parent"] is None:
                    raise ValueError("已回到初始设置。")
                db.execute("UPDATE profiles SET head=? WHERE id=?", (row["parent"], key))
                return
            settings = json.loads(row["settings"])
            settings.update({k: body[k] for k in ("wear", "preset", "sensitivity") if k in body})
            settings["wear"] = short_text(settings["wear"], "佩戴配置")
            if not isinstance(settings["preset"], str) or settings["preset"] not in PRESETS:
                raise ValueError("找不到该鼓组。")
            if not finite(settings["sensitivity"], .25, 3):
                raise ValueError("灵敏度范围为 0.25–3。")
            if calibration is not None:
                settings["calibration"] = calibration
            elif body.get("reset_calibration") or settings["wear"] != json.loads(row["settings"])["wear"]:
                settings["calibration"] = None
            if body.get("copy_version") is not None:
                old = db.execute("SELECT settings FROM profile_versions WHERE profile_id=? AND version=?",
                                 (key, body["copy_version"])).fetchone()
                if old is None:
                    raise LookupError("找不到该设置版本。")
                settings = json.loads(old["settings"])
            version = db.execute("SELECT max(version)+1 FROM profile_versions WHERE profile_id=?",
                                 (key,)).fetchone()[0]
            db.execute("INSERT INTO profile_versions VALUES (?,?,?,?,?)",
                       (key, version, row["head"], utc_now(), encode(settings)))
            db.execute("UPDATE profiles SET head=? WHERE id=?", (version, key))

    def snapshot(self, key, guest_preset=None):
        if key is None:
            if guest_preset is not None and (not isinstance(guest_preset, str) or guest_preset not in PRESETS):
                raise ValueError("找不到该鼓组。")
            return {**DEFAULT_SNAPSHOT, "preset": guest_preset or DEFAULT_SETTINGS["preset"]}
        for row in self.list():
            if row["id"] == key:
                return {**DEFAULT_SNAPSHOT, **row["settings"], "profile_id": key,
                        "profile": row["name"], "profile_version": row["head"]}
        raise LookupError("找不到该档案。")


class CalibrationRun:
    def __init__(self, owner, profile_id, kind, now, wear=None):
        self.owner = owner
        self.profile_id = profile_id
        self.kind = kind
        self.wear = wear
        self.started = now
        self.clock = PacketClock()
        self.replay = RhythmReplay(guard=True)
        self.cycles = []

    def push(self, sample, now):
        if now - self.started > 25 or self.clock.accept(sample, now) is None:
            return
        axes = tuple(getattr(sample, key) for key in FLAT_AXES)
        before = self.replay.crossing
        self.replay.push(MotionSample(self.clock.segment, self.clock.elapsed_us / 1e6, axes))
        if self.replay.crossing != before and self.replay.period and self.replay.gyro is not None:
            self.cycles.append((self.replay.gyro, 60 / self.replay.period))

    def result(self):
        if len(self.cycles) < 5:
            raise ValueError("至少需要五个稳定动作周期，请继续跳几次后再结束本组。")
        return {"cycles": len(self.cycles), "gyro": round(median(c[0] for c in self.cycles), 2),
                "spm": round(median(c[1] for c in self.cycles), 1)}


def calibration_result(light, strong):
    if not light or not strong:
        raise ValueError("请分别完成轻挥和重挥校准。")
    difference = abs(light["spm"] - strong["spm"]) / max(light["spm"], strong["spm"])
    if difference > .15:
        raise ValueError("两组跳速相差超过 15%。请以相近速度重测，或使用手动灵敏度。")
    return {"low": light["gyro"], "high": max(light["gyro"], strong["gyro"]),
            "light": light, "strong": strong, "fixed": strong["gyro"] - light["gyro"] < 20,
            "mapping": "gyro-p85-v1"}
