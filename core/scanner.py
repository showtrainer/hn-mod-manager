"""Find every Hello Neighbor mod on the PC and describe its layout (milestone 2).

Where it looks:
  1. <game>/HelloNeighbor/Mods/*                  installed mods (each subfolder = one mod)
  2. <steam library>/steamapps/workshop/content/521890/<id>/   Workshop downloads
  3. the rest of the game folder                  mods dropped in the wrong place
  4. Downloads, Desktop, Documents + extra dirs   mods never installed
  5. <game>/HelloNeighbor/Mods_Disabled/*         mods turned off on purpose (never "fixed")
Plus any files or folders passed as install_paths (what the user dropped on the window).

A correctly installed mod looks like (confirmed on the dev PC):
  Mods/<Folder>/<Plugin>.uplugin
  Mods/<Folder>/Content/Paks/WindowsNoEditor/<Plugin>.pak

The scanner records layout facts as Findings (MISSING_PAK, NESTED_FOLDER, ...)
and gives each mod a Status. Milestone 3 turns these into rules with fixes.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional

from .game_locator import HN_APP_ID, GameInstall
from . import vdf
from .backup import BACKUPS_DIR_NAME
from .mod_model import DISABLED_DIR_NAME, Finding, Kind, Location, Mod, PakFile, PluginInfo, Severity, Status
from .pak import PakError, file_size, read_pak

ARCHIVE_EXTS = {".zip", ".rar", ".7z"}
EXPECTED_PAK_DIR = Path("Content", "Paks", "WindowsNoEditor")
_HN_NAME_HINT = re.compile(r"neighbou?r|(?<![a-z])hn(?![a-z])", re.IGNORECASE)  # "hn_mod.zip" counts
_SKIP_DIR_NAMES = {"node_modules", ".git", "$recycle.bin", "appdata"}
_MAX_FILES_PER_ROOT = 200_000  # stop walking a huge folder rather than hang


@dataclass
class ScanResult:
    game: GameInstall
    mods: list[Mod] = field(default_factory=list)
    scanned: list[tuple[Location, Path]] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)  # things we couldn't read

    def by_location(self, location: Location) -> list[Mod]:
        return [m for m in self.mods if m.location == location]

    def to_dict(self) -> dict:
        return {
            "game_root": str(self.game.root),
            "scanned": [{"location": loc.value, "path": str(p)} for loc, p in self.scanned],
            "skipped": self.skipped,
            "mods": [m.to_dict() for m in self.mods],
        }


# --------------------------------------------------------------------------
# Public entry point
# --------------------------------------------------------------------------

def scan(
    game: GameInstall,
    *,
    extra_dirs: Iterable[str | Path] = (),
    user_dirs: Optional[list[Path]] = None,
    workshop_dirs: Optional[list[Path]] = None,
    seven_zip: Optional[str] = "auto",
    max_depth_outside: int = 3,
    install_paths: Iterable[str | Path] = (),
) -> ScanResult:
    """Scan one game install. Pass user_dirs=[] to skip Downloads/Desktop/Documents.

    install_paths: files or folders the user picked to install. Unlike the folders searched
    automatically, these don't need to look like Hello Neighbor mods by name.
    """
    if not game.is_valid:
        raise ValueError(f"not a valid Hello Neighbor install: {game.root}")
    result = ScanResult(game=game)
    if seven_zip == "auto":
        seven_zip = find_7zip()
    lister = _ArchiveLister(seven_zip, result.skipped)

    # 1. Mods folder
    mods_dir = game.mods_dir
    if mods_dir and mods_dir.is_dir():
        result.scanned.append((Location.MODS, mods_dir))
        for child in sorted(mods_dir.iterdir(), key=lambda p: p.name.lower()):
            if child.is_dir():
                result.mods += _scan_mod_folder(child, Location.MODS, lister)
            else:
                mod = _mod_from_loose_file(child, Location.MODS, lister)
                if mod:
                    result.mods.append(mod)

    # 1b. Mods the user disabled (kept out of Mods so the game can't load them)
    disabled_dir = mods_dir.parent / DISABLED_DIR_NAME if mods_dir else None
    if disabled_dir and disabled_dir.is_dir():
        result.scanned.append((Location.DISABLED, disabled_dir))
        for child in sorted(disabled_dir.iterdir(), key=lambda p: p.name.lower()):
            if child.is_dir():
                result.mods += _scan_mod_folder(child, Location.DISABLED, lister)

    # 2. Steam Workshop
    if workshop_dirs is None:
        workshop_dirs = default_workshop_dirs(game)
    for wdir in workshop_dirs:
        if not wdir.is_dir():
            continue
        result.scanned.append((Location.WORKSHOP, wdir))
        steam_items = _read_workshop_manifest(wdir)
        for item in sorted(wdir.iterdir(), key=lambda p: p.name):
            if item.is_dir():
                mods = _scan_mod_folder(item, Location.WORKSHOP, lister)
                for m in mods:
                    m.workshop_id = item.name
                _check_workshop_item(item, mods, steam_items.pop(item.name, None))
                result.mods += mods
                if not mods:
                    m = Mod(name=f"Workshop item {item.name}", kind=Kind.FOLDER,
                            location=Location.WORKSHOP, path=item, top_folder=item, workshop_id=item.name)
                    m.add("EMPTY_FOLDER", Severity.ERROR,
                          "Workshop folder has no mod files (download incomplete? Try re-subscribing).")
                    result.mods.append(m)
        for wid, info in steam_items.items():  # Steam lists it, but there is no folder at all
            if not info.get("subscribed"):
                continue
            m = Mod(name=f"Workshop item {wid}", kind=Kind.FOLDER, location=Location.WORKSHOP,
                    path=wdir / wid, top_folder=wdir / wid, workshop_id=wid)
            m.add("WORKSHOP_NOT_DOWNLOADED", Severity.ERROR,
                  "You're subscribed to this mod, but Steam hasn't downloaded it.")
            result.mods.append(m)

    # 3. Rest of the game folder
    prune = [p for p in (mods_dir, game.root / "Engine", disabled_dir,
                         mods_dir.parent / BACKUPS_DIR_NAME if mods_dir else None) if p]
    result.scanned.append((Location.GAME_OTHER, game.root))
    result.mods += _scan_tree(game.root, Location.GAME_OTHER, lister, max_depth=12, prune=prune)

    # 4. What the user asked to install (before the automatic searches, so it wins the dedupe)
    for raw in install_paths:
        p = Path(raw)
        if not p.exists() or _is_inside(p, game.root):
            continue  # inside the game folder: already scanned above
        result.scanned.append((Location.OUTSIDE, p))
        if p.is_dir():
            result.mods += _scan_tree(p, Location.OUTSIDE, lister, max_depth=6,
                                      prune=[game.root, *workshop_dirs])
        elif p.suffix.lower() == ".uplugin":
            result.mods += _scan_tree(p.parent, Location.OUTSIDE, lister, max_depth=6)
        elif p.suffix.lower() == ".pak":
            result.mods.append(_loose_pak_mod(p, Location.OUTSIDE, top=None))
        elif p.suffix.lower() in ARCHIVE_EXTS:
            m = _archive_mod(p, Location.OUTSIDE, lister, top=None)
            if m:
                result.mods.append(m)

    # 5. Outside the game
    if user_dirs is None:
        user_dirs = default_user_dirs()
    seen_roots = set()
    outside = [(Path(d), max_depth_outside) for d in user_dirs] + [(Path(d), 6) for d in extra_dirs]
    for root, depth in outside:
        key = os.path.normcase(str(root.resolve())) if root.exists() else None
        if not key or key in seen_roots or not root.is_dir():
            continue
        if _is_inside(root, game.root):
            continue  # already covered
        seen_roots.add(key)
        result.scanned.append((Location.OUTSIDE, root))
        result.mods += _scan_tree(root, Location.OUTSIDE, lister, max_depth=depth,
                                  prune=[game.root, *workshop_dirs], require_hn=True)

    _dedupe(result)
    _cross_reference(result)
    return result


def _dedupe(result: ScanResult) -> None:
    """A dropped file in Downloads is found twice: once as dropped, once by the Downloads search."""
    seen, keep = set(), []
    for m in result.mods:
        k = (os.path.normcase(os.path.abspath(m.path)), m.key)
        if k not in seen:
            seen.add(k)
            keep.append(m)
    result.mods = keep


def _read_workshop_manifest(wdir: Path) -> dict[str, dict]:
    """Steam's record of the Workshop items: {id: {size, manifest, latest_manifest, subscribed}}.

    wdir is <library>/steamapps/workshop/content/521890; the record is
    <library>/steamapps/workshop/appworkshop_521890.acf. Missing or unreadable: {}.
    """
    acf = wdir.parent.parent / f"appworkshop_{HN_APP_ID}.acf"
    try:
        data = vdf.get_ci(vdf.load(acf), "AppWorkshop") or {}
    except (OSError, ValueError, vdf.VdfError):
        return {}
    items: dict[str, dict] = {}
    for wid, info in (vdf.get_ci(data, "WorkshopItemsInstalled") or {}).items():
        if isinstance(info, dict):
            items.setdefault(wid, {}).update(subscribed=True, size=_int(vdf.get_ci(info, "size")),
                                             manifest=vdf.get_ci(info, "manifest"))
    for wid, info in (vdf.get_ci(data, "WorkshopItemDetails") or {}).items():
        if isinstance(info, dict):
            entry = items.setdefault(wid, {})
            entry["subscribed"] = True
            entry.setdefault("manifest", vdf.get_ci(info, "manifest"))
            entry["latest_manifest"] = vdf.get_ci(info, "latest_manifest")
    return items


def _check_workshop_item(item: Path, mods: list[Mod], info: Optional[dict]) -> None:
    """Compare a Workshop folder with what Steam says it should hold."""
    if not info or not mods:
        return
    expected = info.get("size")
    if expected:
        actual = sum(f.stat().st_size for f in item.rglob("*") if f.is_file())
        if actual < expected:  # on the dev PC every complete item matches to the byte
            for m in mods:
                m.add("WORKSHOP_INCOMPLETE", Severity.ERROR,
                      f"Only part of this Workshop download is here ({actual / 1_048_576:.1f} of "
                      f"{expected / 1_048_576:.1f} MB).")
    latest, have = info.get("latest_manifest"), info.get("manifest")
    if latest and have and latest != have:
        for m in mods:
            m.add("WORKSHOP_UPDATE_PENDING", Severity.WARNING,
                  "The mod's author released an update that Steam hasn't downloaded yet.")


def _int(v) -> Optional[int]:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


# A file the engine skips because of its name: "Foo.pak.txt", "Foo.pak (1)", "Foo.uplugin.txt".
_MISNAMED = re.compile(r"^(?P<stem>.+?)\.(?P<ext>pak|uplugin)(?P<junk>[ ._(~-].*)$", re.IGNORECASE)
_PARTIAL_DOWNLOAD = {".crdownload", ".part", ".partial", ".download", ".tmp", ".opdownload", ".!ut", ".!qb"}


def _check_misnamed(folder: Path, mods: list[Mod]) -> None:
    """Find .pak/.uplugin files with a wrong extension in a Mods or Workshop folder."""
    if not mods:
        return
    for dirpath, dirnames, filenames in os.walk(folder):
        if len(Path(dirpath).relative_to(folder).parts) > 8:
            dirnames[:] = []
            continue
        for name in filenames:
            m = _MISNAMED.match(name)
            if not m:
                continue
            path = Path(dirpath, name)
            owner = next((x for x in mods if x.kind == Kind.FOLDER and _is_inside(path, x.path)), mods[0])
            clean = f"{m.group('stem')}.{m.group('ext').lower()}"
            missing_code = "MISSING_PAK" if m.group("ext").lower() == "pak" else "MISSING_UPLUGIN"
            missing = next((f for f in owner.findings if f.code == missing_code), None)
            if path.suffix.lower() in _PARTIAL_DOWNLOAD:
                finding = Finding("INCOMPLETE_DOWNLOAD", Severity.ERROR,
                                  f"{name} is an unfinished download; the game can't use it.", path)
            elif missing_code == "MISSING_PAK" and missing:
                try:
                    read_pak(path)
                except (OSError, PakError):
                    owner.add("BAD_FILENAME", Severity.INFO, f"{name} isn't a usable .pak either.")
                    continue
                finding = Finding("BAD_FILENAME", Severity.ERROR,
                                  f"{name} has the wrong name: the game only loads files ending in "
                                  f"\".pak\". It should be {clean}.", path)
            elif missing_code == "MISSING_UPLUGIN" and missing:
                finding = Finding("BAD_FILENAME", Severity.INFO,
                                  f"{name} has the wrong name; it should be {clean}.", path)
                owner.findings.append(finding)
                continue  # the missing .uplugin rule renames it (see missing_companion)
            else:
                owner.add("EXTRA_FILE", Severity.INFO, f"{name} is ignored by the game (wrong name).")
                continue
            if missing:
                owner.findings[owner.findings.index(missing)] = finding  # this explains the "missing" file
            else:
                owner.findings.append(finding)


def default_workshop_dirs(game: GameInstall) -> list[Path]:
    libs = [game.steam_library] if game.steam_library else []
    # The game's own library first; Workshop content always lives there for Steam.
    return [lib / "steamapps" / "workshop" / "content" / HN_APP_ID for lib in libs]


def default_user_dirs() -> list[Path]:
    home = Path.home()
    dirs = [home / "Downloads", home / "Desktop", home / "Documents"]
    onedrive = os.environ.get("OneDrive")
    if onedrive:
        dirs += [Path(onedrive, "Desktop"), Path(onedrive, "Documents")]
    return dirs


def find_7zip() -> Optional[str]:
    exe = shutil.which("7z") or shutil.which("7z.exe")
    if exe:
        return exe
    for env in ("ProgramFiles", "ProgramFiles(x86)"):
        base = os.environ.get(env)
        if base and Path(base, "7-Zip", "7z.exe").is_file():
            return str(Path(base, "7-Zip", "7z.exe"))
    return None


# --------------------------------------------------------------------------
# Mods folder / Workshop item: one top folder, possibly holding a nested plugin
# --------------------------------------------------------------------------

def _scan_mod_folder(folder: Path, location: Location, lister: "_ArchiveLister") -> list[Mod]:
    uplugins, paks, archives = _collect(folder, max_depth=8)
    mods: list[Mod] = []

    plugin_dirs = sorted({u.parent for u in uplugins}, key=lambda p: len(p.parts), reverse=True)
    assigned: dict[Path, list[Path]] = {d: [] for d in plugin_dirs}
    loose: list[Path] = []
    for pak in paks:
        owner = next((d for d in plugin_dirs if _is_inside(pak, d)), None)
        if owner is None and len(plugin_dirs) == 1:
            owner = plugin_dirs[0]  # single plugin: a stray pak in the folder is still its pak
        (assigned[owner] if owner else loose).append(pak)

    for u in sorted(uplugins):
        pdir = u.parent
        mine = assigned.pop(pdir, []) if pdir in assigned else []
        mods.append(_assess_plugin(pdir, u, mine, location, top=folder))
    for leftover in assigned.values():  # second .uplugin in the same dir: paks already given out
        loose += [p for p in leftover if p not in loose]

    for pak in loose:
        mods.append(_loose_pak_mod(pak, location, top=folder))

    for arc in archives:
        m = _archive_mod(arc, location, lister, top=folder)
        if m:
            mods.append(m)

    if len(uplugins) > 1:
        for m in mods:
            m.add("MULTIPLE_MODS_IN_FOLDER", Severity.ERROR,
                  f"{folder.name} contains {len(uplugins)} mods; each needs its own folder in Mods.")

    if not mods and location == Location.MODS:
        m = Mod(name=folder.name, kind=Kind.FOLDER, location=location, path=folder, top_folder=folder)
        m.add("EMPTY_FOLDER", Severity.ERROR, "Folder contains no .uplugin, .pak or archive.")
        mods.append(m)
    _check_misnamed(folder, mods)
    return mods


def _assess_plugin(pdir: Path, uplugin: Path, paks: list[Path], location: Location,
                   top: Optional[Path]) -> Mod:
    plugin = read_uplugin(uplugin)
    mod = Mod(name=plugin.friendly_name or plugin.name, kind=Kind.FOLDER, location=location,
              path=pdir, top_folder=top, plugin=plugin)
    if plugin.error:
        mod.add("BAD_UPLUGIN", Severity.ERROR, f"{uplugin.name} can't be read: {plugin.error}")

    if top is not None and pdir != top:
        depth = len(pdir.relative_to(top).parts)
        mod.add("NESTED_FOLDER", Severity.ERROR,
                f"The mod is {depth} folder(s) too deep: {uplugin.name} should be directly in {top.name}.")

    if not paks:
        mod.add("MISSING_PAK", Severity.ERROR,
                f"No .pak file. Expected {EXPECTED_PAK_DIR}\\{plugin.name}.pak next to {uplugin.name}.")
    for p in paks:
        mod.paks.append(_read_pak_file(p, mod))
        try:
            rel = p.parent.relative_to(pdir)
        except ValueError:
            rel = None
        if rel is None or rel == Path("."):
            mod.add("PAK_MISPLACED", Severity.ERROR,
                    f"{p.name} is not inside {EXPECTED_PAK_DIR} of the mod folder.")
        elif rel != EXPECTED_PAK_DIR:
            in_paks = len(rel.parts) >= 2 and rel.parts[:2] == ("Content", "Paks")
            mod.add("PAK_MISPLACED", Severity.WARNING if in_paks else Severity.ERROR,
                    f"{p.name} is in {rel}, expected {EXPECTED_PAK_DIR}.")
    if len(paks) > 1:
        mod.add("MULTIPLE_PAKS", Severity.INFO, f"{len(paks)} .pak files in one mod.")

    for pf in mod.paks:
        names = pf.info.plugin_names if pf.info else []
        if names and plugin.name.lower() not in (n.lower() for n in names):
            mod.add("PLUGIN_NAME_MISMATCH", Severity.WARNING,
                    f"{pf.path.name} was built for plugin '{names[0]}' but the .uplugin is '{plugin.name}'.")
    return mod


def _loose_pak_mod(pak: Path, location: Location, top: Optional[Path]) -> Mod:
    mod = Mod(name=pak.stem, kind=Kind.LOOSE_PAK, location=location, path=pak, top_folder=top)
    pf = _read_pak_file(pak, mod)
    mod.paks.append(pf)
    if pf.info and pf.info.plugin_names:
        mod.name = pf.info.plugin_names[0]
    mod.add("MISSING_UPLUGIN", Severity.ERROR,
            "A .pak on its own; Hello Neighbor mods need a <Plugin>.uplugin file and "
            f"{EXPECTED_PAK_DIR} folder around it.")
    return mod


def _read_pak_file(path: Path, mod: Mod) -> PakFile:
    pf = PakFile(path=path, size=file_size(path))
    try:
        pf.info = read_pak(path)
    except (OSError, PakError) as e:
        pf.error = str(e)
        mod.add("BAD_PAK", Severity.ERROR, f"{path.name}: {e}")
        return pf
    if pf.info.index_error:
        mod.add("PAK_INDEX_UNREADABLE", Severity.INFO, f"{path.name}: {pf.info.index_error}")
    elif not pf.info.is_hello_neighbor:
        mod.add("NOT_HN_PAK", Severity.WARNING, f"{path.name} has no Hello Neighbor files (another game's pak?).")
    return pf


def read_uplugin(path: Path) -> PluginInfo:
    info = PluginInfo(path=path)
    try:
        text = path.read_text(encoding="utf-8-sig", errors="replace")
        try:
            data = json.loads(text)
        except ValueError:
            data = json.loads(re.sub(r",\s*([}\]])", r"\1", text))  # tolerate trailing commas
        if not isinstance(data, dict):
            raise ValueError("not a JSON object")
    except (OSError, ValueError) as e:
        info.error = str(e)
        return info
    def s(key):
        v = data.get(key)
        return str(v) if v not in (None, "") else None
    info.friendly_name = s("FriendlyName")
    info.version_name = s("VersionName")
    info.created_by = s("CreatedBy")
    info.engine_version = s("EngineVersion")
    info.description = s("Description")
    return info


# --------------------------------------------------------------------------
# Loose files directly in Mods/
# --------------------------------------------------------------------------

def _mod_from_loose_file(path: Path, location: Location, lister) -> Optional[Mod]:
    ext = path.suffix.lower()
    if ext == ".pak":
        mod = _loose_pak_mod(path, location, top=None)
        mod.add("PAK_LOOSE_IN_MODS", Severity.ERROR, "The .pak is sitting directly in the Mods folder.")
        return mod
    if ext in ARCHIVE_EXTS:
        return _archive_mod(path, location, lister, top=None)
    if ext == ".uplugin":
        mod = Mod(name=path.stem, kind=Kind.FOLDER, location=location, path=path.parent,
                  plugin=read_uplugin(path))
        mod.add("UPLUGIN_LOOSE_IN_MODS", Severity.ERROR,
                f"{path.name} is directly in Mods; it needs its own folder (Mods\\{path.stem}\\).")
        return mod
    return None


# --------------------------------------------------------------------------
# Any other folder tree (rest of the game, Downloads, ...)
# --------------------------------------------------------------------------

def _scan_tree(root: Path, location: Location, lister, *, max_depth: int,
               prune: Iterable[Path] = (), require_hn: bool = False) -> list[Mod]:
    uplugins, paks, archives = _collect(root, max_depth=max_depth, prune=prune)
    mods: list[Mod] = []

    plugin_dirs = sorted({u.parent for u in uplugins}, key=lambda p: len(p.parts), reverse=True)
    by_dir: dict[Path, list[Path]] = {d: [] for d in plugin_dirs}
    loose = []
    for pak in paks:
        owner = next((d for d in plugin_dirs if _is_inside(pak, d)), None)
        (by_dir[owner] if owner else loose).append(pak)

    for u in sorted(uplugins):
        mine = by_dir.get(u.parent, [])
        if not mine:
            continue  # .uplugin without a pak outside Mods: engine plugin or junk, not a mod
        by_dir[u.parent] = []
        mods.append(_assess_plugin(u.parent, u, mine, location, top=None))

    for pak in loose:
        mod = _loose_pak_mod(pak, location, top=None)
        info = mod.paks[0].info
        if require_hn and not (info and info.is_hello_neighbor):
            continue  # some other game's pak in Downloads
        mods.append(mod)

    for arc in archives:
        m = _archive_mod(arc, location, lister, top=None, require_hn=require_hn)
        if m:
            mods.append(m)
    return mods


# --------------------------------------------------------------------------
# Archives
# --------------------------------------------------------------------------

class _ArchiveLister:
    def __init__(self, seven_zip: Optional[str], skipped: list[str]):
        self.seven_zip = seven_zip
        self.skipped = skipped

    def list(self, path: Path) -> Optional[list[str]]:
        if path.suffix.lower() == ".zip":
            try:
                with zipfile.ZipFile(path) as z:
                    return [n for n in z.namelist() if not n.endswith("/")]
            except (OSError, zipfile.BadZipFile, RuntimeError) as e:
                self.skipped.append(f"{path}: can't read zip ({e})")
                return None
        if not self.seven_zip:
            return None
        try:
            out = subprocess.run(
                # -pNONE + no stdin: a password-protected archive fails at once instead of
                # waiting for someone to type a password (that made scans hang for minutes)
                [self.seven_zip, "l", "-slt", "-pNONE", "--", str(path)],
                capture_output=True, text=True, timeout=60, errors="replace", stdin=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.TimeoutExpired) as e:
            self.skipped.append(f"{path}: 7-Zip failed ({e})")
            return None
        if out.returncode != 0:
            self.skipped.append(f"{path}: 7-Zip could not list it (password-protected or damaged?)")
            return None
        members, in_entries, is_dir = [], False, False
        current = None
        for line in out.stdout.splitlines():
            if line.startswith("----------"):
                in_entries = True
            elif in_entries and line.startswith("Path = "):
                current = line[7:]
                is_dir = False
            elif in_entries and line.startswith("Folder = ") and line.endswith("+"):
                is_dir = True
            elif in_entries and line == "" and current is not None:
                if not is_dir:
                    members.append(current)
                current = None
        if current is not None and not is_dir:
            members.append(current)
        return members

    def read_member(self, path: Path, member: str, limit: int = 256 * 1024) -> Optional[bytes]:
        if path.suffix.lower() != ".zip":
            return None
        try:
            with zipfile.ZipFile(path) as z:
                with z.open(member) as f:
                    return f.read(limit)
        except (OSError, KeyError, zipfile.BadZipFile, RuntimeError):
            return None


def _archive_mod(path: Path, location: Location, lister: _ArchiveLister, *,
                 top: Optional[Path], require_hn: bool = False) -> Optional[Mod]:
    members = lister.list(path)
    hinted = bool(_HN_NAME_HINT.search(path.name))
    if members is None:
        if require_hn and not hinted:
            return None
        mod = Mod(name=path.stem, kind=Kind.ARCHIVE, location=location, path=path, top_folder=top)
        reason = "install 7-Zip so .rar/.7z contents can be checked" if not lister.seven_zip \
            else "contents could not be listed"
        mod.add("ARCHIVE_UNREADABLE", Severity.WARNING, f"Possible mod archive; {reason}.")
        mod.add("NOT_EXTRACTED", Severity.ERROR, "Archive has not been extracted.")
        return mod

    uplugins = [m for m in members if m.lower().endswith(".uplugin")]
    paks = [m for m in members if m.lower().endswith(".pak")]
    if not uplugins and not paks:
        return None  # an archive, but not a mod
    if require_hn and not uplugins and not hinted:
        return None  # a pak in a random zip: can't tell which game without extracting

    mod = Mod(name=Path(uplugins[0].replace("\\", "/")).stem if uplugins else path.stem,
              kind=Kind.ARCHIVE, location=location, path=path, top_folder=top,
              archive_members=members)
    if uplugins:
        raw = lister.read_member(path, uplugins[0])
        if raw:
            try:
                data = json.loads(raw.decode("utf-8-sig", "replace"))
                if isinstance(data, dict) and data.get("FriendlyName"):
                    mod.name = str(data["FriendlyName"])
            except ValueError:
                pass
    mod.add("NOT_EXTRACTED", Severity.ERROR,
            f"Archive has not been extracted ({len(uplugins)} .uplugin, {len(paks)} .pak inside).")
    if len(uplugins) > 1:
        mod.add("MULTIPLE_MODS_IN_ARCHIVE", Severity.INFO, f"Archive contains {len(uplugins)} mods.")
    return mod


# --------------------------------------------------------------------------
# Cross-reference copies, Workshop vs Mods, engine version
# --------------------------------------------------------------------------

def _cross_reference(result: ScanResult) -> None:
    game_mm = _major_minor(result.game.exe_version)
    installed: dict[str, list[Mod]] = {}
    for m in result.by_location(Location.MODS):
        if m.kind == Kind.FOLDER and m.plugin:
            installed.setdefault(m.key, []).append(m)

    disabled = {m.key for m in result.by_location(Location.DISABLED)} - set(installed)

    for key, copies in installed.items():
        if len(copies) > 1:
            where = ", ".join(c.top_folder.name if c.top_folder else str(c.path) for c in copies)
            for c in copies:
                c.add("DUPLICATE", Severity.WARNING, f"Installed {len(copies)} times ({where}).")

    max_pak = _MAX_PAK_VERSION.get(game_mm) if game_mm else None
    for m in result.mods:
        for pk in m.paks:
            if max_pak and pk.info and pk.info.version > max_pak:
                m.add("PAK_TOO_NEW", Severity.ERROR,
                      f"{pk.path.name} was packed with a newer Unreal Engine (pak version "
                      f"{pk.info.version}); this game (engine {result.game.exe_version}) can only load "
                      f"up to version {max_pak}. It's probably for a different game.")

    for m in result.mods:
        if m.plugin and m.plugin.engine_version and game_mm:
            mm = _major_minor(m.plugin.engine_version)
            if mm and mm != game_mm:
                m.add("ENGINE_MISMATCH", Severity.WARNING,
                      f"Made for engine {m.plugin.engine_version}; the game is {result.game.exe_version}.")

        if m.location in (Location.WORKSHOP, Location.OUTSIDE, Location.GAME_OTHER) and m.key in disabled:
            m.add("DISABLED_BY_YOU", Severity.INFO,
                  f"You disabled this mod (it's in {DISABLED_DIR_NAME}); use Enable to turn it back on.")
            continue

        if m.location == Location.WORKSHOP and m.kind == Kind.FOLDER:
            if m.key in installed:
                m.add("ALSO_IN_MODS", Severity.INFO, "A copy is also in the game's Mods folder.")
                for copy in installed[m.key]:
                    if not _has_error(m) and _is_older(copy, m):  # never "update" from a broken download
                        copy.add("MODS_COPY_OUTDATED", Severity.WARNING,
                                 f"Steam has a newer version of this mod (Workshop item {m.workshop_id}).")
            elif m.plugin and not any(f.severity == Severity.ERROR and f.code not in _COPY_FIXES
                                      for f in m.findings):
                # Confirmed on the dev PC: a valid Workshop item that isn't in Mods doesn't show in game.
                m.add("WORKSHOP_NOT_IN_MODS", Severity.ERROR,
                      "Downloaded by Steam but not copied into the game's Mods folder, so the game "
                      "won't load it.")

        if (m.location in (Location.OUTSIDE, Location.GAME_OTHER) and m.kind == Kind.FOLDER
                and m.key not in installed and not m.has("PAK_TOO_NEW")):
            m.add("NOT_IN_MODS", Severity.ERROR, "Not in the game's Mods folder, so the game won't load it.")

    _find_conflicts(result)

    for m in result.mods:  # second pass: MODS_COPY_OUTDATED may have been added after a mod's status
        m.status = _status_for(m, installed)


# Newest pak format each engine can mount (UE source: EPakFileVersion). Unknown engine: no check.
_MAX_PAK_VERSION = {(4, 20): 5, (4, 21): 6}

# Editor-only files the Mod Kit packs into many mods; they never matter in game.
_EDITOR_ONLY = ("engine/content/tutorial/", "engine/content/editor", "engine/editorresources/")
# Files that change how the game plays (maps, blueprints, AI), not just how it looks or sounds.
_FUNCTIONAL_PATH = re.compile(r"\.umap$|/(maps|blueprints|ai)/|/(bp|wbp|abp|gm|pc|bt|bb)_[^/]*$", re.IGNORECASE)


def _find_conflicts(result: ScanResult) -> None:
    """Two enabled mods that pack the same file with different contents: only one can win.

    Mod Kit mods often carry identical copies of stock files (61 of 64 shared files on the
    dev PC were byte-identical), so files are compared by the SHA-1 stored in each pak index.
    """
    active = [m for m in result.by_location(Location.MODS) if m.kind == Kind.FOLDER and m.plugin]
    owners: dict[str, list[tuple[Mod, str]]] = {}
    for m in active:
        for pk in m.paks:
            if not pk.info:
                continue
            for f, h in pk.info.hashes.items():
                low = f.lower()
                if not low.startswith(_EDITOR_ONLY):
                    owners.setdefault(low, []).append((m, h))
    clashes: dict[tuple[int, int], list[str]] = {}
    pair_mods: dict[tuple[int, int], tuple[Mod, Mod]] = {}
    for f, lst in owners.items():
        for i in range(len(lst)):
            for j in range(i + 1, len(lst)):
                (a, ha), (b, hb) = lst[i], lst[j]
                if a is b or a.key == b.key or ha == hb:
                    continue  # same mod twice is DUPLICATE; same bytes is harmless
                k = (id(a), id(b)) if id(a) < id(b) else (id(b), id(a))
                pair_mods[k] = (a, b) if id(a) < id(b) else (b, a)
                clashes.setdefault(k, []).append(f)
    for k, files in clashes.items():
        a, b = pair_mods[k]
        functional = [f for f in files if _FUNCTIONAL_PATH.search(f)]
        shown = ", ".join(Path(f).name for f in (functional or files)[:3]) + (", ..." if len(files) > 3 else "")
        for me, other in ((a, b), (b, a)):
            if functional:
                me.add("CONFLICT", Severity.WARNING,
                       f"Clashes with {other.name}: both change {len(files)} of the same game file(s) "
                       f"differently, including gameplay files ({shown}). Only one version can be used, "
                       f"so one of the two mods may not work properly.", other.path)
            else:
                me.add("CONFLICT_MINOR", Severity.INFO,
                       f"Shares {len(files)} game file(s) with {other.name} but with different contents "
                       f"({shown}). Only one version can be used, so some things may look or sound "
                       f"different. Usually harmless.", other.path)


def _has_error(m: Mod) -> bool:
    return any(f.severity == Severity.ERROR for f in m.findings)


# Problems that copying the plugin folder into Mods fixes on its own way (nested folders are copied flat).
_COPY_FIXES = {"NESTED_FOLDER", "MULTIPLE_MODS_IN_FOLDER", "BAD_FILENAME"}  # BAD_FILENAME: renamed in Mods


def _is_older(installed_copy: Mod, workshop: Mod) -> bool:
    """True if a pak of the same name differs in size and the Workshop one is newer."""
    theirs = {p.path.name.lower(): p for p in workshop.paks if p.error is None}
    for p in installed_copy.paks:
        w = theirs.get(p.path.name.lower())
        if w is None or w.size == p.size:
            continue
        try:
            if w.path.stat().st_mtime > p.path.stat().st_mtime:
                return True
        except OSError:
            continue
    return False


def _status_for(m: Mod, installed: dict[str, list[Mod]]) -> Status:
    if m.location == Location.DISABLED:
        return Status.DISABLED
    if m.has("DISABLED_BY_YOU"):
        return Status.COPY
    if m.location in (Location.OUTSIDE, Location.GAME_OTHER):
        return Status.COPY if m.key in installed else Status.NOT_INSTALLED
    if m.has("WORKSHOP_NOT_IN_MODS"):
        return Status.NOT_INSTALLED  # the download is fine; it just needs copying into Mods
    if any(f.severity == Severity.ERROR for f in m.findings):
        return Status.BROKEN
    if any(f.severity == Severity.WARNING for f in m.findings):
        return Status.WARNING
    return Status.OK


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------

def _collect(root: Path, *, max_depth: int, prune: Iterable[Path] = ()):
    prune_keys = {os.path.normcase(os.path.abspath(p)) for p in prune if p}
    uplugins, paks, archives = [], [], []
    base_depth = len(Path(root).parts)
    limit = {os.path.normpath(str(root)): max_depth}  # per-dir depth limit, inherited by children
    visited = 0
    for dirpath, dirnames, filenames in os.walk(root, onerror=lambda e: None):
        depth = len(Path(dirpath).parts) - base_depth
        my_limit = limit.pop(os.path.normpath(dirpath), max_depth)
        if any(n.lower().endswith(".uplugin") for n in filenames):
            my_limit = max(my_limit, depth + 6)  # look inside a plugin folder for its Content/Paks/...
        keep = []
        for d in dirnames:
            full = os.path.join(dirpath, d)
            if (d.lower() in _SKIP_DIR_NAMES or d.startswith(".")
                    or os.path.normcase(os.path.abspath(full)) in prune_keys
                    or depth + 1 > my_limit):
                continue
            keep.append(d)
            limit[os.path.normpath(full)] = my_limit
        dirnames[:] = sorted(keep)
        for name in filenames:
            visited += 1
            ext = os.path.splitext(name)[1].lower()
            if ext in ARCHIVE_EXTS or ext == ".pak":
                if _is_cloud_only(os.path.join(dirpath, name)):
                    continue  # OneDrive placeholder: reading it would download it
            if ext == ".uplugin":
                uplugins.append(Path(dirpath, name))
            elif ext == ".pak":
                paks.append(Path(dirpath, name))
            elif ext in ARCHIVE_EXTS:
                archives.append(Path(dirpath, name))
        if visited > _MAX_FILES_PER_ROOT:
            break
    return uplugins, paks, archives


_CLOUD_ONLY_ATTRS = 0x1000 | 0x40000 | 0x400000  # OFFLINE | RECALL_ON_OPEN | RECALL_ON_DATA_ACCESS


def _is_cloud_only(path: str) -> bool:
    try:
        return bool(getattr(os.stat(path), "st_file_attributes", 0) & _CLOUD_ONLY_ATTRS)
    except OSError:
        return True


def _is_inside(path: Path, folder: Path) -> bool:
    try:
        Path(os.path.abspath(path)).relative_to(os.path.abspath(folder))
        return True
    except ValueError:
        return False


def _major_minor(version: Optional[str]) -> Optional[tuple[int, int]]:
    if not version:
        return None
    m = re.match(r"\s*(\d+)\.(\d+)", version)
    return (int(m.group(1)), int(m.group(2))) if m else None
