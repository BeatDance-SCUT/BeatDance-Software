"""Local HTTP API and same-origin WebSocket for BeatDance Studio."""

import argparse
from base64 import b64decode
from datetime import date, timedelta
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from tempfile import NamedTemporaryFile
from threading import RLock
from pathlib import Path
from secrets import compare_digest, token_urlsafe
from select import select
from sqlite3 import Error as DatabaseError
from statistics import median
from time import monotonic
from urllib.parse import parse_qs, urlencode, urlsplit
from zipfile import BadZipFile

from websockets.datastructures import Headers
from websockets.http11 import Request
from websockets.protocol import OPEN
from websockets.server import ServerProtocol

from ..imu_udp import utc_now
from ..paths import PROJECT_ROOT
from .accounts import ADMIN, SESSION_SECONDS, Accounts, digest
from .guidance_review import take_review
from .instance import InstanceLock
from .journal import Journal, encode
from .library import backup_library, before_upgrade, finish_upgrade, recover_library, stage_library
from .live import RECOVERY_SECONDS, LiveStudio, identity
from .maintenance import BACKUP_MAX, Maintenance, recover_before_start
from .materials import DEFAULT_ALGORITHM, DEMOS, Materials
from .midi import midi_bytes
from .personal import restore_personal
from .profiles import PRESETS, Profiles
from .records import MAX_RHYTHM_IMPORT_BYTES, Records, records_csv
from .sport import sport_id, work_sport
from .works import MAX_PACKAGE, Works, active_beats, mix_content


WEB = Path(__file__).with_name("web")
ASSETS = {
    "/": ("live.html", "text/html; charset=utf-8"),
    "/studio": ("music.html", "text/html; charset=utf-8"),
    "/records": ("records.html", "text/html; charset=utf-8"),
    "/account": ("account.html", "text/html; charset=utf-8"),
    "/rhythms": ("rhythms.html", "text/html; charset=utf-8"),
    "/settings": ("settings.html", "text/html; charset=utf-8"),
    "/stage": ("stage.html", "text/html; charset=utf-8"),
    "/works": ("works.html", "text/html; charset=utf-8"),
    "/live": ("live.html", "text/html; charset=utf-8"),
    "/review": ("review.html", "text/html; charset=utf-8"),
    "/studio.css": ("studio.css", "text/css; charset=utf-8"),
    "/session.css": ("session.css", "text/css; charset=utf-8"),
    "/motion.css": ("motion.css", "text/css; charset=utf-8"),
    "/movement.css": ("movement.css", "text/css; charset=utf-8"),
}
for module in ("studio", "cover", "audio", "timing", "session", "local", "instrument", "works", "analysis", "settings", "stage", "account", "rhythms", "sport", "review", "guidance", "records", "motion-data", "motion-state", "personal-rhythm"):
    ASSETS[f"/dist/{module}.js"] = (f"dist/{module}.js", "text/javascript; charset=utf-8")


class Workspace:
    def __init__(self, root, home, recordings, restore_result=None):
        self.journal = Journal(home)
        self.recordings = recordings
        self.materials = Materials(root)
        self.materials.store.recordings = recordings
        self.profiles = Profiles(self.journal)
        self.works = Works(self.journal, self.materials)
        self.records = self.works.records = Records(self.journal, self.materials, self.works)
        self.maintenance = Maintenance(self.journal, self.works, recordings, restore_result)
        self.recover_capture_metadata()

    def recover_capture_metadata(self):
        from infra.store import read_json, write_json
        with self.journal.connect() as db:
            captures = db.execute("SELECT capture FROM takes WHERE status='recoverable'").fetchall()
        for capture, in captures:
            if not capture:
                continue
            try:
                path = self.materials.store.capture_path(capture) / "session.json"
                meta = read_json(path)
                if meta.get("status") == "recording":
                    write_json(path, {**meta, "status": "recovered"})
            except (OSError, ValueError):
                continue


class StudioServer(ThreadingHTTPServer):
    def __init__(self, port, root=PROJECT_ROOT, *, home=None, recovery_seconds=RECOVERY_SECONDS):
        super().__init__(("127.0.0.1", port), StudioHandler)
        try:
            self.root = Path(root).resolve()
            self.home = Path(home or self.root / "data" / "studio").resolve()
            recordings = self.root / "data" / "recordings"
            self.instance = InstanceLock(self.home)
            self.operations = RLock()
            rollback = recover_library(self.home, recordings)
            restore_result = recover_before_start(self.home, recordings)
            if rollback:
                restore_result = f"全库已还原。原有文件保存在 {rollback.name} 回滚目录。"
            if not (self.home / "accounts.sqlite3").is_file():
                before_upgrade(self.home, recordings)
            self.accounts = Accounts(self.home)
            admin = Workspace(self.root, self.home, recordings, restore_result)
            finish_upgrade(self.home, recordings)
            self.workspaces = {ADMIN: admin}
            self.journal, self.works, self.maintenance = admin.journal, admin.works, admin.maintenance
            self.live = LiveStudio(admin.journal, recordings, recovery_seconds)
            self.live_access = None
            self.live_client = None
            self.stage_access = None
            self.token = token_urlsafe(32)
        except BaseException:
            self.server_close()
            raise

    def workspace(self, account):
        key = account["id"]
        with self.operations:
            if key not in self.workspaces:
                home = self.home / "users" / key
                self.workspaces[key] = Workspace(self.root, home, home / "recordings")
            return self.workspaces[key]

    def release_account(self, account=None, session=None):
        with self.live.lock:
            access = self.live_access
            if not access or (account and access[0] != account) or (session and access[1] != session):
                return
            try:
                self.live.finish(monotonic(), "recoverable")
            except (ValueError, OSError, DatabaseError):
                # The live journal already attempted to preserve a recoverable draft.
                pass
            finally:
                self.live.release(self.live.controller, monotonic())
                self.live.owner = None
                self.live.last_id = None
                self.live.last_clients.clear()
                self.live.error = None
                self.live.recent.clear()
                self.live.records = self.live.participant_id = None
                self.live_access = None
                self.live_client = None
                self.stage_access = None

    def server_close(self):
        try:
            if hasattr(self, "live"):
                self.live.close()
        finally:
            super().server_close()
            if hasattr(self, "instance"):
                self.instance.close()


class StudioHandler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(5)

    def send_content(self, body, content_type, status=HTTPStatus.OK, headers=()):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; media-src 'self' blob:; object-src 'none'; frame-ancestors 'none'")
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def send_json(self, data, status=HTTPStatus.OK, *, headers=()):
        self.send_content(encode(data).encode("utf-8"), "application/json; charset=utf-8", status, headers)

    def allowed(self):
        port = self.server.server_port
        host = self.headers.get("Host")
        return (host in {f"127.0.0.1:{port}", f"localhost:{port}"}
                and self.headers.get("Origin") in {None, f"http://{host}"}
                and self.headers.get("Sec-Fetch-Site") not in {"cross-site", "same-site"})

    def session_cookie(self):
        jar = SimpleCookie(self.headers.get("Cookie", ""))
        return jar["studio_session"].value if "studio_session" in jar else ""

    def read_account(self):
        return self.server.accounts.by_session(self.session_cookie())

    def csrf(self, account=None):
        return digest(self.server.token + self.session_cookie()) if account else self.server.token

    def forbidden(self):
        self.send_json({"error": "请从本机打开编曲台或刷新页面。"}, HTTPStatus.FORBIDDEN)

    def require_account(self):
        if not self.account:
            self.send_json({"error": "请先登录。"}, HTTPStatus.UNAUTHORIZED)
            return False
        self.space = self.server.workspace(self.account)
        return True

    def do_GET(self):
        if not self.allowed():
            return self.forbidden()
        url = urlsplit(self.path)
        params = parse_qs(url.query, keep_blank_values=True)
        try:
            if url.path == "/" and "material" in params:
                return self.send_content(b"", "text/plain", HTTPStatus.FOUND,
                                         headers=[("Location", "/studio?" + urlencode(params, doseq=True))])
            if url.path in ASSETS:
                path, content_type = ASSETS[url.path]
                return self.send_content((WEB / path).read_bytes(), content_type)
            self.account = self.read_account()
            if url.path == "/api/session":
                public = ({k: self.account[k] for k in ("id", "login", "name", "preferences")}
                          if self.account else None)
                return self.send_json({"token": self.csrf(self.account), "account": public})
            supplied = self.headers.get("X-Studio-Token")
            if supplied is not None and not compare_digest(supplied.encode(), self.csrf(self.account).encode()):
                return self.send_json({"error": "登录会话已变更。"}, HTTPStatus.UNAUTHORIZED)
            if url.path == "/api/stream":
                return self.stream(params)
            if url.path in {"/api/materials", "/api/composition"}:
                key = next((value for value in params.get("id", []) if value), "demo")
                materials = self.server.workspace(self.account).materials if self.account else Materials(self.server.root)
                if url.path == "/api/materials":
                    return self.send_json(materials.listing(public_only=not self.account))
                if not self.account and key not in {item["id"] for item in DEMOS}:
                    return self.require_account()
                default = next((item.get("default_algorithm", DEFAULT_ALGORITHM) for item in DEMOS
                                if item["id"] == key), DEFAULT_ALGORITHM)
                return self.send_json(materials.composition(key, params.get("algorithm", [default])[0]))
            if not self.require_account():
                return
            if url.path == "/api/clock":
                self.send_json({"server_mono": monotonic()})
            elif url.path == "/api/live/readiness":
                self.send_json(self.live_readiness())
            elif url.path == "/api/live/running-targets":
                self.send_json(self.space.records.running_target_estimates(utc_now()))
            elif url.path == "/api/live/jump-targets":
                self.send_json(self.space.records.jump_target_estimates(utc_now()))
            elif url.path == "/api/profiles":
                profile = params.get("id", [None])[0]
                history = self.space.profiles.history(identity(profile)) if profile else []
                if profile and not history:
                    raise LookupError
                self.send_json({"profiles": self.space.profiles.list(), "history": history,
                                "presets": {key: value["name"] for key, value in PRESETS.items()},
                                "patterns": {key: value["tracks"] for key, value in PRESETS.items()}})
            elif url.path == "/api/takes":
                self.send_json(self.space.journal.list_takes())
            elif url.path.startswith("/api/takes/"):
                take_path = url.path.removeprefix("/api/takes/")
                key, _, view = take_path.partition("/")
                take = self.space.journal.take(identity(key))
                if view == "review":
                    take = {"id": take["id"], "duration": take["duration"], "started": take["started"],
                            "assessment": take["snapshot"].get("assessment"), "review": take_review(take)}
                elif view:
                    raise LookupError
                self.send_json(take)
            elif url.path.startswith(("/api/works", "/api/exports/")):
                self.read_work(url.path, params)
            elif url.path == "/api/storage":
                self.send_json(self.space.maintenance.storage())
            elif url.path == "/api/records" or url.path.startswith(("/api/rhythms", "/api/records/")):
                with self.server.operations:
                    self.read_rhythms(url.path, params)
            else:
                raise LookupError("找不到该页面。")
        except (ConnectionError, TimeoutError):
            return
        except LookupError:
            self.send_json({"error": "找不到该资源。"}, HTTPStatus.NOT_FOUND)
        except (ValueError, OSError, DatabaseError) as error:
            self.bad_request(error)

    def do_POST(self):
        if not self.allowed():
            return self.forbidden()
        try:
            with self.server.operations:
                self.post()
        except (ConnectionError, TimeoutError):
            return
        except LookupError:
            self.send_json({"error": "找不到该资源。"}, HTTPStatus.NOT_FOUND)
        except (ValueError, OSError, RecursionError, DatabaseError) as error:
            self.bad_request(error)

    def post(self):
        self.account = self.read_account()
        path = urlsplit(self.path).path
        if not path.startswith("/api/account/") and not self.require_account():
            return
        if not compare_digest(self.headers.get("X-Studio-Token", "").encode(), self.csrf(self.account).encode()):
            return self.forbidden()
        if path == "/api/storage/restore":
            return self.upload_backup()
        if path.startswith("/api/wav/"):
            return self.upload_wav(path)
        limit = {"/api/works/import": MAX_PACKAGE, "/api/rhythms/import": MAX_RHYTHM_IMPORT_BYTES}.get(path, 32_768)
        size = int(self.headers.get("Content-Length", 0))
        if not 0 < size <= limit or self.headers.get_content_type() != "application/json":
            raise ValueError("请求大小或格式无效。")
        data = json.loads(self.rfile.read(size))
        if not isinstance(data, dict):
            raise ValueError("请求需要 JSON 对象。")
        if path.startswith("/api/account/"):
            self.change_account(path.removeprefix("/api/account/"), data)
        elif path.startswith("/api/storage/"):
            self.manage_storage(path.removeprefix("/api/storage/"), data)
        elif path.startswith("/api/works/"):
            self.change_work(path.removeprefix("/api/works/"), data)
        elif path.startswith("/api/profiles/"):
            action = path.removeprefix("/api/profiles/")
            if action == "create":
                self.send_json({"id": self.space.profiles.create(data.get("name"))})
            elif action in {"save", "undo"}:
                self.space.profiles.change(identity(data.get("id")), data, undo=action == "undo")
                self.send_json({"ok": True})
            else:
                raise LookupError
        elif path.startswith("/api/live/"):
            self.live_command(path.removeprefix("/api/live/"), data)
        elif path == "/api/takes/assessment":
            values = {field: data.get(field) for field in ("effort", "comfort", "difficulty")}
            if any(value is not None and (type(value) is not int or not 1 <= value <= 10)
                   for value in values.values()):
                raise ValueError("自评请填写 1–10 的整数。")
            pace_feel = data.get("pace_feel")
            if pace_feel is not None and pace_feel not in ("slow", "just_right", "fast"):
                raise ValueError("节奏感受参数无效。")
            if pace_feel is not None:
                values["pace_feel"] = pace_feel
            self.space.journal.assess(identity(data.get("id")), values)
            self.send_json({"ok": True})
        elif path.startswith("/api/rhythms/"):
            self.change_rhythms(path.removeprefix("/api/rhythms/"), data)
        else:
            raise LookupError

    def change_account(self, action, data):
        def cookie(value, age):
            return [("Set-Cookie", f"studio_session={value}; Path=/; Max-Age={age}; HttpOnly; SameSite=Strict")]

        if action in {"logout", "name", "preferences"}:
            if not self.require_account():
                return
            if action == "logout":
                self.server.accounts.revoke(self.account["session"])
                self.server.release_account(session=self.account["session"])
                return self.send_json({"ok": True}, headers=cookie("", 0))
            if action == "preferences":
                updates = {}
                if data.get("theme") in ("dark", "light"):
                    updates["theme"] = data["theme"]
                if isinstance(choice := data.get("accessibility"), dict):
                    updates["accessibility"] = {key: choice[key] for key in ("reduce", "hideLamps", "mute")
                                                if type(choice.get(key)) is bool}
                    volume = choice.get("volume")
                    if type(volume) in (int, float) and 0 <= volume <= 1:
                        updates["accessibility"]["volume"] = volume
                preferences = {**json.loads(self.account["preferences"]), **updates}
                with self.server.accounts.connect() as db:
                    db.execute("UPDATE accounts SET preferences=? WHERE id=?", (encode(preferences), self.account["id"]))
                return self.send_json({"ok": True})
            result, _ = self.server.accounts.change(action, data, self.account)
            return self.send_json(result)
        if action not in {"login", "register", "setup", "recover"}:
            raise LookupError
        result, value = self.server.accounts.change(action, data, self.account)
        if action == "recover":
            self.server.release_account(account=result["account"]["id"])
        if self.account:
            self.server.release_account(session=self.account["session"])
            self.server.accounts.revoke(self.account["session"])
        self.send_json(result, headers=cookie(value, SESSION_SECONDS))

    def live_command(self, action, data):
        server, live = self.server, self.server.live
        access = (self.account["id"], self.account["session"])
        with live.lock:
            if server.live_access and server.live_access != access:
                if not live.take and not live.controller:
                    server.release_account()
                else:
                    raise ValueError("设备使用中。")
            if action == "control" and server.live_access != access:
                live.journal, live.recordings, live.profiles = self.space.journal, self.space.recordings, self.space.profiles
                live.records, live.participant_id = self.space.records, access[0]
                server.live_access = access
            if server.live_access != access:
                raise LookupError
            if action == "start":
                sport_id(data.get("sport"))
            if action.startswith("calibrate-") and data.get("sport") == "running":
                raise ValueError("轻重挥校准仅适用于跳绳。")
            if action.startswith("trial-") and data.get("sport") != "running":
                raise ValueError("请先选择跑步。")
            if action == "project":
                if not live.take or live.controller != identity(data.get("client")):
                    raise ValueError("请先开始本次运动。")
                key = token_urlsafe(24)
                server.stage_access = (live.take.id, live.lease_revision, key)
                return self.send_json({"key": key})
            if action == "stop-project":
                if not live.take or live.controller != identity(data.get("client")):
                    raise ValueError("请先取得演奏控制。")
                server.stage_access = None
                return self.send_json({"ok": True})
            result = live.command(action, data)
            if action == "control":
                server.live_client = live.controller
            if action in {"start", "end", "release", "handoff"}:
                server.stage_access = None
            self.send_json(result)

    def live_readiness(self):
        live = self.server.live
        access = (self.account["id"], self.account["session"])
        with live.lock:
            owned = self.server.live_access == access
            state = live.status()
            return {"paired": owned and any(source["ip"] == state["owner"] for source in state["sources"]),
                    "busy": state["controller_busy"] or bool(live.take and not owned),
                    "resume": live.take.id if owned and live.take else None,
                    "sport": live.take.sport if owned and live.take else None}

    def idle_storage(self):
        if self.server.live.take and self.server.live.journal is self.space.journal:
            raise ValueError("请先结束演奏，再备份或还原。")

    def manage_storage(self, action, data):
        maintenance = self.space.maintenance
        if action == "backup":
            with NamedTemporaryFile(dir=self.space.journal.home, suffix=".zip", delete=False) as file:
                path = Path(file.name)
            try:
                with self.server.operations, self.server.live.lock:
                    self.idle_storage()
                    self.space.records.sync()
                    maintenance.backup(path, data.get("raw") is True, personal=True)
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "application/zip")
                self.send_header("Content-Length", str(path.stat().st_size))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Disposition", 'attachment; filename="BeatDance-personal.zip"')
                self.end_headers()
                from shutil import copyfileobj
                with path.open("rb") as stream:
                    copyfileobj(stream, self.wfile)
            finally:
                path.unlink(missing_ok=True)
        elif action == "delete-export":
            with self.server.operations:
                maintenance.clear_export(identity(data.get("id")))
            self.send_json({"ok": True})
        elif action == "delete-archived":
            with self.server.operations:
                maintenance.clear_archived(identity(data.get("id")))
            self.send_json({"ok": True})
        else:
            raise LookupError("未知存储操作。")

    def upload_backup(self):
        size = int(self.headers.get("Content-Length", 0))
        if not 0 < size <= BACKUP_MAX or self.headers.get_content_type() != "application/zip":
            raise ValueError("请选择 350 MB 以内的 BeatDance 备份 ZIP。")
        with NamedTemporaryFile(dir=self.space.journal.home, suffix=".zip", delete=False) as file:
            path = Path(file.name)
        try:
            with path.open("wb") as output:
                remaining = size
                while remaining:
                    data = self.rfile.read(min(65536, remaining))
                    if not data:
                        raise ValueError("备份上传不完整。")
                    output.write(data)
                    remaining -= len(data)
            with self.server.operations, self.server.live.lock:
                self.idle_storage()
                self.space.records.sync()
                self.send_json(restore_personal(self.space, path))
        finally:
            path.unlink(missing_ok=True)

    def read_work(self, path, params):
        works = self.space.works
        if path == "/api/works":
            self.send_json(works.list())
        elif path.startswith("/api/works/"):
            revision = params.get("revision", [None])[0]
            work = works.get(identity(path.removeprefix("/api/works/")), identity(revision) if revision else None)
            self.send_json({**work, "record": self.space.records.link(work["body"].get("capture"))})
        elif path.startswith("/api/exports/"):
            export, target = works.exported(identity(path.removeprefix("/api/exports/")))
            mime = {"wav": "audio/wav", "mid": "audio/midi", "json": "application/json"}[export["format"]]
            with self.space.journal.connect() as db:
                row = db.execute("SELECT body FROM revisions WHERE id=?", (export["revision"],)).fetchone()
            sport = work_sport(json.loads(row[0])) or "unclassified"
            self.send_content(target.read_bytes(), mime, headers=[
                ("Content-Disposition", f'attachment; filename="BeatDance-{sport}.{export["format"]}"')
            ])
        else:
            raise LookupError("找不到该作品接口。")

    def change_work(self, action, data):
        works = self.space.works
        if action == "from-take":
            return self.send_json({"id": works.from_take(identity(data.get("id")))})
        if action == "from-material":
            profile = data.get("profile")
            snapshot = self.space.profiles.snapshot(identity(profile)) if profile else None
            material, algorithm = data.get("material"), data.get("algorithm", DEFAULT_ALGORITHM)
            if not isinstance(material, str) or not isinstance(algorithm, str):
                raise ValueError("请选择素材和编曲算法。")
            return self.send_json({"id": works.from_material(material, algorithm, data.get("variant"),
                                                             data.get("song"), snapshot)})
        if action == "import":
            return self.send_json({"id": works.import_package(data)})
        key = identity(data.get("id"))
        if action == "metadata":
            works.change(key, data)
            return self.send_json({"id": key})
        base = identity(data.get("revision"))
        work = works.get(key, base)
        if action in ("mix", "rearrange"):
            content = mix_content(work["body"], data) if action == "mix" else works.rearrange(work, data)
            revision = works.revise(key, identity(data.get("parent")), content, base)
            return self.send_json({"id": key, "revision": revision})
        if action == "duplicate":
            return self.send_json({"id": works.create(data.get("title"), work["body"])})
        if action == "export":
            kind = data.get("format")
            if kind == "mid":
                content = midi_bytes(work["body"])
            elif kind == "json":
                content = encode(works.package(work, data.get("raw") is True)).encode("utf-8")
            else:
                raise ValueError("导出格式无效。")
            return self.send_json(works.export(key, base, identity(data.get("job")), kind, content))
        raise LookupError("未知作品操作。")

    def read_rhythms(self, path, params):
        records = self.space.records
        parts = path.split("/")[3:]
        history = path == "/api/records" or path.startswith("/api/records/")
        if not parts or parts == ["csv"]:
            def query(name, default):
                return params.get(name, [default])[0]
            today = date.today()
            sport = query("sport", "any" if history else "jump-rope")
            limit = query("limit", "")
            rows = records.list(sport, query("from", (today - timedelta(days=29)).isoformat()),
                                query("to", today.isoformat()), int(query("tz", 0)),
                                min(100, max(1, int(limit))) if limit else None, history=history)
            if parts:
                return self.send_content(records_csv(rows, sport), "text/csv; charset=utf-8", headers=[
                    ("Content-Disposition", f'attachment; filename="BeatDance-{sport}-records.csv"')])
            return self.send_json(rows)
        if not history and parts == ["overview"]:
            sport = params.get("sport", ["jump-rope"])[0]
            return self.send_json(records.baseline_overview(sport, utc_now(), participant_id=self.account["id"]))
        key = identity(parts[0])
        if len(parts) == 1:
            if history:
                detail = records.detail(key, take_alias=True)
                take = self.space.journal.take(detail["take_id"]) if detail["take_id"] else None
                if take:
                    beats, unknown = active_beats(take)
                    confirmed = {beat["target_s"] for beat in beats}
                    superseded = {event["supersedes"] for event in take["events"] if "supersedes" in event}
                    gaps = [event["beat"]["target_s"] for event in take["events"]
                            if event["kind"] == "beat" and event["seq"] not in superseded
                            and event["beat"]["target_s"] not in confirmed]
                    gaps.extend(event.get("target_s", event["at_s"]) for event in take["events"] if event["kind"] == "missed")
                    output_delays = [r["output_delay_s"] for r in take["receipts"] if r["kind"] == "scheduled"
                                     and type(r.get("output_delay_s")) in (int, float) and 0 <= r["output_delay_s"] < 10]
                    detail["take"] = {"id": take["id"], "status": take["status"], "duration": take["duration"],
                                      "assessment": take["snapshot"].get("assessment"), "playback": beats,
                                      "song": detail["sport"] == "running" or bool(detail["guidance"]),
                                      "gaps": sorted(gaps),
                                      "unknown": unknown, "guide": take_review(take),
                                      "output_delay_ms": round(1000 * median(output_delays)) if output_delays else None}
                detail["baseline"] = records.baseline(detail["id"])
                detail["previous"] = detail["baseline"]["previous"]
                return self.send_json(detail)
            detail = records.detail(key)
            detail["baseline"] = records.baseline(key)
            return self.send_json(detail)
        if parts[1:] == ["baseline"]:
            return self.send_json(records.baseline(key))
        if parts[1:] == ["raw"]:
            return self.send_content(records.raw(key), "text/csv", headers=[
                ("Content-Disposition", 'attachment; filename="BeatDance-motion-raw.csv"')])
        raise LookupError

    def change_rhythms(self, action, data):
        records = self.space.records
        if action == "import":
            value = data.get("csv")
            if not isinstance(value, str) or len(value) > 16_000_000:
                raise ValueError("请选择有效的运动 CSV（最大 12 MB）。")
            return self.send_json(records.import_csv(b64decode(value, validate=True), data.get("sport"),
                                                     data.get("started"), synthetic=data.get("synthetic") is True))
        if action in {"delete", "classify"}:
            sport = sport_id(data.get("sport")) if action == "classify" else None
            records.change(identity(data.get("id")), sport)
            return self.send_json({"ok": True})
        if action == "baseline-inclusion":
            included = data.get("include_in_baseline")
            if type(included) is not bool:
                raise ValueError("基线纳入标记无效。")
            records.set_baseline_inclusion(identity(data.get("id")), included)
            return self.send_json({"ok": True, "include_in_baseline": included})
        raise LookupError

    def upload_wav(self, path):
        import io
        import wave
        parts = path.removeprefix("/api/wav/").split("/")
        if len(parts) != 3:
            raise ValueError("导出路径无效。")
        key, revision, job = map(identity, parts)
        size = int(self.headers.get("Content-Length", 0))
        if not 44 < size <= 54_000_000 or self.headers.get_content_type() != "audio/wav":
            raise ValueError("WAV 大小或格式无效。")
        content = self.rfile.read(size)
        try:
            with wave.open(io.BytesIO(content), "rb") as audio:
                frames = audio.getnframes()
                if (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) != (1, 2, 44100):
                    raise ValueError("仅支持单声道 44.1 kHz、16 位 PCM WAV。")
                if frames < 1 or len(audio.readframes(frames)) != frames * 2:
                    raise ValueError("WAV 音频数据不完整。")
        except (wave.Error, EOFError) as error:
            raise ValueError("WAV 数据无效。") from error
        self.send_json(self.space.works.export(key, revision, job, "wav", content))

    def bad_request(self, error):
        self.log_error("%s", error)
        message = str(error) if isinstance(error, ValueError) else "无法读写本机文件。"
        self.send_json({"error": message}, HTTPStatus.UNPROCESSABLE_ENTITY)

    def stream(self, params):
        host = self.headers["Host"]
        if not self.account:
            return self.send_json({"error": "请先登录。"}, HTTPStatus.UNAUTHORIZED)
        viewer = params.get("view", [""])[0] == "stage"
        stage_key = params.get("key", [""])[0]
        client = None if viewer else identity(params.get("client", [""])[0])
        key = params.get("id", [None])[0]
        since = max(0, int(params.get("since", [0])[0]))
        access = (self.account["id"], self.account["session"])
        if viewer and not self.projection_allowed(access, stage_key):
            return self.send_json({"error": "找不到该资源。"}, HTTPStatus.NOT_FOUND)
        socket = self.connection
        protocol = ServerProtocol(origins=[f"http://{host}"], max_size=4096)
        request = Request(self.path, Headers(self.headers.items()))
        response = protocol.accept(request)
        protocol.send_response(response)
        self.close_connection = True

        def flush():
            for data in protocol.data_to_send():
                if data:
                    socket.sendall(data)

        flush()
        if protocol.state is not OPEN:
            return
        live = self.server.live
        last_status = 0.0
        last_pulse = None
        first = True
        visual = None
        auth_check = 0
        try:
            while not live.stop.is_set() and protocol.state is OPEN:
                readable, _, _ = select([socket], [], [], 0.015)
                if readable:
                    data = socket.recv(8192)
                    if not data:
                        break
                    protocol.receive_data(data)
                    protocol.events_received()
                    flush()
                now = monotonic()
                if now >= auth_check:
                    auth_check = now + .25
                    if not self.read_account():
                        self.server.release_account(session=access[1])
                        protocol.send_close(1008, "session ended")
                        flush()
                        break
                with live.lock:
                    if viewer and not self.projection_allowed(access, stage_key):
                        protocol.send_close(1008, "projection ended")
                        flush()
                        break
                    owned = self.server.live_access == access
                    if owned and (viewer or self.server.live_client == client):
                        status, current, events = live.poll(client, key, since)
                    else:
                        status = {"server_mono": now, "controller": False, "controller_busy": bool(
                            live.controller or (live.take and not owned)), "state": "waiting", "sources": [], "calibrated": [],
                            "id": None, "last_id": None, "packets": 0}
                        current, events = None, []
                if current != key:
                    key, since = current, 0
                if events:
                    since = events[-1]["seq"]
                pulse = (status.get("guidance") or {}).get("visual")
                pulse_key = pulse["seq"] if pulse else None
                if first or events or pulse_key != last_pulse or status["server_mono"] - last_status >= 0.15:
                    last_status = status["server_mono"]
                    last_pulse = pulse_key
                    if viewer:
                        guide = status.get("guidance")
                        sounding = (guide["visual"] is not None and not status["paused"]
                                    if guide else status["state"] == "locked")
                        if guide:
                            visual = guide["visual"] if sounding else None
                        elif not sounding:
                            visual = None
                        elif events:
                            for event in events:
                                if event["kind"] == "cutoff":
                                    visual = None
                                if event["kind"] == "beat":
                                    beat = event["beat"]
                                    visual = {"beat": beat["beat"], "bpm": beat["drum_bpm"],
                                              "brightness": beat["brightness"], "sport": status.get("sport"),
                                              "cadence": beat.get("step_spm", beat.get("jump_spm")), "seq": event["seq"]}
                        projection_state = "locked" if guide and sounding else status["state"]
                        if guide and not sounding and projection_state == "locked":
                            projection_state = "seeking"
                        rhythm = status["personal_rhythm"]
                        payload = {"version": 1, "state": projection_state, "visual": visual, "sport": status.get("sport"),
                                   "count": status.get("count", 0), "cadence": status.get("cadence"),
                                   "elapsed": max(0, now - status["started_mono"]) if status.get("started_mono") else 0,
                                   "reason": guide.get("reason") if guide else status.get("reason"),
                                   "music_active": sounding if guide else None,
                                   "personal_rhythm": {key: rhythm[key] for key in ("stage", "trend_note")} if rhythm else None,
                                   "muted": status.get("muted", False)}
                    else:
                        payload = {"version": 1, "status": status, "events": events, "backlog": first}
                    protocol.send_text(encode(payload).encode("utf-8"))
                    flush()
                    first = False
        except OSError:
            pass
        finally:
            with live.lock:
                if client is not None and self.server.live_access == access and live.controller == client:
                    # A reconnect with the same id can renew before the lease expires.
                    live.expires = min(live.expires, monotonic() + 0.35)


    def projection_allowed(self, access, key):
        server = self.server
        with server.live.lock:
            return bool(server.live_access == access and server.live.take and server.live.controller
                        and server.stage_access and server.stage_access[0] == server.live.take.id
                        and server.stage_access[1] == server.live.lease_revision
                        and compare_digest(server.stage_access[2].encode(), key.encode()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--setup-admin", action="store_true", help="print a one-time admin setup code")
    mode.add_argument("--backup-library", type=Path, metavar="ZIP", help="back up all accounts with Studio stopped")
    mode.add_argument("--restore-library", type=Path, metavar="ZIP", help="stage an offline full-library restore")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--root", type=Path, default=PROJECT_ROOT, help="workspace containing data/recordings")
    parser.add_argument("--home", type=Path, help="directory for the local Studio database")
    parser.add_argument("--recovery-seconds", type=float, default=RECOVERY_SECONDS)
    args = parser.parse_args()
    if not 1 <= args.recovery_seconds <= 300:
        parser.error("--recovery-seconds must be between 1 and 300")
    if not (args.backup_library or args.restore_library) and not (WEB / "dist" / "studio.js").is_file():
        parser.exit(1, "Build the frontend first: npm --prefix beatdance/studio/web ci "
                       "and npm --prefix beatdance/studio/web run build\n")
    try:
        if args.restore_library:
            home = Path(args.home or args.root / "data" / "studio").resolve()
            instance = InstanceLock(home)
            try:
                print(stage_library(home, args.root.resolve() / "data" / "recordings", args.restore_library))
            finally:
                instance.close()
            return
        with StudioServer(0 if args.backup_library else args.port, args.root, home=args.home,
                          recovery_seconds=args.recovery_seconds) as server:
            if args.backup_library:
                if args.backup_library.suffix.lower() != ".zip" or args.backup_library.exists():
                    raise ValueError("请选择尚不存在的 ZIP 文件作为全库备份。")
                backup_library(server, args.backup_library.resolve())
                print(args.backup_library.resolve())
                return
            url = f"http://127.0.0.1:{server.server_port}"
            if args.setup_admin:
                print(f"Admin setup code: {server.accounts.setup_code()}", flush=True)
            print(f"BeatDance Studio  {url}", flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
    except (ValueError, OSError, DatabaseError, KeyError, BadZipFile) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
