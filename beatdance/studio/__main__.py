"""Run the offline composition studio on the loopback interface."""

import argparse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from ..paths import PROJECT_ROOT
from .materials import DEFAULT_ALGORITHM, MaterialNotFound, Materials


WEB = Path(__file__).with_name("web")
ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/studio.css": ("studio.css", "text/css; charset=utf-8"),
    "/dist/studio.js": ("dist/studio.js", "text/javascript; charset=utf-8"),
    "/dist/cover.js": ("dist/cover.js", "text/javascript; charset=utf-8"),
    "/dist/audio.js": ("dist/audio.js", "text/javascript; charset=utf-8"),
    "/dist/timing.js": ("dist/timing.js", "text/javascript; charset=utf-8"),
}


class StudioServer(ThreadingHTTPServer):
    def __init__(self, port, root=PROJECT_ROOT):
        self.materials = Materials(root)
        super().__init__(("127.0.0.1", port), StudioHandler)


class StudioHandler(BaseHTTPRequestHandler):
    def send_content(self, body, content_type, status=HTTPStatus.OK):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; media-src 'self' blob:; object-src 'none'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(body)

    def send_json(self, data, status=HTTPStatus.OK):
        self.send_content(json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8"),
                          "application/json; charset=utf-8", status)

    def do_GET(self):
        port = self.server.server_port
        host = self.headers.get("Host")
        if (host not in {f"127.0.0.1:{port}", f"localhost:{port}"}
                or self.headers.get("Origin") not in {None, f"http://{host}"}
                or self.headers.get("Sec-Fetch-Site") in {"cross-site", "same-site"}):
            self.send_json({"error": "请从本机打开编曲台。"}, HTTPStatus.FORBIDDEN)
            return
        url = urlsplit(self.path)
        try:
            if url.path == "/api/materials":
                self.send_json(self.server.materials.listing())
            elif url.path == "/api/composition":
                params = parse_qs(url.query, keep_blank_values=True)
                key = next((value for value in params.get("id", []) if value), "demo")
                algorithm = params.get("algorithm", [DEFAULT_ALGORITHM])[0]
                self.send_json(self.server.materials.composition(key, algorithm))
            elif url.path in ASSETS:
                path, content_type = ASSETS[url.path]
                self.send_content((WEB / path).read_bytes(), content_type)
            else:
                self.send_json({"error": "找不到该页面。"}, HTTPStatus.NOT_FOUND)
        except MaterialNotFound as error:
            self.send_json({"error": str(error)}, HTTPStatus.NOT_FOUND)
        except (BrokenPipeError, ConnectionResetError):
            return
        except (ValueError, OSError) as error:
            self.log_error("%s", error)
            message = str(error) if isinstance(error, ValueError) else "无法读取素材或应用文件。"
            self.send_json({"error": message}, HTTPStatus.UNPROCESSABLE_ENTITY)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--root", type=Path, default=PROJECT_ROOT,
                        help="workspace containing data/recordings")
    args = parser.parse_args()
    if not (WEB / "dist" / "studio.js").is_file():
        parser.exit(1, "Build the frontend first: npm --prefix beatdance/studio/web ci "
                       "and npm --prefix beatdance/studio/web run build\n")
    with StudioServer(args.port, args.root) as server:
        print(f"BeatDance Studio  http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
