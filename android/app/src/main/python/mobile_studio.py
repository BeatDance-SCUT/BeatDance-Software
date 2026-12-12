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
from beatdance.studio.live import SOURCE_TIMEOUT, identity
from beatdance.studio.server import StudioHandler, StudioServer, WEB

from mobile_haptics import Haptics
import studio_sync


_lock = Lock()
_server = None
PREVIEW_SECONDS = 6
DISCOVERY_SECONDS = 7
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

    def live_command(self, action, data):
        if action == "haptic":
            server = self.server
            with server.live.lock:
                client = identity(data.get("client"))
                take = server.live.take
                if not take or client != server.live.controller or identity(data.get("id")) != take.id:
                    raise ValueError("请先开始本次运动。")
                enabled = data.get("enabled")
                if type(enabled) is not bool:
                    raise ValueError("腕带振动状态无效。")
                server.set_haptic(enabled)
                status = server.live.status(client)
            return self.send_json(status)
        if action != "preview":
            return super().live_command(action, data)
        active = data.get("active")
        if type(active) is not bool:
            raise ValueError("腕带预览状态无效。")
        with self.server.live.lock:
            self.server.preview_until = monotonic() + PREVIEW_SECONDS if active else 0
        self.send_json({"ok": True})

    def live_readiness(self):
        result = super().live_readiness()
        with self.server.live.lock:
            self.server.expire_discovery(monotonic())
            result["wristband_online"] = bool(self.server.discovery) or result["paired"]
        return result

    def log_message(self, _format, *_args):
        pass


class MobileServer(StudioServer):
    def __init__(self, root):
        super().__init__(0, Path(root), recovery_seconds=75)
        self.RequestHandlerClass = MobileHandler
        self.mobile_key = token_urlsafe(32)
        self.preview_until = 0
        self.discovery = {}
        self.take_id = self.take_device = None
        self.haptic_pref = Path(root) / "haptic-enabled"
        enabled = self.haptic_pref.is_file() and self.haptic_pref.read_bytes() == b"1"
        self.live.haptics = Haptics(enabled)
        self.live.allow_discovery = self.allow_discovery
        self.live.allow_sample = self.allow_sample
        try:
            self.live.listen("0.0.0.0", 5005)
        except ValueError as error:
            # A port conflict must not prevent opening Studio or choosing another port.
            self.live.error = str(error)
        with self.journal.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS deleted_mobile_works (id TEXT PRIMARY KEY);
                CREATE TRIGGER IF NOT EXISTS mark_mobile_work_deleted AFTER DELETE ON works
                BEGIN
                    INSERT OR IGNORE INTO deleted_mobile_works VALUES (OLD.id);
                END;
            """)

    def set_haptic(self, enabled):
        path = self.haptic_pref.with_suffix(".tmp")
        path.write_bytes(b"1" if enabled else b"0")
        path.replace(self.haptic_pref)
        haptics = self.live.haptics
        if enabled != haptics.enabled:
            haptics.enabled = enabled
            if not enabled:
                haptics.stop(monotonic())

    def expire_discovery(self, now):
        for ip in [ip for ip, seen in self.discovery.items() if now - seen > DISCOVERY_SECONDS]:
            del self.discovery[ip]

    def allow_discovery(self, ip):
        with self.live.lock:
            now = monotonic()
            self.expire_discovery(now)
            if ip in self.discovery or len(self.discovery) < 32:
                self.discovery[ip] = now
            take = self.live.take
            if take:
                device = self.track_take(take)
                seen = self.live.sources.get(take.owner, {}).get("seen", 0)
                return ip == take.owner or (device is not None and now - seen > SOURCE_TIMEOUT)
            return now < self.preview_until

    def track_take(self, take):
        if self.take_id != take.id:
            self.take_id = take.id
            self.take_device = self.live.sources.get(take.owner, {}).get("device")
        return self.take_device

    def allow_sample(self, ip, device):
        # LiveStudio calls this with its lock held, after expiring old sources.
        take = self.live.take
        if not take:
            return True
        expected = self.track_take(take)
        if ip == take.owner:
            if expected is None:
                self.take_device = device
            return expected is None or device == expected
        if expected is not None and device == expected and take.owner not in self.live.sources:
            take.owner = self.live.owner = ip
        return True


def start(root):
    global _server
    with _lock:
        if _server is None:
            server = MobileServer(root)
            Thread(target=server.serve_forever, name="studio-http", daemon=True).start()
            _server = server
    return json.dumps({"origin": f"http://127.0.0.1:{_server.server_port}", "key": _server.mobile_key})


def audio_tick(client, key, cursor):
    try:
        client = identity(client)
    except ValueError:
        return '{"active":false}'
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
