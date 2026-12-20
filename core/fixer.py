"""Carry out a fix plan (milestone 4).

    fixer = Fixer(game)
    problems = fixer.preflight(steps)      # checks everything first, changes nothing
    report = fixer.apply(steps, label=...) # backup journal, run steps, roll back on any error

Safety rules:
  - preflight must pass before anything is touched (all or nothing)
  - writes only go into HelloNeighbor\\Mods or HelloNeighbor\\Mods_Disabled
  - files are only *moved* if they're inside the game folder; the user's own files
    (Downloads etc.) and Steam's Workshop files are only ever copied from
  - nothing is deleted: replaced/removed things are moved into the run's backup folder
  - archives are checked for paths that escape the target folder before extracting
  - if a step fails, everything done so far in that run is undone
  - refuses to run while the game is open (its files may be locked or in use)
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import zipfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Callable, Optional

from .backup import BACKUPS_DIR_NAME, STATUS_APPLIED, STATUS_ROLLED_BACK, Journal, undo
from .fix_model import Action, Step
from .game_locator import GameInstall
from .rules import DISABLED_DIR_NAME
from .scanner import _ArchiveLister, find_7zip

MAX_EXTRACT_BYTES = 8 * 1024 ** 3  # refuse archives that would unpack to more than 8 GB
GAME_PROCESSES = ("HelloNeighbor.exe", "HelloNeighbor-Win64-Shipping.exe", "HelloNeighbor-Win32-Shipping.exe")

_NEEDS_SRC = {Action.COPY_FOLDER, Action.MOVE_FOLDER, Action.COPY_FILE, Action.MOVE_FILE,
              Action.EXTRACT, Action.RENAME, Action.DISABLE, Action.REMOVE}
_MOVES_SRC = {Action.MOVE_FOLDER, Action.MOVE_FILE, Action.RENAME, Action.DISABLE, Action.REMOVE}
_SKIPPED = {Action.MANUAL, Action.STEAM_VALIDATE}


class FixError(Exception):
    pass


@dataclass
class FixReport:
    run_dir: Optional[Path] = None
    applied: list[Step] = field(default_factory=list)
    skipped: list[Step] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)  # preflight failures (nothing was changed)
    error: Optional[str] = None  # a step failed mid-run
    rolled_back: bool = False
    rollback_warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems and self.error is None


class Fixer:
    def __init__(self, game: GameInstall, *, seven_zip: Optional[str] = "auto",
                 is_game_running: Optional[Callable[[], bool]] = None,
                 log: Optional[Callable[[str], None]] = None):
        if not game.is_valid or game.mods_dir is None:
            raise ValueError("not a valid game install")
        self.game = game
        self.mods_dir = game.mods_dir
        self.hn_dir = game.mods_dir.parent
        self.disabled_dir = self.hn_dir / DISABLED_DIR_NAME
        self.backups_root = self.hn_dir / BACKUPS_DIR_NAME
        self.seven_zip = find_7zip() if seven_zip == "auto" else seven_zip
        self.is_game_running = is_game_running or game_is_running
        self.log = log or (lambda s: None)

    # ======================================================================
    # Preflight
    # ======================================================================

    def preflight(self, steps: list[Step]) -> list[str]:
        """Check every step against a simulated file system. Empty list = safe to apply."""
        problems: list[str] = []
        if self.is_game_running():
            problems.append("Hello Neighbor is running. Close the game first.")
        # Simulated file system: a list of events in step order. An "appear" knows what is inside
        # the new path: a copy of `origin` (as it was at event index `at`), a set of archive
        # `contents`, or nothing below it (a created file).
        events: list[dict] = []

        def exists(p: Path, upto: Optional[int] = None) -> bool:
            evs = events if upto is None else events[:upto]
            for i in range(len(evs) - 1, -1, -1):
                e = evs[i]
                q = e["path"]
                if not _inside(p, q):
                    continue
                if e["kind"] == "vanish":
                    return False
                if _same(p, q):
                    return True
                rel = Path(os.path.relpath(p, q))
                if e.get("origin") is not None:
                    return exists(e["origin"] / rel, upto=e["at"])
                if e.get("contents") is not None:
                    return rel.as_posix() in e["contents"]
                return False
            return p.exists()

        def vanish(p: Path) -> None:
            events.append({"kind": "vanish", "path": p})

        def appear(p: Path, origin: Optional[Path] = None, at: Optional[int] = None, contents=None) -> None:
            events.append({"kind": "appear", "path": p, "origin": origin,
                           "at": len(events) if at is None else at, "contents": contents})

        for n, s in enumerate(steps, 1):
            where = f"Step {n} ({s.action.value})"
            if s.action in _SKIPPED:
                continue
            if s.action in _NEEDS_SRC:
                if s.src is None or not exists(s.src):
                    problems.append(f"{where}: source not found: {s.src}")
                    continue
                if s.action in _MOVES_SRC and not _inside(s.src, self.game.root):
                    problems.append(f"{where}: won't move files from outside the game folder: {s.src}")
                    continue
                if _inside(s.src, self.backups_root):
                    problems.append(f"{where}: won't touch the backups folder: {s.src}")
                    continue
            if s.action == Action.REMOVE:
                if not _inside(s.src, self.mods_dir) or _same(s.src, self.mods_dir):
                    problems.append(f"{where}: only things inside Mods can be removed: {s.src}")
                    continue
                vanish(s.src)
                continue

            dst = s.dst
            if s.action == Action.DISABLE:
                dst = s.dst or self.disabled_dir / s.src.name
                if not (_inside(dst, self.disabled_dir) and _inside(s.src, self.mods_dir)):
                    problems.append(f"{where}: disable must move from Mods to {DISABLED_DIR_NAME}")
                    continue
                at = len(events)
                vanish(s.src)
                appear(dst, origin=s.src, at=at)
                continue

            if dst is None:
                problems.append(f"{where}: no destination")
                continue
            if not _inside(dst, self.mods_dir) or _same(dst, self.mods_dir):
                problems.append(f"{where}: destination must be inside Mods: {dst}")
                continue
            flatten = s.action == Action.MOVE_FOLDER and s.src is not None and _inside(s.src, dst) \
                and not _same(s.src, dst)
            target, contents = dst, None
            if s.action == Action.EXTRACT:
                files = [m.replace("\\", "/") for m in (self._members(s.src) or [])]
                member = (s.member or "").replace("\\", "/").rstrip("/")
                if member and member in files:  # a single file, extracted into the dst folder
                    target = dst / PurePosixPath(member).name
                else:
                    inner = [f[len(member) + 1:] if member else f for f in files
                             if not member or f.startswith(member + "/")]
                    contents = set()
                    for f in inner:
                        parts = PurePosixPath(f).parts
                        contents.update("/".join(parts[:k]) for k in range(1, len(parts) + 1))
            if exists(target) and not (s.replace or flatten):
                problems.append(f"{where}: already exists: {target}")
                continue
            if s.action == Action.EXTRACT:
                problems += [f"{where}: {p}" for p in self._check_archive(s)]
                appear(target, contents=contents)
            elif s.action in (Action.COPY_FOLDER, Action.COPY_FILE):
                appear(target, origin=s.src)
            elif s.action in _MOVES_SRC:
                at = len(events)
                vanish(s.src)
                appear(target, origin=s.src, at=at)
            else:  # CREATE_UPLUGIN
                appear(target)
        return problems

    # ======================================================================
    # Apply
    # ======================================================================

    def apply(self, steps: list[Step], label: str = "fix") -> FixReport:
        report = FixReport()
        report.problems = self.preflight(steps)
        if report.problems:
            return report

        journal = Journal.start(self.backups_root, game_root=self.game.root, label=label,
                                steps=[s.to_dict() for s in steps])
        report.run_dir = journal.run_dir
        try:
            for s in steps:
                if s.action in _SKIPPED:
                    report.skipped.append(s)
                    continue
                self.log(f"{s.action.value}: {s.src or ''} -> {s.dst or ''}")
                self._run(s, journal)
                report.applied.append(s)
        except Exception as e:  # anything at all: roll the whole run back
            report.error = f"{type(e).__name__}: {e}"
            self.log(f"FAILED: {report.error}. Rolling back...")
            report.rollback_warnings = undo(journal, self.log)
            journal.set_status(STATUS_ROLLED_BACK)
            report.rolled_back = True
            report.applied = []
            return report
        finally:
            shutil.rmtree(journal.run_dir / "staging", ignore_errors=True)
        journal.set_status(STATUS_APPLIED)
        return report

    # ---- one step --------------------------------------------------------

    def _run(self, s: Step, j: Journal) -> None:
        a = s.action
        if a == Action.COPY_FOLDER:
            self._clear(s.dst, s.replace, j)
            self._mkparents(s.dst, j)
            self._create(s.dst, lambda: shutil.copytree(s.src, s.dst), j)
        elif a == Action.COPY_FILE:
            self._clear(s.dst, s.replace, j)
            self._mkparents(s.dst, j)
            self._create(s.dst, lambda: shutil.copy2(s.src, s.dst), j)
        elif a == Action.MOVE_FOLDER and s.dst.exists() and _inside(s.src, s.dst) and not _same(s.src, s.dst):
            # Flatten Mods\Foxy\Foxy -> Mods\Foxy: park the inner folder, back up what's left, put it back.
            tmp = j.staging_dir() / f"flatten_{s.src.name}"
            self._move(s.src, tmp, j)
            self._move(s.dst, j.backup_slot(s.dst.name), j)
            self._move(tmp, s.dst, j)
        elif a in (Action.MOVE_FOLDER, Action.MOVE_FILE, Action.RENAME):
            self._clear(s.dst, s.replace, j)
            self._mkparents(s.dst, j)
            self._move(s.src, s.dst, j)
        elif a == Action.DISABLE:
            dst = _unique(s.dst or self.disabled_dir / s.src.name)
            self._mkparents(dst, j)
            self._move(s.src, dst, j)
        elif a == Action.REMOVE:
            self._move(s.src, j.backup_slot(s.src.name), j)
        elif a == Action.CREATE_UPLUGIN:
            self._clear(s.dst, s.replace, j)
            self._mkparents(s.dst, j)
            text = json.dumps(s.data or {}, indent="\t") + "\n"
            self._create(s.dst, lambda: s.dst.write_text(text, encoding="utf-8"), j)
        elif a == Action.EXTRACT:
            self._extract(s, j)
        else:
            raise FixError(f"unknown action {a}")

    def _create(self, dst: Path, make: Callable[[], object], j: Journal) -> None:
        """Journal dst first (so a crash mid-copy can still be undone), then make it.
        If making it fails halfway, remove the partial result before re-raising."""
        j.created(dst, pending=True)
        try:
            make()
        except BaseException:
            if dst.is_dir():
                shutil.rmtree(dst, ignore_errors=True)
            elif dst.exists():
                dst.unlink()
            raise
        j.confirm_last()

    def _move(self, src: Path, dst: Path, j: Journal) -> None:
        if dst.exists():
            raise FixError(f"won't overwrite {dst}")
        shutil.move(str(src), str(dst))
        j.moved(src, dst)

    def _clear(self, dst: Path, replace: bool, j: Journal) -> None:
        if dst.exists():
            if not replace:
                raise FixError(f"already exists: {dst}")
            self._move(dst, j.backup_slot(dst.name), j)

    def _mkparents(self, path: Path, j: Journal) -> None:
        missing = []
        p = path.parent
        while not p.exists():
            missing.append(p)
            p = p.parent
        for d in reversed(missing):
            d.mkdir()
            j.mkdir(d)

    # ---- archives --------------------------------------------------------

    def _members(self, archive: Path) -> Optional[list[str]]:
        return _ArchiveLister(self.seven_zip, []).list(archive)

    def _check_archive(self, s: Step) -> list[str]:
        members = self._members(s.src)
        if members is None:
            return [f"can't read archive {s.src.name}" +
                    ("" if self.seven_zip or s.src.suffix.lower() == ".zip" else " (7-Zip needed)")]
        problems = [f"unsafe path inside archive: {m}" for m in members if not _safe_member(m)]
        if s.member:
            m = s.member.replace("\\", "/").rstrip("/")
            if not any(x.replace("\\", "/") == m or x.replace("\\", "/").startswith(m + "/") for x in members):
                problems.append(f"'{s.member}' is not in {s.src.name}")
        if s.src.suffix.lower() == ".zip":
            try:
                with zipfile.ZipFile(s.src) as z:
                    total = sum(i.file_size for i in z.infolist())
                if total > MAX_EXTRACT_BYTES:
                    problems.append(f"{s.src.name} would unpack to {total / 1024 ** 3:.1f} GB; refusing")
            except (OSError, zipfile.BadZipFile) as e:
                problems.append(f"can't read {s.src.name}: {e}")
        return problems

    def _extract(self, s: Step, j: Journal) -> None:
        stage = j.staging_dir() / f"extract_{len(j.ops)}"
        stage.mkdir()
        members = self._members(s.src) or []
        if any(not _safe_member(m) for m in members):
            raise FixError(f"unsafe paths in {s.src.name}")
        if s.src.suffix.lower() == ".zip":
            with zipfile.ZipFile(s.src) as z:
                z.extractall(stage)
        else:
            if not self.seven_zip:
                raise FixError("7-Zip is needed to extract this archive")
            out = subprocess.run([self.seven_zip, "x", "-y", "-pNONE", f"-o{stage}", "--", str(s.src)],
                                 capture_output=True, text=True, timeout=600, stdin=subprocess.DEVNULL,
                                 errors="replace", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if out.returncode != 0:
                raise FixError(f"7-Zip failed on {s.src.name} (password-protected or damaged?)")
        for p in stage.rglob("*"):  # belt and braces: nothing may point outside the stage
            if p.is_symlink() or not _inside(p.resolve(), stage.resolve()):
                raise FixError(f"unsafe file in archive: {p.name}")

        member = (s.member or "").replace("\\", "/").rstrip("/")
        picked = stage.joinpath(*PurePosixPath(member).parts) if member else stage
        if not picked.exists():
            raise FixError(f"'{member}' not found after extracting {s.src.name}")
        target = s.dst / picked.name if picked.is_file() else s.dst
        if target.exists():
            raise FixError(f"already exists: {target}")
        self._mkparents(target, j)
        self._create(target, lambda: shutil.move(str(picked), str(target)), j)


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------

def game_is_running() -> bool:
    if os.name != "nt":
        return False
    try:
        out = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True, timeout=15,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired):
        return False
    running = out.stdout.lower()
    return any(f'"{name.lower()}"' in running for name in GAME_PROCESSES)


def _safe_member(name: str) -> bool:
    n = name.replace("\\", "/")
    if n.startswith("/") or (len(n) > 1 and n[1] == ":"):
        return False
    return ".." not in PurePosixPath(n).parts


def _inside(p: Path, folder: Path) -> bool:
    try:
        Path(os.path.abspath(p)).relative_to(os.path.abspath(folder))
        return True
    except ValueError:
        return False


def _same(a: Path, b: Path) -> bool:
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def _unique(p: Path) -> Path:
    if not p.exists():
        return p
    n = 2
    while True:
        cand = p.with_name(f"{p.name} ({n})")
        if not cand.exists():
            return cand
        n += 1
