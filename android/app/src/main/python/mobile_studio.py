"""Device-only entry point for the existing Studio core."""

from http.cookies import SimpleCookie
from http import HTTPStatus
from pathlib import Path
from secrets import compare_digest, token_urlsafe
from threading import Lock, Thread
from time import monotonic
import json
from urllib.parse import urlsplit

from beatdance.studio.accounts import ADMIN
from beatdance.studio.live import identity
from beatdance.studio.server import StudioHandler, StudioServer, WEB

import studio_sync


_lock = Lock()
_server = None
MOBILE_ASSETS = {
    "/dist/mobile-tools.js": ("dist/mobile-tools.js", "text/javascript; charset=utf-8"),
    "/mobile-tools.css": ("mobile-tools.css", "text/css; charset=utf-8"),
    "/portrait.css": ("portrait.css", "text/css; charset=utf-8"),
}


class MobileHandler(StudioHandler):
    def do_GET(self):
        asset = MOBILE_ASSETS.get(urlsplit(self.path).path)
        if not asset:
            return super().do_GET()
        if not self.allowed():
            return self.forbidden()
        path, content_type = asset
        try:
            content = (WEB / path).read_bytes()
        except OSError:
            return self.send_json({"error": "移动端资源未打包。"}, HTTPStatus.NOT_FOUND)
        self.send_content(content, content_type)

    def allowed(self):
        if not super().allowed():
            return False
        jar = SimpleCookie(self.headers.get("Cookie", ""))
        value = jar.get("bd_mobile")
        return value is not None and compare_digest(value.value, self.server.mobile_key)

    def session_cookie(self):
        return self.server.mobile_key

    def read_account(self):
        with self.server.accounts.connect() as db:
            row = db.execute("SELECT id,login,name,preferences FROM accounts WHERE id=?", (ADMIN,)).fetchone()
        return {**dict(row), "session": "android-local", "name": "本机资料库"}

    def change_account(self, action, data):
        if action not in {"preferences", "name"}:
            raise ValueError("云端账号请在 Android 的「云同步」中管理。")
        super().change_account(action, data)

    def log_message(self, _format, *_args):
        pass


class MobileServer(StudioServer):
    def __init__(self, root):
        super().__init__(0, Path(root), recovery_seconds=75)
        self.RequestHandlerClass = MobileHandler
        self.mobile_key = token_urlsafe(32)
        with self.journal.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS deleted_mobile_works (id TEXT PRIMARY KEY);
                CREATE TRIGGER IF NOT EXISTS mark_mobile_work_deleted AFTER DELETE ON works
                BEGIN
                    INSERT OR IGNORE INTO deleted_mobile_works VALUES (OLD.id);
                END;
            """)


def start(root):
    global _server
    with _lock:
        if _server is None:
            server = MobileServer(root)
            Thread(target=server.serve_forever, name="studio-http", daemon=True).start()
            _server = server
    return json.dumps({"origin": f"http://127.0.0.1:{_server.server_port}", "key": _server.mobile_key})


def audio_tick(client, key, cursor):
    live = _server.live
    with live.lock:
        if live.controller != client or not live.take:
            return '{"active":false}'
        state, current, events = live.poll(client, key or None, int(cursor))
        if state.get("pending_beat"):
            events.append(state["pending_beat"])
        return json.dumps({"active": True, "id": current, "now": monotonic(),
                           "muted": state["muted"] or state["paused"],
                           "events": [row for row in events if row["kind"] in {"beat", "cutoff"}]})


def audio_receipt(client, key, seq, at, scheduled):
    try:
        _server.live.command("receipts", {"client": identity(client), "id": identity(key),
                                          "receipts": [{"seq": int(seq), "at_s": float(at),
                                                        "kind": "scheduled" if scheduled else "missed",
                                                        "clock": "android_audio"}]})
    except (LookupError, ValueError):
        pass


def sync(action, endpoint, payload):
    if _server is None:
        raise RuntimeError("Studio 尚未启动。")
    with _lock:
        return json.dumps(studio_sync.run(_server, action, endpoint, json.loads(payload)), ensure_ascii=False)
