"""Offline whole-library backups and resumable installation of validated files."""

from contextlib import closing
import json
from pathlib import Path
import re
from shutil import copyfile, copyfileobj
import sqlite3
from tempfile import TemporaryDirectory
from uuid import uuid4
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile

from ..imu_udp import utc_now
from .accounts import ADMIN
from .journal import encode
from .maintenance import BACKUP_MAX, NAME, digest_file, sqlite_copy, unpack_backup

FULL_LIMIT = 2_000_000_000
WORKSPACE = re.compile(r"([0-9a-f]{32})\.zip")
WORKSPACE_FILE = re.compile(r"([0-9a-f]{32})/(.+)")
TABLES = ("profiles", "profile_versions", "takes", "take_events", "receipts", "works", "revisions", "exports")


def atomic_copy(source, destination):
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name("." + uuid4().hex + ".tmp")
    try:
        copyfile(source, temporary)
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)


def write_json(path, value):
    temp = path.with_suffix(".tmp")
    temp.write_text(encode(value), encoding="utf-8")
    temp.replace(path)


def workspace_files(home, recordings):
    for folder, base, glob in (("recordings", recordings, "*/*/*"),
                               ("exports", home / "exports", "*"), ("raw", home / "raw", "*")):
        for file in base.glob(glob):
            name = folder + "/" + file.relative_to(base).as_posix()
            if file.is_file() and not file.is_symlink() and file.resolve().is_relative_to(base.resolve()) and NAME.fullmatch(name):
                yield name, file


def counts(path):
    if not path.is_file():
        return dict.fromkeys(TABLES, 0)
    with closing(sqlite3.connect(path)) as db:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        return {name: db.execute(f"SELECT count(*) FROM {name}").fetchone()[0] if name in tables else 0
                for name in TABLES}


def before_upgrade(home, recordings):
    report = home / "migration-1.1.json"
    if report.is_file():
        return
    database = home / "studio.sqlite3"
    files = dict(workspace_files(home, recordings))
    if database.is_file() or files:
        checkpoint = home / "pre-1.1"
        checkpoint.mkdir(exist_ok=True)
        db_copy = checkpoint / "studio.sqlite3"
        if database.is_file() and not db_copy.is_file():
            temp = checkpoint / "studio.tmp"
            sqlite_copy(database, temp)
            temp.replace(db_copy)
        for name, source in files.items():
            target = checkpoint / name
            if not target.is_file() or digest_file(target) != digest_file(source):
                atomic_copy(source, target)
        write_json(report, {"admin": ADMIN, "created": utc_now(), "phase": "prepared",
                            "rows": counts(db_copy), "files": {name: digest_file(checkpoint / name) for name in files}})


def finish_upgrade(home, recordings):
    report = home / "migration-1.1.json"
    if not report.is_file():
        return
    manifest = json.loads(report.read_bytes())
    if manifest["phase"] == "verified":
        return
    actual = counts(home / "studio.sqlite3")
    files = dict(workspace_files(home, recordings))
    missing = sorted(set(manifest["files"]) - set(files))
    if actual != manifest["rows"] or missing:
        raise ValueError("旧工作区迁移对账失败。原始副本位于 pre-1.1。")
    write_json(report, {**manifest, "phase": "verified", "admin_counts": actual, "unassigned": 0})


def backup_library(server, target):
    with TemporaryDirectory(dir=server.home, prefix="library-") as temporary:
        folder = Path(temporary)
        with server.accounts.connect() as db:
            ids = [row[0] for row in db.execute("SELECT id FROM accounts ORDER BY id")]
        credentials = folder / "accounts.sqlite3"
        sqlite_copy(server.accounts.path, credentials)
        with closing(sqlite3.connect(credentials)) as db, db:
            db.execute("DELETE FROM sessions")
        paths = {credentials.name: credentials}
        for key in ids:
            package = folder / f"{key}.zip"
            space = server.workspace({"id": key})
            space.records.sync()
            space.maintenance.backup(package, True)
            paths[package.name] = package
        if sum(path.stat().st_size for path in paths.values()) > FULL_LIMIT:
            raise ValueError("全库备份超过 2 GB。")
        pack = folder / "complete.zip"
        with ZipFile(pack, "w", compression=ZIP_DEFLATED) as archive:
            manifest = {"format": "beatdance-library", "version": 1, "created": utc_now(), "files": {}}
            for name, path in paths.items():
                archive.write(path, name)
                manifest["files"][name] = digest_file(path)
            archive.writestr("manifest.json", encode(manifest))
        atomic_copy(pack, target)


def target_file(home, recordings, name):
    if name == "accounts.sqlite3":
        return home / name
    match = WORKSPACE_FILE.fullmatch(name)
    if not match or not NAME.fullmatch(match[2]):
        raise ValueError("全库包含无效的文件路径。")
    owner, item = match.groups()
    base = home if owner == ADMIN else home / "users" / owner
    if item.startswith("recordings/"):
        return (recordings if owner == ADMIN else base / "recordings") / item.removeprefix("recordings/")
    return base / item


def recover_library(home, recordings):
    pointer = home / "pending-library.json"
    if not pointer.is_file():
        return
    state = json.loads(pointer.read_bytes())
    key = state["id"]
    if not re.fullmatch(r"[0-9a-f]{32}", key):
        raise ValueError("待恢复全库标识无效。")
    stage = home / f"restore-{key}"
    for name in state["remove"]:
        target_file(home, recordings, name).unlink(missing_ok=True)
    for name in state["install"]:
        target = target_file(home, recordings, name)
        if target.suffix == ".sqlite3":
            target.with_suffix(".sqlite3-wal").unlink(missing_ok=True)
            target.with_suffix(".sqlite3-shm").unlink(missing_ok=True)
        atomic_copy(stage / "incoming" / name, target)
    pointer.unlink()
    return stage / "previous"


def stage_library(home, recordings, source):
    """Prepare all inputs and rollback files before making any workspace change."""
    home, recordings = Path(home), Path(recordings)
    with ZipFile(source) as archive:
        header = archive.getinfo("manifest.json")
        if header.file_size > 4_000_000:
            raise ValueError("备份清单过大。")
        manifest = json.loads(archive.read(header))
        if manifest.get("format") == "beatdance-backup":
            with TemporaryDirectory(dir=home, prefix="verify-legacy-") as folder:
                unpack_backup(source, Path(folder))
            atomic_copy(source, home / "pending-restore.zip")
            return "1.0/单工作区备份已安排归入 admin。"
        if manifest.get("format") != "beatdance-library" or manifest.get("version") != 1:
            raise ValueError("不支持的全库备份格式。")
        files = manifest["files"]
        entries = [entry for entry in archive.infolist() if entry.filename != "manifest.json"]
        if (len(entries) != len(files) or set(files) != {entry.filename for entry in entries}
                or "accounts.sqlite3" not in files
                or sum(entry.file_size for entry in entries) > FULL_LIMIT):
            raise ValueError("全库备份清单不一致。")
        key = uuid4().hex
        stage = home / f"restore-{key}"
        stage.mkdir()
        expanded = stage / "incoming"
        install = []
        incoming_accounts = set()
        total = 0
        for entry in entries:
            match = WORKSPACE.fullmatch(entry.filename)
            if entry.filename != "accounts.sqlite3" and not match:
                raise ValueError("全库备份路径无效。")
            path = stage / entry.filename
            with archive.open(entry) as stream, path.open("xb") as output:
                copyfileobj(stream, output)
            if digest_file(path) != files[entry.filename]:
                raise ValueError("全库备份文件校验失败。")
            if match:
                owner = match[1]
                with ZipFile(path) as package:
                    total += sum(entry.file_size for entry in package.infolist())
                if total > FULL_LIMIT:
                    raise ValueError("全库备份解包超过 2 GB。")
                unpacked = unpack_backup(path, expanded / owner)
                install.extend(owner + "/" + name for name in sorted(unpacked["files"]))
                incoming_accounts.add(owner)
                path.unlink()
        credentials = stage / "accounts.sqlite3"
        with closing(sqlite3.connect(credentials)) as db, db:
            db.execute("PRAGMA trusted_schema=OFF")
            valid = db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            users = dict(db.execute("SELECT id,login FROM accounts"))
            if not valid or ADMIN not in users or users[ADMIN] != "admin" or set(users) != incoming_accounts:
                raise ValueError("账户索引与工作区清单不一致。")
            db.execute("DELETE FROM sessions")
        credentials.replace(expanded / credentials.name)
        install.append(credentials.name)
        previous = stage / "previous"
        present = set(install)
        known = [ADMIN, *(path.name for path in (home / "users").glob("*")
                         if path.is_dir() and re.fullmatch(r"[0-9a-f]{32}", path.name))]
        for owner in known:
            base = home if owner == ADMIN else home / "users" / owner
            files = workspace_files(base, recordings if owner == ADMIN else base / "recordings")
            present.update(f"{owner}/{name}" for name, _ in files)
            present.add(f"{owner}/studio.sqlite3")
        for name in sorted(present):
            path = target_file(home, recordings, name)
            if path.is_file():
                saved = previous / name
                saved.parent.mkdir(parents=True, exist_ok=True)
                if path.suffix == ".sqlite3":
                    sqlite_copy(path, saved)
                else:
                    atomic_copy(path, saved)
        write_json(home / "pending-library.json", {"id": key, "remove": sorted(present - set(install)), "install": install})
    return "全库已校验，将在下次启动时安装。"
