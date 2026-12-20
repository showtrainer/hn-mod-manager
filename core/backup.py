"""Backup journal and undo (milestone 4).

Every fix run gets a folder:

    HelloNeighbor/Mods_Backups/<YYYY-MM-DD_HH-MM-SS>/
        journal.json     what was done, written after every single file operation
        files/           anything moved out of the way (replaced, removed) lives here
        staging/         temporary space for extraction and flattening (emptied at the end)

The backups live next to Mods (not in AppData) so that backing up a 170 MB mod is a
same-drive rename, not a copy. They are outside Mods, so the game never loads them.

Journal operations, undone in reverse order:
    created  path         something new that the fixer made (a copy, an extracted mod, a file)
                          -> undo deletes it
    mkdir    path         an empty folder made to hold something -> undo removes it if empty
    moved    src, dst     a move/rename -> undo moves it back
"""
from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path
from typing import Callable, Optional

BACKUPS_DIR_NAME = "Mods_Backups"
JOURNAL_NAME = "journal.json"

STATUS_RUNNING = "running"
STATUS_APPLIED = "applied"
STATUS_ROLLED_BACK = "failed, rolled back"
STATUS_UNDONE = "undone"


class Journal:
    def __init__(self, run_dir: Path, data: dict):
        self.run_dir = run_dir
        self.data = data
        self._slot = len(list((run_dir / "files").iterdir())) if (run_dir / "files").is_dir() else 0

    # ---- create / load ---------------------------------------------------
    @classmethod
    def start(cls, backups_root: Path, *, game_root: Path, label: str, steps: list[dict]) -> "Journal":
        backups_root.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y-%m-%d_%H-%M-%S")
        run_dir = backups_root / stamp
        n = 2
        while run_dir.exists():
            run_dir = backups_root / f"{stamp}_{n}"
            n += 1
        run_dir.mkdir()
        j = cls(run_dir, {
            "created": time.strftime("%Y-%m-%d %H:%M:%S"),
            "label": label,
            "game_root": str(game_root),
            "status": STATUS_RUNNING,
            "steps": steps,
            "ops": [],
        })
        j.save()
        return j

    @classmethod
    def load(cls, run_dir: Path) -> "Journal":
        with open(run_dir / JOURNAL_NAME, encoding="utf-8") as f:
            return cls(run_dir, json.load(f))

    # ---- properties ------------------------------------------------------
    @property
    def name(self) -> str:
        return self.run_dir.name

    @property
    def status(self) -> str:
        return self.data.get("status", "?")

    @property
    def ops(self) -> list[dict]:
        return self.data["ops"]

    # ---- recording -------------------------------------------------------
    def created(self, path: Path, pending: bool = False) -> None:
        """pending=True: recorded just before making it; confirm_last() once it's made."""
        op = {"op": "created", "path": str(path)}
        if pending:
            op["pending"] = True
        self._add(op)

    def confirm_last(self) -> None:
        self.data["ops"][-1].pop("pending", None)
        self.save()

    def mkdir(self, path: Path) -> None:
        self._add({"op": "mkdir", "path": str(path)})

    def moved(self, src: Path, dst: Path) -> None:
        self._add({"op": "moved", "src": str(src), "dst": str(dst)})

    def set_status(self, status: str) -> None:
        self.data["status"] = status
        self.save()

    def backup_slot(self, name: str) -> Path:
        """A fresh path under files/ to move something out of the way."""
        self._slot += 1
        files = self.run_dir / "files"
        files.mkdir(exist_ok=True)
        return files / f"{self._slot:03d}_{name}"

    def staging_dir(self) -> Path:
        d = self.run_dir / "staging"
        d.mkdir(exist_ok=True)
        return d

    def save(self) -> None:
        tmp = self.run_dir / (JOURNAL_NAME + ".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.run_dir / JOURNAL_NAME)

    def _add(self, op: dict) -> None:
        self.data["ops"].append(op)
        self.save()


def list_runs(backups_root: Path) -> list[Journal]:
    """All fix runs, newest first."""
    if not backups_root.is_dir():
        return []
    runs = []
    for d in backups_root.iterdir():
        if (d / JOURNAL_NAME).is_file():
            try:
                runs.append(Journal.load(d))
            except (OSError, ValueError):
                continue
    runs.sort(key=lambda j: j.name, reverse=True)
    return runs


def undo(journal: Journal, log: Optional[Callable[[str], None]] = None) -> list[str]:
    """Reverse every recorded operation. Returns warnings for anything that couldn't be undone."""
    log = log or (lambda s: None)
    warnings: list[str] = []
    for op in reversed(journal.ops):
        kind = op["op"]
        try:
            if kind == "created":
                p = Path(op["path"])
                if p.is_dir():
                    shutil.rmtree(p)
                elif p.exists():
                    p.unlink()
                elif op.get("pending"):
                    continue  # the step failed before (or while) making it, and cleaned up
                else:
                    warnings.append(f"Already gone: {p}")
                    continue
                log(f"removed {p}")
            elif kind == "mkdir":
                p = Path(op["path"])
                if p.is_dir() and not any(p.iterdir()):
                    p.rmdir()
                elif p.is_dir():
                    warnings.append(f"Left folder in place (not empty): {p}")
            elif kind == "moved":
                src, dst = Path(op["src"]), Path(op["dst"])
                if not dst.exists():
                    warnings.append(f"Can't move back, missing: {dst}")
                    continue
                if src.exists():
                    warnings.append(f"Can't move back, something is already at: {src}")
                    continue
                src.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(dst), str(src))
                log(f"moved back {src}")
        except OSError as e:
            warnings.append(f"{kind} {op}: {e}")
    journal.data.setdefault("undo_warnings", []).extend(warnings)
    if journal.status != STATUS_RUNNING:
        journal.set_status(STATUS_UNDONE)
    else:
        journal.save()
    staging = journal.run_dir / "staging"
    if staging.is_dir():
        shutil.rmtree(staging, ignore_errors=True)
    return warnings
