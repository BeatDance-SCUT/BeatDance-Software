"""Validate a personal backup and merge it into one workspace."""

from contextlib import closing
import json
import re
from shutil import copyfile
import sqlite3
from tempfile import TemporaryDirectory
from uuid import uuid4

from .journal import encode
from .maintenance import NAME, digest_file, unpack_backup
from .works import validate_content

OBJECT_ID = re.compile(r"[0-9a-f]{32}")
RAW_ID = re.compile(r"[0-9a-f]{64}")


def checked_id(value, pattern=OBJECT_ID):
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise ValueError("备份包含无效的对象标识。")
    return value


def insert(db, table, row):
    db.execute(f"INSERT INTO {table} VALUES ({','.join('?' for _ in row)})", tuple(row))


def read_rows(db, table, columns):
    if not db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?", (table,)).fetchone():
        return []
    return [dict(row) for row in db.execute(f"SELECT {columns} FROM {table}")]


class PersonalImport:
    def __init__(self, space, folder, names):
        self.space, self.folder, self.names = space, folder, names
        self.new_files = []

    def copy(self, name, path):
        if name not in self.names:
            return False
        source = self.folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            if digest_file(path) != self.names[name]:
                raise ValueError("文件校验值冲突。")
            return True
        temp = path.with_name("." + uuid4().hex + ".tmp")
        try:
            copyfile(source, temp)
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)
        self.new_files.append(path)
        return True

    def merge(self, db, old):
        maps = {}
        columns = {
            "takes": "id,started,status,duration,snapshot,capture",
            "profiles": "id,name,head",
            "works": "id,title,created,updated,head,source_key,favorite,archived",
            "revisions": "id,work_id,parent,created,asset,body",
            "exports": "id,revision,format,size,hash,created",
        }
        rows = {name: read_rows(old, name, cols) for name, cols in columns.items()}
        record_cols = "id,capture,take_id,source_key,started,sport,wear,origin,stamp,deleted"
        if old.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='motion_records'").fetchone():
            available = {col["name"] for col in old.execute("PRAGMA table_info(motion_records)")}
            if "include_in_baseline" in available:
                record_cols += ",include_in_baseline"
        rows["motion_records"] = read_rows(old, "motion_records", record_cols)
        for name in rows:
            maps[name] = {checked_id(row["id"]): uuid4().hex for row in rows[name]}
        profiles, takes, works, revisions, exports, records = (maps[name] for name in (
            "profiles", "takes", "works", "revisions", "exports", "motion_records"))
        captures = {}
        new_capture = set()
        attachments = {}
        for name in self.names:
            if name.startswith("recordings/"):
                key, filename = name.removeprefix("recordings/").rsplit("/", 1)
                attachments.setdefault(key, []).append((name, filename))

        def capture(value):
            if not value:
                return value
            if not isinstance(value, str) or not NAME.fullmatch(f"recordings/{value}/session.json"):
                raise ValueError("备份包含无效的采集引用。")
            if value in captures:
                return captures[value]
            archive_raw = f"recordings/{value}/imu_raw.csv"
            source_key = self.names.get(archive_raw)
            existing = None
            if source_key:
                existing = db.execute("SELECT capture FROM motion_records WHERE source_key=?", (source_key,)).fetchone()
                path = self.space.materials.store.capture_path(value) / "imu_raw.csv"
                if not existing and path.is_file() and digest_file(path) == source_key:
                    existing = {"capture": value}
            if existing:
                captures[value] = existing["capture"]
                return captures[value]
            key = value.split("/")[0] + "/" + uuid4().hex
            captures[value] = key
            new_capture.add(key)
            path = self.space.materials.store.capture_path(key)
            for name, filename in attachments.get(value, []):
                if filename == "session.json":
                    meta = json.loads((self.folder / name).read_bytes())
                    meta.pop("account", None)
                    meta.pop("account_id", None)
                    meta["capture_id"] = path.name
                    if meta.get("status") == "recording":
                        meta["status"] = "recovered"
                    if meta.get("studio_import"):
                        meta["studio_import"] = source_key
                    path.mkdir(parents=True, exist_ok=True)
                    target = path / filename
                    self.space.works.atomic_bytes(target, encode(meta).encode())
                    self.new_files.append(target)
                else:
                    self.copy(name, path / filename)
            return key

        def snapshot(data):
            settings = json.loads(data) if isinstance(data, str) else data
            if not isinstance(settings, dict):
                raise ValueError("档案快照无效。")
            if settings.get("profile_id"):
                settings["profile_id"] = profiles.get(settings["profile_id"])
            settings.pop("account_id", None)
            return settings

        for row in rows["profiles"]:
            name = row["name"]
            candidate = name
            serial = 2
            while db.execute("SELECT 1 FROM profiles WHERE name=?", (candidate,)).fetchone():
                candidate = f"{name[:40]} ({serial})"
                serial += 1
            insert(db, "profiles", (profiles[row["id"]], candidate, row["head"]))
        for row in read_rows(old, "profile_versions", "profile_id,version,parent,created,settings"):
            insert(db, "profile_versions", (profiles[row["profile_id"]], row["version"], row["parent"],
                                           row["created"], row["settings"]))
        reused = set()
        for row in rows["takes"]:
            key = capture(row["capture"])
            if key and key not in new_capture:
                existing = db.execute("SELECT id FROM takes WHERE capture=? LIMIT 1", (key,)).fetchone()
                if existing:
                    takes[row["id"]] = existing["id"]
                    reused.add(row["id"])
                    continue
            status = "recoverable" if row["status"] == "recording" else row["status"]
            insert(db, "takes", (takes[row["id"]], row["started"], status, row["duration"],
                                 encode(snapshot(row["snapshot"])), key))
        for table, cols in (("take_events", "take_id,seq,kind,at_s,payload"), ("receipts", "take_id,seq,kind,payload")):
            for row in read_rows(old, table, cols):
                if row["take_id"] in reused:
                    continue
                row["take_id"] = takes[row["take_id"]]
                data = json.loads(row["payload"])
                if "performance_id" in data:
                    data["performance_id"] = row["take_id"]
                row["payload"] = encode(data)
                insert(db, table, row.values())
        for row in read_rows(old, "sound_assets", "hash,manifest"):
            db.execute("INSERT OR IGNORE INTO sound_assets VALUES (?,?)", tuple(row.values()))
        old_revisions = {row["id"]: row for row in rows["revisions"]}
        for row in rows["works"]:
            head = old_revisions[row["head"]]
            if head["work_id"] != row["id"]:
                raise ValueError("作品的当前版本引用无效。")
            source = row["source_key"] or ""
            source = "take:" + takes[source[5:]] if source.startswith("take:") and source[5:] in takes else None
            if source and db.execute("SELECT 1 FROM works WHERE source_key=?", (source,)).fetchone():
                source = None
            insert(db, "works", (works[row["id"]], row["title"], row["created"], row["updated"],
                                 revisions[row["head"]], source, row["favorite"], row["archived"]))
        for row in rows["revisions"]:
            parent = row["parent"]
            if parent and old_revisions[parent]["work_id"] != row["work_id"]:
                raise ValueError("作品版本引用了另一作品。")
            body = validate_content(json.loads(row["body"]))
            if body.get("capture"):
                body["capture"] = capture(body["capture"])
            if body.get("raw_hash"):
                raw = checked_id(body["raw_hash"], RAW_ID) + ".csv"
                if not self.copy("raw/" + raw, self.space.works.raw / raw):
                    body.pop("raw_hash")
            if body.get("profile"):
                body["profile"] = snapshot(body["profile"])
            if body.get("derived_from"):
                body["derived_from"] = revisions.get(body["derived_from"])
            body.pop("account_id", None)
            insert(db, "revisions", (revisions[row["id"]], works[row["work_id"]], revisions.get(parent),
                                     row["created"], row["asset"], encode(body)))
        for row in rows["exports"]:
            ext = row["format"]
            if ext not in {"mid", "wav", "json"}:
                raise ValueError("备份包含无效的导出格式。")
            old_name = f'exports/{row["id"]}.{ext}'
            name = f'{exports[row["id"]]}.{ext}'
            if self.names.get(old_name) != row["hash"]:
                raise ValueError("备份的导出文件与版本记录不一致。")
            self.copy(old_name, self.space.works.exports / name)
            insert(db, "exports", (exports[row["id"]], revisions[row["revision"]], ext,
                                   row["size"], row["hash"], row["created"]))
        for key in attachments:
            capture(key)
        for row in rows["motion_records"]:
            key = capture(row["capture"])
            if key and key not in new_capture:
                continue
            name = f'recordings/{row["capture"]}/imu_raw.csv'
            source = self.names.get(name) if row["source_key"] else None
            if source and db.execute("SELECT 1 FROM motion_records WHERE source_key=?", (source,)).fetchone():
                source = None
            insert(db, "motion_records", (records[row["id"]], key, takes.get(row["take_id"]), source, row["started"],
                                          row["sport"], row["wear"], row["origin"], "", row["deleted"],
                                          int(bool(row.get("include_in_baseline", 1)))))
        return {name: len(items) for name, items in rows.items()}


def restore_personal(space, source):
    fingerprint = digest_file(source)
    with TemporaryDirectory(dir=space.journal.home, prefix="verify-personal-") as folder:
        folder = space.journal.home / folder
        manifest = unpack_backup(source, folder, personal=True)
        incoming = PersonalImport(space, folder, manifest["files"])
        try:
            with closing(sqlite3.connect(folder / "studio.sqlite3")) as old, space.journal.connect() as db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("PRAGMA defer_foreign_keys=ON")
                db.execute("CREATE TABLE IF NOT EXISTS restored_packages (sha256 TEXT PRIMARY KEY)")
                if db.execute("SELECT 1 FROM restored_packages WHERE sha256=?", (fingerprint,)).fetchone():
                    return {"already_imported": True, "files": len(incoming.names)}
                old.row_factory = sqlite3.Row
                old.execute("PRAGMA trusted_schema=OFF")
                counts = incoming.merge(db, old)
                db.execute("INSERT INTO restored_packages VALUES (?)", (fingerprint,))
        except (KeyError, TypeError, ValueError, OSError, sqlite3.Error) as error:
            for path in reversed(incoming.new_files):
                path.unlink(missing_ok=True)
            raise ValueError("无法合并个人备份，原有工作区已保留。") from error
    return {"files": len(incoming.names), "counts": counts}
