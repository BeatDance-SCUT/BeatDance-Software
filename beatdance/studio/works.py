"""Versioned works, portable symbol packages and deterministic mix edits."""

from base64 import b64decode, b64encode
from binascii import Error as Base64Error
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
from statistics import median
from uuid import uuid4

from ..imu_udp import utc_now
from ..recordings import load_raw_csv
from .continuous import CONTINUOUS_VERSIONS
from .guidance import MODE
from .journal import encode
from .profiles import DEFAULT_SNAPSHOT, PRESETS, finite, preset_beat, short_text
from .rhythm import TAIL, arrange, samples_from_frame
from .running import RUNNING_CANDIDATES
from .sport import SPORTS, sport_id, work_sport

WORK_SCHEMA = """
CREATE TABLE IF NOT EXISTS sound_assets (
    hash TEXT PRIMARY KEY, manifest TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS works (
    id TEXT PRIMARY KEY, title TEXT NOT NULL, created TEXT NOT NULL, updated TEXT NOT NULL,
    head TEXT NOT NULL, source_key TEXT UNIQUE, favorite INTEGER NOT NULL DEFAULT 0,
    archived INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS revisions (
    id TEXT PRIMARY KEY, work_id TEXT NOT NULL REFERENCES works(id) ON DELETE CASCADE,
    parent TEXT REFERENCES revisions(id) ON DELETE CASCADE, created TEXT NOT NULL,
    asset TEXT NOT NULL REFERENCES sound_assets(hash), body TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS revision_work ON revisions(work_id, created);
CREATE TABLE IF NOT EXISTS exports (
    id TEXT PRIMARY KEY, revision TEXT NOT NULL REFERENCES revisions(id) ON DELETE CASCADE,
    format TEXT NOT NULL, size INTEGER NOT NULL, hash TEXT NOT NULL, created TEXT NOT NULL
);
"""

AUDIO_MANIFEST = {
    "id": "beatdance-synth-v1", "render": "Web Audio", "sample_rate": 44100,
    "drums": ["kick", "hat", "rim", "clap", "snare", "wood"],
    "voices": ["melody", "harmony", "bass", "pluck", "grit"],
    "hat_seed": 20261130, "percussion_seed": 20261203, "source": "BeatDance Studio audio.ts",
}
AUDIO_HASH = sha256(encode(AUDIO_MANIFEST).encode()).hexdigest()
DRUMS = set(AUDIO_MANIFEST["drums"])
PITCH = {"melody", "harmony", "bass"}
TRACKS = DRUMS | PITCH
MAX_SECONDS = 601
MAX_PACKAGE = 20_000_000
PORTABLE_FIELDS = {"duration", "song", "beats", "cues", "source", "preset", "markers",
                   "unknown", "decisions", "variant", "algorithm", "sport", "profile", "motion_offset"}


def portable_digest(value):
    def normalized(item):
        if isinstance(item, dict):
            return {key: normalized(val) for key, val in sorted(item.items())}
        if isinstance(item, (tuple, list)):
            return [normalized(val) for val in item]
        if isinstance(item, float) and item.is_integer():
            return int(item)
        return item
    return sha256(encode(normalized(value)).encode("utf-8")).hexdigest()


def checked_object(obj, name):
    if not isinstance(obj, dict) or any(not isinstance(key, str) for key in obj):
        raise ValueError(f"{name}格式无效。")
    return obj


def validate_note(note, pitched=False):
    checked_object(note, "音符")
    track = note.get("track")
    if not isinstance(track, str) or track not in (PITCH if pitched else DRUMS):
        raise ValueError("作品使用了未知轨道。")
    if not finite(note.get("velocity"), 0, 2):
        raise ValueError("音符力度无效。")
    if pitched:
        if (not finite(note.get("midi"), 0, 127) or int(note["midi"]) != note["midi"]
                or not finite(note.get("start_s"), 0, MAX_SECONDS)
                or not finite(note.get("end_s"), note["start_s"], MAX_SECONDS + 2)
                or note.get("voice", track) not in AUDIO_MANIFEST["voices"]):
            raise ValueError("音高或音符时间无效。")
    elif not finite(note.get("offset_beats", 0), 0, 2):
        raise ValueError("鼓点拍内位置无效。")


def validate_content(body):
    checked_object(body, "作品")
    if body.get("sport") is not None:
        sport_id(body["sport"])
    if not finite(body.get("motion_offset", 0), 0, MAX_SECONDS):
        raise ValueError("原始动作片段起点无效。")
    duration = body.get("duration")
    if not finite(duration, .04, MAX_SECONDS):
        raise ValueError("作品时长无效。")
    beats = body.get("beats")
    cues = body.get("cues", [])
    if not isinstance(beats, list) or len(beats) > 5000 or not isinstance(cues, list) or len(cues) > 5000:
        raise ValueError("事件数量或格式无效。")
    last = -1
    for beat in beats:
        checked_object(beat, "节拍")
        if (not finite(beat.get("target_s"), max(0, last), duration)
                or not finite(beat.get("drum_bpm"), 1, 500)
                or not finite(beat.get("brightness"), 0, 1)
                or not finite(beat.get("bar"), 0, 5000)
                or not finite(beat.get("span"), 0, 100_000)
                or not finite(beat.get("beat"), 1, 16)):
            raise ValueError("节拍的时序、速度或音色无效。")
        last = beat["target_s"]
        for key in ("jump_spm", "step_spm", "gyro_dps", "cutoff_s", "cancelled_s"):
            if beat.get(key) is not None and not finite(beat[key], 0, 100_000):
                raise ValueError("节拍参数无效。")
        notes = beat.get("notes")
        if not isinstance(notes, list) or len(notes) > 32:
            raise ValueError("每拍音符格式无效。")
        for note in notes:
            validate_note(note)
        music = beat.get("music")
        if music is not None:
            checked_object(music, "旋律")
            if not isinstance(music.get("notes"), list) or len(music["notes"]) > 64:
                raise ValueError("旋律音符格式无效。")
            if "cutoff_s" in music and not finite(music["cutoff_s"], 0, MAX_SECONDS + 2):
                raise ValueError("旋律收音位置无效。")
            release = checked_object(music.get("release_s", {}), "收音")
            if any(key not in PITCH or not finite(value, 0, 1) for key, value in release.items()):
                raise ValueError("旋律收音长度无效。")
            for note in music["notes"]:
                validate_note(note, pitched=True)
    for cue in cues:
        checked_object(cue, "提示音")
        if not finite(cue.get("at_s"), 0, duration) or cue.get("kind") not in ("pickup", "ending"):
            raise ValueError("提示音时间无效。")
        if cue.get("drum") is not None:
            validate_note(cue["drum"])
        if cue.get("note") is not None:
            validate_note(cue["note"], pitched=True)
        if "cutoff_s" in cue and not finite(cue["cutoff_s"], 0, MAX_SECONDS + 2):
            raise ValueError("提示音收音位置无效。")
    markers = body.get("markers", [])
    if not isinstance(markers, list) or len(markers) > 20_000:
        raise ValueError("作品标记格式无效。")
    for marker in markers:
        checked_object(marker, "标记")
        label = marker.get("label")
        if (not finite(marker.get("at_s"), 0, duration + 1e-6)
                or not isinstance(label, str) or len(label) > 120
                or marker.get("kind") not in ("state", "mark")):
            raise ValueError("作品标记时间或文本无效。")
    if type(body.get("song")) is not bool:
        raise ValueError("旋律开关格式无效。")
    return body


def active_beats(take):
    scheduled = {receipt["seq"] for receipt in take["receipts"] if receipt["kind"] == "scheduled"}
    cutoffs = {receipt["seq"]: receipt for receipt in take["receipts"] if receipt["kind"] == "cutoff"}
    continuous = take.get("snapshot", {}).get("guidance_version") in CONTINUOUS_VERSIONS
    superseded = {event["supersedes"] for event in take["events"] if continuous and "supersedes" in event}
    end = next((event["at_s"] for event in reversed(take["events"])
                if event["kind"] == "transport" and event["reason"] == "end"), float("inf")) if continuous else float("inf")
    planned = [event for event in take["events"] if event["kind"] == "beat" and event["seq"] not in superseded]
    beats = []
    for event in planned:
        receipt = cutoffs.get(event["seq"])
        if event["seq"] not in scheduled or (receipt and receipt.get("cancelled")) or event["beat"]["target_s"] >= end:
            continue
        beat = event["beat"]
        if receipt:
            cutoff = max(beat["target_s"], receipt["at_s"])
            beat = {**beat, "cutoff_s": cutoff}
            if beat.get("music"):
                beat["music"] = {**beat["music"], "cutoff_s": cutoff}
        beats.append(beat)
    reviewed = scheduled | {receipt["seq"] for receipt in take["receipts"] if receipt["kind"] == "missed"}
    return sorted(beats, key=lambda beat: beat["target_s"]), sum(event["seq"] not in reviewed for event in planned)


def summarize(body):
    observed = [b for b in body["beats"] if b.get("cancelled_s") is None]
    cadence_key = "step_spm" if work_sport(body) == "running" else "jump_spm"
    cadences = [b[cadence_key] for b in observed if b.get(cadence_key) is not None]
    bars = {(beat["span"], beat["bar"]) for beat in observed}
    levels = sorted(beat["brightness"] for beat in observed if beat.get("gyro_dps") is not None)
    effective = sum(min(60 / b["drum_bpm"], max(0, body["duration"] - b["target_s"])) for b in observed)
    return {"beats": len(observed), "bars": len(bars), "duration": body["duration"], "effective_s": effective,
            "spm": median(cadences) if cadences else None, "bpm": median([b["drum_bpm"] for b in observed]) if observed else None,
            "tone": [levels[0], levels[-1]] if levels else None}


def mix_content(base, request):
    start, end = request.get("start"), request.get("end")
    duration = base["duration"]
    epsilon = 1e-6
    if not finite(start, 0, duration) or not finite(end, start + .04 - epsilon, duration + epsilon):
        raise ValueError("请检查选段起止时间。")
    end = min(end, duration)
    gains = checked_object(request.get("gains", {}), "轨道增益")
    if any(track not in TRACKS or not finite(value, 0, 2) for track, value in gains.items()):
        raise ValueError("请检查轨道增益。")
    brightness = request.get("tone")
    if brightness is not None and not finite(brightness, 0, 1):
        raise ValueError("请检查固定音色。")
    song = request.get("song", base["song"])
    if type(song) is not bool:
        raise ValueError("请检查旋律开关。")

    def shift_note(note, pitched=False):
        value = deepcopy(note)
        value["velocity"] *= gains.get(value["track"], 1)
        value["velocity"] = min(2, value["velocity"])
        if pitched:
            value["start_s"] = max(0, note["start_s"] - start)
            value["end_s"] = min(end, note["end_s"]) - start
        return value

    def shift_time(event, key):
        if event.get(key) is not None:
            event[key] = max(0, min(end, event[key]) - start)

    output = []
    for beat in base["beats"]:
        time = beat["target_s"]
        if not start <= time < end or beat.get("cancelled_s") is not None:
            continue
        item = deepcopy(beat)
        item["target_s"] -= start
        item["cutoff_s"] = min(end, beat.get("cutoff_s", end) if beat.get("cutoff_s") is not None else end) - start
        item["notes"] = [shift_note(note) for note in beat["notes"]
                         if time + note.get("offset_beats", 0) * 60 / beat["drum_bpm"] < end]
        if brightness is not None:
            item["brightness"] = brightness
        if music := item.get("music"):
            music["cutoff_s"] = min(end, music.get("cutoff_s", end)) - start
            music["cutoff_s"] = max(0, music["cutoff_s"])
            music["notes"] = [shift_note(note, True) for note in music["notes"] if start <= note["start_s"] < end]
        output.append(item)
    cues = []
    for cue in base.get("cues", []):
        if start <= cue["at_s"] < end:
            item = deepcopy(cue)
            item["at_s"] -= start
            shift_time(item, "cutoff_s")
            shift_time(item, "cancelled_s")
            if item.get("note"):
                item["note"] = shift_note(item["note"], True)
            if item.get("drum"):
                item["drum"] = shift_note(item["drum"])
            cues.append(item)
    markers = [{**mark, "at_s": mark["at_s"] - start} for mark in base.get("markers", [])
               if start <= mark["at_s"] < end]
    decisions = {"start": start, "end": end, "gains": gains, "tone": brightness, "song": song}
    return validate_content({**base, "beats": output, "cues": cues, "song": song, "duration": end - start,
                             "markers": markers, "decisions": decisions,
                             "motion_offset": base.get("motion_offset", 0) + start})


class Works:
    def __init__(self, journal, materials):
        self.journal = journal
        self.materials = materials
        self.records = None
        self.raw = journal.home / "raw"
        self.exports = journal.home / "exports"
        self.raw.mkdir(exist_ok=True)
        self.exports.mkdir(exist_ok=True)
        with journal.connect() as db:
            db.executescript(WORK_SCHEMA)
            db.execute("INSERT OR IGNORE INTO sound_assets VALUES (?,?)", (AUDIO_HASH, encode(AUDIO_MANIFEST)))

    def list(self):
        with self.journal.connect() as db:
            rows = db.execute("""SELECT w.*,r.body FROM works w JOIN revisions r ON r.id=w.head
                                 ORDER BY w.favorite DESC,w.updated DESC""")
            result = []
            for row in rows:
                entry = dict(row)
                body = json.loads(entry.pop("body"))
                result.append({**entry, "summary": summarize(body), "source": body.get("source"),
                               "profile": body.get("profile"), "preset": body.get("preset"),
                               "unknown": body.get("unknown", 0), "sport": work_sport(body)})
        return result

    def get(self, key, revision=None):
        with self.journal.connect() as db:
            work = db.execute("SELECT * FROM works WHERE id=?", (key,)).fetchone()
            if work is None:
                raise LookupError("找不到该作品。")
            revisions = [dict(row) for row in db.execute(
                "SELECT id,parent,created FROM revisions WHERE work_id=? ORDER BY created DESC", (key,))]
            row = db.execute("SELECT * FROM revisions WHERE id=? AND work_id=?",
                             (revision or work["head"], key)).fetchone()
            if row is None:
                raise LookupError("找不到该版本。")
            exports = [dict(x) for x in db.execute(
                "SELECT id,format,size,hash,created FROM exports WHERE revision=? ORDER BY created DESC", (row["id"],))]
        body = json.loads(row["body"])
        return {**dict(work), "revisions": revisions, "revision": row["id"], "exports": exports,
                "body": {**body, "sport": work_sport(body)}}

    def create(self, title, body, source_key=None):
        title = short_text(title, "作品名", 100)
        content = encode(validate_content(body))
        key, revision, now = uuid4().hex, uuid4().hex, utc_now()
        with self.journal.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if source_key:
                existing = db.execute("SELECT id FROM works WHERE source_key=?", (source_key,)).fetchone()
                if existing:
                    return existing["id"]
            db.execute("""INSERT INTO works (id,title,created,updated,head,source_key) VALUES (?,?,?,?,?,?)""",
                       (key, title, now, now, revision, source_key))
            db.execute("INSERT INTO revisions VALUES (?,?,?,?,?,?)", (revision, key, None, now, AUDIO_HASH, content))
        return key

    def change(self, key, data):
        label = data.get("title")
        if label is not None:
            label = short_text(label, "作品名", 100)
        favorite, archived = (data.get(name) for name in ("favorite", "archived"))
        if any(value is not None and type(value) is not bool for value in (favorite, archived)):
            raise ValueError("作品状态无效。")
        with self.journal.connect() as db:
            updated = db.execute("""UPDATE works SET title=coalesce(?,title),favorite=coalesce(?,favorite),
                archived=coalesce(?,archived),updated=? WHERE id=?""", (label, favorite, archived, utc_now(), key))
            if not updated.rowcount:
                raise LookupError("找不到该作品。")

    def revise(self, key, parent, body, base=None):
        base = base or parent
        if base != parent:
            body = {**body, "derived_from": base}
        content = encode(validate_content(body))
        now, revision = utc_now(), uuid4().hex
        with self.journal.connect() as db:
            updated = db.execute("UPDATE works SET head=?,updated=? WHERE id=? AND head=?", (revision, now, key, parent))
            if not updated.rowcount:
                raise ValueError("作品已在另一页更新，请重新打开后保存。")
            db.execute("INSERT INTO revisions VALUES (?,?,?,?,?,?)", (revision, key, parent, now, AUDIO_HASH, content))
        return revision

    def from_take(self, take_id):
        take = self.journal.take(take_id)
        if take["status"] == "recording":
            raise ValueError("演奏结束后才能保存作品。")
        beats, unknown = active_beats(take)
        snapshot = take["snapshot"]
        profile = {key: value for key, value in snapshot.items() if key not in {"account_id", "prior_baseline"}}
        sport = snapshot.get("sport") or work_sport({"beats": beats})
        guide = snapshot.get("guidance_version")
        body = {"beats": beats, "cues": [], "duration": max(.05, take["duration"]), "song": sport == "running" or bool(guide),
                "sport": sport, "algorithm": guide or ("live-running-v1" if sport == "running" else "live-loss-longer-v1"),
                "source": "恢复草稿" if take["status"] == "recoverable" else "现场版",
                "unknown": unknown, "preset": snapshot.get("preset"), "profile": profile,
                "capture": take["capture"] or None, "markers": [
                    {"at_s": event["at_s"], "label": event.get("label") or event.get("reason")
                     or event.get("guidance", {}).get("reason", ""),
                     "kind": "state" if event["kind"] == "guidance" else event["kind"]}
                    for event in take["events"] if event["kind"] in ("state", "mark", "guidance")
                ]}
        name = SPORTS.get(sport, {}).get("name", "运动待分类") + "演奏 " + take["started"][:10]
        return self.create(name, body, "take:" + take_id)

    def from_material(self, key, algorithm, variant, song, profile=None):
        if variant not in ("motion", "fixed-tempo", "fixed-tone", MODE) or type(song) is not bool:
            raise ValueError("试听版本无效。")
        result = self.materials.composition(key, algorithm)
        beats = result["variants"].get(variant)
        if beats is None:
            raise ValueError("该素材没有此试听版本。")
        source_hash = result.get("raw_sha256")
        if result["material"]["mode"] == "running" and profile:
            profile = {**profile, "calibration": None, "wear": "右腕 · 跑步预设"}
        body = {"beats": beats, "cues": result.get("cues", {}).get(variant, []),
                "duration": result["duration_s"], "song": song, "profile": profile, "preset": result["preset"],
                "sport": result["material"]["mode"],
                "source": result["material"]["source"], "capture": key if source_hash else None, "raw_hash": source_hash,
                "markers": [{"at_s": item["at_s"], "label": item["reason"], "kind": "state"}
                            for item in result.get("states", [])], "variant": variant, "algorithm": algorithm}
        if result.get("guidance"):
            guide = result["guidance"]
            body["decisions"] = {"guidance_version": guide["version"], "parameters": guide["parameters"],
                                 "initial": guide["initial"], "changes": guide["decisions"]}
        fingerprint = portable_digest([key, algorithm, variant, song, source_hash or result.get("fixture_version"),
                                       profile and profile["profile_id"]])
        return self.create(result["material"]["title"], body, "material:" + fingerprint)

    def raw_bytes(self, body):
        capture = body.get("capture")
        raw_hash = body.get("raw_hash")
        if capture:
            path = self.materials.store.capture_path(capture) / "imu_raw.csv"
            return path.read_bytes()
        if raw_hash:
            return (self.raw / (raw_hash + ".csv")).read_bytes()
        raise ValueError("此版本没有关联的原始动作。")

    def rearrange(self, work, data):
        preset = data.get("preset")
        body = work["body"]
        sport = sport_id(work_sport(body))
        choices = RUNNING_CANDIDATES if sport == "running" else PRESETS
        if not isinstance(preset, str) or preset not in choices:
            raise ValueError("请选择与运动类型一致的编曲。")
        raw = self.raw_bytes(body)
        frame = load_raw_csv(BytesIO(raw))
        if sport == "running":
            _, algorithm = RUNNING_CANDIDATES[preset]
            result = algorithm(samples_from_frame(frame))
            return {**body, "source": "动作重编", "preset": preset, "algorithm": preset, "song": True,
                    "beats": result["variants"]["motion"], "cues": [], "unknown": 0,
                    "duration": result["duration_s"], "motion_offset": 0, "decisions": {"preset": preset},
                    "markers": [{"at_s": item["at_s"], "label": item["reason"], "kind": "state"}
                                for item in result["states"]]}
        snapshot = {**DEFAULT_SNAPSHOT, **(body.get("profile") or {}), "preset": preset}
        result = arrange(samples_from_frame(frame), guard=True)
        notes = []
        index, span, target, bar = 0, None, None, 0
        for beat in result["variants"]["motion"]:
            if beat["span"] != span or target is not None and beat["target_s"] - target > 1.4:
                span, index = beat["span"], 0
            target = beat["target_s"]
            if beat.get("cancelled_s") is None:
                styled = preset_beat(snapshot, beat, index)
                index += 1
                if styled:
                    bar += styled["beat"] == 1
                    notes.append({**styled, "bar": bar})
        return {**body, "source": "动作重编", "preset": preset, "song": False, "beats": notes, "cues": [],
                "unknown": 0, "duration": result["duration_s"], "motion_offset": 0, "decisions": {"preset": preset},
                "markers": [{"at_s": item["at_s"], "label": item["reason"], "kind": "state"}
                            for item in result["states"]]}

    def package(self, work, with_raw):
        content = {key: value for key, value in work["body"].items() if key in PORTABLE_FIELDS}
        content["sport"] = work_sport(work["body"])
        profile = work["body"].get("profile") or {}
        content["profile"] = {k: profile[k] for k in ("calibration", "sensitivity", "preset", "sound_version") if k in profile}
        content["markers"] = [mark for mark in content.get("markers", []) if mark["kind"] == "state"]
        package = {"schema_version": 1, "format": "beatdance-work", "title": work["title"],
                   "asset": {"sha256": AUDIO_HASH, "manifest": AUDIO_MANIFEST}, "content": content}
        if with_raw:
            data = self.raw_bytes(work["body"])
            if len(data) > 12_000_000:
                raise ValueError("原始记录太大，无法附在作品包内。")
            package["raw"] = {"sha256": sha256(data).hexdigest(), "csv_base64": b64encode(data).decode("ascii")}
            if self.records and (source := self.records.reference(work["body"].get("capture"))):
                package["raw"].update({key: source[key] for key in ("started", "wear", "origin")})
        return {**package, "checksum": portable_digest(package)}

    def import_package(self, package):
        checked_object(package, "作品包")
        if package.get("schema_version") != 1 or package.get("format") != "beatdance-work":
            raise ValueError("作品包版本不受支持。")
        checksum = package.get("checksum")
        unsigned = {key: value for key, value in package.items() if key != "checksum"}
        legacy = sha256(encode(unsigned).encode("utf-8")).hexdigest()
        if portable_digest(unsigned) != checksum and legacy != checksum:
            raise ValueError("作品包校验失败。")
        asset = checked_object(package.get("asset"), "音源")
        if asset.get("sha256") != AUDIO_HASH or asset.get("manifest") != AUDIO_MANIFEST:
            raise ValueError("此设备缺少作品使用的音源版本。")
        original = validate_content(package.get("content"))
        content = {key: value for key, value in original.items() if key in PORTABLE_FIELDS}
        content["sport"] = work_sport(content)
        data = package.get("raw")
        if data is not None:
            checked_object(data, "原始记录")
            encoded = data.get("csv_base64")
            try:
                if not isinstance(encoded, str):
                    raise ValueError
                raw = b64decode(encoded, validate=True)
            except (Base64Error, ValueError) as error:
                raise ValueError("原始记录编码无效。") from error
            raw_hash = sha256(raw).hexdigest()
            if len(raw) > 12_000_000 or data.get("sha256") != raw_hash:
                raise ValueError("原始记录大小或校验值无效。")
            load_raw_csv(BytesIO(raw))
            path = self.raw / (raw_hash + ".csv")
            if not path.exists():
                self.atomic_bytes(path, raw)
            content["raw_hash"] = raw_hash
            if self.records and content["sport"] and data.get("origin") != "synthetic":
                content["capture"] = self.records.import_csv(raw, content["sport"], data.get("started"),
                                                             data.get("wear"))["capture"]
        # Portable settings can drive sound, but cannot assign a person on this PC.
        profile = checked_object(content.get("profile") or {}, "音色参数")
        content["profile"] = {key: profile[key] for key in ("calibration", "sensitivity") if key in profile}
        title = short_text(package.get("title"), "作品名", 100)
        return self.create(title, content, "package:" + checksum)

    @staticmethod
    def atomic_bytes(path, data):
        temporary = path.with_name("." + uuid4().hex + ".tmp")
        try:
            temporary.write_bytes(data)
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)

    def export(self, key, revision, export_id, kind, data):
        checksum = sha256(data).hexdigest()
        with self.journal.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT id FROM revisions WHERE id=? AND work_id=?", (revision, key)).fetchone()
            if row is None:
                raise LookupError("找不到该导出的来源版本。")
            previous = db.execute("SELECT * FROM exports WHERE id=?", (export_id,)).fetchone()
            if previous:
                if (previous["revision"], previous["format"], previous["hash"]) != (revision, kind, checksum):
                    raise ValueError("该导出任务已被另一份文件使用。")
                return dict(previous)
            path = self.exports / f"{export_id}.{kind}"
            self.atomic_bytes(path, data)
            try:
                now = utc_now()
                db.execute("INSERT INTO exports VALUES (?,?,?,?,?,?)",
                           (export_id, revision, kind, len(data), checksum, now))
                db.commit()
            except BaseException:
                path.unlink(missing_ok=True)
                raise
        return {"id": export_id, "revision": revision, "format": kind, "hash": checksum, "size": len(data), "created": now}

    def exported(self, key):
        with self.journal.connect() as db:
            row = db.execute("SELECT * FROM exports WHERE id=?", (key,)).fetchone()
        if row is None:
            raise LookupError("找不到此导出文件。")
        return dict(row), self.exports / f'{key}.{row["format"]}'
