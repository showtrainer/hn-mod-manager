"""The app layer the window uses (milestone 5): settings, scan, plans, apply, enable/disable, undo.

Everything here blocks and never touches the UI, so it can be tested on its own. The window
runs these calls on a worker thread, one at a time.
"""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Optional

from .backup import BACKUPS_DIR_NAME, STATUS_APPLIED, Journal, list_runs, undo
from .describe import describe_step, shortener
from .fix_model import PHASE_CLEANUP, PHASE_PLACE, Action, Diagnosis, Issue, Step
from .fixer import FixReport, Fixer, game_is_running
from .game_locator import GameInstall, locate_installs
from .mod_model import DISABLED_DIR_NAME, Kind, Location, Mod, Status
from .rules import diagnose, safe_folder_name
from .scanner import ScanResult, scan

APP_DIR_NAME = "HNModManager"


def default_settings_path() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home())
    return Path(base) / APP_DIR_NAME / "settings.json"


@dataclass
class Settings:
    game_path: Optional[str] = None  # None: use the first install found automatically
    extra_dirs: list[str] = field(default_factory=list)  # more folders to look for mods in
    scan_user_folders: bool = True  # Downloads, Desktop, Documents

    @classmethod
    def load(cls, path: Path) -> "Settings":
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return cls()
        known = {k: data[k] for k in cls.__dataclass_fields__ if k in data}
        try:
            return cls(**known)
        except TypeError:
            return cls()

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")
        os.replace(tmp, path)


@dataclass
class Plan:
    """A set of steps ready for the confirm dialog."""
    title: str
    steps: list[Step] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)  # the automatic issues the steps come from
    manual: list[Issue] = field(default_factory=list)  # needs the user; not in the steps
    optional_left: list[Issue] = field(default_factory=list)  # optional fixes not included
    messages: list[str] = field(default_factory=list)  # anything else worth telling the user
    label: str = ""  # recorded in the backup journal
    lines: list[str] = field(default_factory=list)  # each step in plain English, same order as steps

    @property
    def empty(self) -> bool:
        return not self.steps


@dataclass
class ApplyResult:
    report: FixReport
    still_broken: list[str] = field(default_factory=list)  # "Mod: problem" left after re-scanning
    needs_user: list[str] = field(default_factory=list)


class ModManager:
    def __init__(self, settings: Optional[Settings] = None, *, settings_path: Optional[Path] = None,
                 locate: Callable[..., list[GameInstall]] = locate_installs,
                 workshop_dirs: Optional[list[Path]] = None, user_dirs: Optional[list[Path]] = None,
                 seven_zip: Optional[str] = "auto",
                 is_game_running: Optional[Callable[[], bool]] = None):
        self.settings_path = settings_path or default_settings_path()
        self.settings = settings or Settings.load(self.settings_path)
        self._locate = locate
        self._workshop_dirs = workshop_dirs  # tests: fixed folders instead of the Steam ones
        self._user_dirs = user_dirs  # tests: fixed folders instead of Downloads/Desktop/Documents
        self.seven_zip = seven_zip
        self.is_game_running = is_game_running or game_is_running
        self.games: list[GameInstall] = []
        self.game: Optional[GameInstall] = None
        self.result: Optional[ScanResult] = None
        self.diagnosis: Optional[Diagnosis] = None

    # ------------------------------------------------------------------ game
    def find_games(self) -> list[GameInstall]:
        """Every install found; the chosen one (settings.game_path) first. Sets self.game."""
        manual = [self.settings.game_path] if self.settings.game_path else []
        installs = self._locate(manual_paths=manual)
        valid = [i for i in installs if i.is_valid]
        if self.settings.game_path:
            want = os.path.normcase(os.path.abspath(self.settings.game_path))
            valid.sort(key=lambda i: os.path.normcase(os.path.abspath(i.root)) != want)
        self.games = valid
        self.game = valid[0] if valid else None
        return installs

    def set_game_path(self, path: str) -> GameInstall:
        """Use this folder (or any folder inside it) as the game. Saves the choice."""
        installs = self._locate(manual_paths=[path])
        manual = [i for i in installs if i.source == "Manual"]
        chosen = next((i for i in manual if i.is_valid), None)
        if chosen is None:
            why = "; ".join(p for i in manual for p in i.problems) or "no HelloNeighbor\\Content folder"
            raise ValueError(f"Not a Hello Neighbor install: {path} ({why})")
        self.settings.game_path = str(chosen.root)
        self.save_settings()
        self.find_games()
        return chosen

    def save_settings(self) -> None:
        self.settings.save(self.settings_path)

    # ------------------------------------------------------------------ scan
    def _scan(self, install_paths: Iterable[Path] = ()) -> ScanResult:
        if self.game is None:
            raise RuntimeError("No Hello Neighbor install selected.")
        user_dirs = self._user_dirs if self._user_dirs is not None else None
        if not self.settings.scan_user_folders:
            user_dirs = []
        return scan(self.game, extra_dirs=self.settings.extra_dirs, user_dirs=user_dirs,
                    workshop_dirs=self._workshop_dirs, seven_zip=self.seven_zip,
                    install_paths=install_paths)

    def refresh(self) -> ScanResult:
        if self.game is None:
            self.find_games()
        self.result = self._scan()
        self.diagnosis = diagnose(self.result)
        return self.result

    def issues_for(self, mod: Mod) -> list[Issue]:
        return self.diagnosis.for_mod(mod) if self.diagnosis else []

    def short(self, path: Optional[Path]) -> str:
        return shortener(self.result)(path) if self.result else str(path)

    def describe(self, step: Step) -> str:
        return describe_step(step, shortener(self.result)) if self.result else step.action.value

    # ------------------------------------------------------------------ plans
    def plan_fix(self, mods: Optional[list[Mod]] = None, include_optional: bool = False) -> Plan:
        """'Fix all' (mods=None) or 'Fix selected'."""
        if self.diagnosis is None:
            self.refresh()
        issues = self.diagnosis.issues
        if mods is not None:
            ids = {id(m) for m in mods}
            issues = [i for i in issues if id(i.mod) in ids]
        title = "Fix all" if mods is None else f"Fix {_names(mods)}"
        return _plan_from(title, issues, self.diagnosis, self.result, include_optional)

    def plan_install(self, paths: Iterable[str | Path], include_optional: bool = False) -> Plan:
        """Install mods from files/folders the user dropped or picked (zip, rar, 7z, pak, folder)."""
        paths = [Path(p) for p in paths]
        # A dropped .uplugin stands for its whole folder.
        roots = [p.parent if p.suffix.lower() == ".uplugin" else p for p in paths]
        if self.game is None:
            self.find_games()
        result = self._scan(install_paths=paths)
        diag = diagnose(result)
        dropped = [m for m in result.mods if m.location == Location.OUTSIDE
                   and any(_is_inside(m.path, r) for r in roots)]
        plan = Plan(title=f"Install {', '.join(p.name for p in paths)}")
        inside_game = [p for p in paths if _is_inside(p, self.game.root)]
        for p in inside_game:
            plan.messages.append(f"{p.name} is already inside the game folder; use Scan and Fix instead.")
        for p, r in zip(paths, roots):
            if p in inside_game:
                continue
            if not p.exists():
                plan.messages.append(f"{p} doesn't exist.")
            elif not any(_is_inside(m.path, r) for m in dropped):
                plan.messages.append(f"No Hello Neighbor mod found in {p.name}.")

        issues = []
        for m in dropped:
            if m.status == Status.COPY:
                if m.has("DISABLED_BY_YOU"):
                    plan.messages.append(f"{m.name} is installed but disabled. Select it and click Enable.")
                else:
                    plan.messages.append(f"{m.name} is already installed.")
                continue
            issues += diag.for_mod(m)
        if issues:
            plan = _plan_from(plan.title, issues, diag, result, include_optional, messages=plan.messages)
        return plan  # self.result is left alone: this scan is only a preview

    def plan_toggle(self, mods: list[Mod]) -> Plan:
        """Enable mods in Mods_Disabled, disable mods in Mods. Mixed selections do both."""
        if self.game is None:
            raise RuntimeError("No Hello Neighbor install selected.")
        mods_dir = self.game.mods_dir
        disabled_dir = mods_dir.parent / DISABLED_DIR_NAME
        installed = {m.key for m in (self.result.mods if self.result else [])
                     if m.location == Location.MODS and m.plugin}
        plan = Plan(title="Enable / disable")
        seen: set[str] = set()
        enabled, disabled = [], []
        for m in mods:
            folder = m.top_folder
            if m.location not in (Location.MODS, Location.DISABLED) or folder is None or m.kind != Kind.FOLDER:
                plan.messages.append(f"{m.name}: only mods in the Mods folder can be disabled "
                                     f"(this one is in {m.location.value}).")
                continue
            k = os.path.normcase(str(folder))
            if k in seen:
                continue  # several plugins in one folder: one move covers them all
            seen.add(k)
            if m.location == Location.MODS:
                plan.steps.append(Step(Action.DISABLE, src=folder, dst=disabled_dir / folder.name,
                                       phase=PHASE_CLEANUP, detail="disabled by you"))
                disabled.append(m)
            else:
                dst = mods_dir / safe_folder_name(folder.name)
                if m.key in installed:
                    plan.messages.append(f"{m.name}: another copy is already in Mods; "
                                         f"disable that one first.")
                elif dst.exists():
                    plan.messages.append(f"{m.name}: Mods\\{dst.name} already exists.")
                else:
                    plan.steps.append(Step(Action.MOVE_FOLDER, src=folder, dst=dst,
                                           phase=PHASE_PLACE, detail="enabled by you"))
                    enabled.append(m)
        plan.steps.sort(key=lambda s: s.phase)
        parts = []
        if enabled:
            parts.append(f"enable {_names(enabled)}")
        if disabled:
            parts.append(f"disable {_names(disabled)}")
        title = ", ".join(parts) or "Enable / disable"
        plan.title = title[0].upper() + title[1:]
        plan.label = plan.title
        short = shortener(self.result) if self.result else str
        plan.lines = [describe_step(st, short) for st in plan.steps]
        return plan

    # ------------------------------------------------------------------ apply
    def fixer(self, log: Optional[Callable[[str], None]] = None) -> Fixer:
        return Fixer(self.game, seven_zip=self.seven_zip, is_game_running=self.is_game_running, log=log)

    def preflight(self, plan: Plan) -> list[str]:
        return self.fixer().preflight(plan.steps)

    def apply(self, plan: Plan, log: Optional[Callable[[str], None]] = None) -> ApplyResult:
        report = self.fixer(log).apply(plan.steps, label=plan.label or plan.title)
        out = ApplyResult(report=report)
        if not report.ok:
            return out
        self.refresh()
        fixed = {i.mod.key for i in plan.issues if not i.optional}
        out.still_broken = [f"{i.mod.name}: {i.title}" for i in self.diagnosis.issues
                            if i.mod.key in fixed and i.automatic and not i.optional]
        out.needs_user = sorted({i.mod.name for i in self.diagnosis.needs_user})
        return out

    # ------------------------------------------------------------------ undo
    @property
    def backups_root(self) -> Path:
        return self.game.mods_dir.parent / BACKUPS_DIR_NAME

    def runs(self) -> list[Journal]:
        return list_runs(self.backups_root) if self.game else []

    def undo_blocker(self, run: Journal) -> Optional[str]:
        """Why this run can't be undone right now, or None."""
        if run.status != STATUS_APPLIED:
            return f"This run is '{run.status}', so there is nothing to undo."
        newer = [j.name for j in self.runs() if j.name > run.name and j.status == STATUS_APPLIED]
        if newer:
            return f"Undo the newer run(s) first: {', '.join(newer)}"
        if self.is_game_running():
            return "Hello Neighbor is running. Close the game first."
        return None

    def undo(self, run: Journal, log: Optional[Callable[[str], None]] = None) -> list[str]:
        why = self.undo_blocker(run)
        if why:
            raise RuntimeError(why)
        warnings = undo(run, log)
        self.refresh()
        return warnings


# --------------------------------------------------------------------------

def _plan_from(title: str, issues: list[Issue], diag: Diagnosis, result: ScanResult,
               include_optional: bool, messages: Optional[list[str]] = None) -> Plan:
    steps = diag.steps_for(issues, include_optional=include_optional)
    short = shortener(result)
    chosen = {id(s) for s in steps}
    used = [i for i in issues if any(id(s) in chosen for s in i.steps)]
    return Plan(
        title=title, steps=steps, issues=used,
        manual=[i for i in issues if not i.automatic],
        optional_left=[] if include_optional else [i for i in issues if i.optional and i.automatic],
        messages=list(messages or []),
        label=", ".join(sorted({i.mod.name for i in used})),
        lines=[describe_step(st, short) for st in steps],
    )


def _names(mods: list[Mod], limit: int = 3) -> str:
    names = [m.name for m in mods]
    if len(names) <= limit:
        return ", ".join(names)
    return f"{', '.join(names[:limit])} and {len(names) - limit} more"


def _is_inside(path: Path, folder: Path) -> bool:
    a = os.path.normcase(os.path.abspath(path))
    b = os.path.normcase(os.path.abspath(folder))
    return a == b or a.startswith(b.rstrip("\\/") + os.sep)
