"""Local HTTP API and same-origin WebSocket for BeatDance Studio."""

import argparse
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from secrets import compare_digest, token_urlsafe
from select import select
from time import monotonic
from urllib.parse import parse_qs, urlsplit

from websockets.datastructures import Headers
from websockets.http11 import Request
from websockets.protocol import OPEN
from websockets.server import ServerProtocol

from ..paths import PROJECT_ROOT
from .journal import Journal, encode
from .live import RECOVERY_SECONDS, LiveStudio, identity
from .materials import DEFAULT_ALGORITHM, MaterialNotFound, Materials
from .profiles import PRESETS


WEB = Path(__file__).with_name("web")
ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/live": ("live.html", "text/html; charset=utf-8"),
    "/studio.css": ("studio.css", "text/css; charset=utf-8"),
    "/session.css": ("session.css", "text/css; charset=utf-8"),
}
for module in ("studio", "cover", "audio", "timing", "session", "local", "instrument"):
    ASSETS[f"/dist/{module}.js"] = (f"dist/{module}.js", "text/javascript; charset=utf-8")


class StudioServer(ThreadingHTTPServer):
    def __init__(self, port, root=PROJECT_ROOT, *, home=None, recovery_seconds=RECOVERY_SECONDS):
        super().__init__(("127.0.0.1", port), StudioHandler)
        try:
            self.materials = Materials(root)
            self.journal = Journal(home or root / "data" / "studio")
            self.live = LiveStudio(self.journal, root / "data" / "recordings", recovery_seconds)
            self.token = token_urlsafe(32)
        except BaseException:
            self.server_close()
            raise

    def server_close(self):
        try:
            if hasattr(self, "live"):
                self.live.close()
        finally:
            super().server_close()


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
            elif url.path in ASSETS:
                path, content_type = ASSETS[url.path]
                self.send_content((WEB / path).read_bytes(), content_type)
            else:
                raise LookupError("找不到该页面。")
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            return
        except (LookupError, MaterialNotFound) as error:
            self.send_json({"error": str(error)}, HTTPStatus.NOT_FOUND)
        except (ValueError, OSError) as error:
            self.bad_request(error)

    def do_POST(self):
        if not self.allowed() or not self.authorized():
            return self.forbidden()
        try:
            path = urlsplit(self.path).path
            if not path.startswith(("/api/live/", "/api/profiles/")):
                raise LookupError("找不到该操作。")
            size = int(self.headers.get("Content-Length", 0))
            if not 0 < size <= 32_768 or self.headers.get_content_type() != "application/json":
                raise ValueError("请求大小或格式无效。")
            payload = json.loads(self.rfile.read(size))
            if not isinstance(payload, dict):
                raise ValueError("请求需要 JSON 对象。")
            if path.startswith("/api/profiles/"):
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
        except (ValueError, OSError, RecursionError) as error:
            self.bad_request(error)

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
        client = identity(params.get("client", [""])[0])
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
                    protocol.send_text(encode({
                        "version": 1, "status": status, "events": events, "backlog": first,
                    }).encode("utf-8"))
                    flush()
                    first = False
        except OSError:
            pass
        finally:
            with live.lock:
                if live.controller == client:
                    # A reconnect with the same id can renew before the lease expires.
                    live.expires = min(live.expires, monotonic() + 0.35)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--root", type=Path, default=PROJECT_ROOT, help="workspace containing data/recordings")
    parser.add_argument("--home", type=Path, help="directory for the local Studio database")
    parser.add_argument("--recovery-seconds", type=float, default=RECOVERY_SECONDS)
    args = parser.parse_args()
    if args.recovery_seconds < 1:
        parser.error("--recovery-seconds must be at least one second")
    if not (WEB / "dist" / "studio.js").is_file():
        parser.exit(1, "Build the frontend first: npm --prefix beatdance/studio/web ci "
                       "and npm --prefix beatdance/studio/web run build\n")
    with StudioServer(args.port, args.root, home=args.home, recovery_seconds=args.recovery_seconds) as server:
        print(f"BeatDance Studio  http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
