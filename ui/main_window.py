"""Main window (milestone 5): mod list, details, Fix all / Fix selected / Enable-Disable / Undo,
and drag-and-drop install. All disk work runs on a worker thread through core.manager."""
from __future__ import annotations

import os
import queue
import sys
from pathlib import Path
import subprocess
import threading
import tkinter as tk
import traceback
from functools import partial
from tkinter import messagebox, ttk
from typing import Callable, Optional

from core import APP_NAME, __version__
from core.describe import size_text, where_label
from core.manager import ApplyResult, ModManager, Plan
from core.mod_model import Location, Mod, Severity, Status

from .dialogs import PlanDialog, SettingsDialog, UndoDialog, ask_mod_files
from .dnd import enable_file_drop

APP_TITLE = f"{APP_NAME} {__version__}"


def resource_path(*parts: str) -> Path:
    """A bundled file: next to the source when run from Python, unpacked by PyInstaller in the .exe."""
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    return base.joinpath(*parts)

# status -> (text in the list, sort order, row tag)
STATUS_LOOK = {
    Status.BROKEN: ("\u2716 Broken", 0, "broken"),
    Status.NOT_INSTALLED: ("\u2193 Not installed", 1, "missing"),
    Status.WARNING: ("\u26a0 Installed, warning", 2, "warning"),
    Status.OK: ("\u2714 Installed", 3, "ok"),
    Status.DISABLED: ("\u23f8 Disabled", 4, "disabled"),
    Status.COPY: ("\u2261 Spare copy", 5, "copy"),
}
ROW_COLORS = {
    "broken": {"background": "#fde2e2"},
    "missing": {"background": "#fff1d6"},
    "warning": {"background": "#fffbd1"},
    "ok": {},
    "disabled": {"foreground": "#777777"},
    "copy": {"foreground": "#999999"},
}


def shown_status(m: Mod) -> Status:
    """Status as the list shows it: a Workshop download of a mod that's already in Mods is a
    spare copy, not a second installed mod."""
    if m.location == Location.WORKSHOP and m.has("ALSO_IN_MODS") and m.status in (Status.OK, Status.WARNING):
        return Status.COPY
    return m.status


class MainWindow(ttk.Frame):
    def __init__(self, root: tk.Tk, manager: ModManager):
        super().__init__(root)
        self.root = root
        self.manager = manager
        self.rows: dict[str, Mod] = {}
        self.view = None  # (ScanResult, Diagnosis) currently on screen
        self.busy = False
        self.jobs: "queue.Queue[tuple]" = queue.Queue()
        self.show_copies = tk.BooleanVar(value=False)

        root.title(APP_TITLE)
        icon = resource_path("assets", "icon.ico")
        if icon.is_file():
            try:
                root.iconbitmap(default=str(icon))  # default=: dialogs get it too
            except tk.TclError:
                pass
        root.geometry("1100x700")
        root.minsize(820, 480)
        self._style()
        self._build()
        self.pack(fill="both", expand=True)
        self._poll_id = self.after(100, self._poll)
        self.dnd = enable_file_drop(root, self.install_paths)
        self._set_hint()
        self.after(50, self.start)

    # ================================================================ layout
    def _style(self):
        style = ttk.Style(self.root)
        if "vista" in style.theme_names():
            style.theme_use("vista")
        style.configure("Treeview", rowheight=24, font=("Segoe UI", 10))
        style.configure("Treeview.Heading", font=("Segoe UI", 10, "bold"))
        style.configure("Title.TLabel", font=("Segoe UI", 13, "bold"))
        style.configure("Dim.TLabel", foreground="#555555")
        style.configure("Summary.TLabel", font=("Segoe UI", 10))
        style.configure("Accent.TButton", font=("Segoe UI", 10, "bold"))

    def _build(self):
        # Header: game
        head = ttk.Frame(self, padding=(12, 10, 12, 4))
        head.pack(fill="x")
        self.game_label = ttk.Label(head, text="Looking for Hello Neighbor...", style="Title.TLabel")
        self.game_label.pack(side="left")
        ttk.Button(head, text="Settings...", command=self.open_settings).pack(side="right")
        ttk.Button(head, text="Open game folder", command=self.open_game_folder).pack(side="right", padx=6)
        self.game_info = ttk.Label(self, style="Dim.TLabel", padding=(12, 0, 12, 6))
        self.game_info.pack(fill="x")

        # Toolbar
        bar = ttk.Frame(self, padding=(12, 2, 12, 6))
        bar.pack(fill="x")
        self.btn_scan = ttk.Button(bar, text="Scan", command=self.start)
        self.btn_fix_all = ttk.Button(bar, text="Fix all", style="Accent.TButton", command=self.fix_all)
        self.btn_fix_sel = ttk.Button(bar, text="Fix selected", command=self.fix_selected)
        self.btn_toggle = ttk.Button(bar, text="Disable", command=self.toggle_selected, width=9)
        self.btn_install = ttk.Button(bar, text="Install mod file...", command=self.install_dialog)
        self.btn_open = ttk.Button(bar, text="Open folder", command=self.open_selected)
        self.btn_undo = ttk.Button(bar, text="Undo...", command=self.undo_dialog)
        for b in (self.btn_scan, self.btn_fix_all, self.btn_fix_sel, self.btn_toggle,
                  self.btn_install, self.btn_open):
            b.pack(side="left", padx=(0, 6))
        self.btn_undo.pack(side="right")
        ttk.Checkbutton(bar, text="Show spare copies", variable=self.show_copies,
                        command=self._fill_tree).pack(side="right", padx=12)

        self.summary = ttk.Label(self, style="Summary.TLabel", padding=(12, 0, 12, 6))
        self.summary.pack(fill="x")

        # Mod list + details
        panes = ttk.PanedWindow(self, orient="vertical")
        panes.pack(fill="both", expand=True, padx=12)
        list_frame = ttk.Frame(panes)
        cols = ("status", "where", "version", "size", "problem")
        self.tree = ttk.Treeview(list_frame, columns=cols, selectmode="extended")
        self.tree.heading("#0", text="Mod", anchor="w")
        self.tree.column("#0", width=280, stretch=False)
        for c, label, w, stretch in (("status", "Status", 150, False), ("where", "Where", 170, False),
                                     ("version", "Version", 70, False), ("size", "Size", 85, False),
                                     ("problem", "Problem", 260, True)):
            self.tree.heading(c, text=label, anchor="w")
            self.tree.column(c, width=w, stretch=stretch, anchor="w")
        for tag, opts in ROW_COLORS.items():
            self.tree.tag_configure(tag, **opts)
        sb = ttk.Scrollbar(list_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        panes.add(list_frame, weight=3)

        det_frame = ttk.Frame(panes)
        self.details = tk.Text(det_frame, wrap="word", height=10, relief="flat", font=("Segoe UI", 10),
                               padx=10, pady=8, background="#fafafa", state="disabled")
        dsb = ttk.Scrollbar(det_frame, orient="vertical", command=self.details.yview)
        self.details.configure(yscrollcommand=dsb.set)
        self.details.pack(side="left", fill="both", expand=True)
        dsb.pack(side="right", fill="y")
        self.details.tag_configure("h", font=("Segoe UI", 11, "bold"))
        self.details.tag_configure("sub", font=("Segoe UI", 10, "bold"), spacing1=6)
        self.details.tag_configure("dim", foreground="#666666")
        self.details.tag_configure("error", foreground="#b00020")
        self.details.tag_configure("warning", foreground="#8a6100")
        self.details.tag_configure("ok", foreground="#1b7f3b")
        panes.add(det_frame, weight=2)

        # Status bar
        status = ttk.Frame(self, padding=(12, 4))
        status.pack(fill="x", side="bottom")
        self.progress = ttk.Progressbar(status, mode="indeterminate", length=120)
        self.status = ttk.Label(status, style="Dim.TLabel")
        self.status.pack(side="left", fill="x", expand=True)

        self.tree.bind("<<TreeviewSelect>>", lambda e: self._on_select())
        self.tree.bind("<Double-1>", lambda e: self.open_selected())
        self.tree.bind("<Button-3>", self._context_menu)
        self.tree.bind("<Delete>", lambda e: self.toggle_selected())
        self.root.bind("<F5>", lambda e: self.start())
        self.menu = tk.Menu(self.root, tearoff=False)
        self._update_buttons()

    # ================================================================ background jobs
    def run_job(self, message: str, work: Callable[[], object], done: Callable[[object], None]):
        """Run work() on a worker thread; done(result) runs on the UI thread afterwards.

        work must not hold any Tk object (use the manager only): if a worker thread drops the
        last reference to one, Tcl aborts the whole program ("deleted by the wrong thread").
        """
        if self.busy:
            return
        self.busy = True
        self.status.configure(text=message)
        self.progress.pack(side="right")
        self.progress.start(12)
        self.root.config(cursor="watch")
        self._update_buttons()

        self._done = done  # stays on the UI thread
        threading.Thread(target=_worker, args=(work, self.jobs), daemon=True).start()

    def _poll(self):
        try:
            while True:
                result, err = self.jobs.get_nowait()
                done, self._done = self._done, None
                self.busy = False
                self.progress.stop()
                self.progress.pack_forget()
                self.root.config(cursor="")
                self._set_hint()
                if err:
                    e, tb = err
                    messagebox.showerror(APP_TITLE, f"Something went wrong:\n\n{e}\n\n{tb[-1500:]}")
                    self._update_buttons()
                else:
                    done(result)
        except queue.Empty:
            pass
        self._poll_id = self.after(100, self._poll)

    def destroy(self):
        self.after_cancel(self._poll_id)
        super().destroy()

    # ================================================================ scan
    def start(self):
        self.run_job("Scanning for mods...", partial(_scan_job, self.manager), lambda r: self.show_scan())

    def show_scan(self):
        g = self.manager.game
        if g is None:
            self.view = None
            self.game_label.configure(text="Hello Neighbor not found")
            self.game_info.configure(text="Click Settings... and choose the game folder "
                                          "(the one with HelloNeighbor.exe in it).")
            self.summary.configure(text="")
            self._fill_tree()
            return
        self.view = (self.manager.result, self.manager.diagnosis)
        self.game_label.configure(text=f"Hello Neighbor  \u2013  {g.root}")
        bits = [g.source]
        if g.exe_version:
            bits.append(f"version {g.exe_version}")
        if g.steam_build_id:
            bits.append(f"Steam build {g.steam_build_id}")
        bits.append(f"mods go in {g.mods_dir}")
        self.game_info.configure(text="  \u00b7  ".join(bits))
        self._fill_tree()

    def _visible_mods(self) -> list[Mod]:
        if not self.view:
            return []
        result, _ = self.view
        mods = [m for m in result.mods if self.show_copies.get() or shown_status(m) != Status.COPY]
        return sorted(mods, key=lambda m: (STATUS_LOOK[shown_status(m)][1], m.name.lower(), m.location != Location.MODS))

    def _fill_tree(self):
        selected = {self.rows[i].path for i in self.tree.selection() if i in self.rows}
        self.tree.delete(*self.tree.get_children())
        self.rows.clear()
        for n, m in enumerate(self._visible_mods()):
            iid = f"m{n}"
            self.rows[iid] = m
            text, _, tag = STATUS_LOOK[shown_status(m)]
            version = m.plugin.version_name if m.plugin and m.plugin.version_name else ""
            self.tree.insert("", "end", iid=iid, text=m.name, tags=(tag,),
                             values=(text, where_label(m), version, size_text(m.size), self._problem(m)))
            if m.path in selected:
                self.tree.selection_add(iid)
        self._summary()
        self._on_select()

    def _problem(self, m: Mod) -> str:
        if m.status == Status.DISABLED:
            return "Turned off. Select it and click Enable to turn it back on."
        if shown_status(m) == Status.COPY:
            return "Already installed in Mods" if not m.has("DISABLED_BY_YOU") else "This mod is disabled"
        issues = self.manager.issues_for(m) if self.view else []
        if issues:
            first = next((i for i in issues if not i.optional), issues[0])
            tag = "can fix" if first.automatic else "needs you"
            more = f" (+{len(issues) - 1} more)" if len(issues) > 1 else ""
            return f"{first.title} [{tag}]{more}"
        worst = [f for f in m.findings if f.severity != Severity.INFO]
        if worst:
            return worst[0].message
        minor = [f for f in m.findings if f.code == "CONFLICT_MINOR"]
        if minor:
            names = [x.name for x in self.view[0].mods if x.path in {f.path for f in minor}] if self.view else []
            return f"Shares a few files with {', '.join(names) or 'another mod'} (usually harmless)"
        return ""

    def _summary(self):
        if not self.view:
            self.summary.configure(text="")
            return
        result, diag = self.view
        counts = {}
        for m in result.mods:
            counts[shown_status(m)] = counts.get(shown_status(m), 0) + 1
        parts = []
        for s, word in ((Status.OK, "installed"), (Status.WARNING, "with warnings"),
                        (Status.BROKEN, "broken"), (Status.NOT_INSTALLED, "not installed"),
                        (Status.DISABLED, "disabled")):
            if counts.get(s):
                parts.append(f"{counts[s]} {word}")
        auto = len({id(i.mod) for i in diag.issues if i.automatic and not i.optional})
        you = len({id(i.mod) for i in diag.needs_user})
        text = (", ".join(parts) or "No mods found") + "."
        if auto:
            text += f"   {auto} mod{'s' if auto > 1 else ''} can be fixed automatically: click Fix all."
        elif not you:
            text += "   Everything is installed correctly."
        if you:
            text += f"   {you} mod{'s need' if you > 1 else ' needs'} you (see the details below)."
        n_copy = counts.get(Status.COPY, 0)
        if n_copy and not self.show_copies.get():
            text += f"   ({n_copy} spare cop{'ies' if n_copy > 1 else 'y'} hidden)"
        self.summary.configure(text=text)

    # ================================================================ selection
    def selected_mods(self) -> list[Mod]:
        return [self.rows[i] for i in self.tree.selection() if i in self.rows]

    def _on_select(self):
        self._update_buttons()
        self._show_details(self.selected_mods())

    def _update_buttons(self):
        idle = not self.busy
        have_game = self.manager.game is not None
        diag = self.view[1] if self.view else None
        sel = self.selected_mods()
        fixable_sel = bool(diag) and any(i.automatic for m in sel for i in self.manager.issues_for(m))
        toggles = [m for m in sel if m.location in (Location.MODS, Location.DISABLED) and m.top_folder]
        enabling = bool(toggles) and all(m.location == Location.DISABLED for m in toggles)

        def st(b, on):
            b.configure(state="normal" if (on and idle) else "disabled")
        st(self.btn_scan, True)
        st(self.btn_fix_all, bool(diag and diag.plan))
        st(self.btn_fix_sel, fixable_sel)
        st(self.btn_toggle, bool(toggles))
        self.btn_toggle.configure(text="Enable" if enabling else "Disable")
        st(self.btn_install, have_game)
        st(self.btn_open, len(sel) == 1)
        st(self.btn_undo, have_game)

    def _show_details(self, mods: list[Mod]):
        t = self.details
        t.configure(state="normal")
        t.delete("1.0", "end")
        if not mods:
            if self.view:
                t.insert("end", "Select a mod to see its files, problems and what a fix would do.\n", "dim")
                diag = self.view[1]
                if diag.needs_user:
                    t.insert("end", "\nNeeds you:\n", "sub")
                    for i in diag.needs_user:
                        t.insert("end", f"  {i.mod.name}: {i.title}\n", "error")
        elif len(mods) > 1:
            t.insert("end", f"{len(mods)} mods selected\n", "h")
            for m in mods:
                t.insert("end", f"  {m.name}  ({STATUS_LOOK[shown_status(m)][0]})\n")
        else:
            self._details_for(mods[0])
        t.configure(state="disabled")

    def _details_for(self, m: Mod):
        t = self.details
        t.insert("end", f"{m.name}\n", "h")
        p = m.plugin
        facts = []
        if p:
            if p.name != m.name:
                facts.append(f"Plugin: {p.name}")
            if p.version_name:
                facts.append(f"Version {p.version_name}")
            if p.created_by:
                facts.append(f"by {p.created_by}")
            if p.engine_version:
                facts.append(f"engine {p.engine_version}")
        if m.size:
            facts.append(size_text(m.size))
        if m.workshop_id:
            facts.append(f"Workshop item {m.workshop_id}")
        overrides = sum(len(k.info.base_overrides) for k in m.paks if k.info)
        if overrides:
            facts.append(f"replaces {overrides} game file(s)")
        if facts:
            t.insert("end", "  \u00b7  ".join(facts) + "\n", "dim")
        t.insert("end", f"{m.path}\n", "dim")

        problems = [f for f in m.findings if f.severity != Severity.INFO]
        notes = [f for f in m.findings if f.severity == Severity.INFO]
        if problems:
            t.insert("end", "What's wrong\n", "sub")
            for f in problems:
                mark = "\u2716" if f.severity == Severity.ERROR else "\u26a0"
                t.insert("end", f"  {mark} {f.message}\n", f.severity.value)
        elif m.status == Status.OK:
            t.insert("end", "Installed correctly.\n", "ok")
        if notes:
            t.insert("end", "Notes\n", "sub")
            for f in notes:
                t.insert("end", f"  \u2022 {f.message}\n", "dim")

        issues = self.manager.issues_for(m)
        for i in issues:
            kind = "optional" if i.optional else ("Fix will do this" if i.automatic else "Needs you")
            t.insert("end", f"{i.title}  ({kind})\n", "sub")
            for s in i.steps:
                t.insert("end", f"  \u2192 {self.manager.describe(s)}\n")
            for note in i.notes:
                t.insert("end", f"  {note}\n", "dim")

    def _context_menu(self, event):
        row = self.tree.identify_row(event.y)
        if not row:
            return
        if row not in self.tree.selection():
            self.tree.selection_set(row)
        self._update_buttons()
        self.menu.delete(0, "end")
        for label, btn, cmd in (("Fix", self.btn_fix_sel, self.fix_selected),
                                (self.btn_toggle["text"], self.btn_toggle, self.toggle_selected),
                                ("Open folder", self.btn_open, self.open_selected)):
            self.menu.add_command(label=label, command=cmd, state=str(btn["state"]))
        self.menu.tk_popup(event.x_root, event.y_root)

    # ================================================================ actions
    def fix_all(self):
        if self.view:
            self._confirm_and_apply(lambda opt: self.manager.plan_fix(None, include_optional=opt))

    def fix_selected(self):
        mods = self.selected_mods()
        if mods:
            self._confirm_and_apply(lambda opt: self.manager.plan_fix(mods, include_optional=opt))

    def toggle_selected(self):
        mods = [m for m in self.selected_mods() if m.location in (Location.MODS, Location.DISABLED)]
        if mods and str(self.btn_toggle["state"]) == "normal":
            self._confirm_and_apply(lambda opt: self.manager.plan_toggle(mods))

    def install_dialog(self):
        files = ask_mod_files(self.root)
        if files:
            self.install_paths(files)

    def install_paths(self, paths: list[str]):
        """Install from files/folders dropped on the window or picked in the file dialog."""
        if self.busy or self.manager.game is None:
            if self.manager.game is None:
                messagebox.showinfo(APP_TITLE, "Choose the game folder in Settings first.")
            return
        self.run_job("Reading the dropped files...", partial(self.manager.plan_install, list(paths)),
                     lambda plan: self._confirm_and_apply(
                         lambda opt: plan if not opt else self.manager.plan_install(paths, include_optional=True),
                         plan))

    def _confirm_and_apply(self, make_plan: Callable[[bool], Plan], plan: Optional[Plan] = None):
        if self.busy:
            return
        plan = plan or make_plan(False)
        chosen = PlanDialog(self.root, self.manager, make_plan, plan).show()
        if chosen is None:
            return
        self.run_job(f"{chosen.title}...", partial(self.manager.apply, chosen),
                     lambda out: self._after_apply(chosen, out))

    def _after_apply(self, plan: Plan, out: ApplyResult):
        self.show_scan()
        r = out.report
        if r.problems:
            messagebox.showwarning(APP_TITLE, "Couldn't apply; nothing was changed:\n\n" + "\n".join(r.problems))
            return
        if r.error:
            msg = f"A step failed:\n{r.error}\n\n"
            msg += "Everything this run had done was put back." if r.rolled_back else ""
            if r.rollback_warnings:
                msg += "\n\nSome things couldn't be put back:\n" + "\n".join(r.rollback_warnings)
            messagebox.showerror(APP_TITLE, msg)
            return
        msg = f"Done: {len(r.applied)} step(s) applied.\n"
        if out.still_broken:
            msg += "\nStill not fixed after re-scanning:\n" + "\n".join(out.still_broken) + "\n"
        elif plan.issues:
            msg += "Re-scan: everything that was fixed checks out.\n"
        if out.needs_user:
            msg += "\nStill needs you: " + ", ".join(out.needs_user) + "\n"
        msg += "\nYou can undo this with Undo..."
        (messagebox.showwarning if out.still_broken else messagebox.showinfo)(APP_TITLE, msg)

    def undo_dialog(self):
        if self.busy or self.manager.game is None:
            return
        run = UndoDialog(self.root, self.manager).show()
        if run is None:
            return

        def done(warnings):
            self.show_scan()
            if warnings:
                messagebox.showwarning(APP_TITLE, "Undone, with some problems:\n\n" + "\n".join(warnings))
            else:
                messagebox.showinfo(APP_TITLE, "Undone. Everything that run changed is back the way it was.")
        self.run_job("Undoing...", partial(self.manager.undo, run), done)

    def open_settings(self):
        if self.busy:
            return
        if SettingsDialog(self.root, self.manager).show():
            self.manager.find_games()
            self.start()

    def open_selected(self):
        mods = self.selected_mods()
        if len(mods) == 1:
            _reveal(mods[0].path)

    def open_game_folder(self):
        if self.manager.game:
            _reveal(self.manager.game.mods_dir if self.manager.game.mods_dir.is_dir() else self.manager.game.root)

    def _set_hint(self):
        what = "Drop a .zip, .rar, .7z, .pak or mod folder on this window to install it." if self.dnd \
            else "Use Install mod file... to install a downloaded mod."
        self.status.configure(text=what)


def _worker(work: Callable[[], object], jobs: "queue.Queue[tuple]") -> None:
    try:
        jobs.put((work(), None))
    except Exception as e:  # shown to the user, never lost
        jobs.put((None, (e, traceback.format_exc())))


def _scan_job(manager: ModManager):
    if manager.game is None:
        manager.find_games()
    return manager.refresh() if manager.game is not None else None


def _reveal(path):
    """Open a folder, or open its parent with the file selected."""
    path = os.path.normpath(str(path))
    if os.path.isdir(path):
        os.startfile(path)
    elif os.path.exists(path):
        subprocess.Popen(["explorer", "/select,", path])


def run(manager: Optional[ModManager] = None) -> None:
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # crisp text on high-DPI screens (before Tk starts)
        # Own taskbar group and icon, instead of Python's
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("HNModManager.App")
    except (AttributeError, OSError):
        pass
    root = tk.Tk()
    MainWindow(root, manager or ModManager())
    root.mainloop()
