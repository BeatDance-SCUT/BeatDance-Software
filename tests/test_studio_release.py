from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from beatdance.paths import PROJECT_ROOT
from beatdance.studio.__main__ import StudioServer
from beatdance.studio.maintenance import unpack_backup
from beatdance.studio.materials import DEFAULT_ALGORITHM


class ReleaseTests(unittest.TestCase):
    def test_backup_to_independent_install_with_privacy_and_restore_checkpoint(self):
        with TemporaryDirectory() as source, TemporaryDirectory() as destination:
            source, destination = Path(source), Path(destination)
            archive = source / "backup.zip"
            with StudioServer(0, PROJECT_ROOT, home=source / "studio") as first:
                profile = first.live.profiles.create("本地档案")
                key = first.works.from_material("2026-11-04/125933_337845_8e4eafd3",
                                                DEFAULT_ALGORITHM, "motion", False)
                first.maintenance.backup(archive, include_raw=False)
                with self.assertRaisesRegex(ValueError, "另一个"):
                    StudioServer(0, PROJECT_ROOT, home=source / "studio")
            with ZipFile(archive) as zip:
                self.assertEqual(set(zip.namelist()), {"studio.sqlite3", "manifest.json"})
            with StudioServer(0, destination) as clean:
                staged = clean.maintenance.stage(archive)
                self.assertFalse(staged["include_raw"])
                self.assertFalse(clean.works.list())
            with StudioServer(0, destination) as restored:
                self.assertEqual(restored.works.list()[0]["id"], key)
                self.assertEqual(restored.live.profiles.list()[0]["id"], profile)
                self.assertIn("已还原", restored.maintenance.storage()["restore_result"])
                self.assertFalse(restored.works.get(key)["body"].get("capture"))
                self.assertTrue((restored.journal.home / "pre-restore.sqlite3").is_file())
                restored.works.change(key, {"archived": True})
                restored.maintenance.clear_archived(key)
                self.assertEqual(restored.works.list(), [])

    def test_restore_rejects_tampered_archive(self):
        with TemporaryDirectory() as root:
            root = Path(root)
            archive = root / "bad.zip"
            with ZipFile(archive, "w") as output:
                output.writestr("manifest.json", '{"format":"beatdance-backup","version":1,"files":{}}')
                output.writestr("../outside", b"test")
            with self.assertRaises(ValueError):
                unpack_backup(archive, root / "verify")
            self.assertFalse((root / "outside").exists())
