"""Studio 1.1 acceptance checks, using disposable workspaces and known motion."""

from http.cookiejar import CookieJar
import json
from math import sin, tau
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, Request, build_opener
from uuid import uuid4
import unittest

from beatdance.imu_udp import IMUSample
from beatdance.studio.__main__ import StudioServer
from beatdance.studio.accounts import ADMIN
from beatdance.studio.journal import Journal
from beatdance.studio.library import backup_library, before_upgrade, stage_library
from beatdance.studio.live import Take
from beatdance.studio.materials import DEFAULT_ALGORITHM, demo_samples
from beatdance.studio.profiles import DEFAULT_SNAPSHOT
from beatdance.studio.records import summarize
from beatdance.studio.rhythm import MotionSample


class BrowserSession:
    def __init__(self, port):
        self.base = f"http://127.0.0.1:{port}"
        self.cookies = CookieJar()
        self.open = build_opener(HTTPCookieProcessor(self.cookies)).open
        self.token = self.request("/api/session")["token"]

    def request(self, path, data=None, content_type="application/json", binary=False):
        body = json.dumps(data).encode() if isinstance(data, dict) else data
        with self.open(Request(self.base + path, body,
                               {"Content-Type": content_type, "X-Studio-Token": getattr(self, "token", "")}
                               if hasattr(self, "token") else {}), timeout=10) as response:
            return response.read() if binary else json.load(response)

    def authenticate(self, action, name, **data):
        result = self.request("/api/account/" + action, {"login": name, "password": "local-password-11", **data})
        self.token = self.request("/api/session")["token"]
        return result


def running_samples():
    for i in range(600):
        t = i / 100
        moving = t < 2.5 or t > 3.5
        phase = t % .36
        yield MotionSample(0, t, (0, 0, 4.6 if moving and .06 < phase < .13 else 1,
                                  0, 135 * sin(t * tau / .72) if moving else 0, 0))


def make_take(space, sport, start):
    preset = "running-dnb" if sport == "running" else "half-time-v1"
    snapshot = {**DEFAULT_SNAPSHOT, "sport": sport, "preset": preset}
    key = uuid4().hex
    take = Take(space.journal, space.recordings, key, snapshot, "127.0.0.1", 100)
    take.started_utc = start + "T10:00:00+00:00"
    samples = list(running_samples() if sport == "running" else demo_samples())
    for seq, sample in enumerate(samples):
        take.push(IMUSample(seq, round(sample.device_s * 1e6), *sample.axes), 100 + sample.device_s, True)
    take.finish(100 + samples[-1].device_s + .05, "saved")
    with space.journal.connect() as db:
        db.execute("UPDATE takes SET started=? WHERE id=?", (take.started_utc, key))
    saved = space.journal.take(key)
    beats = [event for event in saved["events"] if event["kind"] == "beat"]
    space.journal.acknowledge(key, [{"seq": event["seq"], "kind": "scheduled", "at_s": event["beat"]["target_s"]}
                                    for event in beats])
    return key, saved, beats


class Studio11Tests(unittest.TestCase):
    def test_statistics_and_long_gap_do_not_use_music(self):
        data = summarize("running", [("step", t, span) for t, span in
                         [(0, 0), (.3, 0), (.7, 0), (1.2, 0), (2.5, 0), (2.9, 1), (3.3, 1)]],
                         duration=4, breaks=[(1.3, "pause"), (2.5, "uncertain"), (2.65, "gap"), (2.9, "uncertain")])
        self.assertEqual(data["count"], 7)
        self.assertEqual(data["interval_count"], 4)
        self.assertAlmostEqual(data["frequency"], 150)
        self.assertAlmostEqual(data["variation"], 12.5)
        self.assertAlmostEqual(data["effective"], 1.6)
        self.assertAlmostEqual(data["coverage"], .4)
        self.assertIn([1.3, 2.5, "pause"], data["timeline"])

    def test_sessions_sports_portrait_exports_and_personal_merge(self):
        with TemporaryDirectory() as root:
            with StudioServer(0, root) as server:
                thread = Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    self.check_accounts(server)
                finally:
                    server.shutdown()
                    thread.join()

    def check_accounts(self, server):
        admin = server.workspace({"id": ADMIN})
        legacy = admin.works.from_material("demo", DEFAULT_ALGORITHM, "motion", False)
        setup = server.accounts.setup_code()
        alice, bob = BrowserSession(server.server_port), BrowserSession(server.server_port)
        with self.assertRaises(HTTPError) as unauthed:
            bob.request("/api/works")
        self.assertEqual(unauthed.exception.code, 401)
        self.assertEqual({item["id"] for item in bob.request("/api/materials")["available"]},
                         {"demo", "demo-continuous", "demo-guidance", "demo-start-stop", "demo-running"})
        alice.authenticate("setup", "admin", code=setup)
        b = bob.authenticate("register", "bob")
        bspace = server.workspace({"id": b["account"]["id"]})
        self.assertEqual(alice.request("/api/works")[0]["id"], legacy)
        self.assertEqual(bob.request("/api/works"), [])

        akey, _, rope_beats = make_take(admin, "jump-rope", "2026-11-02")
        second, _, _ = make_take(admin, "jump-rope", "2026-11-06")
        bkey, bsaved, run_beats = make_take(bspace, "running", "2026-11-06")
        self.assertGreater(len(rope_beats), 25)
        self.assertGreater(len(run_beats), 5)
        self.assertTrue(all(beat["target_mono"] - 100 > beat["at_s"] for beat in run_beats))
        self.assertTrue(all("step_spm" in event["beat"] and "jump_spm" not in event["beat"] for event in run_beats))
        self.assertFalse(any(2.9 < event["at_s"] < 3.5 for event in run_beats))
        self.assertTrue(any(event["kind"] == "confirmation" and event["motion"] == "arm" for event in bsaved["events"]))
        self.assertTrue(all(event["beat"]["jump_spm"] > event["beat"]["drum_bpm"] * 1.9 for event in rope_beats))
        opts = "&from=2026-11-01&to=2026-11-30"
        self.assertEqual(len(alice.request("/api/rhythms?sport=jump-rope" + opts)), 2)
        self.assertEqual(len(bob.request("/api/rhythms?sport=running" + opts)), 1)
        self.assertFalse(bob.request("/api/rhythms?sport=jump-rope" + opts))
        self.assertEqual([row["id"] for row in alice.request("/api/records?" + opts[1:])], [second, akey])
        self.assertEqual([row["id"] for row in bob.request("/api/records?" + opts[1:])], [bkey])
        legacy_review = alice.request("/api/records/" + akey)
        self.assertGreater(legacy_review["metrics"]["count"], 0)
        self.assertIsNone(legacy_review["take"]["guide"])
        self.assertTrue(legacy_review["take"]["playback"])
        self.assertFalse(legacy_review["works"])
        run_review = bob.request("/api/records/" + bkey)
        self.assertGreater(run_review["metrics"]["arm_count"], 0)
        self.assertIsNone(run_review["previous"])
        bob.request("/api/takes/assessment", {"id": bkey, "comfort": 9})
        self.assertEqual(bob.request("/api/records/" + bkey)["take"]["assessment"]["comfort"], 9)
        work = alice.request("/api/works/from-take", {"id": second})["id"]
        detail = alice.request("/api/works/" + work)
        duplicate = alice.request("/api/works/duplicate", {"id": work, "revision": detail["revision"], "title": "第二版"})["id"]
        self.assertEqual(alice.request("/api/works/" + duplicate)["record"], second)
        self.assertEqual(len(alice.request("/api/rhythms/" + second)["works"]), 2)
        mixed = alice.request("/api/works/mix", {"id": work, "parent": detail["revision"],
                                              "revision": detail["revision"], "start": 1, "end": 3})["revision"]
        self.assertEqual(alice.request("/api/works/" + work + "?revision=" + mixed)["record"], second)
        self.assertEqual(len(alice.request("/api/rhythms/" + second)["works"]), 3)
        self.assertEqual(len(alice.request("/api/records?sport=jump-rope" + opts)), 2)
        self.assertEqual(len(alice.request("/api/records/" + second)["works"]), 3)
        self.assertEqual(alice.request("/api/rhythms/" + second + "/baseline")["previous"]["id"], akey)
        self.assertEqual(len(alice.request("/api/rhythms?sport=jump-rope" + opts)), 2)
        export = alice.request("/api/works/export", {"id": work, "revision": detail["revision"], "job": uuid4().hex,
                                                    "format": "json"})
        for path in ("/api/works/" + work, "/api/takes/" + akey, "/api/records/" + akey, "/api/rhythms/" + akey + "/raw",
                     "/api/exports/" + export["id"]):
            with self.assertRaises(HTTPError) as private:
                bob.request(path)
            self.assertEqual(private.exception.code, 404)
        bwork = bob.request("/api/works/from-take", {"id": bkey})["id"]
        for browser, key, sport in ((alice, work, "jump-rope"), (bob, bwork, "running")):
            saved = browser.request("/api/works/" + key)
            package = browser.request("/api/works/export", {"id": key, "revision": saved["revision"], "job": uuid4().hex,
                                                           "format": "json"})
            content = browser.request("/api/exports/" + package["id"])
            imported = browser.request("/api/works/import", content)
            self.assertEqual(browser.request("/api/works/" + imported["id"])["body"]["sport"], sport)
        self.assertIn("步/分", bob.request("/api/rhythms/csv?sport=running" + opts, binary=True).decode())
        bcopy = bob.request("/api/storage/backup", {"raw": True}, binary=True)
        restore = alice.request("/api/storage/restore", bcopy, "application/zip")
        self.assertEqual(restore["counts"]["takes"], 1)
        self.assertTrue(alice.request("/api/storage/restore", bcopy, "application/zip")["already_imported"])
        remapped = alice.request("/api/rhythms?sport=running" + opts)
        self.assertEqual(len(remapped), 1)
        self.assertNotEqual(remapped[0]["id"], bkey)
        self.assertEqual(len(alice.request("/api/rhythms/" + remapped[0]["id"])["works"]), 1)
        # Raw histories have a record and cadence without a take or authored music.
        raw = (admin.recordings / admin.journal.take(second)["capture"] / "imu_raw.csv").read_bytes()
        historical = admin.records.import_csv(raw + b"\n", "jump-rope", "2026-10-16T00:00:00+00:00")["id"]
        raw_review = alice.request("/api/records/" + historical)
        self.assertIsNone(raw_review.get("take"))
        self.assertGreater(raw_review["metrics"]["count"], 0)
        self.assertFalse(raw_review["works"])
        alice.request("/api/rhythms/delete", {"id": akey})
        self.assertEqual(len(alice.request("/api/rhythms?sport=jump-rope" + opts)), 1)
        self.assertNotIn(akey, alice.request("/api/rhythms/csv?sport=jump-rope" + opts, binary=True).decode())
        bob.authenticate("recover", "bob", code=b["recovery"])
        with self.assertRaises(HTTPError) as rotated:
            BrowserSession(server.server_port).authenticate("recover", "bob", code=b["recovery"])
        self.assertEqual(rotated.exception.code, 422)

    def test_legacy_checkpoint_and_offline_full_restore(self):
        with TemporaryDirectory() as original, TemporaryDirectory() as restored:
            source = Path(original)
            home = source / "data/studio"
            old = Journal(home)
            take = uuid4().hex
            old.start(take, "2026-12-04T00:00:00+00:00", DEFAULT_SNAPSHOT, "")
            with old.connect() as db:
                db.execute("PRAGMA user_version=2")
            before_upgrade(home, source / "data/recordings")
            Journal(home)
            package = source / "library.zip"
            with StudioServer(0, source) as server:
                self.assertEqual(server.journal.take(take)["status"], "recoverable")
                report = json.loads((home / "migration-1.1.json").read_text(encoding="utf-8"))
                self.assertEqual((report["phase"], report["rows"]["takes"], report["unassigned"]), ("verified", 1, 0))
                result, _ = server.accounts.change("register", {"login": "runner", "password": "a-password"}, None)
                other = server.workspace(result["account"])
                other.works.from_material("demo-running", "running-dnb", "motion", True)
                backup_library(server, package)
            target = Path(restored)
            target_home = target / "data/studio"
            target_home.mkdir(parents=True)
            stage_library(target_home, target / "data/recordings", package)
            with StudioServer(0, target) as server:
                self.assertEqual(server.journal.take(take)["status"], "recoverable")
                self.assertFalse(server.works.list())
                self.assertEqual(server.workspace(result["account"]).works.list()[0]["sport"], "running")
