"""Window smoke tests: a real Tk window on a fake install, dialogs answered automatically."""
import gc
import tempfile
import time
import tkinter as tk
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from core.game_locator import locate_installs
from core.manager import ModManager, Settings
from core.mod_model import DISABLED_DIR_NAME, Status
from tests.fakes import make_game, make_mod_folder

try:
    tk.Tcl()  # Tk itself is checked in setUp; this only checks Tcl is present
    HAVE_TK = True
except tk.TclError:
    HAVE_TK = False


@unittest.skipUnless(HAVE_TK, "no display for Tk")
class GuiTests(unittest.TestCase):
    def setUp(self):
        from ui import main_window
        self.mw = main_window
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.root_dir = make_game(self.tmp / "Hello Neighbor")
        self.hn = self.root_dir / "HelloNeighbor"
        self.mods = self.hn / "Mods"
        self.workshop = self.tmp / "workshop" / "521890"
        self.workshop.mkdir(parents=True)
        self.downloads = self.tmp / "Downloads"
        self.downloads.mkdir()
        make_mod_folder(self.mods / "Foxy", "Foxy")
        make_mod_folder(self.mods / "GM", "GM", pak=False)
        make_mod_folder(self.workshop / "111", "Alpha")
        make_mod_folder(self.workshop / "222", "Foxy")  # spare copy

        def locate(manual_paths=()):
            return locate_installs(list(manual_paths) or [self.root_dir], steam_roots=[],
                                   epic_manifest_dir=self.tmp / "x", common_paths=[],
                                   read_version=lambda exe: "4.20.2.0")
        self.manager = ModManager(Settings(), settings_path=self.tmp / "settings.json", locate=locate,
                                  workshop_dirs=[self.workshop], user_dirs=[self.downloads],
                                  seven_zip=None, is_game_running=lambda: False)
        self.tk = tk.Tk()
        self.tk.withdraw()
        self.patches = [mock.patch.object(self.mw.messagebox, name, return_value=True)
                        for name in ("showinfo", "showwarning", "showerror", "askyesno")]
        self.boxes = {p.attribute: p.start() for p in self.patches}
        self.win = self.mw.MainWindow(self.tk, self.manager)
        self.wait()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.win.destroy()
        self.tk.destroy()
        # Free this Tk on the main thread now. Left to the cyclic GC, it could be freed on the next
        # test's worker thread, and Tcl aborts if an interpreter is deleted from another thread.
        del self.win, self.tk
        gc.collect()
        self._tmp.cleanup()

    def wait(self, timeout=10):
        """Pump the event loop until the window is idle again."""
        end = time.time() + timeout
        self.tk.update()
        while (self.win.busy or not self.win.view) and time.time() < end:
            self.tk.update()
            time.sleep(0.02)
        self.tk.update()
        self.assertFalse(self.win.busy, "background job didn't finish")

    def rows(self):
        return {self.win.tree.item(i, "text"): self.win.tree.item(i, "values") for i in self.win.tree.get_children()}

    def select(self, name):
        iid = next(i for i, m in self.win.rows.items() if m.name == name)
        self.win.tree.selection_set(iid)
        self.tk.update()

    def auto_confirm(self):
        """Make the plan dialog accept whatever it is shown."""
        seen = []

        class FakeDialog:
            def __init__(_self, parent, manager, make_plan, plan):
                seen.append(plan)
                _self.plan = plan

            def show(_self):
                return _self.plan if _self.plan.steps else None
        return mock.patch.object(self.mw, "PlanDialog", FakeDialog), seen

    def test_list_and_buttons(self):
        rows = self.rows()
        self.assertEqual(set(rows), {"Foxy", "GM", "Alpha"}, "spare copies are hidden by default")
        self.assertIn("Broken", rows["GM"][0])
        self.assertIn("Not installed", rows["Alpha"][0])
        self.assertEqual(rows["Alpha"][1], "Workshop 111")
        self.assertIn("Installed", rows["Foxy"][0])
        self.assertEqual(str(self.win.btn_fix_all["state"]), "normal")
        self.assertIn("can be fixed automatically", self.win.summary["text"])

        self.win.show_copies.set(True)
        self.win._fill_tree()
        self.assertEqual(len(self.win.tree.get_children()), 4)

        self.select("Foxy")
        self.assertEqual(self.win.btn_toggle["text"], "Disable")
        self.assertEqual(str(self.win.btn_fix_sel["state"]), "disabled")
        details = self.win.details.get("1.0", "end")
        self.assertIn("Installed correctly", details)

        self.select("Alpha")
        self.assertEqual(str(self.win.btn_fix_sel["state"]), "normal")
        self.assertEqual(str(self.win.btn_toggle["state"]), "disabled")
        self.assertIn("copy folder", self.win.details.get("1.0", "end"))

    def test_fix_all_through_the_window(self):
        patch, seen = self.auto_confirm()
        with patch:
            self.win.fix_all()
            self.wait()
        self.assertEqual(len(seen[0].steps), 1)
        self.assertTrue((self.mods / "Alpha" / "Alpha.uplugin").is_file())
        self.assertIn("Installed", self.rows()["Alpha"][0])
        self.boxes["showinfo"].assert_called_once()
        self.assertEqual(str(self.win.btn_fix_all["state"]), "disabled", "nothing left to fix automatically")

    def test_disable_enable_and_undo(self):
        patch, _ = self.auto_confirm()
        with patch:
            self.select("Foxy")
            self.win.toggle_selected()
            self.wait()
            self.assertTrue((self.hn / DISABLED_DIR_NAME / "Foxy").is_dir())
            self.assertIn("Disabled", self.rows()["Foxy"][0])
            self.select("Foxy")
            self.assertEqual(self.win.btn_toggle["text"], "Enable")

        run = self.manager.runs()[0]
        with mock.patch.object(self.mw, "UndoDialog") as dlg:
            dlg.return_value.show.return_value = run
            self.win.undo_dialog()
            self.wait()
        self.assertTrue((self.mods / "Foxy" / "Foxy.uplugin").is_file())
        self.assertIn("Installed", self.rows()["Foxy"][0])

    def test_dropped_zip_installs(self):
        src = make_mod_folder(self.tmp / "src" / "Puzzles", "Puzzles")
        z = self.tmp / "puzzles_v9.zip"
        with zipfile.ZipFile(z, "w") as zf:
            for f in src.rglob("*"):
                if f.is_file():
                    zf.write(f, Path("Puzzles") / f.relative_to(src))
        patch, seen = self.auto_confirm()
        with patch:
            self.win.install_paths([str(z)])
            self.wait()
            self.wait()  # planning job, then the apply job
        self.assertTrue((self.mods / "Puzzles" / "Puzzles.uplugin").is_file())
        self.assertEqual(self.manager.result and
                         next(m for m in self.manager.result.mods if m.name == "Puzzles").status, Status.OK)

    def test_real_plan_dialog_builds(self):
        from ui.dialogs import PlanDialog, SettingsDialog, UndoDialog
        plan = self.manager.plan_fix(include_optional=False)
        d = PlanDialog(self.tk, self.manager, lambda opt: self.manager.plan_fix(include_optional=opt), plan)
        self.tk.update()
        text = d.text.get("1.0", "end")
        self.assertIn("copy folder", text)
        self.assertIn("GM", text)  # needs-you section
        self.assertEqual(str(d.apply_btn["state"]), "normal")
        d.optional.set(True)
        d._rebuild()
        self.assertIn("disable", d.text.get("1.0", "end"))
        d.destroy()
        UndoDialog(self.tk, self.manager).destroy()
        SettingsDialog(self.tk, self.manager).destroy()

    def test_preflight_problem_blocks_apply_button(self):
        from ui.dialogs import PlanDialog
        self.manager.is_game_running = lambda: True
        plan = self.manager.plan_fix()
        d = PlanDialog(self.tk, self.manager, lambda opt: plan, plan)
        self.tk.update()
        self.assertEqual(str(d.apply_btn["state"]), "disabled")
        self.assertIn("running", d.text.get("1.0", "end"))
        d.destroy()


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(HAVE_TK and __import__("sys").platform == "win32", "Windows drag and drop")
class FileDropTests(unittest.TestCase):
    def test_wm_dropfiles_reaches_the_callback(self):
        """Send the window the same message Explorer sends when files are dropped on it."""
        import ctypes
        from ctypes import wintypes
        from ui.dnd import WM_DROPFILES, enable_file_drop

        root = tk.Tk()
        try:
            got = []
            self.assertTrue(enable_file_drop(root, got.extend))
            files = [r"C:\some folder\mod one.zip", r"D:\Ünïcode\mod.pak"]
            payload = ("\0".join(files) + "\0\0").encode("utf-16-le")
            header = ctypes.c_uint32(20).value.to_bytes(4, "little") + b"\0" * 12 + (1).to_bytes(4, "little")
            k32 = ctypes.WinDLL("kernel32")
            k32.GlobalAlloc.restype = ctypes.c_void_p
            k32.GlobalLock.restype = ctypes.c_void_p
            k32.GlobalLock.argtypes = k32.GlobalUnlock.argtypes = [ctypes.c_void_p]
            hglobal = k32.GlobalAlloc(0x42, len(header) + len(payload))
            ptr = k32.GlobalLock(hglobal)
            ctypes.memmove(ptr, header + payload, len(header) + len(payload))
            k32.GlobalUnlock(hglobal)
            user32 = ctypes.WinDLL("user32")
            user32.GetParent.restype = wintypes.HWND
            user32.GetParent.argtypes = [wintypes.HWND]
            user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
            hwnd = user32.GetParent(root.winfo_id()) or root.winfo_id()
            self.assertTrue(user32.PostMessageW(hwnd, WM_DROPFILES, hglobal, 0))
            end = time.time() + 5
            while not got and time.time() < end:
                root.update()
                time.sleep(0.02)
            self.assertEqual(got, files)
        finally:
            root.destroy()
            del root
            gc.collect()
