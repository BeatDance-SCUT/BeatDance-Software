"""Software acceptance for the v1 network, causal scheduler and journal."""

import json
from pathlib import Path
import socket
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, sleep
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4

from websockets.sync.client import connect

from beatdance.imu_udp import IMUSample, FLAT_AXES
from beatdance.studio.__main__ import StudioServer
from beatdance.studio.journal import Journal
from beatdance.studio.live import Take
from beatdance.studio.profiles import DEFAULT_SNAPSHOT
from beatdance.studio.materials import demo_samples


class LiveTests(unittest.TestCase):
    def test_pause_relock_no_backdated_notes_and_saved_receipts(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            journal = Journal(root / "studio")
            key = uuid4().hex
            take = Take(journal, root / "recordings", key, DEFAULT_SNAPSHOT, "127.0.0.1", 1000)
            try:
                for seq, sample in enumerate(demo_samples()):
                    now = 1000 + sample.device_s * 1.0003 + (seq % 3) * .003
                    if seq == 600:
                        take.interrupt(now, "paused", "test_pause")
                    take.push(IMUSample(seq, round(sample.device_s * 1e6), *sample.axes), now,
                              not 600 <= seq < 650)
                take.finish(1036, "saved")
            finally:
                take.csv.close()
            detail = journal.take(key)
            states = [event["state"] for event in detail["events"] if event["kind"] == "state"]
            self.assertIn("paused", states)
            self.assertIn("lost", states)
            self.assertGreaterEqual(states.count("locked"), 3)
            beats = [event for event in detail["events"] if event["kind"] == "beat"]
            self.assertGreater(len(beats), 35)
            self.assertFalse(any(27 <= event["at_s"] < 28 for event in beats))
            self.assertTrue(all(event["target_mono"] - 1000 >= event["at_s"] + .017 for event in beats))
            targets = [event["target_mono"] for event in beats]
            self.assertGreater(min(b - a for a, b in zip(targets, targets[1:])), .22)
            receipt = {"seq": beats[0]["seq"], "kind": "scheduled", "at_s": beats[0]["beat"]["target_s"]}
            journal.acknowledge(key, [receipt, receipt])
            self.assertEqual(journal.take(key)["receipts"], [receipt])
            self.assertEqual((take.path / "imu_raw.csv").read_text().count("\n"), 1801)

    def test_udp_claim_http_auth_reconnect_and_single_controller(self):
        with TemporaryDirectory() as directory, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as source:
            with StudioServer(0, Path(directory), recovery_seconds=1) as server:
                thread = Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    self.check_http_flow(server, source)
                finally:
                    server.shutdown()
                    thread.join()

    def check_http_flow(self, server, source):
        base = f"http://127.0.0.1:{server.server_port}"
        with urlopen(base + "/api/session", timeout=3) as response:
            token = json.load(response)["token"]
        credentials = json.dumps({"login": "admin", "password": "local-testing",
                                  "code": server.accounts.setup_code()}).encode()
        headers = {"X-Studio-Token": token, "Content-Type": "application/json"}
        with urlopen(Request(base + "/api/account/setup", credentials, headers), timeout=3) as response:
            cookie = response.headers["Set-Cookie"].split(";")[0]
        with urlopen(Request(base + "/api/session", headers={"Cookie": cookie}), timeout=3) as response:
            token = json.load(response)["token"]
        client, viewer, key = (uuid4().hex for _ in range(3))
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as spare:
            spare.bind(("127.0.0.1", 0))
            port = spare.getsockname()[1]

        def post(action, who=client, **data):
            body = json.dumps({"client": who, "sport": "jump-rope", **data}).encode()
            headers = {"X-Studio-Token": token, "Content-Type": "application/json", "Cookie": cookie}
            with urlopen(Request(base + "/api/live/" + action, body, headers), timeout=3) as response:
                return json.load(response)

        with self.assertRaises(HTTPError) as forbidden:
            urlopen(Request(base + "/api/session", headers={"Origin": "https://example.org"}), timeout=3)
        self.assertEqual(forbidden.exception.code, 403)
        post("control")
        with self.assertRaises(HTTPError):
            post("control", viewer)
        with connect(base.replace("http", "ws") + "/api/stream?client=" + client,
                     origin=base, additional_headers={"Cookie": cookie}, proxy=None) as ws:
            self.assertTrue(json.loads(ws.recv(timeout=2))["status"]["controller"])
            post("listen", bind="127.0.0.1", port=port)

            def packet(seq):
                axes = dict(zip(FLAT_AXES, (0, 0, 1, 0, 120, 0)))
                source.sendto(json.dumps({"v": 1, "seq": seq, "t_us": seq * 20_000,
                                          **axes}).encode(), ("127.0.0.1", port))

            packet(0)
            while not json.loads(ws.recv(timeout=2))["status"]["sources"]:
                pass
            post("claim", ip="127.0.0.1")
            post("start", id=key)
            post("start", id=key)
            for seq in range(1, 8):
                packet(seq)
        deadline = monotonic() + 2
        while server.live.controller is not None and monotonic() < deadline:
            sleep(.05)
        self.assertIsNone(server.live.controller)
        post("control", viewer)
        self.assertEqual(post("end", viewer, id=key)["saved"], key)
        self.assertEqual(post("end", viewer, id=key)["saved"], key)
        take = server.journal.take(key)
        self.assertEqual(take["status"], "saved")
        self.assertIn("controller_disconnected", [event.get("reason") for event in take["events"]])


if __name__ == "__main__":
    unittest.main()
