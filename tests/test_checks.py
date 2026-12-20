"""Milestone 6 checks: clashes between mods, paks too new for the game, misnamed files,
unfinished downloads and Workshop items Steam hasn't (fully) downloaded."""
import tempfile
import unittest
from pathlib import Path

from core.fix_model import Action
from core.fixer import Fixer
from core.game_locator import locate_installs
from core.mod_model import DISABLED_DIR_NAME, Location, Severity, Status
from core.rules import diagnose
from core.scanner import EXPECTED_PAK_DIR, scan
from tests.fakes import make_game, make_mod_folder, make_pak, make_uplugin

MAP = "HelloNeighbor/Content/Maps/House.umap"
BP = "HelloNeighbor/Content/Objects/BP_Objects/BP_Door.uasset"
TEXTURE = "HelloNeighbor/Content/Objects/Textures/wall_dif.uasset"
EDITOR = "Engine/Content/Tutorial/BlueprintTutorials/TutorialAssets/Blueprint_64x.uasset"


class CheckTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.root = make_game(self.tmp / "Hello Neighbor")
        self.hn = self.root / "HelloNeighbor"
        self.mods = self.hn / "Mods"
        self.workshop = self.tmp / "steamapps" / "workshop" / "content" / "521890"
        self.workshop.mkdir(parents=True)
        self.downloads = self.tmp / "Downloads"
        self.downloads.mkdir()

    def tearDown(self):
        self._tmp.cleanup()

    def game(self):
        [g] = locate_installs([self.root], steam_roots=[], epic_manifest_dir=self.tmp / "x",
                              common_paths=[], read_version=lambda exe: "4.20.2.0")
        return g

    def scan(self):
        return scan(self.game(), user_dirs=[self.downloads], workshop_dirs=[self.workshop], seven_zip=None)

    def mod(self, result, name, location=Location.MODS):
        return next(m for m in result.mods if m.name == name and m.location == location)

    def codes(self, mod):
        return {f.code for f in mod.findings}

    def fix_all(self):
        result = self.scan()
        diag = diagnose(result)
        report = Fixer(self.game(), seven_zip=None, is_game_running=lambda: False).apply(diag.plan, "test")
        self.assertTrue(report.ok, report)
        return report

    # ---------------------------------------------------------------- clashes
    def test_gameplay_clash_is_a_warning_with_one_issue(self):
        make_mod_folder(self.mods / "A", "A", files={MAP: "a", TEXTURE: "same"})
        make_mod_folder(self.mods / "B", "B", files={MAP: "b", TEXTURE: "same"})
        result = self.scan()
        a, b = self.mod(result, "A"), self.mod(result, "B")
        for m, other in ((a, b), (b, a)):
            self.assertIn("CONFLICT", self.codes(m))
            self.assertEqual(m.status, Status.WARNING)
            f = next(f for f in m.findings if f.code == "CONFLICT")
            self.assertIn(other.name, f.message)
            self.assertIn("1 of the same", f.message, "identical texture must not count")
        diag = diagnose(result)
        clashes = [i for i in diag.issues if i.code == "CONFLICT"]
        self.assertEqual(len(clashes), 1, "one issue per pair")
        self.assertFalse(clashes[0].automatic)
        self.assertEqual(diag.plan, [], "never auto-disables either mod")

    def test_cosmetic_clash_is_only_a_note(self):
        make_mod_folder(self.mods / "A", "A", files={TEXTURE: "a"})
        make_mod_folder(self.mods / "B", "B", files={TEXTURE: "b"})
        result = self.scan()
        a = self.mod(result, "A")
        self.assertIn("CONFLICT_MINOR", self.codes(a))
        self.assertEqual(a.status, Status.OK)
        self.assertEqual(diagnose(result).issues, [])

    def test_identical_or_editor_only_files_are_not_clashes(self):
        make_mod_folder(self.mods / "A", "A", files={MAP: "same", BP: "same", EDITOR: "a"})
        make_mod_folder(self.mods / "B", "B", files={MAP: "same", BP: "same", EDITOR: "b"})
        result = self.scan()
        for name in "AB":
            self.assertFalse(self.codes(self.mod(result, name)) & {"CONFLICT", "CONFLICT_MINOR"})

    def test_disabled_and_workshop_copies_dont_clash(self):
        make_mod_folder(self.mods / "A", "A", files={BP: "a"})
        make_mod_folder(self.hn / DISABLED_DIR_NAME / "B", "B", files={BP: "b"})
        make_mod_folder(self.workshop / "9", "C", files={BP: "c"})
        result = self.scan()
        self.assertNotIn("CONFLICT", self.codes(self.mod(result, "A")))

    def test_same_mod_twice_is_a_duplicate_not_a_clash(self):
        make_mod_folder(self.mods / "A", "A", files={BP: "a"})
        make_mod_folder(self.mods / "A copy", "A", files={BP: "b"})
        result = self.scan()
        for m in result.by_location(Location.MODS):
            self.assertIn("DUPLICATE", self.codes(m))
            self.assertNotIn("CONFLICT", self.codes(m))

    # ---------------------------------------------------------------- pak version
    def test_pak_too_new_in_mods(self):
        make_mod_folder(self.mods / "New", "New", pak_version=8)
        make_mod_folder(self.mods / "Ok", "Ok")
        result = self.scan()
        new = self.mod(result, "New")
        self.assertIn("PAK_TOO_NEW", self.codes(new))
        self.assertEqual(new.status, Status.BROKEN)
        self.assertNotIn("PAK_TOO_NEW", self.codes(self.mod(result, "Ok")))
        diag = diagnose(result)
        issues = diag.for_mod(new)
        self.assertTrue(any(not i.automatic for i in issues))
        self.assertTrue(any(i.optional and i.steps[0].action == Action.DISABLE for i in issues))
        self.assertEqual(diag.plan, [])

    def test_pak_too_new_is_not_installed_from_outside(self):
        make_mod_folder(self.downloads / "hn_newmod", "NewMod", pak_version=8)
        make_mod_folder(self.workshop / "5", "WsNew", pak_version=8)
        result = self.scan()
        out = self.mod(result, "NewMod", Location.OUTSIDE)
        ws = self.mod(result, "WsNew", Location.WORKSHOP)
        self.assertNotIn("NOT_IN_MODS", self.codes(out))
        self.assertNotIn("WORKSHOP_NOT_IN_MODS", self.codes(ws))
        self.assertEqual(diagnose(result).plan, [])

    # ---------------------------------------------------------------- misnamed files
    def test_pak_txt_is_renamed(self):
        folder = make_mod_folder(self.mods / "Foo", "Foo", pak=False)
        make_pak(folder / EXPECTED_PAK_DIR / "Foo.pak.txt", plugin="Foo")
        result = self.scan()
        foo = self.mod(result, "Foo")
        self.assertIn("BAD_FILENAME", self.codes(foo))
        self.assertNotIn("MISSING_PAK", self.codes(foo), "the misnamed file explains the missing pak")
        [step] = diagnose(result).plan
        self.assertEqual(step.action, Action.RENAME)
        self.fix_all()
        self.assertTrue((folder / EXPECTED_PAK_DIR / "Foo.pak").is_file())
        self.assertEqual(self.mod(self.scan(), "Foo").status, Status.OK)

    def test_pak_copy_suffix_in_wrong_folder_is_renamed_into_place(self):
        folder = make_mod_folder(self.mods / "Foo", "Foo", pak=False)
        make_pak(folder / "Foo.pak (1)", plugin="Foo")
        self.fix_all()
        self.assertTrue((folder / EXPECTED_PAK_DIR / "Foo.pak").is_file())
        self.assertEqual(self.mod(self.scan(), "Foo").status, Status.OK)

    def test_workshop_item_with_misnamed_pak_is_copied_then_renamed(self):
        item = make_mod_folder(self.workshop / "77", "Foo", pak=False)
        make_pak(item / EXPECTED_PAK_DIR / "Foo.pak.txt", plugin="Foo")
        self.fix_all()
        self.assertTrue((self.mods / "Foo" / EXPECTED_PAK_DIR / "Foo.pak").is_file())
        self.assertTrue((item / EXPECTED_PAK_DIR / "Foo.pak.txt").is_file(), "Workshop folder untouched")
        self.assertEqual(self.mod(self.scan(), "Foo").status, Status.OK)

    def test_uplugin_txt_is_renamed(self):
        folder = self.mods / "Foo"
        make_uplugin(folder / "Foo.uplugin.txt", friendly="Foo", author="the author")
        make_pak(folder / EXPECTED_PAK_DIR / "Foo.pak", plugin="Foo")
        result = self.scan()
        steps = diagnose(result).plan
        self.assertEqual([s.action for s in steps], [Action.RENAME])
        self.fix_all()
        foo = self.mod(self.scan(), "Foo")
        self.assertEqual(foo.status, Status.OK)
        self.assertEqual(foo.plugin.created_by, "the author", "kept the author's own .uplugin")

    def test_unfinished_download_needs_the_user(self):
        folder = make_mod_folder(self.mods / "Foo", "Foo", pak=False)
        (folder / EXPECTED_PAK_DIR).mkdir(parents=True)
        (folder / EXPECTED_PAK_DIR / "Foo.pak.crdownload").write_bytes(b"\0" * 100)
        result = self.scan()
        foo = self.mod(result, "Foo")
        self.assertIn("INCOMPLETE_DOWNLOAD", self.codes(foo))
        self.assertNotIn("MISSING_PAK", self.codes(foo))
        [issue] = diagnose(result).for_mod(foo)
        self.assertFalse(issue.automatic)
        self.assertIn("never finished", issue.steps[0].detail)

    def test_extra_misnamed_copy_next_to_a_good_pak_is_only_a_note(self):
        folder = make_mod_folder(self.mods / "Foo", "Foo")
        make_pak(folder / EXPECTED_PAK_DIR / "Foo.pak (1)", plugin="Foo")
        result = self.scan()
        foo = self.mod(result, "Foo")
        self.assertEqual(foo.status, Status.OK)
        self.assertIn("EXTRA_FILE", self.codes(foo))
        self.assertEqual(diagnose(result).issues, [])

    # ---------------------------------------------------------------- Workshop downloads
    def write_manifest(self, installed: dict, details: dict):
        def block(items):
            out = ""
            for wid, kv in items.items():
                out += f'\t\t"{wid}"\n\t\t{{\n' + "".join(f'\t\t\t"{k}"\t\t"{v}"\n' for k, v in kv.items()) + "\t\t}\n"
            return out
        acf = self.workshop.parent.parent / "appworkshop_521890.acf"
        acf.write_text('"AppWorkshop"\n{\n\t"appid"\t\t"521890"\n'
                       f'\t"WorkshopItemsInstalled"\n\t{{\n{block(installed)}\t}}\n'
                       f'\t"WorkshopItemDetails"\n\t{{\n{block(details)}\t}}\n}}\n', encoding="utf-8")

    def folder_size(self, folder):
        return sum(f.stat().st_size for f in folder.rglob("*") if f.is_file())

    def test_workshop_manifest_checks(self):
        good = make_mod_folder(self.workshop / "1", "Good")
        part = make_mod_folder(self.workshop / "2", "Partial")
        upd = make_mod_folder(self.workshop / "3", "Updating")
        self.write_manifest(
            installed={"1": {"size": self.folder_size(good), "manifest": "11"},
                       "2": {"size": self.folder_size(part) + 5000, "manifest": "22"},
                       "3": {"size": self.folder_size(upd), "manifest": "33"},
                       "4": {"size": 1000, "manifest": "44"}},
            details={"1": {"manifest": "11", "latest_manifest": "11"},
                     "3": {"manifest": "33", "latest_manifest": "34"},
                     "5": {"manifest": "0", "latest_manifest": "55"}})
        result = self.scan()
        g = self.mod(result, "Good", Location.WORKSHOP)
        self.assertFalse(self.codes(g) & {"WORKSHOP_INCOMPLETE", "WORKSHOP_UPDATE_PENDING"})
        self.assertIn("WORKSHOP_NOT_IN_MODS", self.codes(g))

        p = self.mod(result, "Partial", Location.WORKSHOP)
        self.assertIn("WORKSHOP_INCOMPLETE", self.codes(p))
        self.assertNotIn("WORKSHOP_NOT_IN_MODS", self.codes(p), "never install half a download")

        u = self.mod(result, "Updating", Location.WORKSHOP)
        self.assertIn("WORKSHOP_UPDATE_PENDING", self.codes(u))

        missing = {m.workshop_id for m in result.mods if m.has("WORKSHOP_NOT_DOWNLOADED")}
        self.assertEqual(missing, {"4", "5"})

        diag = diagnose(result)
        self.assertEqual([s.src.name for s in diag.plan], ["1", "3"],
                         "complete items are copied; the partial one is left alone")
        for wid in ("2", "4", "5"):
            m = next(m for m in result.mods if m.workshop_id == wid)
            issues = diag.for_mod(m)
            self.assertEqual(len(issues), 1, [i.title for i in issues])
            self.assertFalse(issues[0].automatic)

    def test_no_manifest_means_no_workshop_checks(self):
        make_mod_folder(self.workshop / "1", "Good")
        result = self.scan()
        self.assertEqual(self.codes(self.mod(result, "Good", Location.WORKSHOP)), {"WORKSHOP_NOT_IN_MODS"})

    def test_installed_copy_is_not_updated_from_a_partial_download(self):
        make_mod_folder(self.mods / "Foo", "Foo")
        item = make_mod_folder(self.workshop / "8", "Foo")
        pak = item / EXPECTED_PAK_DIR / "Foo.pak"
        pak.write_bytes(pak.read_bytes()[:40])  # truncated, and newer
        self.write_manifest(installed={"8": {"size": self.folder_size(item) + 999, "manifest": "1"}},
                            details={})
        result = self.scan()
        self.assertNotIn("MODS_COPY_OUTDATED", self.codes(self.mod(result, "Foo")))
        self.assertEqual(diagnose(result).plan, [])


if __name__ == "__main__":
    unittest.main()
