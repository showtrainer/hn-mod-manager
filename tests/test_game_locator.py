"""Tests for core.game_locator using fake Steam/Epic folders in a temp directory."""
import json
import tempfile
import unittest
from pathlib import Path

from core import game_locator as gl


def make_game(root: Path, mods=("SomeMod",), exe=True) -> Path:
    """Fake install shaped like the Steam release: loose Content + Mods/<Mod>/.../<Mod>.pak."""
    (root / "HelloNeighbor" / "Content").mkdir(parents=True)
    for name in mods:
        pak_dir = root / "HelloNeighbor" / "Mods" / name / "Content" / "Paks" / "WindowsNoEditor"
        pak_dir.mkdir(parents=True)
        (pak_dir / f"{name}.pak").write_bytes(b"")
    if exe:
        (root / "HelloNeighbor.exe").write_bytes(b"")
    return root


def write_manifest(library: Path, installdir="Hello Neighbor", buildid="1234567", flags="4"):
    steamapps = library / "steamapps"
    steamapps.mkdir(parents=True, exist_ok=True)
    (steamapps / f"appmanifest_{gl.HN_APP_ID}.acf").write_text(
        f'"AppState"\n{{\n\t"appid"\t"{gl.HN_APP_ID}"\n\t"StateFlags"\t"{flags}"\n'
        f'\t"installdir"\t"{installdir}"\n\t"buildid"\t"{buildid}"\n}}\n',
        encoding="utf-8",
    )


def write_library_folders(steam_root: Path, libraries):
    steamapps = steam_root / "steamapps"
    steamapps.mkdir(parents=True, exist_ok=True)
    entries = "".join(
        f'\t"{n}"\n\t{{\n\t\t"path"\t\t"{str(p).replace(chr(92), chr(92) * 2)}"\n\t}}\n'
        for n, p in enumerate(libraries)
    )
    (steamapps / "libraryfolders.vdf").write_text(f'"libraryfolders"\n{{\n{entries}}}\n', encoding="utf-8")


class LocatorTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def locate(self, manual=(), steam_roots=(), epic_dir=None, common=()):
        return gl.locate_installs(
            manual,
            steam_roots=list(steam_roots),
            epic_manifest_dir=epic_dir or self.tmp / "no-epic",
            common_paths=list(common),
            read_version=lambda exe: "4.8.3.0",
        )

    def test_finds_game_in_secondary_steam_library(self):
        steam = self.tmp / "Steam"
        lib2 = self.tmp / "SteamLibrary"
        steam.mkdir()
        write_library_folders(steam, [steam, lib2])
        write_manifest(lib2, buildid="999")
        make_game(lib2 / "steamapps" / "common" / "Hello Neighbor", mods=("A", "B"))

        [inst] = self.locate(steam_roots=[steam])
        self.assertTrue(inst.is_valid)
        self.assertEqual(inst.source, "Steam")
        self.assertEqual(inst.steam_build_id, "999")
        self.assertEqual(inst.steam_library, lib2)
        self.assertEqual(inst.mod_folder_count, 2)
        self.assertIsNone(inst.paks_dir)
        self.assertEqual(inst.exe_version, "4.8.3.0")
        self.assertEqual(inst.problems, [])

    def test_old_libraryfolders_format(self):
        steam = self.tmp / "Steam"
        lib2 = self.tmp / "Old Lib"
        (steam / "steamapps").mkdir(parents=True)
        (steam / "steamapps" / "libraryfolders.vdf").write_text(
            '"LibraryFolders"\n{\n"TimeNextStatsReport" "1"\n"1" "%s"\n}\n' % str(lib2).replace("\\", "\\\\"),
            encoding="utf-8",
        )
        write_manifest(lib2)
        make_game(lib2 / "steamapps" / "common" / "Hello Neighbor")
        [inst] = self.locate(steam_roots=[steam])
        self.assertTrue(inst.is_valid)

    def test_steam_partial_install_is_flagged(self):
        steam = self.tmp / "Steam"
        write_manifest(steam, flags="1026")  # updating, bit 4 not set
        make_game(steam / "steamapps" / "common" / "Hello Neighbor")
        [inst] = self.locate(steam_roots=[steam])
        self.assertTrue(inst.is_valid)
        self.assertTrue(any("not fully installed" in p for p in inst.problems))

    def test_steam_manifest_but_files_missing(self):
        steam = self.tmp / "Steam"
        write_manifest(steam)
        [inst] = self.locate(steam_roots=[steam])
        self.assertFalse(inst.is_valid)
        self.assertIn("Folder does not exist.", inst.problems)

    def test_steam_folder_without_manifest(self):
        steam = self.tmp / "Steam"
        make_game(steam / "steamapps" / "common" / "Hello Neighbor")
        [inst] = self.locate(steam_roots=[steam])
        self.assertTrue(inst.is_valid)
        self.assertTrue(any("no manifest" in p for p in inst.problems))

    def test_epic_manifest_matches_hn_but_not_hn2(self):
        epic = self.tmp / "Manifests"
        epic.mkdir()
        hn = make_game(self.tmp / "Epic" / "HelloNeighbor")
        hn2 = make_game(self.tmp / "Epic" / "HelloNeighbor2")
        (epic / "a.item").write_text(json.dumps({"DisplayName": "Hello Neighbor", "InstallLocation": str(hn)}))
        (epic / "b.item").write_text(json.dumps({"DisplayName": "Hello Neighbor 2", "InstallLocation": str(hn2)}))
        (epic / "c.item").write_text("not json")
        [inst] = self.locate(epic_dir=epic)
        self.assertEqual(inst.source, "Epic")
        self.assertEqual(inst.root, hn)

    def test_manual_path_inside_game_walks_up(self):
        game = make_game(self.tmp / "Games" / "HN")
        [inst] = self.locate(manual=[game / "HelloNeighbor" / "Mods" / "SomeMod"])
        self.assertTrue(inst.is_valid)
        self.assertEqual(inst.root, game)
        self.assertEqual(len(inst.notes), 1)

    def test_manual_path_that_is_not_the_game(self):
        other = self.tmp / "SomethingElse"
        other.mkdir()
        [inst] = self.locate(manual=[other])
        self.assertFalse(inst.is_valid)
        self.assertTrue(any("Missing" in p for p in inst.problems))
        self.assertTrue(any("executable" in p for p in inst.problems))

    def test_duplicates_are_merged_and_valid_sorted_first(self):
        steam = self.tmp / "Steam"
        game = make_game(steam / "steamapps" / "common" / "Hello Neighbor")
        bad = self.tmp / "Bad"
        bad.mkdir()
        results = self.locate(manual=[bad, game], steam_roots=[steam], common=[game])
        self.assertEqual([r.root for r in results], [game, bad])
        self.assertEqual(results[0].source, "Steam")

    def test_shipping_exe_found_when_no_root_launcher(self):
        game = make_game(self.tmp / "HN", exe=False)
        ship = game / "HelloNeighbor" / "Binaries" / "Win64" / "HelloNeighbor-Win64-Shipping.exe"
        ship.parent.mkdir(parents=True)
        ship.write_bytes(b"")
        [inst] = self.locate(manual=[game])
        self.assertEqual(inst.exe_path, ship)
        self.assertEqual(inst.problems, [])

    def test_valid_install_without_mods_folder(self):
        game = make_game(self.tmp / "HN", mods=())
        [inst] = self.locate(manual=[game])
        self.assertTrue(inst.is_valid)
        self.assertEqual(inst.problems, [])
        self.assertFalse(inst.mods_dir.is_dir())
        self.assertTrue(any("No HelloNeighbor" in n for n in inst.notes))

    def test_nothing_found(self):
        self.assertEqual(self.locate(), [])


if __name__ == "__main__":
    unittest.main()
