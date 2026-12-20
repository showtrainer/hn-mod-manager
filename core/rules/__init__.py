"""Rules: turn the scanner's Findings into Issues with fix plans (milestone 3).

Each rule module has:
    CODES = {"FINDING_CODE", ...}     the scanner findings it handles
    def plan(mod, finding, ctx) -> Issue | list[Issue] | None

diagnose() runs every rule over every mod. Mods are visited in priority order
(Mods folder, Workshop, rest of game, outside) so that when two copies of a mod
want the same Mods\\<Name> folder, the Steam/installed one wins.

Rules never touch the disk; they only plan Steps (see fix_model).
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from ..fix_model import Action, Diagnosis, Issue, Step
from ..mod_model import DISABLED_DIR_NAME, Finding, Kind, Location, Mod, Severity, Status
from ..scanner import EXPECTED_PAK_DIR, ScanResult

_LOCATION_ORDER = [Location.MODS, Location.WORKSHOP, Location.GAME_OTHER, Location.OUTSIDE]


@dataclass
class RuleContext:
    scan: ScanResult
    issues: list[Issue] = field(default_factory=list)
    claimed: dict[str, Issue] = field(default_factory=dict)  # destination folder -> issue that claimed it
    final_dirs: dict[int, Path] = field(default_factory=dict)  # id(mod) -> where its folder will end up
    done_groups: set[str] = field(default_factory=set)  # for rules that act once per group

    # ---- paths ----------------------------------------------------------
    @property
    def game_root(self) -> Path:
        return self.scan.game.root

    @property
    def mods_dir(self) -> Path:
        return self.scan.game.mods_dir

    @property
    def disabled_dir(self) -> Path:
        return self.mods_dir.parent / DISABLED_DIR_NAME

    def install_dir_for(self, plugin_name: str) -> Path:
        return self.mods_dir / safe_folder_name(plugin_name)

    def final_dir(self, mod: Mod) -> Path:
        """Where the mod's plugin folder will be once PHASE_PLACE steps have run."""
        return self.final_dirs.get(id(mod), mod.path)

    def after_place(self, mod: Mod, path: Path) -> Path:
        """Map a path inside the mod's current folder to the same file after it is moved/copied."""
        final = self.final_dirs.get(id(mod))
        if final is None or mod.kind != Kind.FOLDER:
            return path
        try:
            return final / path.relative_to(mod.path)
        except ValueError:
            return path

    def expected_pak_path(self, mod: Mod, pak_name: str) -> Path:
        return self.final_dir(mod) / EXPECTED_PAK_DIR / pak_name

    # ---- claiming destinations -----------------------------------------
    def claim(self, dst: Path, issue: Issue, *, allow_existing: Optional[Path] = None) -> bool:
        """Reserve a destination folder. Fails if another issue took it or it already exists.

        allow_existing: the folder may exist if it is this path (e.g. flattening Mods\\Foxy\\Foxy
        into Mods\\Foxy).
        """
        key = _key(dst)
        if key in self.claimed and self.claimed[key] is not issue:
            other = self.claimed[key]
            issue.automatic = False
            issue.notes.append(f"{_short(dst, self)} is already planned for '{other.mod.name}' "
                               f"({other.mod.location.value}).")
            return False
        if dst.exists() and not (allow_existing and _key(allow_existing) == key):
            issue.automatic = False
            issue.notes.append(f"{_short(dst, self)} already exists; move or rename it first.")
            return False
        self.claimed[key] = issue
        return True

    # ---- lookups --------------------------------------------------------
    def same_mod_elsewhere(self, mod: Mod) -> list[Mod]:
        return [m for m in self.scan.mods if m is not mod and m.key == mod.key]

    def engine_version(self) -> str:
        v = self.scan.game.exe_version or "4.20"
        m = re.match(r"(\d+)\.(\d+)", v)
        return f"{m.group(1)}.{m.group(2)}.0" if m else "4.20.0"


def diagnose(scan: ScanResult) -> Diagnosis:
    from . import (bad_filename, compat, conflict, duplicate, missing_companion, nested_folder,
                   not_extracted, pak_problems, workshop, wrong_folder)

    # Order matters: rules that move the mod folder (PHASE_PLACE) set final_dirs, which the
    # in-folder rules (PHASE_REPAIR) use to aim at the new location.
    place_rules = [not_extracted, wrong_folder, nested_folder]
    repair_rules = [missing_companion, bad_filename, pak_problems, duplicate, compat, workshop, conflict]
    by_code = {}
    for rule in place_rules + repair_rules:
        for code in rule.CODES:
            by_code[code] = rule

    ctx = RuleContext(scan=scan)
    mods = sorted((m for m in scan.mods if m.location != Location.DISABLED),  # turned off on purpose
                  key=lambda m: _LOCATION_ORDER.index(m.location))
    for group in (place_rules, repair_rules):
        for mod in mods:
            if mod.status == Status.COPY:
                continue  # spare copy of an installed mod: nothing to fix
            for finding in list(mod.findings):
                rule = by_code.get(finding.code)
                if rule in group:
                    out = rule.plan(mod, finding, ctx)
                    if isinstance(out, list):
                        ctx.issues.extend(out)
                    elif out is not None:
                        ctx.issues.append(out)
    return Diagnosis(issues=ctx.issues)


# --------------------------------------------------------------------------
# Helpers shared by rules
# --------------------------------------------------------------------------

def new_issue(mod: Mod, finding: Finding, title: str, **kw) -> Issue:
    return Issue(code=finding.code, severity=finding.severity, mod=mod, title=title, **kw)


def manual(mod: Mod, finding: Finding, title: str, what_to_do: str, **kw) -> Issue:
    return new_issue(mod, finding, title, automatic=False,
                     steps=[Step(Action.MANUAL, src=mod.path, detail=what_to_do)], **kw)


def uplugin_template(name: str, engine_version: str) -> dict:
    """Same fields as the .uplugin files that ship with working Mod Kit mods."""
    return {
        "FileVersion": 3, "Version": 1, "VersionName": "1.0", "FriendlyName": name,
        "Description": "", "Category": "Other", "CreatedBy": "", "CreatedByURL": "",
        "DocsURL": "", "MarketplaceURL": "", "SupportURL": "", "EngineVersion": engine_version,
        "CanContainContent": True, "IsBetaVersion": False, "Installed": False,
    }


def safe_folder_name(name: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")
    return cleaned or "Mod"


def _inside_mods(p: Path, ctx: RuleContext) -> bool:
    a, b = _key(p), _key(ctx.mods_dir)
    return a.startswith(b.rstrip("\\/") + os.sep)


def _key(p: Path) -> str:
    return os.path.normcase(os.path.abspath(p))


def _short(p: Path, ctx: RuleContext) -> str:
    try:
        return str(Path("Mods") / p.relative_to(ctx.mods_dir))
    except ValueError:
        return str(p)
