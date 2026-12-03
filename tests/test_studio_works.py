from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4

from beatdance.paths import PROJECT_ROOT
from beatdance.studio.journal import Journal
from beatdance.studio.materials import DEFAULT_ALGORITHM, Materials
from beatdance.studio.midi import midi_bytes
from beatdance.studio.works import Works, mix_content, portable_digest


class WorksTests(unittest.TestCase):
    def test_mix_midi_and_clean_install_package_roundtrip(self):
        with TemporaryDirectory() as folder, TemporaryDirectory() as destination:
            library = Works(Journal(folder), Materials(PROJECT_ROOT))
            key = library.from_material("demo", DEFAULT_ALGORITHM, "motion", True)
            self.assertEqual(library.from_material("demo", DEFAULT_ALGORITHM, "motion", True), key)
            first = library.get(key)
            edit = mix_content(first["body"], {"start": 8, "end": 16, "gains": {"kick": .5}, "tone": .2})
            revision = library.revise(key, first["revision"], edit)
            second = library.get(key)
            self.assertEqual(second["revision"], revision)
            self.assertEqual(second["body"]["duration"], 8)
            self.assertTrue(all(beat["brightness"] == .2 for beat in second["body"]["beats"]))
            self.assertEqual(library.get(key, first["revision"])["body"], first["body"])
            with self.assertRaises(ValueError):
                library.revise(key, first["revision"], edit)
            package = library.package(second, False)
            self.assertNotIn("raw", package)
            copy = Works(Journal(destination), Materials(Path(destination)))
            imported = copy.import_package(package)
            self.assertEqual(copy.import_package(package), imported)
            reloaded = copy.get(imported)["body"]
            self.assertEqual(reloaded["beats"], edit["beats"])
            self.assertEqual(midi_bytes(reloaded), midi_bytes(edit))
            midi = midi_bytes(reloaded)
            self.assertTrue(midi.startswith(b"MThd"))
            self.assertIn(b"\x99\x24", midi)
            job = uuid4().hex
            export = library.export(key, revision, job, "mid", midi)
            self.assertEqual(library.export(key, revision, job, "mid", midi), export)
            self.assertEqual(library.exported(job)[1].read_bytes(), midi)
            tampered = deepcopy(package)
            tampered["content"]["beats"][0]["notes"][0]["track"] = "missing"
            with self.assertRaisesRegex(ValueError, "校验"):
                copy.import_package(tampered)
            tampered["checksum"] = portable_digest({k: v for k, v in tampered.items() if k != "checksum"})
            with self.assertRaisesRegex(ValueError, "轨道"):
                copy.import_package(tampered)

    def test_explicit_raw_inclusion_and_rearrangement(self):
        with TemporaryDirectory() as source, TemporaryDirectory() as destination:
            library = Works(Journal(source), Materials(PROJECT_ROOT))
            key = library.from_material("2026-11-04/125933_337845_8e4eafd3", DEFAULT_ALGORITHM, "motion", False)
            detail = library.get(key)
            package = library.package(detail, True)
            copy = Works(Journal(destination), Materials(Path(destination)))
            reopened = copy.get(copy.import_package(package))
            self.assertEqual(copy.raw_bytes(reopened["body"]), library.raw_bytes(detail["body"]))
            adapted = copy.rearrange(reopened, {"preset": "room-break-v1"})
            self.assertEqual(adapted["preset"], "room-break-v1")
            self.assertTrue(adapted["beats"])
