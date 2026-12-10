"""Exercise the mobile adapter and production sync code against simulated devices."""

from contextlib import ExitStack
from hashlib import sha256
from io import BytesIO
from itertools import islice
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4
import json
import os
import socket
import sys
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "android" / "app" / "src" / "main" / "python")]

from beatdance.studio.materials import demo_samples
from beatdance.imu_udp import FLAT_AXES
from mobile_studio import MobileServer
import mobile_studio
from studio_sync import Remote, SYNC_USER_AGENT, encode, run


class MobileTests(unittest.TestCase):
    def setUp(self):
        self.resources = ExitStack()
        self.addCleanup(self.resources.close)

    def device(self):
        directory = self.resources.enter_context(TemporaryDirectory())
        return self.resources.enter_context(MobileServer(directory))

    def start_http(self, server):
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.resources.callback(thread.join, 2)
        self.resources.callback(server.shutdown)
        self.endpoint = f"http://127.0.0.1:{server.server_port}"
        self.headers = {"Cookie": "bd_mobile=" + server.mobile_key}
        self.headers["X-Studio-Token"] = self.request("/api/session")["token"]

    def request(self, path, data=None, mime="application/json"):
        with urlopen(Request(self.endpoint + path, data if isinstance(data, bytes) else encode(data) if data is not None else None,
                             {**self.headers, "Content-Type": mime}), timeout=7) as response:
            return json.load(response) if "json" in response.headers["Content-Type"] else response.read()

    def test_remote_identifies_android_and_reports_edge_rejection(self):
        endpoint = "https://api.anota.best"
        response = HTTPError(endpoint + "/v1/changes", 403, "Forbidden", {"cf-ray": "simulated-ray"},
                             BytesIO(b"error code: 1010"))
        with patch("studio_sync.urlopen", side_effect=response) as request:
            with self.assertRaisesRegex(ValueError, "Cloudflare.*1010.*simulated-ray"):
                Remote(endpoint).request("/v1/changes")
        self.assertEqual(request.call_args.args[0].get_header("User-agent"), SYNC_USER_AGENT)

    def test_offline_training_keeps_lease_without_websocket_and_round_trips_zip(self):
        server = self.device()
        self.start_http(server)
        with self.assertRaises(HTTPError) as untrusted:
            urlopen(self.endpoint + "/api/session", timeout=3)
        self.assertEqual(untrusted.exception.code, 403)
        client, key = uuid4().hex, uuid4().hex
        source = self.resources.enter_context(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]

        def command(action, **values):
            return self.request("/api/live/" + action, {"client": client, "sport": "jump-rope", **values})

        def send(seq, axes):
            source.sendto(encode({"v": 1, "seq": seq, "t_us": seq * 20000, **dict(zip(FLAT_AXES, axes))}),
                          ("127.0.0.1", port))

        command("control", audio_ready=True)
        command("listen", bind="127.0.0.1", port=port)
        send(0, (0, 0, 1, 0, 120, 0))
        deadline = monotonic() + 3
        while not server.live.status()["sources"] and monotonic() < deadline:
            sleep(.02)
        command("claim", ip="127.0.0.1")
        command("start", id=key)
        old = mobile_studio._server
        mobile_studio._server = server
        try:
            cursor = 0
            for seq, sample in enumerate(islice(demo_samples(), 280), 1):
                send(seq, sample.axes)
                state = json.loads(mobile_studio.audio_tick(client, key, cursor))
                self.assertTrue(state["active"])
                for event in state["events"]:
                    cursor = max(cursor, event["seq"])
                    if event["kind"] == "beat":
                        mobile_studio.audio_receipt(client, key, event["seq"], event["at_s"], True)
                sleep(.02)
        finally:
            mobile_studio._server = old
        self.assertEqual(command("end", id=key)["saved"], key)
        take = server.journal.take(key)
        self.assertGreater(len(take["events"]), 5)
        work = server.works.from_take(key)
        detail = server.works.get(work)
        self.assertTrue(detail["revisions"])
        backup = self.request("/api/storage/backup", {"raw": True})
        target = self.device()
        self.start_http(target)
        self.request("/api/storage/restore", backup, "application/zip")
        self.assertEqual(len(target.works.list()), 1)
        try:
            self.request("/api/storage/restore", backup, "application/zip")
        except HTTPError as error:
            self.assertEqual(error.code, 422)
        self.assertEqual(len(target.works.list()), 1)

    @unittest.skipUnless(os.environ.get("BEATDANCE_SYNC_TEST_URL"), "Wrangler 模拟服务未启动")
    def test_two_devices_keep_conflicting_work_revisions_and_fetch_raw(self):
        endpoint = os.environ["BEATDANCE_SYNC_TEST_URL"]
        device_a, device_b = self.device(), self.device()
        credentials = {"login": "test-" + uuid4().hex[:12], "password": "simulation-passphrase"}
        asset = max(ROOT.glob("data/recordings/*/*/imu_raw.csv"), key=lambda path: path.stat().st_size)
        source = asset.read_bytes()
        before = device_a.workspaces[next(iter(device_a.workspaces))]
        after = device_b.workspaces[next(iter(device_b.workspaces))]
        before.records.import_csv(source, "running")
        body = {"beats": [], "duration": 4, "sport": "running", "song": False}
        work = before.works.create("模拟编曲", body)
        run(device_a, "register", endpoint, credentials)
        run(device_a, "sync", endpoint, {})
        run(device_b, "login", endpoint, credentials)
        run(device_b, "sync", endpoint, {})
        self.assertEqual(after.works.get(work)["title"], "模拟编曲")
        id = run(device_b, "recordings", endpoint, {})["rows"][0]["id"]
        self.assertFalse(list(after.recordings.rglob("imu_raw.csv")))
        run(device_b, "download", endpoint, {"id": id})
        downloaded = next(after.recordings.rglob("imu_raw.csv"))
        self.assertEqual(sha256(downloaded.read_bytes()).digest(), sha256(next(before.recordings.rglob("imu_raw.csv")).read_bytes()).digest())
        head = before.works.get(work)["head"]
        rev_a = before.works.revise(work, head, {**body, "duration": 5})
        rev_b = after.works.revise(work, head, {**body, "duration": 6})
        request = Remote.request

        def lost_response(remote, path, method="GET", data=None):
            result = request(remote, path, method, data)
            if method == "POST" and path == "/v1/changes":
                raise ConnectionResetError("simulated response lost after Worker committed")
            return result

        with patch.object(Remote, "request", lost_response), self.assertRaises(ConnectionResetError):
            run(device_a, "sync", endpoint, {})
        for device in (device_a, device_b, device_a, device_b):
            run(device, "sync", endpoint, {})
        for space in (before, after):
            detail = space.works.get(work)
            self.assertEqual(detail["head"], rev_b)
            self.assertEqual({row["id"] for row in detail["revisions"]}, {head, rev_a, rev_b})
        before.works.change(work, {"archived": True})
        before.maintenance.clear_archived(work)
        run(device_a, "sync", endpoint, {})
        run(device_b, "sync", endpoint, {})
        with self.assertRaises(LookupError):
            after.works.get(work)
        stranger = json.loads(Remote(endpoint).request("/v1/auth/register", "POST",
            encode({**credentials, "login": "other-" + uuid4().hex[:12]})))
        other = Remote(endpoint, stranger["token"])
        self.assertEqual(json.loads(other.request("/v1/changes")), {"changes": []})
        self.assertIsNone(other.request("/v1/blobs/" + sha256(downloaded.read_bytes()[:1048576]).hexdigest(), "HEAD"))


if __name__ == "__main__":
    unittest.main()
