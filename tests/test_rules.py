"""Rule tests: build a broken install, scan it, diagnose it, check the planned steps."""
import json
import os
import tempfile
import time
import unittest
import zipfile
from pathlib import Path

from core.fix_model import PHASE_CLEANUP, PHASE_PLACE, PHASE_REPAIR, Action
from core.game_locator import locate_installs
from core.rules import diagnose
from core.scanner import EXPECTED_PAK_DIR, scan
from tests.fakes import make_game, make_mod_folder, make_pak, make_uplugin


class RuleTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.root = make_game(self.tmp / "Hello Neighbor")
        self.mods = self.root / "HelloNeighbor" / "Mods"
        self.disabled = self.root / "HelloNeighbor" / "Mods_Disabled"
        self.workshop = self.tmp / "workshop" / "521890"
        self.workshop.mkdir(parents=True)
        self.downloads = self.tmp / "Downloads"
        self.downloads.mkdir()

    def tearDown(self):
        self._tmp.cleanup()

    def diagnose(self):
        [game] = locate_installs([self.root], steam_roots=[], epic_manifest_dir=self.tmp / "x",
                                 common_paths=[], read_version=lambda exe: "4.20.2.0")
        self.result = scan(game, user_dirs=[self.downloads], workshop_dirs=[self.workshop], seven_zip=None)
        return diagnose(self.result)

    def issues(self, diag, code):
        return [i for i in diag.issues if i.code == code]

    def one(self, diag, code):
        found = self.issues(diag, code)
        self.assertEqual(len(found), 1, f"{code}: {[(i.code, i.mod.name) for i in diag.issues]}")
        return found[0]

    def actions(self, issue):
        return [(s.action, s.src, s.dst) for s in issue.steps]

    def pak_dir(self, folder):
        return folder / EXPECTED_PAK_DIR

    # ---- nothing to do ------------------------------------------------------

    def test_healthy_install_has_no_issues(self):
        make_mod_folder(self.mods / "Foxy", "Foxy")
        make_mod_folder(self.workshop / "111", "Foxy")
        make_mod_folder(self.downloads / "Foxy", "Foxy")  # spare copy: status COPY, nothing to fix
        self.assertEqual(self.diagnose().issues, [])

    # ---- wrong_folder -------------------------------------------------------

    def test_workshop_item_is_copied_into_mods(self):
        make_mod_folder(self.workshop / "3608338585", "OnlyOne_Room")
        issue = self.one(self.diagnose(), "WORKSHOP_NOT_IN_MODS")
        self.assertTrue(issue.automatic)
        self.assertEqual(self.actions(issue),
                         [(Action.COPY_FOLDER, self.workshop / "3608338585", self.mods / "OnlyOne_Room")])
        self.assertEqual(issue.steps[0].phase, PHASE_PLACE)

    def test_nested_workshop_item_is_copied_flat(self):
        make_mod_folder(self.workshop / "5" / "Inner", "Inner")
        issue = self.one(self.diagnose(), "WORKSHOP_NOT_IN_MODS")
        self.assertEqual(self.actions(issue),
                         [(Action.COPY_FOLDER, self.workshop / "5" / "Inner", self.mods / "Inner")])

    def test_extracted_folder_in_downloads_is_copied(self):
        make_mod_folder(self.downloads / "NewMod-main" / "NewMod", "NewMod")
        issue = self.one(self.diagnose(), "NOT_IN_MODS")
        self.assertEqual(self.actions(issue)[0][0], Action.COPY_FOLDER)
        self.assertEqual(issue.steps[0].dst, self.mods / "NewMod")

    def test_mod_inside_game_content_is_moved(self):
        make_mod_folder(self.root / "HelloNeighbor" / "Content" / "Stray", "Stray")
        issue = self.one(self.diagnose(), "NOT_IN_MODS")
        self.assertEqual(issue.steps[0].action, Action.MOVE_FOLDER)

    def test_workshop_wins_over_downloads_copy(self):
        make_mod_folder(self.workshop / "9", "Both")
        make_mod_folder(self.downloads / "Both", "Both")
        diag = self.diagnose()
        ws = self.one(diag, "WORKSHOP_NOT_IN_MODS")
        dl = self.one(diag, "NOT_IN_MODS")
        self.assertTrue(ws.automatic)
        self.assertFalse(dl.automatic)
        self.assertIn("already planned", dl.notes[0])
        self.assertEqual([s.dst for s in diag.plan], [self.mods / "Both"])

    def test_destination_already_exists(self):
        (self.mods / "Taken").mkdir()
        (self.mods / "Taken" / "readme.txt").write_text("x")  # not a mod, but the name is taken
        make_mod_folder(self.workshop / "1", "Taken")
        issue = self.one(self.diagnose(), "WORKSHOP_NOT_IN_MODS")
        self.assertFalse(issue.automatic)
        self.assertIn("already exists", issue.notes[0])

    # ---- not_extracted ------------------------------------------------------

    def test_zip_in_downloads_is_extracted(self):
        with zipfile.ZipFile(self.downloads / "HelloPuzzles.9.zip", "w") as z:
            z.writestr("HelloPuzzles/HelloPuzzles.uplugin", json.dumps({"FriendlyName": "Hello Puzzles"}))
            z.writestr("HelloPuzzles/Content/Paks/WindowsNoEditor/HelloPuzzles.pak", b"x")
        issue = self.one(self.diagnose(), "NOT_EXTRACTED")
        self.assertEqual(len(issue.steps), 1)
        step = issue.steps[0]
        self.assertEqual((step.action, step.member, step.dst), (Action.EXTRACT, "HelloPuzzles", self.mods / "HelloPuzzles"))

    def test_zip_in_mods_with_flat_layout(self):
        with zipfile.ZipFile(self.mods / "Flat.zip", "w") as z:
            z.writestr("Flat.uplugin", "{}")
            z.writestr("Flat.pak", b"x")
        issue = self.one(self.diagnose(), "NOT_EXTRACTED")
        self.assertEqual([s.action for s in issue.steps], [Action.EXTRACT, Action.MOVE_FILE, Action.REMOVE])
        self.assertEqual(issue.steps[0].member, "")
        self.assertEqual(issue.steps[1].src, self.mods / "Flat" / "Flat.pak")
        self.assertEqual(issue.steps[1].dst, self.pak_dir(self.mods / "Flat") / "Flat.pak")
        self.assertEqual(issue.steps[2].src, self.mods / "Flat.zip")
        self.assertEqual(issue.steps[2].phase, PHASE_CLEANUP)

    def test_zip_with_only_a_pak_gets_a_uplugin(self):
        with zipfile.ZipFile(self.downloads / "hn_skin.zip", "w") as z:
            z.writestr("files/SkinMod.pak", b"x")
        issue = self.one(self.diagnose(), "NOT_EXTRACTED")
        self.assertEqual([s.action for s in issue.steps], [Action.EXTRACT, Action.CREATE_UPLUGIN])
        self.assertEqual(issue.steps[1].dst, self.mods / "SkinMod" / "SkinMod.uplugin")
        self.assertEqual(issue.steps[1].data["EngineVersion"], "4.20.0")

    def test_unreadable_rar_needs_user(self):
        (self.downloads / "HelloNeighbor_Mod.rar").write_bytes(b"Rar!")
        issue = self.one(self.diagnose(), "NOT_EXTRACTED")
        self.assertFalse(issue.automatic)
        self.assertEqual(issue.steps[0].action, Action.MANUAL)

    # ---- nested_folder ------------------------------------------------------

    def test_nested_same_name_is_flattened(self):
        make_mod_folder(self.mods / "Foxy" / "Foxy", "Foxy")
        issue = self.one(self.diagnose(), "NESTED_FOLDER")
        self.assertTrue(issue.automatic)
        self.assertEqual(self.actions(issue), [(Action.MOVE_FOLDER, self.mods / "Foxy" / "Foxy", self.mods / "Foxy")])
        self.assertIn("flatten", issue.steps[0].detail)

    def test_pack_folder_is_split_and_removed(self):
        make_mod_folder(self.mods / "Pack" / "One", "One")
        make_mod_folder(self.mods / "Pack" / "Two", "Two")
        diag = self.diagnose()
        steps = [(s.action, s.src, s.dst) for s in diag.plan]
        self.assertEqual(steps, [
            (Action.MOVE_FOLDER, self.mods / "Pack" / "One", self.mods / "One"),
            (Action.MOVE_FOLDER, self.mods / "Pack" / "Two", self.mods / "Two"),
            (Action.REMOVE, self.mods / "Pack", None),
        ])

    def test_nested_plus_misplaced_pak_uses_new_location(self):
        make_uplugin(self.mods / "W" / "Deep" / "Deep.uplugin")
        make_pak(self.mods / "W" / "Deep" / "Deep.pak", plugin="Deep")
        diag = self.diagnose()
        steps = [(s.action, s.src, s.dst) for s in diag.plan]
        self.assertEqual(steps[0], (Action.MOVE_FOLDER, self.mods / "W" / "Deep", self.mods / "Deep"))
        self.assertEqual(steps[1], (Action.MOVE_FILE, self.mods / "Deep" / "Deep.pak",
                                    self.pak_dir(self.mods / "Deep") / "Deep.pak"))
        self.assertEqual(steps[2], (Action.REMOVE, self.mods / "W", None))

    # ---- missing_companion -------------------------------------------------

    def test_missing_pak_with_no_source_needs_user_and_offers_disable(self):  # the real GM case
        make_mod_folder(self.mods / "GM", "GM", pak=False)
        diag = self.diagnose()
        fix, disable = self.issues(diag, "MISSING_PAK")
        self.assertFalse(fix.automatic)
        self.assertEqual(fix.steps[0].action, Action.MANUAL)
        self.assertTrue(disable.optional)
        self.assertEqual(self.actions(disable), [(Action.DISABLE, self.mods / "GM", self.disabled / "GM")])
        self.assertEqual(diag.plan, [])
        self.assertEqual(len(diag.optional_plan), 1)

    def test_missing_pak_copied_from_workshop(self):
        make_mod_folder(self.mods / "Foxy", "Foxy", pak=False)
        make_mod_folder(self.workshop / "111", "Foxy")
        issue = self.one(self.diagnose(), "MISSING_PAK")
        self.assertEqual(self.actions(issue), [(
            Action.COPY_FILE, self.pak_dir(self.workshop / "111") / "Foxy.pak", self.pak_dir(self.mods / "Foxy") / "Foxy.pak")])

    def test_loose_pak_in_mods_gets_a_folder_and_uplugin(self):
        make_pak(self.mods / "random_name.pak", plugin="RealName")
        issue = self.one(self.diagnose(), "MISSING_UPLUGIN")
        self.assertEqual(self.actions(issue), [
            (Action.MOVE_FILE, self.mods / "random_name.pak", self.pak_dir(self.mods / "RealName") / "random_name.pak"),
            (Action.CREATE_UPLUGIN, None, self.mods / "RealName" / "RealName.uplugin"),
        ])
        self.assertEqual(self.issues(self.diagnose(), "PAK_LOOSE_IN_MODS"), [])  # covered by MISSING_UPLUGIN

    def test_loose_pak_and_uplugin_in_mods_are_paired(self):
        make_pak(self.mods / "Pair.pak", plugin="Pair")
        make_uplugin(self.mods / "Pair.uplugin")
        diag = self.diagnose()
        self.assertEqual(len(diag.issues), 1, [(i.code, i.mod.name) for i in diag.issues])
        actions = sorted((s.src.name, s.dst) for s in diag.plan)
        self.assertEqual(actions, [
            ("Pair.pak", self.pak_dir(self.mods / "Pair") / "Pair.pak"),
            ("Pair.uplugin", self.mods / "Pair" / "Pair.uplugin"),
        ])

    def test_pak_only_folder_in_mods_completed_in_place(self):
        make_mod_folder(self.mods / "My Folder", "Inner", uplugin=False)
        make_uplugin(self.workshop / "7" / "Inner.uplugin", friendly="From Workshop")
        make_pak(self.pak_dir(self.workshop / "7") / "Inner.pak", plugin="Inner")
        issue = self.one(self.diagnose(), "MISSING_UPLUGIN")
        self.assertEqual(self.actions(issue), [
            (Action.COPY_FILE, self.workshop / "7" / "Inner.uplugin", self.mods / "My Folder" / "Inner.uplugin")])

    def test_loose_pak_in_downloads_is_installed(self):
        make_pak(self.downloads / "hn_mod.pak", plugin="DlMod")
        issue = self.one(self.diagnose(), "MISSING_UPLUGIN")
        self.assertEqual(issue.steps[0].action, Action.COPY_FILE)
        self.assertEqual(issue.steps[0].dst, self.pak_dir(self.mods / "DlMod") / "hn_mod.pak")

    def test_bad_uplugin_is_regenerated(self):
        make_mod_folder(self.mods / "Broken", "Broken")
        (self.mods / "Broken" / "Broken.uplugin").write_text("{not json")
        issue = self.one(self.diagnose(), "BAD_UPLUGIN")
        self.assertEqual(issue.steps[0].action, Action.CREATE_UPLUGIN)
        self.assertTrue(issue.steps[0].replace)

    def test_empty_folder_removal_is_optional(self):
        (self.mods / "Empty").mkdir()
        issue = self.one(self.diagnose(), "EMPTY_FOLDER")
        self.assertTrue(issue.optional)
        self.assertEqual(issue.steps[0].action, Action.REMOVE)

    # ---- pak_problems ------------------------------------------------------

    def test_pak_in_wrong_subfolder_is_moved(self):
        make_uplugin(self.mods / "M" / "M.uplugin")
        make_pak(self.mods / "M" / "Content" / "Paks" / "M.pak", plugin="M")
        issue = self.one(self.diagnose(), "PAK_MISPLACED")
        self.assertEqual(self.actions(issue), [
            (Action.MOVE_FILE, self.mods / "M" / "Content" / "Paks" / "M.pak", self.pak_dir(self.mods / "M") / "M.pak")])

    def test_bad_pak_replaced_from_workshop(self):
        make_mod_folder(self.mods / "Foxy", "Foxy")
        (self.pak_dir(self.mods / "Foxy") / "Foxy.pak").write_bytes(b"half a download")
        make_mod_folder(self.workshop / "111", "Foxy")
        issue = self.one(self.diagnose(), "BAD_PAK")
        self.assertEqual(issue.steps[0].action, Action.COPY_FILE)
        self.assertTrue(issue.steps[0].replace)

    def test_bad_pak_without_source_needs_user(self):
        make_mod_folder(self.mods / "Foxy", "Foxy")
        (self.pak_dir(self.mods / "Foxy") / "Foxy.pak").write_bytes(b"half a download")
        issue = self.one(self.diagnose(), "BAD_PAK")
        self.assertFalse(issue.automatic)

    def test_uplugin_renamed_to_match_pak(self):
        make_uplugin(self.mods / "M" / "Renamed.uplugin")
        make_pak(self.pak_dir(self.mods / "M") / "Renamed.pak", plugin="Original")
        issue = self.one(self.diagnose(), "PLUGIN_NAME_MISMATCH")
        self.assertEqual(self.actions(issue), [
            (Action.RENAME, self.mods / "M" / "Renamed.uplugin", self.mods / "M" / "Original.uplugin")])

    # ---- duplicate / outdated / compat --------------------------------------

    def test_duplicate_keeps_best_copy(self):
        make_mod_folder(self.mods / "Same", "Same")
        make_mod_folder(self.mods / "Same (old copy)", "Same")
        issue = self.one(self.diagnose(), "DUPLICATE")
        self.assertEqual(issue.mod.top_folder, self.mods / "Same")
        self.assertEqual(self.actions(issue), [
            (Action.DISABLE, self.mods / "Same (old copy)", self.disabled / "Same (old copy)")])

    def test_outdated_mods_copy_updated_from_workshop(self):
        make_mod_folder(self.mods / "Foxy", "Foxy")
        make_mod_folder(self.workshop / "111", "Foxy")
        ws_pak = self.pak_dir(self.workshop / "111") / "Foxy.pak"
        ws_pak.write_bytes(ws_pak.read_bytes()[:-45] + b"\0" * 100 + ws_pak.read_bytes()[-45:])
        old = time.time() - 3600
        os.utime(self.pak_dir(self.mods / "Foxy") / "Foxy.pak", (old, old))
        make_pak(ws_pak, files=["HelloNeighbor/Mods/Foxy/Content/A.uasset", "HelloNeighbor/Mods/Foxy/Content/B.uasset"])
        issue = self.one(self.diagnose(), "MODS_COPY_OUTDATED")
        self.assertEqual(self.actions(issue), [(Action.COPY_FOLDER, self.workshop / "111", self.mods / "Foxy")])
        self.assertTrue(issue.steps[0].replace)

    def test_engine_mismatch_needs_user(self):
        make_mod_folder(self.mods / "Old", "Old", engine="4.18.0")
        issue = self.one(self.diagnose(), "ENGINE_MISMATCH")
        self.assertFalse(issue.automatic)

    def test_plan_is_in_phase_order(self):
        make_mod_folder(self.mods / "Same", "Same")
        make_mod_folder(self.mods / "Same2", "Same")
        make_uplugin(self.mods / "M" / "M.uplugin")
        make_pak(self.mods / "M" / "Content" / "Paks" / "M.pak", plugin="M")
        make_mod_folder(self.workshop / "1", "FromSteam")
        phases = [s.phase for s in self.diagnose().plan]
        self.assertEqual(phases, sorted(phases))
        self.assertEqual(phases, [PHASE_PLACE, PHASE_REPAIR, PHASE_CLEANUP])


if __name__ == "__main__":
    unittest.main()
