"""Local HTTP API and same-origin WebSocket for BeatDance Studio."""

import argparse
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import sys
from tempfile import NamedTemporaryFile
from threading import RLock
import webbrowser
from pathlib import Path
from secrets import compare_digest, token_urlsafe
from select import select
from sqlite3 import Error as DatabaseError
from time import monotonic
from urllib.parse import parse_qs, urlsplit

from websockets.datastructures import Headers
from websockets.http11 import Request
from websockets.protocol import OPEN
from websockets.server import ServerProtocol

from ..paths import PROJECT_ROOT
from .instance import InstanceLock
from .journal import Journal, encode
from .live import RECOVERY_SECONDS, LiveStudio, identity
from .maintenance import BACKUP_MAX, Maintenance, recover_before_start
from .materials import DEFAULT_ALGORITHM, MaterialNotFound, Materials
from .midi import midi_bytes
from .profiles import PRESETS
from .works import MAX_PACKAGE, Works, mix_content


WEB = Path(__file__).with_name("web")
ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/settings": ("settings.html", "text/html; charset=utf-8"),
    "/stage": ("stage.html", "text/html; charset=utf-8"),
    "/works": ("works.html", "text/html; charset=utf-8"),
    "/live": ("live.html", "text/html; charset=utf-8"),
    "/studio.css": ("studio.css", "text/css; charset=utf-8"),
    "/session.css": ("session.css", "text/css; charset=utf-8"),
}
for module in ("studio", "cover", "audio", "timing", "session", "local", "instrument", "works", "analysis", "settings", "stage"):
    ASSETS[f"/dist/{module}.js"] = (f"dist/{module}.js", "text/javascript; charset=utf-8")


class StudioServer(ThreadingHTTPServer):
    def __init__(self, port, root=PROJECT_ROOT, *, home=None, recovery_seconds=RECOVERY_SECONDS):
        super().__init__(("127.0.0.1", port), StudioHandler)
        try:
            root = Path(root).resolve()
            home = Path(home or root / "data" / "studio").resolve()
            recordings = root / "data" / "recordings"
            self.instance = InstanceLock(home)
            self.operations = RLock()
            restore_result = recover_before_start(home, recordings)
            self.materials = Materials(root)
            self.journal = Journal(home)
            self.recover_capture_metadata()
            self.live = LiveStudio(self.journal, recordings, recovery_seconds)
            self.works = Works(self.journal, self.materials)
            self.maintenance = Maintenance(self.journal, self.works, recordings, restore_result)
            self.token = token_urlsafe(32)
        except BaseException:
            self.server_close()
            raise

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

    def authorized(self):
        token = self.headers.get("X-Studio-Token", "")
        return compare_digest(token.encode(), self.server.token.encode())

    def forbidden(self):
        self.send_json({"error": "请从本机打开编曲台或刷新页面。"}, HTTPStatus.FORBIDDEN)

    def do_GET(self):
        if not self.allowed():
            return self.forbidden()
        url = urlsplit(self.path)
        params = parse_qs(url.query, keep_blank_values=True)
        try:
            if url.path == "/api/materials":
                self.send_json(self.server.materials.listing())
            elif url.path == "/api/composition":
                key = next((value for value in params.get("id", []) if value), "demo")
                algorithm = params.get("algorithm", [DEFAULT_ALGORITHM])[0]
                self.send_json(self.server.materials.composition(key, algorithm))
            elif url.path == "/api/session":
                self.send_json({"token": self.server.token}, headers=[
                    ("Set-Cookie", f"studio_session={self.server.token}; Path=/api/stream; HttpOnly; SameSite=Strict")
                ])
            elif url.path == "/api/stream":
                return self.stream(params)
            elif url.path == "/api/clock":
                self.send_json({"server_mono": monotonic()})
            elif url.path == "/api/profiles":
                if not self.authorized():
                    return self.forbidden()
                profile = params.get("id", [None])[0]
                self.send_json({"profiles": self.server.live.profiles.list(),
                                "history": self.server.live.profiles.history(identity(profile)) if profile else [],
                                "presets": {key: value["name"] for key, value in PRESETS.items()},
                                "patterns": {key: value["tracks"] for key, value in PRESETS.items()}})
            elif url.path.startswith("/api/takes"):
                if not self.authorized():
                    return self.forbidden()
                if url.path == "/api/takes":
                    self.send_json(self.server.journal.list_takes())
                else:
                    self.send_json(self.server.journal.take(identity(url.path.removeprefix("/api/takes/"))))
            elif url.path.startswith(("/api/works", "/api/exports/")):
                if not self.authorized():
                    return self.forbidden()
                self.read_work(url.path, params)
            elif url.path == "/api/storage":
                if not self.authorized():
                    return self.forbidden()
                self.send_json(self.server.maintenance.storage())
            elif url.path in ASSETS:
                path, content_type = ASSETS[url.path]
                self.send_content((WEB / path).read_bytes(), content_type)
            else:
                raise LookupError("找不到该页面。")
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            return
        except (LookupError, MaterialNotFound) as error:
            self.send_json({"error": str(error)}, HTTPStatus.NOT_FOUND)
        except (ValueError, OSError, DatabaseError) as error:
            self.bad_request(error)

    def do_POST(self):
        if not self.allowed() or not self.authorized():
            return self.forbidden()
        try:
            path = urlsplit(self.path).path
            if path == "/api/storage/restore":
                return self.upload_backup()
            if path.startswith("/api/wav/"):
                with self.server.operations:
                    return self.upload_wav(path)
            if not path.startswith(("/api/live/", "/api/profiles/", "/api/works/", "/api/storage/")):
                raise LookupError("找不到该操作。")
            size = int(self.headers.get("Content-Length", 0))
            limit = MAX_PACKAGE if path == "/api/works/import" else 32_768
            if not 0 < size <= limit or self.headers.get_content_type() != "application/json":
                raise ValueError("请求大小或格式无效。")
            payload = json.loads(self.rfile.read(size))
            if not isinstance(payload, dict):
                raise ValueError("请求需要 JSON 对象。")
            if path.startswith("/api/storage/"):
                return self.manage_storage(path.removeprefix("/api/storage/"), payload)
            if path.startswith("/api/works/"):
                with self.server.operations:
                    self.change_work(path.removeprefix("/api/works/"), payload)
            elif path.startswith("/api/profiles/"):
                profiles = self.server.live.profiles
                action = path.removeprefix("/api/profiles/")
                if action == "create":
                    self.send_json({"id": profiles.create(payload.get("name"))})
                elif action in {"save", "undo"}:
                    profiles.change(identity(payload.get("id")), payload, undo=action == "undo")
                    self.send_json({"ok": True})
                else:
                    raise LookupError("找不到档案操作。")
            else:
                self.send_json(self.server.live.command(path.removeprefix("/api/live/"), payload))
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            return
        except LookupError as error:
            self.send_json({"error": str(error)}, HTTPStatus.NOT_FOUND)
        except (ValueError, OSError, RecursionError, DatabaseError) as error:
            self.bad_request(error)

    def idle_storage(self):
        if self.server.live.take:
            raise ValueError("请先结束演奏，再备份或还原。")

    def manage_storage(self, action, data):
        maintenance = self.server.maintenance
        if action == "backup":
            with NamedTemporaryFile(dir=self.server.journal.home, suffix=".zip", delete=False) as file:
                path = Path(file.name)
            try:
                with self.server.operations, self.server.live.lock:
                    self.idle_storage()
                    maintenance.backup(path, data.get("raw") is True)
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "application/zip")
                self.send_header("Content-Length", str(path.stat().st_size))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Disposition", 'attachment; filename="BeatDance-backup.zip"')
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
        elif action == "cancel-restore":
            with self.server.operations:
                (self.server.journal.home / "pending-restore.zip").unlink(missing_ok=True)
            self.send_json({"ok": True})
        else:
            raise LookupError("未知存储操作。")

    def upload_backup(self):
        size = int(self.headers.get("Content-Length", 0))
        if not 0 < size <= BACKUP_MAX or self.headers.get_content_type() != "application/zip":
            raise ValueError("请选择 350 MB 以内的 BeatDance 备份 ZIP。")
        with NamedTemporaryFile(dir=self.server.journal.home, suffix=".zip", delete=False) as file:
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
                self.send_json(self.server.maintenance.stage(path))
        finally:
            path.unlink(missing_ok=True)

    def read_work(self, path, params):
        works = self.server.works
        if path == "/api/works":
            self.send_json(works.list())
        elif path.startswith("/api/works/"):
            revision = params.get("revision", [None])[0]
            self.send_json(works.get(identity(path.removeprefix("/api/works/")),
                                     identity(revision) if revision else None))
        elif path.startswith("/api/exports/"):
            export, target = works.exported(identity(path.removeprefix("/api/exports/")))
            mime = {"wav": "audio/wav", "mid": "audio/midi", "json": "application/json"}[export["format"]]
            self.send_content(target.read_bytes(), mime, headers=[
                ("Content-Disposition", f'attachment; filename="BeatDance.{export["format"]}"')
            ])
        else:
            raise LookupError("找不到该作品接口。")

    def change_work(self, action, data):
        works = self.server.works
        if action == "from-take":
            return self.send_json({"id": works.from_take(identity(data.get("id")))})
        if action == "from-material":
            profile = data.get("profile")
            snapshot = self.server.live.profiles.snapshot(identity(profile)) if profile else None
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
        self.send_json(self.server.works.export(key, revision, job, "wav", content))

    def bad_request(self, error):
        self.log_error("%s", error)
        message = str(error) if isinstance(error, ValueError) else "无法读写本机文件。"
        self.send_json({"error": message}, HTTPStatus.UNPROCESSABLE_ENTITY)

    def stream(self, params):
        host = self.headers["Host"]
        cookie = SimpleCookie(self.headers.get("Cookie", ""))
        session = cookie.get("studio_session")
        if session is None or not compare_digest(session.value.encode(), self.server.token.encode()):
            return self.forbidden()
        viewer = params.get("view", [""])[0] == "stage"
        client = None if viewer else identity(params.get("client", [""])[0])
        key = params.get("id", [None])[0]
        since = max(0, int(params.get("since", [0])[0]))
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
        first = True
        visual = None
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
                status, current, events = live.poll(client, key, since)
                if current != key:
                    key, since = current, 0
                if events:
                    since = events[-1]["seq"]
                if first or events or status["server_mono"] - last_status >= 0.15:
                    last_status = status["server_mono"]
                    if viewer:
                        if status["state"] != "locked":
                            visual = None
                        elif events:
                            for event in events:
                                if event["kind"] == "cutoff":
                                    visual = None
                                if event["kind"] == "beat":
                                    beat = event["beat"]
                                    visual = {"beat": beat["beat"], "bpm": beat["drum_bpm"],
                                              "brightness": beat["brightness"]}
                        payload = {"version": 1, "state": status["state"], "visual": visual}
                    else:
                        payload = {"version": 1, "status": status, "events": events, "backlog": first}
                    protocol.send_text(encode(payload).encode("utf-8"))
                    flush()
                    first = False
        except OSError:
            pass
        finally:
            with live.lock:
                if client is not None and live.controller == client:
                    # A reconnect with the same id can renew before the lease expires.
                    live.expires = min(live.expires, monotonic() + 0.35)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int)
    parser.add_argument("--root", type=Path, help="workspace containing data/recordings")
    parser.add_argument("--home", type=Path, help="directory for the local Studio database")
    parser.add_argument("--recovery-seconds", type=float, default=RECOVERY_SECONDS)
    parser.add_argument("--no-browser", action="store_true", help="only start the local server")
    args = parser.parse_args()
    packaged = getattr(sys, "frozen", False)
    appdata = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "BeatDanceStudio"
    root = args.root or (appdata if packaged else PROJECT_ROOT)
    port = args.port if args.port is not None else 8765
    if not 1 <= args.recovery_seconds <= 300:
        parser.error("--recovery-seconds must be between 1 and 300")
    if not (WEB / "dist" / "studio.js").is_file():
        parser.exit(1, "Build the frontend first: npm --prefix beatdance/studio/web ci "
                       "and npm --prefix beatdance/studio/web run build\n")
    try:
        with StudioServer(port, root, home=args.home, recovery_seconds=args.recovery_seconds) as server:
            url = f"http://127.0.0.1:{server.server_port}"
            print(f"BeatDance Studio  {url}", flush=True)
            if packaged and not args.no_browser:
                webbrowser.open(url + "/settings?first=1")
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
    except (ValueError, OSError, DatabaseError) as error:
        print(error, file=sys.stderr)
        if packaged and not args.no_browser and os.name == "nt":
            from ctypes import windll
            windll.user32.MessageBoxW(None, str(error), "BeatDance Studio", 0x10)
        parser.exit(1)


if __name__ == "__main__":
    main()
