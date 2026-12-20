"""ModManager tests: the layer under the window (settings, plans, enable/disable, install, undo)."""
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from core.backup import BACKUPS_DIR_NAME
from core.game_locator import locate_installs
from core.manager import ModManager, Settings
from core.mod_model import DISABLED_DIR_NAME, Location, Status
from tests.fakes import make_game, make_mod_folder, make_pak, make_uplugin


class ManagerTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.root = make_game(self.tmp / "Hello Neighbor")
        self.hn = self.root / "HelloNeighbor"
        self.mods = self.hn / "Mods"
        self.workshop = self.tmp / "workshop" / "521890"
        self.workshop.mkdir(parents=True)
        self.downloads = self.tmp / "Downloads"
        self.downloads.mkdir()
        self.running = False

    def tearDown(self):
        self._tmp.cleanup()

    def manager(self, settings=None):
        def locate(manual_paths=()):
            return locate_installs(list(manual_paths) or [self.root], steam_roots=[],
                                   epic_manifest_dir=self.tmp / "x", common_paths=[],
                                   read_version=lambda exe: "4.20.2.0")
        m = ModManager(settings or Settings(), settings_path=self.tmp / "cfg" / "settings.json",
                       locate=locate, workshop_dirs=[self.workshop], user_dirs=[self.downloads],
                       seven_zip=None, is_game_running=lambda: self.running)
        m.find_games()
        m.refresh()
        return m

    def mod(self, mgr, name, location=None):
        return next(m for m in mgr.result.mods if m.name == name and (location is None or m.location == location))

    def make_zip(self, path, plugin):
        src = make_mod_folder(self.tmp / "zipsrc" / plugin, plugin)
        path.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(path, "w") as z:
            for f in src.rglob("*"):
                if f.is_file():
                    z.write(f, Path(plugin) / f.relative_to(src))
        return path

    # ---------------------------------------------------------------- settings
    def test_settings_round_trip_and_bad_file(self):
        path = self.tmp / "s" / "settings.json"
        Settings(game_path="D:\\HN", extra_dirs=["E:\\mods"], scan_user_folders=False).save(path)
        s = Settings.load(path)
        self.assertEqual((s.game_path, s.extra_dirs, s.scan_user_folders), ("D:\\HN", ["E:\\mods"], False))
        path.write_text("{not json", encoding="utf-8")
        self.assertEqual(Settings.load(path), Settings())
        path.write_text(json.dumps({"game_path": "X", "unknown": 1}), encoding="utf-8")
        self.assertEqual(Settings.load(path).game_path, "X")

    def test_set_game_path(self):
        mgr = self.manager()
        with self.assertRaises(ValueError):
            mgr.set_game_path(str(self.tmp / "Downloads"))
        g = mgr.set_game_path(str(self.hn / "Mods"))  # a folder inside the game is fine
        self.assertEqual(g.root, self.root)
        self.assertEqual(Settings.load(mgr.settings_path).game_path, str(self.root))

    # ---------------------------------------------------------------- fix
    def test_fix_selected_only_touches_that_mod(self):
        make_mod_folder(self.workshop / "111", "Alpha")
        make_mod_folder(self.workshop / "222", "Beta")
        mgr = self.manager()
        plan = mgr.plan_fix([self.mod(mgr, "Alpha")])
        self.assertEqual(len(plan.steps), 1)
        self.assertEqual(plan.label, "Alpha")
        out = mgr.apply(plan)
        self.assertTrue(out.report.ok, out.report)
        self.assertEqual(out.still_broken, [])
        self.assertTrue((self.mods / "Alpha" / "Alpha.uplugin").is_file())
        self.assertFalse((self.mods / "Beta").exists())
        self.assertEqual(self.mod(mgr, "Beta", Location.WORKSHOP).status, Status.NOT_INSTALLED)

    # ---------------------------------------------------------------- enable / disable
    def test_disable_then_enable(self):
        make_mod_folder(self.mods / "Foxy", "Foxy")
        mgr = self.manager()
        plan = mgr.plan_toggle([self.mod(mgr, "Foxy")])
        self.assertEqual(plan.title, "Disable Foxy")
        self.assertTrue(mgr.apply(plan).report.ok)
        self.assertFalse((self.mods / "Foxy").exists())
        self.assertTrue((self.hn / DISABLED_DIR_NAME / "Foxy" / "Foxy.uplugin").is_file())

        foxy = self.mod(mgr, "Foxy")
        self.assertEqual((foxy.location, foxy.status), (Location.DISABLED, Status.DISABLED))
        self.assertEqual(mgr.diagnosis.issues, [], "a disabled mod must not be 'fixed' back into Mods")

        plan = mgr.plan_toggle([foxy])
        self.assertEqual(plan.title, "Enable Foxy")
        self.assertTrue(mgr.apply(plan).report.ok)
        self.assertTrue((self.mods / "Foxy" / "Foxy.uplugin").is_file())
        self.assertEqual(self.mod(mgr, "Foxy").status, Status.OK)

    def test_disabled_mod_is_not_reinstalled_from_workshop(self):
        make_mod_folder(self.workshop / "333", "Foxy")
        make_mod_folder(self.hn / DISABLED_DIR_NAME / "Foxy", "Foxy")
        mgr = self.manager()
        ws = self.mod(mgr, "Foxy", Location.WORKSHOP)
        self.assertEqual(ws.status, Status.COPY)
        self.assertTrue(ws.has("DISABLED_BY_YOU"))
        self.assertTrue(mgr.plan_fix().empty)

    def test_enable_refuses_when_another_copy_is_installed(self):
        make_mod_folder(self.mods / "Foxy", "Foxy")
        make_mod_folder(self.hn / DISABLED_DIR_NAME / "Foxy", "Foxy")
        mgr = self.manager()
        plan = mgr.plan_toggle([self.mod(mgr, "Foxy", Location.DISABLED)])
        self.assertTrue(plan.empty)
        self.assertIn("already in Mods", plan.messages[0])

    def test_toggle_refuses_mods_outside_mods(self):
        make_mod_folder(self.workshop / "444", "Alpha")
        mgr = self.manager()
        plan = mgr.plan_toggle([self.mod(mgr, "Alpha")])
        self.assertTrue(plan.empty)
        self.assertTrue(plan.messages)

    def test_backups_folder_is_not_scanned_as_mods(self):
        make_mod_folder(self.hn / BACKUPS_DIR_NAME / "2026-01-01_00-00-00" / "files" / "Old", "Old")
        mgr = self.manager()
        self.assertEqual([m.name for m in mgr.result.mods], [])

    # ---------------------------------------------------------------- install
    def test_install_dropped_zip_without_neighbor_in_name(self):
        z = self.make_zip(self.tmp / "elsewhere" / "cool_stuff.zip", "Puzzles")
        mgr = self.manager()
        plan = mgr.plan_install([z])
        self.assertEqual(len(plan.steps), 1, plan)
        self.assertEqual(plan.messages, [])
        self.assertTrue(plan.lines[0].startswith("extract"), plan.lines)
        self.assertTrue(mgr.plan_fix().empty, "previewing an install must not change 'Fix all'")
        self.assertTrue(mgr.apply(plan).report.ok)
        self.assertTrue((self.mods / "Puzzles" / "Puzzles.uplugin").is_file())
        self.assertTrue(z.is_file(), "the dropped zip is only read, never moved")

    def test_install_dropped_folder(self):
        src = make_mod_folder(self.tmp / "elsewhere" / "MyMod", "MyMod")
        mgr = self.manager()
        plan = mgr.plan_install([src])
        self.assertEqual(len(plan.steps), 1)
        self.assertTrue(mgr.apply(plan).report.ok)
        self.assertTrue((self.mods / "MyMod" / "Content" / "Paks" / "WindowsNoEditor" / "MyMod.pak").is_file())
        self.assertTrue(src.is_dir())

    def test_install_already_installed_and_not_a_mod(self):
        make_mod_folder(self.mods / "Puzzles", "Puzzles")
        z = self.make_zip(self.downloads / "hn_puzzles.zip", "Puzzles")
        junk = self.tmp / "notes.zip"
        with zipfile.ZipFile(junk, "w") as zf:
            zf.writestr("readme.txt", "hi")
        mgr = self.manager()
        plan = mgr.plan_install([z, junk])
        self.assertTrue(plan.empty)
        self.assertIn("Puzzles is already installed.", plan.messages)
        self.assertIn("No Hello Neighbor mod found in notes.zip.", plan.messages)

    def test_install_disabled_mod_says_enable(self):
        make_mod_folder(self.hn / DISABLED_DIR_NAME / "Puzzles", "Puzzles")
        z = self.make_zip(self.tmp / "p.zip", "Puzzles")
        mgr = self.manager()
        plan = mgr.plan_install([z])
        self.assertTrue(plan.empty)
        self.assertIn("disabled", plan.messages[0])

    def test_install_loose_pak_and_uplugin(self):
        make_pak(self.tmp / "drop" / "Loose.pak", plugin="Loose")
        make_uplugin(self.tmp / "drop" / "Loose.uplugin")
        mgr = self.manager()
        plan = mgr.plan_install([self.tmp / "drop" / "Loose.uplugin"])
        self.assertFalse(plan.empty, plan)
        self.assertTrue(mgr.apply(plan).report.ok)
        self.assertEqual(self.mod(mgr, "Loose", Location.MODS).status, Status.OK)

    # ---------------------------------------------------------------- undo
    def test_undo_order_and_game_running(self):
        make_mod_folder(self.workshop / "1", "Alpha")
        make_mod_folder(self.workshop / "2", "Beta")
        mgr = self.manager()
        mgr.apply(mgr.plan_fix([self.mod(mgr, "Alpha")]))
        # journal names are timestamps to the second; make the second run sort after the first
        first = mgr.runs()[0]
        first.run_dir.rename(first.run_dir.with_name("2000-01-01_00-00-00"))
        mgr.apply(mgr.plan_fix([self.mod(mgr, "Beta")]))
        newest, older = mgr.runs()
        self.assertIn("newer", mgr.undo_blocker(older))
        self.running = True
        self.assertIn("running", mgr.undo_blocker(newest))
        self.running = False
        self.assertEqual(mgr.undo(newest), [])
        self.assertFalse((self.mods / "Beta").exists())
        self.assertIsNone(mgr.undo_blocker(mgr.runs()[1]))
        self.assertIn("undone", mgr.undo_blocker(mgr.runs()[0]))

    def test_apply_refused_while_game_runs(self):
        make_mod_folder(self.workshop / "1", "Alpha")
        mgr = self.manager()
        self.running = True
        plan = mgr.plan_fix()
        self.assertTrue(mgr.preflight(plan))
        out = mgr.apply(plan)
        self.assertFalse(out.report.ok)
        self.assertFalse((self.mods / "Alpha").exists())


if __name__ == "__main__":
    unittest.main()
