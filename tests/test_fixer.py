"""Fixer tests: apply real plans to fake installs, check the result, undo, check nothing changed."""
import hashlib
import json
import os
import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from core import fixer as fixer_mod
from core.backup import BACKUPS_DIR_NAME, STATUS_APPLIED, STATUS_ROLLED_BACK, STATUS_UNDONE, list_runs, undo
from core.fix_model import PHASE_PLACE, Action, Step
from core.fixer import Fixer
from core.game_locator import locate_installs
from core.mod_model import Status
from core.rules import diagnose
from core.scanner import EXPECTED_PAK_DIR, scan
from tests.fakes import make_game, make_mod_folder, make_pak, make_uplugin


def snapshot(*roots, skip=(BACKUPS_DIR_NAME,)):
    """{relative path: sha1} for every file and folder under the roots (backups excluded)."""
    snap = {}
    for root in roots:
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in skip]
            rel_dir = os.path.relpath(dirpath, root)
            snap[(str(root), rel_dir, "<dir>")] = None
            for f in filenames:
                with open(os.path.join(dirpath, f), "rb") as fh:
                    snap[(str(root), rel_dir, f)] = hashlib.sha1(fh.read()).hexdigest()
    return snap


class FixerTests(unittest.TestCase):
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

    def tearDown(self):
        self._tmp.cleanup()

    def game(self):
        [g] = locate_installs([self.root], steam_roots=[], epic_manifest_dir=self.tmp / "x",
                              common_paths=[], read_version=lambda exe: "4.20.2.0")
        return g

    def scan(self):
        return scan(self.game(), user_dirs=[self.downloads], workshop_dirs=[self.workshop], seven_zip=None)

    def fixer(self, running=False):
        return Fixer(self.game(), seven_zip=None, is_game_running=lambda: running)

    def everything(self):
        return snapshot(self.root, self.workshop, self.downloads)

    def pak_dir(self, folder):
        return folder / EXPECTED_PAK_DIR

    # ---- the big one ---------------------------------------------------------

    def build_messy_install(self):
        make_mod_folder(self.mods / "Good", "Good")                                  # fine
        make_mod_folder(self.workshop / "3608338585", "OnlyOne_Room")               # Workshop only
        with zipfile.ZipFile(self.downloads / "HelloPuzzles.9.zip", "w") as z:      # never extracted
            z.writestr("HelloPuzzles/HelloPuzzles.uplugin", json.dumps({"FriendlyName": "Hello Puzzles"}))
            pak = self.tmp / "hp.pak"
            make_pak(pak, plugin="HelloPuzzles")
            z.write(pak, "HelloPuzzles/Content/Paks/WindowsNoEditor/HelloPuzzles.pak")
        make_mod_folder(self.mods / "Foxy" / "Foxy", "Foxy")                         # nested, same name
        (self.mods / "Foxy" / "readme.txt").write_text("leftover")
        make_mod_folder(self.mods / "Pack" / "One", "One")                           # two mods in a pack
        make_mod_folder(self.mods / "Pack" / "Two", "Two")
        make_pak(self.mods / "Loose.pak", plugin="Loose")                            # pak loose in Mods
        make_uplugin(self.mods / "M" / "M.uplugin")                                  # pak in wrong subfolder
        make_pak(self.mods / "M" / "Content" / "Paks" / "M.pak", plugin="M")
        make_mod_folder(self.mods / "Dup", "Dup")                                    # installed twice
        make_mod_folder(self.mods / "Dup (copy)", "Dup")
        make_mod_folder(self.mods / "NoPak", "NoPak", pak=False)                     # needs the user
        make_mod_folder(self.mods / "Patched", "Patched", pak=False)                 # pak from Workshop
        make_mod_folder(self.workshop / "42", "Patched")

    def test_fix_everything_then_undo_restores_every_file(self):
        self.build_messy_install()
        before = self.everything()

        diag = diagnose(self.scan())
        report = self.fixer().apply(diag.plan, label="test")
        self.assertTrue(report.ok, report.problems or report.error)

        # Re-scan: everything automatic is fixed; only NoPak still needs the user.
        after_scan = self.scan()
        installed = {m.name: m.status for m in after_scan.mods if m.location.name == "MODS"}
        for name in ("Good", "OnlyOne_Room", "Hello Puzzles", "Foxy", "One", "Two", "Loose", "M", "Dup", "Patched"):
            self.assertEqual(installed.get(name), Status.OK, f"{name}: {installed}")
        self.assertEqual(installed["NoPak"], Status.BROKEN)
        after = diagnose(after_scan)
        self.assertEqual(after.plan, [], [(i.code, i.mod.name) for i in after.issues])

        # Specific results
        self.assertTrue((self.mods / "Foxy" / "Foxy.uplugin").is_file())
        self.assertFalse((self.mods / "Foxy" / "readme.txt").exists())  # leftover went to backup
        self.assertFalse((self.mods / "Pack").exists())
        self.assertTrue((self.hn / "Mods_Disabled" / "Dup (copy)").is_dir())
        self.assertTrue((self.mods / "Loose" / "Loose.uplugin").is_file())
        # Workshop and Downloads were only copied from, never changed
        self.assertTrue((self.workshop / "3608338585" / "OnlyOne_Room.uplugin").is_file())
        self.assertTrue((self.downloads / "HelloPuzzles.9.zip").is_file())

        [run] = list_runs(self.hn / BACKUPS_DIR_NAME)
        self.assertEqual(run.status, STATUS_APPLIED)
        self.assertFalse((run.run_dir / "staging").exists())

        warnings = undo(run)
        self.assertEqual(warnings, [])
        self.assertEqual(self.everything(), before)
        self.assertEqual(list_runs(self.hn / BACKUPS_DIR_NAME)[0].status, STATUS_UNDONE)

    # ---- preflight -----------------------------------------------------------

    def test_preflight_blocks_and_changes_nothing(self):
        make_mod_folder(self.workshop / "1", "X")
        (self.mods / "X").mkdir()  # appeared after the plan was made
        steps = [Step(Action.COPY_FOLDER, src=self.workshop / "1", dst=self.mods / "X", phase=PHASE_PLACE)]
        before = self.everything()
        report = self.fixer().apply(steps)
        self.assertFalse(report.ok)
        self.assertIn("already exists", report.problems[0])
        self.assertIsNone(report.run_dir)
        self.assertEqual(self.everything(), before)

    def test_refuses_while_game_running(self):
        make_mod_folder(self.workshop / "1", "X")
        steps = [Step(Action.COPY_FOLDER, src=self.workshop / "1", dst=self.mods / "X")]
        self.assertIn("running", self.fixer(running=True).preflight(steps)[0])

    def test_refuses_to_write_outside_mods(self):
        make_mod_folder(self.workshop / "1", "X")
        for dst in (self.hn / "Content" / "X", self.root / "X", self.mods):
            with self.subTest(dst=dst):
                steps = [Step(Action.COPY_FOLDER, src=self.workshop / "1", dst=dst)]
                self.assertIn("inside Mods", self.fixer().preflight(steps)[0])

    def test_refuses_to_move_users_files(self):
        make_mod_folder(self.downloads / "X", "X")
        steps = [Step(Action.MOVE_FOLDER, src=self.downloads / "X", dst=self.mods / "X")]
        self.assertIn("outside the game folder", self.fixer().preflight(steps)[0])

    def test_refuses_to_remove_outside_mods(self):
        steps = [Step(Action.REMOVE, src=self.hn / "Content")]
        self.assertIn("inside Mods", self.fixer().preflight(steps)[0])

    def test_preflight_follows_earlier_steps(self):
        # step 2's source only exists after step 1 runs
        make_uplugin(self.mods / "W" / "Deep" / "Deep.uplugin")
        make_pak(self.mods / "W" / "Deep" / "Deep.pak", plugin="Deep")
        steps = diagnose(self.scan()).plan
        self.assertEqual(self.fixer().preflight(steps), [])

    def test_zip_slip_is_rejected(self):
        with zipfile.ZipFile(self.downloads / "evil_hn.zip", "w") as z:
            z.writestr("Evil/Evil.uplugin", "{}")
            z.writestr("../../escape.txt", "gotcha")
        steps = [Step(Action.EXTRACT, src=self.downloads / "evil_hn.zip", dst=self.mods / "Evil", member="Evil")]
        problems = self.fixer().preflight(steps)
        self.assertTrue(any("unsafe path" in p for p in problems), problems)

    # ---- rollback ------------------------------------------------------------

    def test_failure_midway_rolls_everything_back(self):
        make_mod_folder(self.workshop / "1", "A")
        make_mod_folder(self.workshop / "2", "B")
        make_mod_folder(self.mods / "Foxy" / "Foxy", "Foxy")
        steps = diagnose(self.scan()).plan
        self.assertEqual(len(steps), 3)
        before = self.everything()

        real_copytree = shutil.copytree
        calls = {"n": 0}

        def flaky(*a, **kw):
            calls["n"] += 1
            if calls["n"] == 2:
                raise OSError("disk full (simulated)")
            return real_copytree(*a, **kw)

        with mock.patch.object(fixer_mod.shutil, "copytree", side_effect=flaky):
            report = self.fixer().apply(steps)
        self.assertTrue(report.rolled_back)
        self.assertIn("disk full", report.error)
        self.assertEqual(report.rollback_warnings, [])
        self.assertEqual(self.everything(), before)
        self.assertEqual(list_runs(self.hn / BACKUPS_DIR_NAME)[0].status, STATUS_ROLLED_BACK)

    # ---- individual actions --------------------------------------------------

    def test_replace_backs_up_old_copy(self):
        make_mod_folder(self.mods / "Foxy", "Foxy", version="1.0")
        make_mod_folder(self.workshop / "9", "Foxy", version="2.0")
        steps = [Step(Action.COPY_FOLDER, src=self.workshop / "9", dst=self.mods / "Foxy", replace=True)]
        report = self.fixer().apply(steps)
        self.assertTrue(report.ok)
        self.assertIn('"2.0"', (self.mods / "Foxy" / "Foxy.uplugin").read_text())
        backed_up = list((report.run_dir / "files").iterdir())
        self.assertEqual(len(backed_up), 1)
        self.assertIn('"1.0"', (backed_up[0] / "Foxy.uplugin").read_text())

    def test_disable_picks_a_free_name(self):
        make_mod_folder(self.mods / "X", "X")
        (self.hn / "Mods_Disabled" / "X").mkdir(parents=True)
        report = self.fixer().apply([Step(Action.DISABLE, src=self.mods / "X", dst=self.hn / "Mods_Disabled" / "X")])
        self.assertTrue(report.ok, report.problems)
        self.assertTrue((self.hn / "Mods_Disabled" / "X (2)" / "X.uplugin").is_file())

    def test_extract_single_file_into_folder(self):
        with zipfile.ZipFile(self.downloads / "hn_skin.zip", "w") as z:
            z.writestr("files/SkinMod.pak", b"x")
        steps = diagnose(self.scan()).plan
        report = self.fixer().apply(steps)
        self.assertTrue(report.ok, report.problems or report.error)
        self.assertTrue((self.pak_dir(self.mods / "SkinMod") / "SkinMod.pak").is_file())
        data = json.loads((self.mods / "SkinMod" / "SkinMod.uplugin").read_text())
        self.assertEqual(data["FriendlyName"], "SkinMod")

    def test_undo_skips_safely_if_user_changed_things(self):
        make_mod_folder(self.workshop / "1", "A")
        report = self.fixer().apply(diagnose(self.scan()).plan)
        shutil.rmtree(self.mods / "A")  # user deleted it by hand afterwards
        [run] = list_runs(self.hn / BACKUPS_DIR_NAME)
        warnings = undo(run)
        self.assertEqual(len(warnings), 1)
        self.assertIn("Already gone", warnings[0])


if __name__ == "__main__":
    unittest.main()
