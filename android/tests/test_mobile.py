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
from math import sin, tau
import socket
import sys
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "android" / "app" / "src" / "main" / "python")]
PACKAGED_STUDIO = os.environ.get("BEATDANCE_PACKAGED_STUDIO")
if PACKAGED_STUDIO:
    sys.path.insert(0, str(Path(PACKAGED_STUDIO).resolve()))

from beatdance.studio.materials import demo_samples
from beatdance.studio.records import source_events
from beatdance.imu_udp import FLAT_AXES
from mobile_studio import MobileServer
from mobile_haptics import FILTER_VERSION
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

    @unittest.skipUnless(PACKAGED_STUDIO, "Run the Android-packaged Studio source.")
    def test_motor_markers_filter_motion_without_editing_raw_rows(self):
        import pandas as pd
        from beatdance.counting import AXES

        def report(rows, sport):
            columns = ["segment", "time", *AXES, "haptic_filter"]
            frame = pd.DataFrame(rows, columns=columns)
            original = frame.copy(deep=True)
            events, _, _ = source_events(frame, sport)
            pd.testing.assert_frame_equal(frame, original)
            return [stamp for kind, stamp, _ in events if kind in {"jump", "step"}]

        for sport in ("running", "jump-rope"):
            with self.subTest(sport=sport):
                if sport == "running":
                    samples = [(i * .02, (0., 0., 3.8 if .05 < i * .02 % .36 < .15 else 1.,
                                          0., 135 * sin(i * .02 * tau / .72), 0.)) for i in range(600)]
                else:
                    samples = [(row.device_s, row.axes) for row in islice(demo_samples(), 600)]
                clean = [(0, t, *axes, 0) for t, axes in samples]
                noisy = []
                quiet = []
                for i, (t, axes) in enumerate(samples):
                    # The impulse overlaps the real vertical signal and a separate gyro axis.
                    active = i >= 40 and i % 18 in {3, 4}
                    amplitude = 1.2 if i % 18 == 3 else -.75
                    ax, ay, az, gx, gy, gz = axes
                    noisy.append((0, t, ax, ay, az + amplitude * active, gx, gy,
                                  gz + 65 * active, FILTER_VERSION if active else 0))
                    quiet.append((0, t, 0., 0., 1. + amplitude * active, 0., 0., 65 * active,
                                  FILTER_VERSION if active else 0))
                baseline = report(clean, sport)
                filtered = report(noisy, sport)
                self.assertGreater(len(baseline), 10)
                self.assertEqual(report(quiet, sport), [])
                self.assertLessEqual(abs(len(filtered) - len(baseline)), 2)
                print(f"{sport} marked-motion replay: baseline {len(baseline)}, filtered {len(filtered)}, "
                      "stationary false count 0.")

    @unittest.skipUnless(PACKAGED_STUDIO, "Run the Android-packaged Studio source to exercise its UDP hooks.")
    def test_sampling_demand_and_reconnect_after_address_change(self):
        server = self.device()
        self.start_http(server)
        client, key = str(uuid4()), uuid4().hex
        destination = ("127.0.0.1", 5005)
        device = "beatdance-50084772da90"
        old = self.resources.enter_context(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
        new = self.resources.enter_context(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
        old.bind(("127.0.0.1", 0))
        new.bind(("127.0.0.2", 0))

        def command(action, **values):
            return self.request("/api/live/" + action, {"client": client, "sport": "jump-rope", **values})

        def probe(source, reply=True):
            source.settimeout(1 if reply else .15)
            source.sendto(b"BEATDANCE_DISCOVER_V1 1234abcd", destination)
            if reply:
                self.assertEqual(source.recvfrom(128)[0], b"BEATDANCE_RECEIVER_V1 1234abcd")
            else:
                with self.assertRaises(TimeoutError):
                    source.recvfrom(128)

        def send(source, seq, tag=device):
            source.sendto(encode({"v": 1, "device": tag, "seq": seq, "t_ms": seq * 20,
                                  "acc_g": [0, 0, 1], "gyro_dps": [0, 120, 0]}), destination)

        def wait_for(predicate):
            deadline = monotonic() + 2
            while not predicate():
                self.assertLess(monotonic(), deadline)
                sleep(.02)

        command("control", audio_ready=True)
        command("listen", bind="0.0.0.0", port=5005)
        probe(old, reply=False)
        self.assertTrue(self.request("/api/live/readiness")["wristband_online"])
        command("preview", active=True)
        probe(old)
        send(old, 0)
        wait_for(lambda: server.live.status()["sources"])
        command("claim", ip="127.0.0.1")
        command("start", id=key)
        command("preview", active=False)
        probe(old)
        send(old, 1)
        wait_for(lambda: server.live.status()["packets"] == 1)
        probe(new, reply=False)

        with patch("mobile_studio.SOURCE_TIMEOUT", 0), patch("beatdance.studio.live.SOURCE_TIMEOUT", 0):
            probe(new)
            send(new, 2, "beatdance-000000000000")
            self.assertEqual(server.live.take.owner, "127.0.0.1")
            send(new, 3)
            wait_for(lambda: server.live.take.owner == "127.0.0.2")
        self.assertEqual(server.live.status()["packets"], 2)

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
        client, key = str(uuid4()), uuid4().hex
        source = self.resources.enter_context(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]

        def command(action, **values):
            return self.request("/api/live/" + action, {"client": client, "sport": "jump-rope", **values})

        def send(seq, axes):
            marker = [12345, 0, 1, 20, 60, 0] if seq in (3, 4) else [12345, 0, 0, 0, 0, 0]
            source.sendto(encode({"v": 1, "seq": seq, "t_us": seq * 20000,
                                  "device": "beatdance-50084772da90", "haptic": marker,
                                  **dict(zip(FLAT_AXES, axes))}),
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
        space = next(iter(server.workspaces.values()))
        original_capture = next(space.recordings.rglob("imu_raw.csv")).read_bytes()
        target = self.device()
        self.start_http(target)
        self.request("/api/storage/restore", backup, "application/zip")
        self.assertEqual(len(target.works.list()), 1)
        restored = next(iter(target.workspaces.values()))
        restored_capture = next(restored.recordings.rglob("imu_raw.csv")).read_bytes()
        self.assertEqual(original_capture, restored_capture)
        if PACKAGED_STUDIO:
            self.assertIn(b"haptic_start_ms", restored_capture)
            self.assertIn(b",12345,1,20,60,0,1", restored_capture)
        try:
            self.request("/api/storage/restore", backup, "application/zip")
        except HTTPError as error:
            self.assertEqual(error.code, 422)
        self.assertEqual(len(target.works.list()), 1)
        endpoint = os.environ.get("BEATDANCE_SYNC_TEST_URL")
        if endpoint:
            fresh = self.device()
            credentials = {"login": "test-" + uuid4().hex[:12], "password": "simulation-passphrase"}
            run(server, "register", endpoint, credentials)
            run(server, "sync", endpoint, {})
            run(fresh, "login", endpoint, credentials)
            run(fresh, "sync", endpoint, {})
            records = run(fresh, "recordings", endpoint, {})["rows"]
            self.assertEqual(len(records), 1)
            run(fresh, "download", endpoint, {"id": records[0]["id"]})
            received = next(iter(fresh.workspaces.values()))
            synced_capture = next(received.recordings.rglob("imu_raw.csv")).read_bytes()
            self.assertEqual(original_capture, synced_capture)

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
