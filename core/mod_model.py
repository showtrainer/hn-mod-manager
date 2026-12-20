"""Data classes shared by the scanner, the rules (milestone 3) and the fixer (milestone 4)."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Optional

from .pak import PakInfo


DISABLED_DIR_NAME = "Mods_Disabled"  # HelloNeighbor/Mods_Disabled: where "Disable" puts a mod


class Location(str, Enum):
    MODS = "Mods folder"  # <game>/HelloNeighbor/Mods - the right place
    WORKSHOP = "Steam Workshop"  # steamapps/workshop/content/521890/<id>
    GAME_OTHER = "Elsewhere in game folder"
    OUTSIDE = "Outside the game"  # Downloads, Desktop, extra folders
    DISABLED = "Disabled"  # <game>/HelloNeighbor/Mods_Disabled - turned off on purpose


class Kind(str, Enum):
    FOLDER = "folder"  # a plugin folder (.uplugin and/or .pak)
    LOOSE_PAK = "loose pak"  # a .pak with no plugin folder around it
    ARCHIVE = "archive"  # .zip/.rar/.7z that contains mod files


class Status(str, Enum):
    OK = "OK"
    WARNING = "WARNING"
    BROKEN = "BROKEN"  # in the game's Mods folder but won't load
    NOT_INSTALLED = "NOT INSTALLED"  # a mod that isn't in the Mods folder
    COPY = "COPY"  # a spare copy of a mod that is already installed (or that you disabled)
    DISABLED = "DISABLED"  # in Mods_Disabled: turned off on purpose, nothing to fix


class Severity(str, Enum):
    ERROR = "error"
    WARNING = "warning"
    INFO = "info"


@dataclass
class Finding:
    code: str  # e.g. "MISSING_PAK"; milestone 3 rules map these to fixes
    severity: Severity
    message: str
    path: Optional[Path] = None  # the file it is about, when that isn't the mod's own path


@dataclass
class PluginInfo:
    """Contents of a .uplugin file (JSON)."""
    path: Path
    friendly_name: Optional[str] = None
    version_name: Optional[str] = None
    created_by: Optional[str] = None
    engine_version: Optional[str] = None
    description: Optional[str] = None
    error: Optional[str] = None

    @property
    def name(self) -> str:
        """Unreal's plugin name is the file name without .uplugin."""
        return self.path.stem


@dataclass
class PakFile:
    path: Path
    size: int
    info: Optional[PakInfo] = None
    error: Optional[str] = None  # unreadable / not a pak


@dataclass
class Mod:
    name: str
    kind: Kind
    location: Location
    path: Path  # plugin folder, loose pak or archive
    top_folder: Optional[Path] = None  # the Mods/<x> or workshop/<id> folder it was found in
    plugin: Optional[PluginInfo] = None
    paks: list[PakFile] = field(default_factory=list)
    archive_members: list[str] = field(default_factory=list)
    workshop_id: Optional[str] = None
    findings: list[Finding] = field(default_factory=list)
    status: Status = Status.OK

    @property
    def key(self) -> str:
        """Identity used to match copies of the same mod: the plugin name, lower-case."""
        if self.plugin:
            return self.plugin.name.lower()
        for pak in self.paks:
            if pak.info and pak.info.plugin_names:
                return pak.info.plugin_names[0].lower()
        for m in self.archive_members:
            if m.lower().endswith(".uplugin"):
                return Path(m.replace("\\", "/")).stem.lower()
        return (self.paks[0].path.stem if self.paks else self.path.stem).lower()

    @property
    def size(self) -> int:
        return sum(p.size for p in self.paks)

    def add(self, code: str, severity: Severity, message: str, path: Optional[Path] = None) -> None:
        self.findings.append(Finding(code, severity, message, path))

    def has(self, code: str) -> bool:
        return any(f.code == code for f in self.findings)

    def to_dict(self) -> dict:
        p = self.plugin
        return {
            "name": self.name,
            "key": self.key,
            "status": self.status.value,
            "kind": self.kind.value,
            "location": self.location.value,
            "path": str(self.path),
            "top_folder": str(self.top_folder) if self.top_folder else None,
            "workshop_id": self.workshop_id,
            "plugin": None if p is None else {
                "path": str(p.path), "name": p.name, "friendly_name": p.friendly_name,
                "version": p.version_name, "author": p.created_by,
                "engine_version": p.engine_version, "error": p.error,
            },
            "paks": [{
                "path": str(k.path), "size": k.size, "error": k.error,
                "pak_version": k.info.version if k.info else None,
                "plugin_names": k.info.plugin_names if k.info else [],
                "file_count": len(k.info.files) if k.info else None,
                "base_override_count": len(k.info.base_overrides) if k.info else None,
            } for k in self.paks],
            "archive_members": self.archive_members,
            "findings": [{"code": f.code, "severity": f.severity.value, "message": f.message}
                         for f in self.findings],
        }
