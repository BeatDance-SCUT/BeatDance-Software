"""Incremental sync of Studio entities, with content-addressed attachments."""

from contextlib import closing
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4
import json
import re
import sqlite3

from beatdance.studio.accounts import ADMIN
from beatdance.studio.maintenance import NAME


CHUNK = 1024 * 1024
SYNC_USER_AGENT = "BeatDanceStudio-Android/1"
TABLES = {
    "training": ("takes", "take_events", "receipts", "motion_records", "motion_summaries"),
    "work": ("sound_assets", "works", "revisions", "exports"),
    "profile": ("profiles", "profile_versions"),
    "imports": ("restored_packages",),
}
IMMUTABLE = {"sound_assets", "take_events", "revisions", "profile_versions", "restored_packages"}


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(data):
    return sha256(data).hexdigest()


class Remote:
    def __init__(self, endpoint, token=None):
        if not re.fullmatch(r"https://api\.anota\.best|http://(?:127\.0\.0\.1|10\.0\.2\.2):\d{1,5}", endpoint):
            raise ValueError("云同步地址无效。")
        self.endpoint = endpoint
        self.token = token
        self.checked = set()

    def request(self, path, method="GET", data=None):
        headers = {"User-Agent": SYNC_USER_AGENT, "Content-Type": "application/octet-stream"}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        try:
            with urlopen(Request(self.endpoint + path, method=method, data=data, headers=headers), timeout=15) as response:
                return response.read()
        except HTTPError as error:
            with error:
                if method == "HEAD" and error.code == 404:
                    return None
                body = error.read(8192)
            try:
                details = json.loads(body)
            except ValueError:
                details = {}
            message = details.get("error") if isinstance(details, dict) else None
            if not isinstance(message, str) or not message:
                ray = error.headers.get("cf-ray")
                if error.code == 403 and ray:
                    reason = "1010" if b"error code: 1010" in body.lower() or b"/error-1010/" in body else "403"
                    message = f"Cloudflare 拒绝了同步请求（{reason}）。排查编号 {ray}。"
                else:
                    message = f"云同步请求失败（{error.code}）。"
            raise ValueError(message) from error

    def push_bytes(self, data):
        key = digest(data)
        path = "/v1/blobs/" + key
        if key not in self.checked:
            if self.request(path, "HEAD") is None:
                self.request(path, "PUT", data)
            self.checked.add(key)
        return key

    def read_bytes(self, key):
        if not re.fullmatch(r"[0-9a-f]{64}", key):
            raise ValueError("云端文件校验值无效。")
        data = self.request("/v1/blobs/" + key)
        if digest(data) != key:
            raise ValueError("下载的数据校验失败。")
        return data


def rows(db, table, field=None, value=None):
    if field:
        return [dict(row) for row in db.execute(f"SELECT * FROM {table} WHERE {field}=? ORDER BY rowid", (value,))]
    return [dict(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY rowid")]


def path_for(space, relative):
    if not isinstance(relative, str) or not NAME.fullmatch(relative) or relative == "studio.sqlite3":
        raise ValueError("附件路径无效。")
    folder, name = relative.split("/", 1)
    roots = {"recordings": space.recordings, "raw": space.works.raw, "exports": space.works.exports}
    return roots[folder] / name


def entities(server):
    space = server.workspaces[ADMIN]
    with server.operations, server.live.lock, space.journal.connect() as db:
        space.records.sync()
        for record in rows(db, "motion_records"):
            take = record["take_id"]
            if take and server.live.take and server.live.take.id == take:
                continue
            files = [] if not record["capture"] or record["deleted"] else sorted(
                name for name, _ in space.maintenance.capture_files(record["capture"]))
            yield "training", record["id"], {
                "takes": rows(db, "takes", "id", take) if take else [],
                "take_events": rows(db, "take_events", "take_id", take) if take else [],
                "receipts": rows(db, "receipts", "take_id", take) if take else [],
                "motion_records": [{**record, "stamp": ""}],
                "motion_summaries": rows(db, "motion_summaries", "record_id", record["id"]),
            }, files
        for profile in rows(db, "profiles"):
            yield "profile", profile["id"], {"profiles": [profile],
                "profile_versions": rows(db, "profile_versions", "profile_id", profile["id"])}, []
        for work in rows(db, "works"):
            revisions = rows(db, "revisions", "work_id", work["id"])
            exports = [item for revision in revisions for item in rows(db, "exports", "revision", revision["id"])
                       if (space.works.exports / f"{item['id']}.{item['format']}").is_file()]
            raw = {json.loads(revision["body"]).get("raw_hash") for revision in revisions}
            names = [f"raw/{key}.csv" for key in sorted(raw - {None}) if (space.works.raw / f"{key}.csv").is_file()]
            names.extend(f"exports/{item['id']}.{item['format']}" for item in exports)
            yield "work", work["id"], {"sound_assets": rows(db, "sound_assets"), "works": [work],
                                      "revisions": revisions, "exports": exports}, names
        for deleted in rows(db, "deleted_mobile_works"):
            yield "work", deleted["id"], {"deleted": deleted["id"]}, []
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='restored_packages'").fetchone():
            for item in rows(db, "restored_packages"):
                yield "imports", item["sha256"], {"restored_packages": [item]}, []
    with server.accounts.connect() as db:
        prefs = db.execute("SELECT preferences FROM accounts WHERE id=?", (ADMIN,)).fetchone()[0]
    yield "preferences", "preferences", {"preferences": prefs}, []


def upload_file(remote, path, name):
    chunks = []
    with path.open("rb") as stream:
        while data := stream.read(CHUNK):
            chunks.append(remote.push_bytes(data))
    return {"name": name, "chunks": chunks}


def download_file(remote, target, chunks):
    target.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=target.parent, delete=False) as stream:
        temporary = Path(stream.name)
    try:
        with temporary.open("wb") as stream:
            for key in chunks:
                stream.write(remote.read_bytes(key))
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


def apply_entity(server, kind, key, data):
    if kind == "preferences":
        with server.accounts.connect() as db:
            db.execute("UPDATE accounts SET preferences=? WHERE id=?", (data["preferences"], ADMIN))
        return
    space = server.workspaces[ADMIN]
    with server.operations, space.journal.connect() as db:
        if kind == "work":
            if data.get("deleted") == key:
                db.execute("INSERT OR IGNORE INTO deleted_mobile_works VALUES (?)", (key,))
                db.execute("DELETE FROM works WHERE id=?", (key,))
                return
            if db.execute("SELECT 1 FROM deleted_mobile_works WHERE id=?", (key,)).fetchone():
                return
        if kind == "training":
            previous = db.execute("SELECT deleted,stamp FROM motion_records WHERE id=?", (key,)).fetchone()
            if previous and previous["deleted"]:
                return
            if previous:
                data["motion_records"][0]["stamp"] = previous["stamp"]
        if kind == "imports":
            db.execute("CREATE TABLE IF NOT EXISTS restored_packages (sha256 TEXT PRIMARY KEY)")
        for table in TABLES[kind]:
            columns = [row["name"] for row in db.execute(f"PRAGMA table_info({table})")]
            primary = [row["name"] for row in db.execute(f"PRAGMA table_info({table})") if row["pk"]]
            values = data.get(table, [])
            assignments = ",".join(f"{col}=excluded.{col}" for col in columns if col not in primary)
            conflict = "DO NOTHING" if table in IMMUTABLE else f"DO UPDATE SET {assignments}"
            sql = f"INSERT INTO {table} ({','.join(columns)}) VALUES ({','.join('?' for _ in columns)}) ON CONFLICT ({','.join(primary)}) {conflict}"
            for item in values:
                db.execute(sql, [item[col] for col in columns])


def local_hash(values):
    return digest(encode(values))


def config(db, name, value=None):
    if value is not None:
        db.execute("INSERT INTO config VALUES (?,?) ON CONFLICT(name) DO UPDATE SET value=excluded.value", (name, value))
    row = db.execute("SELECT value FROM config WHERE name=?", (name,)).fetchone()
    return row[0] if row else ""


def run(server, action, endpoint, payload):
    space = server.workspaces[ADMIN]
    remote_state = server.home / "mobile-sync.sqlite3"
    with closing(sqlite3.connect(remote_state)) as db, db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS config (name TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS known (kind TEXT, id TEXT, fingerprint TEXT NOT NULL, PRIMARY KEY(kind,id));
            CREATE TABLE IF NOT EXISTS manifests (kind TEXT,id TEXT,files TEXT NOT NULL, PRIMARY KEY(kind,id));
            CREATE TABLE IF NOT EXISTS pending (kind TEXT,id TEXT,fingerprint TEXT NOT NULL,body BLOB NOT NULL, PRIMARY KEY(kind,id));
        """)
        if action == "status":
            return {"login": config(db, "login"), "connected": bool(config(db, "token"))}
        if action in {"login", "register", "recover"}:
            result = json.loads(Remote(endpoint).request("/v1/auth/" + action, "POST", encode(payload)))
            if config(db, "owner") and config(db, "owner") != result["id"]:
                raise ValueError("此资料库已连到其他账号，请先导出资料并清除应用数据。")
            for name in ("login", "token"):
                config(db, name, result[name])
            config(db, "owner", result["id"])
            return {"login": result["login"], "recovery": result.get("recovery")}
        token = config(db, "token")
        if not token:
            return {"status": "请先登录云端账号。"}
        remote = Remote(endpoint, token)
        if action == "logout":
            remote.request("/v1/auth/logout", "POST", b"")
            config(db, "token", "")
            return {"status": "已退出云同步。"}
        if action == "download":
            files = db.execute("SELECT files FROM manifests WHERE kind='training' AND id=?", (payload.get("id"),)).fetchone()
            if not files:
                raise ValueError("没有找到此轮训练的云端采样。")
            for file in json.loads(files[0]):
                download_file(remote, path_for(space, file["name"]), file["chunks"])
            return {"status": "原始采样已下载。"}
        if action == "recordings":
            with space.journal.connect() as journal:
                return {"rows": [row for row in rows(journal, "motion_records") if not row["deleted"] and
                    db.execute("SELECT 1 FROM manifests WHERE kind='training' AND id=? AND files<>'[]'", (row["id"],)).fetchone()]}
        return synchronize(server, space, remote, db)


def synchronize(server, space, remote, db):
    pushed = pulled = 0
    for kind, key, fingerprint, body in db.execute("SELECT kind,id,fingerprint,body FROM pending").fetchall():
        commit_change(remote, db, kind, key, fingerprint, body)
        pushed += 1
    for kind, key, values, filenames in list(entities(server)):
        fingerprint = local_hash(values)
        saved = db.execute("SELECT fingerprint FROM known WHERE kind=? AND id=?", (kind, key)).fetchone()
        if saved and saved[0] == fingerprint:
            continue
        if not saved and kind == "preferences" and json.loads(values["preferences"]) == {}:
            continue
        sid = db.execute("SELECT files FROM manifests WHERE kind=? AND id=?", (kind, key)).fetchone()
        files = {file["name"]: file for file in json.loads(sid[0])} if sid else {}
        if (kind == "training" and values["motion_records"][0]["deleted"]) or values.get("deleted"):
            files.clear()
        for name in filenames:
            files[name] = upload_file(remote, path_for(space, name), name)
        raw = encode(values)
        body = encode({"kind": kind, "id": key, "files": list(files.values()), "operation": uuid4().hex,
                       "payload": [remote.push_bytes(raw[pos:pos + CHUNK]) for pos in range(0, len(raw), CHUNK)]})
        db.execute("INSERT INTO pending VALUES (?,?,?,?)", (kind, key, fingerprint, body))
        db.commit()
        commit_change(remote, db, kind, key, fingerprint, body)
        pushed += 1
    cursor = int(config(db, "cursor") or 0)
    affected = set()
    while True:
        entries = json.loads(remote.request(f"/v1/changes?after={cursor}"))["changes"]
        if not entries:
            break
        for entry in entries:
            body = entry["body"]
            kind, key = body["kind"], body["id"]
            values = json.loads(b"".join(remote.read_bytes(part) for part in body["payload"]))
            for file in body["files"]:
                if kind == "training" and file["name"].endswith("/imu_raw.csv"):
                    continue
                target = path_for(space, file["name"])
                if not target.is_file():
                    download_file(remote, target, file["chunks"])
            apply_entity(server, kind, key, values)
            db.execute("INSERT OR REPLACE INTO manifests VALUES (?,?,?)", (kind, key, json.dumps(body["files"])))
            affected.add((kind, key))
            cursor = entry["seq"]
            pulled += 1
    for kind, key, values, _ in entities(server):
        if (kind, key) in affected:
            db.execute("INSERT OR REPLACE INTO known VALUES (?,?,?)", (kind, key, local_hash(values)))
    config(db, "cursor", str(cursor))
    return {"status": f"同步完成。上传 {pushed} 项，接收 {pulled} 项。"}


def commit_change(remote, db, kind, key, fingerprint, body):
    remote.request("/v1/changes", "POST", body)
    db.execute("INSERT OR REPLACE INTO known VALUES (?,?,?)", (kind, key, fingerprint))
    db.execute("DELETE FROM pending WHERE kind=? AND id=?", (kind, key))
    db.commit()
