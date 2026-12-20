"""Dialogs: confirm a fix plan, undo a run, settings (game folder and scan folders)."""
from __future__ import annotations

import os
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from typing import Callable, Optional

from core.backup import STATUS_APPLIED
from core.manager import ModManager, Plan

PAD = 10


class _Dialog(tk.Toplevel):
    def __init__(self, parent, title: str):
        super().__init__(parent)
        self.title(title)
        self.transient(parent)
        self.resizable(True, True)
        self.protocol("WM_DELETE_WINDOW", self.cancel)
        self.bind("<Escape>", lambda e: self.cancel())
        self.result = None

    def show(self):
        self.update_idletasks()
        p = self.master
        x = p.winfo_rootx() + max(0, (p.winfo_width() - self.winfo_reqwidth()) // 2)
        y = p.winfo_rooty() + max(0, (p.winfo_height() - self.winfo_reqheight()) // 3)
        self.geometry(f"+{x}+{y}")
        self.grab_set()
        self.focus_set()
        self.wait_window()
        return self.result

    def cancel(self):
        self.result = None
        self.destroy()


def _text_box(parent, height=12) -> tk.Text:
    frame = ttk.Frame(parent)
    text = tk.Text(frame, wrap="word", height=height, width=90, relief="flat",
                   font=("Segoe UI", 10), padx=8, pady=6, background="#ffffff")
    sb = ttk.Scrollbar(frame, orient="vertical", command=text.yview)
    text.configure(yscrollcommand=sb.set)
    text.pack(side="left", fill="both", expand=True)
    sb.pack(side="right", fill="y")
    text.tag_configure("h", font=("Segoe UI", 10, "bold"), spacing1=6, spacing3=2)
    text.tag_configure("bad", foreground="#b00020")
    text.tag_configure("dim", foreground="#666666")
    text.tag_configure("ok", foreground="#1b7f3b")
    frame.text = text
    return frame


class PlanDialog(_Dialog):
    """Shows what a plan will do; returns the plan to apply, or None.

    make_plan(include_optional) rebuilds the plan when the optional box is ticked.
    """

    def __init__(self, parent, manager: ModManager, make_plan: Callable[[bool], Plan], plan: Plan):
        super().__init__(parent, plan.title)
        self.manager = manager
        self.make_plan = make_plan
        self.plan = plan
        self.optional = tk.BooleanVar(value=False)

        box = _text_box(self, height=16)
        box.pack(fill="both", expand=True, padx=PAD, pady=(PAD, 0))
        self.text = box.text

        bottom = ttk.Frame(self)
        bottom.pack(fill="x", padx=PAD, pady=PAD)
        self.opt_check = ttk.Checkbutton(bottom, variable=self.optional, command=self._rebuild)
        self.apply_btn = ttk.Button(bottom, text="Apply", command=self.ok, default="active")
        self.cancel_btn = ttk.Button(bottom, text="Cancel", command=self.cancel)
        self.cancel_btn.pack(side="right")
        self.apply_btn.pack(side="right", padx=(0, 6))
        self.bind("<Return>", lambda e: self.ok())
        self._fill()

    def _rebuild(self):
        self.config(cursor="watch")
        self.update_idletasks()
        try:
            self.plan = self.make_plan(self.optional.get())
        finally:
            self.config(cursor="")
        self._fill()

    def _fill(self):
        plan, t = self.plan, self.text
        t.configure(state="normal")
        t.delete("1.0", "end")
        for m in plan.messages:
            t.insert("end", f"{m}\n")
        problems = self.manager.preflight(plan) if plan.steps else []

        if plan.steps:
            n = len(plan.steps)
            t.insert("end", "This step will run:\n" if n == 1 else f"These {n} steps will run:\n", "h")
            for n, line in enumerate(plan.lines, 1):
                t.insert("end", f"  {n}. {line}\n")
            t.insert("end", "Anything replaced or removed is backed up first, and you can undo the "
                            "whole run with Undo.\n", "dim")
        elif not plan.messages:
            t.insert("end", "Nothing to do here automatically.\n")

        if plan.manual:
            t.insert("end", "\nNot included, needs you:\n", "h")
            for i in plan.manual:
                t.insert("end", f"  {i.mod.name}: {i.title}\n")
                for s in i.steps:
                    if s.detail:
                        t.insert("end", f"      {s.detail}\n", "dim")
                for note in i.notes:
                    t.insert("end", f"      {note}\n", "dim")

        if problems:
            t.insert("end", "\nCan't apply this yet (nothing has been changed):\n", "h")
            for p in problems:
                t.insert("end", f"  {p}\n", "bad")
        t.configure(state="disabled")

        n_opt = len(plan.optional_left)
        if n_opt or self.optional.get():
            self.opt_check.configure(text="Also apply optional fixes"
                                     + (f" ({n_opt})" if n_opt else ""))
            self.opt_check.pack(side="left")
        else:
            self.opt_check.pack_forget()
        can_apply = bool(plan.steps) and not problems
        self.apply_btn.configure(state="normal" if can_apply else "disabled")
        self.cancel_btn.configure(text="Cancel" if plan.steps else "Close")

    def ok(self):
        if str(self.apply_btn["state"]) == "disabled":
            return
        self.result = self.plan
        self.destroy()


class UndoDialog(_Dialog):
    """Lists fix runs; returns the run to undo, or None."""

    def __init__(self, parent, manager: ModManager):
        super().__init__(parent, "Undo a fix")
        self.manager = manager
        self.runs = manager.runs()

        ttk.Label(self, text="Every fix, install, enable and disable is recorded here. "
                             "Undo the newest one first.").pack(anchor="w", padx=PAD, pady=(PAD, 4))
        frame = ttk.Frame(self)
        frame.pack(fill="both", expand=True, padx=PAD)
        cols = ("when", "status", "ops", "what")
        self.tree = ttk.Treeview(frame, columns=cols, show="headings", height=10, selectmode="browse")
        for c, label, w in (("when", "When", 150), ("status", "Status", 120),
                            ("ops", "Changes", 70), ("what", "What", 360)):
            self.tree.heading(c, text=label)
            self.tree.column(c, width=w, stretch=(c == "what"))
        sb = ttk.Scrollbar(frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        for n, j in enumerate(self.runs):
            when = j.name.replace("_", " ", 1).replace("-", ":", 4).replace(":", "-", 2)
            self.tree.insert("", "end", iid=str(n),
                             values=(when, j.status, len(j.ops), j.data.get("label", "")))

        self.why = ttk.Label(self, foreground="#b00020", wraplength=640)
        self.why.pack(anchor="w", padx=PAD, pady=(6, 0))
        bottom = ttk.Frame(self)
        bottom.pack(fill="x", padx=PAD, pady=PAD)
        self.undo_btn = ttk.Button(bottom, text="Undo", command=self.ok, state="disabled")
        ttk.Button(bottom, text="Close", command=self.cancel).pack(side="right")
        self.undo_btn.pack(side="right", padx=(0, 6))
        ttk.Button(bottom, text="Open backups folder", command=self._open).pack(side="left")
        self.tree.bind("<<TreeviewSelect>>", lambda e: self._select())
        if not self.runs:
            self.why.configure(text="No fixes have been applied yet.", foreground="#666666")
        else:
            first = next((n for n, j in enumerate(self.runs) if j.status == STATUS_APPLIED), 0)
            self.tree.selection_set(str(first))

    def _selected(self):
        sel = self.tree.selection()
        return self.runs[int(sel[0])] if sel else None

    def _select(self):
        run = self._selected()
        why = self.manager.undo_blocker(run) if run else "Pick a run."
        self.why.configure(text=why or "")
        self.undo_btn.configure(state="disabled" if why else "normal")

    def _open(self):
        root = self.manager.backups_root
        run = self._selected()
        target = run.run_dir if run else root
        if target.is_dir():
            os.startfile(target)
        else:
            messagebox.showinfo("Undo", "There is no backups folder yet.", parent=self)

    def ok(self):
        run = self._selected()
        if run is None or self.manager.undo_blocker(run):
            return
        label = run.data.get("label", "") or run.name
        if messagebox.askyesno("Undo", f"Undo \"{label}\"?\n\nEverything that run changed will be put "
                                       f"back the way it was.", parent=self):
            self.result = run
            self.destroy()


class SettingsDialog(_Dialog):
    """Game folder and where to look for mods. Returns True if something changed."""

    def __init__(self, parent, manager: ModManager):
        super().__init__(parent, "Settings")
        self.manager = manager
        s = manager.settings
        self.game_var = tk.StringVar(value=s.game_path or "")
        self.user_var = tk.BooleanVar(value=s.scan_user_folders)

        body = ttk.Frame(self, padding=PAD)
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=1)

        ttk.Label(body, text="Game folder (leave empty to find it automatically)").grid(
            row=0, column=0, columnspan=3, sticky="w")
        ttk.Entry(body, textvariable=self.game_var, width=70).grid(row=1, column=0, sticky="ew")
        ttk.Button(body, text="Browse...", command=self._browse_game).grid(row=1, column=1, padx=(6, 0))
        ttk.Button(body, text="Automatic", command=lambda: self.game_var.set("")).grid(
            row=1, column=2, padx=(6, 0))
        found = [str(g.root) for g in manager.games]
        hint = ("Found: " + "; ".join(found)) if found else "No install found automatically."
        ttk.Label(body, text=hint, foreground="#666666").grid(row=2, column=0, columnspan=3, sticky="w")

        ttk.Checkbutton(body, text="Look for mods in Downloads, Desktop and Documents",
                        variable=self.user_var).grid(row=3, column=0, columnspan=3, sticky="w", pady=(12, 0))

        ttk.Label(body, text="Other folders to look for mods in").grid(
            row=4, column=0, columnspan=3, sticky="w", pady=(12, 0))
        self.dirs = tk.Listbox(body, height=5, activestyle="none")
        self.dirs.grid(row=5, column=0, sticky="nsew")
        for d in s.extra_dirs:
            self.dirs.insert("end", d)
        side = ttk.Frame(body)
        side.grid(row=5, column=1, columnspan=2, sticky="n", padx=(6, 0))
        ttk.Button(side, text="Add...", command=self._add_dir).pack(fill="x")
        ttk.Button(side, text="Remove", command=self._remove_dir).pack(fill="x", pady=(4, 0))
        body.rowconfigure(5, weight=1)

        bottom = ttk.Frame(self, padding=(PAD, 0, PAD, PAD))
        bottom.pack(fill="x")
        ttk.Button(bottom, text="Cancel", command=self.cancel).pack(side="right")
        ttk.Button(bottom, text="Save", command=self.ok, default="active").pack(side="right", padx=(0, 6))

    def _browse_game(self):
        d = filedialog.askdirectory(parent=self, title="Choose the Hello Neighbor folder",
                                    initialdir=self.game_var.get() or None, mustexist=True)
        if d:
            self.game_var.set(os.path.normpath(d))

    def _add_dir(self):
        d = filedialog.askdirectory(parent=self, title="Folder to look for mods in", mustexist=True)
        if d and os.path.normpath(d) not in self.dirs.get(0, "end"):
            self.dirs.insert("end", os.path.normpath(d))

    def _remove_dir(self):
        for i in reversed(self.dirs.curselection()):
            self.dirs.delete(i)

    def ok(self):
        s = self.manager.settings
        game = self.game_var.get().strip() or None
        if game and game != s.game_path:
            try:
                self.manager.set_game_path(game)  # checks it, saves it
            except ValueError as e:
                messagebox.showerror("Settings", str(e), parent=self)
                return
        s.game_path = str(self.manager.settings.game_path) if game else None
        s.scan_user_folders = self.user_var.get()
        s.extra_dirs = list(self.dirs.get(0, "end"))
        self.manager.save_settings()
        self.result = True
        self.destroy()


def ask_mod_files(parent) -> Optional[list[str]]:
    files = filedialog.askopenfilenames(
        parent=parent, title="Choose mod files to install",
        filetypes=[("Mod files", "*.zip *.rar *.7z *.pak *.uplugin"), ("All files", "*.*")])
    return list(files) or None
