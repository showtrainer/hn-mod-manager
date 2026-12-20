"""What the rules produce: Issues, each with an ordered list of Steps (a fix plan).

Milestone 3 only *plans*. Milestone 4's fixer carries the Steps out, with a
backup first, so every Step must be undoable:
  - nothing is ever deleted; "remove" means move to the backup folder
  - "disable" means move to HelloNeighbor/Mods_Disabled (outside Mods, so the game
    can't find it even if it searches Mods recursively)
  - replace=True means back up whatever is at dst before writing
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Optional

from .mod_model import Mod, Severity


class Action(str, Enum):
    COPY_FOLDER = "copy folder"
    MOVE_FOLDER = "move folder"
    COPY_FILE = "copy file"
    MOVE_FILE = "move file"
    EXTRACT = "extract"  # src = archive, member = folder/file inside it ("" = whole archive)
    CREATE_UPLUGIN = "create .uplugin"  # dst = new file, data = JSON contents
    RENAME = "rename"
    DISABLE = "disable"  # move src to Mods_Disabled
    REMOVE = "remove"  # move src to the backup folder (leftovers, spare archives)
    STEAM_VALIDATE = "steam validate"  # ask Steam to re-check/redownload
    MANUAL = "manual"  # only the user can do this; detail says what


# Steps run phase by phase so later steps can rely on earlier ones:
PHASE_PLACE = 1  # get the mod folder into Mods (copy/move/extract)
PHASE_REPAIR = 2  # fix things inside the mod folder (pak location, .uplugin, names)
PHASE_CLEANUP = 3  # remove leftovers, disable duplicates


@dataclass
class Step:
    action: Action
    src: Optional[Path] = None
    dst: Optional[Path] = None
    detail: str = ""
    member: Optional[str] = None
    data: Optional[dict] = None
    replace: bool = False
    phase: int = PHASE_REPAIR

    def to_dict(self) -> dict:
        return {
            "action": self.action.value, "src": _s(self.src), "dst": _s(self.dst),
            "member": self.member, "replace": self.replace, "phase": self.phase,
            "detail": self.detail, "data": self.data,
        }


@dataclass
class Issue:
    code: str
    severity: Severity
    mod: Mod
    title: str  # one line, e.g. "Not copied into the Mods folder"
    steps: list[Step] = field(default_factory=list)
    automatic: bool = True  # False: needs the user (steps are MANUAL or the plan had a clash)
    optional: bool = False  # True: suggested, not needed for the mod to work (e.g. disable a broken mod)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "code": self.code, "severity": self.severity.value, "mod": self.mod.name,
            "mod_path": str(self.mod.path), "title": self.title, "automatic": self.automatic,
            "optional": self.optional, "notes": self.notes,
            "steps": [s.to_dict() for s in self.steps],
        }


@dataclass
class Diagnosis:
    issues: list[Issue] = field(default_factory=list)

    @property
    def plan(self) -> list[Step]:
        """Steps the fixer would run for 'Fix all': automatic, non-optional, in phase order."""
        steps = [s for i in self.issues if i.automatic and not i.optional for s in i.steps]
        return sorted(steps, key=lambda s: s.phase)  # stable: keeps rule order inside a phase

    @property
    def optional_plan(self) -> list[Step]:
        steps = [s for i in self.issues if i.automatic and i.optional for s in i.steps]
        return sorted(steps, key=lambda s: s.phase)

    def steps_for(self, issues: list[Issue], include_optional: bool = False) -> list[Step]:
        """Steps for a chosen subset of issues ('Fix selected'), in phase order."""
        steps = [s for i in issues if i.automatic and (include_optional or not i.optional) for s in i.steps]
        return sorted(steps, key=lambda s: s.phase)

    @property
    def needs_user(self) -> list[Issue]:
        return [i for i in self.issues if not i.automatic]

    def for_mod(self, mod: Mod) -> list[Issue]:
        return [i for i in self.issues if i.mod is mod]

    def to_dict(self) -> dict:
        return {
            "issues": [i.to_dict() for i in self.issues],
            "plan": [s.to_dict() for s in self.plan],
            "optional_plan": [s.to_dict() for s in self.optional_plan],
        }


def _s(p: Optional[Path]) -> Optional[str]:
    return str(p) if p is not None else None
