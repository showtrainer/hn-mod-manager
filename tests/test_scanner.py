"""Scanner tests: a fake game, fake Workshop folder and fake Downloads."""
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from core.game_locator import locate_installs
from core.mod_model import Kind, Location, Status
from core.scanner import scan
from tests.fakes import make_game, make_mod_folder, make_pak, make_uplugin


class ScannerTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.root = make_game(self.tmp / "Hello Neighbor")
        self.mods = self.root / "HelloNeighbor" / "Mods"
        self.workshop = self.tmp / "workshop" / "521890"
        self.workshop.mkdir(parents=True)
        self.downloads = self.tmp / "Downloads"
        self.downloads.mkdir()

    def tearDown(self):
        self._tmp.cleanup()

    def run_scan(self, version="4.20.2.0"):
        [game] = locate_installs([self.root], steam_roots=[], epic_manifest_dir=self.tmp / "x",
                                 common_paths=[], read_version=lambda exe: version)
        return scan(game, user_dirs=[self.downloads], workshop_dirs=[self.workshop], seven_zip=None)

    def find(self, result, name, location=None):
        hits = [m for m in result.mods if m.name == name and (location is None or m.location == location)]
        self.assertEqual(len(hits), 1, f"expected one {name!r}, got {[(m.name, m.location) for m in result.mods]}")
        return hits[0]

    def codes(self, mod):
        return {f.code for f in mod.findings}

    # ---- Mods folder --------------------------------------------------------

    def test_good_mod_is_ok(self):
        make_mod_folder(self.mods / "Good Mod Folder", "GoodMod", friendly="Good Mod", version="2.1")
        r = self.run_scan()
        m = self.find(r, "Good Mod")
        self.assertEqual(m.status, Status.OK, m.findings)
        self.assertEqual(m.plugin.version_name, "2.1")
        self.assertEqual(m.key, "goodmod")

    def test_uplugin_without_pak_is_broken(self):  # the real "GM" case
        make_mod_folder(self.mods / "GM", "GM", pak=False)
        m = self.find(self.run_scan(), "GM")
        self.assertEqual(m.status, Status.BROKEN)
        self.assertIn("MISSING_PAK", self.codes(m))

    def test_pak_without_uplugin(self):
        make_mod_folder(self.mods / "NoPlugin", "NoPlugin", uplugin=False)
        m = self.find(self.run_scan(), "NoPlugin")
        self.assertEqual(m.kind, Kind.LOOSE_PAK)
        self.assertEqual(m.status, Status.BROKEN)
        self.assertIn("MISSING_UPLUGIN", self.codes(m))

    def test_nested_folder(self):
        make_mod_folder(self.mods / "Foxy" / "Foxy", "Foxy")
        m = self.find(self.run_scan(), "Foxy")
        self.assertEqual(m.status, Status.BROKEN)
        self.assertIn("NESTED_FOLDER", self.codes(m))
        self.assertEqual(m.top_folder, self.mods / "Foxy")

    def test_pak_next_to_uplugin_is_misplaced(self):
        make_uplugin(self.mods / "Flat" / "Flat.uplugin")
        make_pak(self.mods / "Flat" / "Flat.pak", plugin="Flat")
        m = self.find(self.run_scan(), "Flat")
        self.assertIn("PAK_MISPLACED", self.codes(m))
        self.assertEqual(m.status, Status.BROKEN)

    def test_loose_pak_and_archive_in_mods(self):
        make_pak(self.mods / "Loose.pak", plugin="Loose")
        with zipfile.ZipFile(self.mods / "Zipped.zip", "w") as z:
            z.writestr("Zipped/Zipped.uplugin", json.dumps({"FriendlyName": "Zipped Mod"}))
            z.writestr("Zipped/Content/Paks/WindowsNoEditor/Zipped.pak", b"x")
        r = self.run_scan()
        loose = self.find(r, "Loose")
        self.assertIn("PAK_LOOSE_IN_MODS", self.codes(loose))
        z = self.find(r, "Zipped Mod")
        self.assertEqual(z.kind, Kind.ARCHIVE)
        self.assertIn("NOT_EXTRACTED", self.codes(z))
        self.assertEqual(z.status, Status.BROKEN)

    def test_empty_folder(self):
        (self.mods / "Nothing").mkdir()
        m = self.find(self.run_scan(), "Nothing")
        self.assertIn("EMPTY_FOLDER", self.codes(m))

    def test_corrupt_pak(self):
        make_mod_folder(self.mods / "Bad", "Bad", pak=False)
        p = self.mods / "Bad" / "Content" / "Paks" / "WindowsNoEditor" / "Bad.pak"
        p.parent.mkdir(parents=True)
        p.write_bytes(b"partial download")
        m = self.find(self.run_scan(), "Bad")
        self.assertIn("BAD_PAK", self.codes(m))

    def test_plugin_name_mismatch(self):
        make_uplugin(self.mods / "M" / "Renamed.uplugin")
        make_pak(self.mods / "M" / "Content" / "Paks" / "WindowsNoEditor" / "Renamed.pak", plugin="Original")
        m = self.find(self.run_scan(), "Renamed")
        self.assertIn("PLUGIN_NAME_MISMATCH", self.codes(m))
        self.assertEqual(m.status, Status.WARNING)

    def test_folder_name_can_differ_from_plugin(self):  # like "The Neighbor's Chasing Forever! V 0.2.0"
        make_mod_folder(self.mods / "Some Long Name! V 0.2.0", "ShortName")
        m = self.find(self.run_scan(), "ShortName")
        self.assertEqual(m.status, Status.OK, m.findings)

    def test_engine_mismatch(self):
        make_mod_folder(self.mods / "Old", "Old", engine="4.18.0")
        m = self.find(self.run_scan(), "Old")
        self.assertIn("ENGINE_MISMATCH", self.codes(m))

    def test_duplicate_install(self):
        make_mod_folder(self.mods / "A", "Same")
        make_mod_folder(self.mods / "B", "Same")
        r = self.run_scan()
        dups = [m for m in r.mods if m.key == "same"]
        self.assertEqual(len(dups), 2)
        self.assertTrue(all("DUPLICATE" in self.codes(m) for m in dups))

    def test_two_mods_in_one_folder(self):
        make_mod_folder(self.mods / "Pack" / "One", "One")
        make_mod_folder(self.mods / "Pack" / "Two", "Two")
        r = self.run_scan()
        for name in ("One", "Two"):
            m = self.find(r, name)
            self.assertIn("MULTIPLE_MODS_IN_FOLDER", self.codes(m))
            self.assertIn("NESTED_FOLDER", self.codes(m))
            self.assertEqual(len(m.paks), 1)

    # ---- Workshop -----------------------------------------------------------

    def test_workshop_item_in_and_not_in_mods(self):
        make_mod_folder(self.mods / "Foxy", "Foxy")
        make_mod_folder(self.workshop / "111", "Foxy")
        make_mod_folder(self.workshop / "222", "OnlyOne_Room")
        r = self.run_scan()
        foxy = self.find(r, "Foxy", Location.WORKSHOP)
        self.assertEqual(foxy.status, Status.OK)
        self.assertEqual(foxy.workshop_id, "111")
        room = self.find(r, "OnlyOne_Room")
        self.assertIn("WORKSHOP_NOT_IN_MODS", self.codes(room))
        self.assertEqual(room.status, Status.NOT_INSTALLED)

    def test_empty_workshop_item(self):
        (self.workshop / "333").mkdir()
        m = self.find(self.run_scan(), "Workshop item 333")
        self.assertEqual(m.status, Status.BROKEN)

    # ---- Elsewhere ----------------------------------------------------------

    def test_mod_dropped_in_game_content_folder(self):
        make_mod_folder(self.root / "HelloNeighbor" / "Content" / "Stray", "Stray")
        m = self.find(self.run_scan(), "Stray")
        self.assertEqual(m.location, Location.GAME_OTHER)
        self.assertEqual(m.status, Status.NOT_INSTALLED)

    def test_cef_paks_are_ignored(self):
        r = self.run_scan()
        self.assertEqual(r.mods, [])

    def test_downloads(self):
        make_mod_folder(self.mods / "Foxy", "Foxy")
        make_mod_folder(self.downloads / "Foxy", "Foxy")  # spare copy
        make_mod_folder(self.downloads / "NewMod-main" / "NewMod", "NewMod")  # extracted, not installed
        make_pak(self.downloads / "other_game.pak", files=["OtherGame/Content/A.uasset"])  # ignored
        make_pak(self.downloads / "hn_loose.pak", plugin="LoosePlugin")
        with zipfile.ZipFile(self.downloads / "photos.zip", "w") as z:  # ignored: not a mod
            z.writestr("a.jpg", b"x")
        r = self.run_scan()
        out = {m.name: m for m in r.by_location(Location.OUTSIDE)}
        self.assertEqual(set(out), {"Foxy", "NewMod", "LoosePlugin"})
        self.assertEqual(out["Foxy"].status, Status.COPY)
        self.assertEqual(out["NewMod"].status, Status.NOT_INSTALLED)
        self.assertEqual(out["LoosePlugin"].status, Status.NOT_INSTALLED)

    def test_unreadable_rar_only_reported_if_name_hints_hn(self):
        (self.downloads / "HelloNeighbor_SuperMod.rar").write_bytes(b"Rar!")
        (self.downloads / "random.rar").write_bytes(b"Rar!")
        names = [m.name for m in self.run_scan().mods]
        self.assertEqual(names, ["HelloNeighbor_SuperMod"])


if __name__ == "__main__":
    unittest.main()


class SevenZipListingTests(unittest.TestCase):
    def test_never_waits_for_a_password(self):
        """A password-protected .rar used to make 7-Zip wait 60 s for typed input (twice = 2 min scans)."""
        from unittest import mock
        import subprocess as sp
        from core.scanner import _ArchiveLister
        skipped = []
        with mock.patch("core.scanner.subprocess.run",
                        return_value=sp.CompletedProcess([], 2, "", "Wrong password")) as run:
            self.assertIsNone(_ArchiveLister("7z.exe", skipped).list(Path("x.rar")))
        args, kwargs = run.call_args
        self.assertIn("-pNONE", args[0])
        self.assertIs(kwargs.get("stdin"), sp.DEVNULL)
        self.assertEqual(len(skipped), 1)
