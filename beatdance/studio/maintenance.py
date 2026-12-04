"""Consistent local backups, staged restoration and generated file management."""

from contextlib import closing
from hashlib import file_digest
import json
from pathlib import Path, PurePosixPath
import re
from shutil import copyfile, copyfileobj, disk_usage
import sqlite3
from tempfile import TemporaryDirectory
from uuid import uuid4
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile

from ..imu_udp import utc_now
from .journal import JOURNAL_VERSION, encode

BACKUP_MAX = 350_000_000
MANIFEST_MAX = 4_000_000
NAME = re.compile(
    r"studio\.sqlite3|exports/[0-9a-f]{32}\.(?:wav|mid|json)|raw/[0-9a-f]{64}\.csv|"
    r"recordings/\d{4}-\d\d-\d\d/[A-Za-z0-9_-]{1,80}/[A-Za-z0-9_-]{1,80}\.[A-Za-z0-9]{1,10}"
)


def digest_file(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def sqlite_copy(source, destination):
    with closing(sqlite3.connect(source)) as origin, closing(sqlite3.connect(destination)) as target:
        origin.backup(target)


def verify_database(path):
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if not 1 <= version <= JOURNAL_VERSION:
            raise ValueError("数据库版本不兼容。")
        if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("备份数据库完整性检查失败。")
        if db.execute("PRAGMA foreign_key_check").fetchone():
            raise ValueError("备份数据库含断开的版本引用。")
        if not db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='takes'").fetchone():
            raise ValueError("备份缺少演奏索引。")


def unpack_backup(source, target, *, personal=False):
    try:
        with ZipFile(source) as archive:
            entries = archive.infolist()
            by_name = {entry.filename: entry for entry in entries}
            if len(entries) != len(by_name) or len(entries) > 20_000:
                raise ValueError("备份条目重复或过多。")
            manifest_entry = by_name.pop("manifest.json", None)
            if manifest_entry is None or manifest_entry.file_size > MANIFEST_MAX:
                raise ValueError("备份清单缺失或过大。")
            manifest = json.loads(archive.read(manifest_entry))
            kind = "beatdance-personal" if personal else "beatdance-backup"
            if not isinstance(manifest, dict) or manifest.get("format") != kind or manifest.get("version") != 1:
                raise ValueError("备份格式不受支持。")
            files = manifest.get("files")
            if (not isinstance(files, dict) or set(files) != set(by_name) or "studio.sqlite3" not in by_name
                    or sum(entry.file_size for entry in by_name.values()) > BACKUP_MAX):
                raise ValueError("备份内容与清单不一致或超出容量。")
            for name, entry in by_name.items():
                if NAME.fullmatch(name) is None:
                    raise ValueError("备份包含无效路径。")
                path = target.joinpath(*PurePosixPath(name).parts)
                path.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(entry) as incoming, path.open("xb") as outgoing:
                    copyfileobj(incoming, outgoing)
                if files[name] != digest_file(path):
                    raise ValueError("备份文件校验失败。")
        verify_database(target / "studio.sqlite3")
        return manifest
    except (BadZipFile, KeyError, UnicodeDecodeError, sqlite3.DatabaseError) as error:
        raise ValueError("无法读取备份清单或数据库。") from error


def recover_before_start(home, recordings):
    home, recordings = Path(home), Path(recordings)
    pending = home / "pending-restore.zip"
    if not pending.exists():
        return None
    try:
        with TemporaryDirectory(dir=home, prefix="restore-") as temporary:
            folder = Path(temporary)
            manifest = unpack_backup(pending, folder)
            targets = []
            db = home / "studio.sqlite3"
            for name in manifest["files"]:
                if name == "studio.sqlite3":
                    continue
                src = folder.joinpath(*PurePosixPath(name).parts)
                dst = recordings.joinpath(*src.relative_to(folder / "recordings").parts) if name.startswith("recordings/") else home / name
                if dst.exists():
                    if digest_file(dst) == manifest["files"][name]:
                        continue
                    raise ValueError("还原有同名文件冲突，请使用空白工作区。")
                targets.append((src, dst))
            replace_database = True
            if db.exists():
                with closing(sqlite3.connect(db)) as current:
                    busy = current.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
                    if busy:
                        raise ValueError("作品库仍在使用，请关闭其他进程再还原。")
                replace_database = digest_file(db) != manifest["files"]["studio.sqlite3"]
                if replace_database:
                    rollback = folder / "rollback.sqlite3"
                    sqlite_copy(db, rollback)
                    rollback.replace(home / "pre-restore.sqlite3")
            for src, dst in targets:
                dst.parent.mkdir(parents=True, exist_ok=True)
                # Keep database installation last. Existing files are left intact.
                temporary_file = dst.with_name("." + uuid4().hex + ".tmp")
                try:
                    copyfile(src, temporary_file)
                    temporary_file.replace(dst)
                finally:
                    temporary_file.unlink(missing_ok=True)
            if replace_database:
                (folder / "studio.sqlite3").replace(db)
            pending.unlink()
        return "备份已还原。上一次数据库保存在 pre-restore.sqlite3。"
    except (ValueError, OSError, sqlite3.Error) as error:
        return "待还原备份未应用：" + str(error)


class Maintenance:
    def __init__(self, journal, works, recordings, restore_result=None):
        self.journal = journal
        self.works = works
        self.recordings = recordings
        self.restore_result = restore_result

    def capture_files(self, key):
        path = self.works.materials.store.capture_path(key)
        for file in path.glob("*"):
            name = "recordings/" + key + "/" + file.name
            if file.is_file() and not file.is_symlink() and NAME.fullmatch(name):
                yield name, file

    def backup(self, target, include_raw, *, personal=False):
        with TemporaryDirectory(dir=self.journal.home, prefix="backup-") as working:
            db = Path(working) / "studio.sqlite3"
            sqlite_copy(self.journal.path, db)
            files = {"studio.sqlite3": db}
            with closing(sqlite3.connect(db)) as snapshot, snapshot:
                captures, raw_hashes = set(), set()
                if include_raw:
                    captures.update(row[0] for row in snapshot.execute("SELECT capture FROM takes") if row[0])
                    captures.update(item["key"] for item in self.works.materials.captures())
                    captures.update(path.parent.relative_to(self.recordings).as_posix()
                                    for path in self.recordings.glob("*/*/*")
                                    if path.is_file() and NAME.fullmatch("recordings/" + path.relative_to(self.recordings).as_posix()))
                    for path in self.works.raw.glob("*.csv"):
                        if NAME.fullmatch("raw/" + path.name):
                            raw_hashes.add(path.stem)
                else:
                    snapshot.execute("UPDATE takes SET capture=''")
                for key, raw in list(snapshot.execute("SELECT id,body FROM revisions")):
                    body = json.loads(raw)
                    if include_raw:
                        if body.get("capture"):
                            captures.add(body["capture"])
                        if body.get("raw_hash"):
                            raw_hashes.add(body["raw_hash"])
                    else:
                        body.pop("capture", None)
                        body.pop("raw_hash", None)
                        snapshot.execute("UPDATE revisions SET body=? WHERE id=?", (encode(body), key))
                for key, kind in list(snapshot.execute("SELECT id,format FROM exports")):
                    # Old exported packages can contain an explicit attachment.
                    path = self.works.exports / f"{key}.{kind}"
                    if path.is_file() and (kind != "json" or include_raw):
                        files["exports/" + path.name] = path
                    else:
                        snapshot.execute("DELETE FROM exports WHERE id=?", (key,))
                if include_raw and not personal:
                    for path in self.works.exports.glob("*"):
                        if path.is_file() and NAME.fullmatch("exports/" + path.name):
                            files["exports/" + path.name] = path
                for key in captures:
                    files.update(self.capture_files(key))
                for fingerprint in raw_hashes:
                    path = self.works.raw / (fingerprint + ".csv")
                    if path.is_file():
                        files["raw/" + path.name] = path
            if any(NAME.fullmatch(key) is None for key in files):
                raise ValueError("包含不受支持的备份文件名。")
            if sum(path.stat().st_size for path in files.values()) > BACKUP_MAX:
                raise ValueError("备份超过 350 MB，请先清理导出文件或取消附带原始数据。")
            with ZipFile(target, "w", compression=ZIP_DEFLATED, compresslevel=5) as archive:
                manifest = {"format": "beatdance-personal" if personal else "beatdance-backup", "version": 1, "created": utc_now(),
                            "include_raw": include_raw, "files": {}}
                for name, path in files.items():
                    archive.write(path, name)
                    manifest["files"][name] = digest_file(path)
                archive.writestr("manifest.json", encode(manifest))

    def stage(self, archive):
        with TemporaryDirectory(dir=self.journal.home, prefix="verify-") as target:
            manifest = unpack_backup(archive, Path(target))
        archive.replace(self.journal.home / "pending-restore.zip")
        return {"files": len(manifest["files"]), "include_raw": manifest["include_raw"],
                "created": manifest["created"]}

    def storage(self):
        with self.journal.connect() as db:
            exports = [dict(row) for row in db.execute("""SELECT e.id,e.format,e.size,e.created,w.title
                FROM exports e JOIN revisions r ON r.id=e.revision JOIN works w ON w.id=r.work_id
                ORDER BY e.created DESC""")]
            counts = {name: db.execute(f"SELECT count(*) FROM {name}").fetchone()[0]
                      for name in ("takes", "works", "profiles", "revisions")}
        raw_bytes = sum(file.stat().st_size for file in self.works.raw.glob("*.csv") if file.is_file())
        capture_bytes = sum(file.stat().st_size for file in self.recordings.glob("*/*/imu_raw.csv") if file.is_file())
        database_bytes = sum(file.stat().st_size for file in self.journal.home.glob("studio.sqlite3*"))
        return {"counts": counts, "exports": exports, "raw_bytes": raw_bytes + capture_bytes,
                "database_bytes": database_bytes, "free_bytes": disk_usage(self.journal.home).free,
                "restore_pending": (self.journal.home / "pending-restore.zip").exists(),
                "restore_result": self.restore_result}

    def clear_export(self, key):
        export, file = self.works.exported(key)
        with self.journal.connect() as db:
            db.execute("DELETE FROM exports WHERE id=?", (export["id"],))
        file.unlink(missing_ok=True)

    def clear_archived(self, key):
        with self.journal.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT archived FROM works WHERE id=?", (key,)).fetchone()
            if row is None or not row["archived"]:
                raise ValueError("仅可清理已明确归档的作品。")
            files = [self.works.exports / f"{item['id']}.{item['format']}" for item in db.execute(
                "SELECT e.id,e.format FROM exports e JOIN revisions r ON r.id=e.revision WHERE r.work_id=?", (key,))]
            db.execute("DELETE FROM works WHERE id=?", (key,))
        for file in files:
            file.unlink(missing_ok=True)
