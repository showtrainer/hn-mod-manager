"""Find Hello Neighbor installs on this PC (milestone 1).

Search order:
  1. Steam: registry -> Steam folder -> every library in libraryfolders.vdf
     -> steamapps/appmanifest_521890.acf -> steamapps/common/<installdir>
  2. Epic Games launcher manifests (ProgramData/Epic/.../Manifests/*.item)
  3. A few common non-Steam folders (unverified guesses)
  4. Paths the user gives (--path). A path inside the game (e.g. the Mods
     folder) is walked up to the game root.

A folder only counts as a valid install if it has HelloNeighbor/Content.
Everything found is returned, valid or not, so the UI can explain problems.

Layout seen on the Steam release (build 4340169, exe 4.20.2.0):
    <root>/HelloNeighbor.exe
    <root>/HelloNeighbor/Content/...            base game, loose .uasset files (no base .pak)
    <root>/HelloNeighbor/Mods/<Mod>/Content/Paks/WindowsNoEditor/<Mod>.pak
    <root>/Engine/Binaries/ThirdParty/CEF3/...  .pak files for the built-in browser, NOT mods
"""
from __future__ import annotations

import json
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Optional

from . import vdf

HN_APP_ID = "521890"  # Steam App ID for Hello Neighbor (2017)
PROJECT_DIR = "HelloNeighbor"  # Unreal project folder inside the game root
CONTENT_REL = Path(PROJECT_DIR, "Content")
MODS_REL = Path(PROJECT_DIR, "Mods")  # Mod Kit mods: Mods/<Mod>/Content/Paks/WindowsNoEditor/*.pak
PAKS_REL = Path(PROJECT_DIR, "Content", "Paks")  # base-game paks; absent on the Steam release
DEFAULT_STEAM_FOLDER_NAME = "Hello Neighbor"

# Root launcher first, then the real Unreal shipping binaries.
EXE_CANDIDATES = (
    Path("HelloNeighbor.exe"),
    Path(PROJECT_DIR, "Binaries", "Win64", "HelloNeighbor-Win64-Shipping.exe"),
    Path(PROJECT_DIR, "Binaries", "Win32", "HelloNeighbor-Win32-Shipping.exe"),
)

STEAM_STATE_FULLY_INSTALLED = 4  # bit in the manifest's StateFlags

# Matches "Hello Neighbor" and "Hello Neighbor: ..." but not "Hello Neighbor 2".
_EPIC_NAME = re.compile(r"^\s*hello\s*neighbor\b(?!\s*2)", re.IGNORECASE)


@dataclass
class GameInstall:
    root: Path
    source: str  # "Steam", "Epic", "Common folder", "Manual"
    content_dir: Optional[Path] = None
    mods_dir: Optional[Path] = None  # set even if it doesn't exist yet, when the install is valid
    paks_dir: Optional[Path] = None  # only if the base game ships packed
    exe_path: Optional[Path] = None
    exe_version: Optional[str] = None
    steam_build_id: Optional[str] = None
    steam_library: Optional[Path] = None
    mod_folder_count: int = 0  # subfolders of Mods/ (milestone 2 checks what's inside)
    problems: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)  # informational, not errors

    @property
    def is_valid(self) -> bool:
        return self.content_dir is not None

    def to_dict(self) -> dict:
        def s(p):
            return str(p) if p is not None else None

        return {
            "root": s(self.root),
            "source": self.source,
            "valid": self.is_valid,
            "content_dir": s(self.content_dir),
            "mods_dir": s(self.mods_dir),
            "mods_dir_exists": bool(self.mods_dir and self.mods_dir.is_dir()),
            "paks_dir": s(self.paks_dir),
            "exe_path": s(self.exe_path),
            "exe_version": self.exe_version,
            "steam_build_id": self.steam_build_id,
            "steam_library": s(self.steam_library),
            "mod_folder_count": self.mod_folder_count,
            "problems": list(self.problems),
            "notes": list(self.notes),
        }


# --------------------------------------------------------------------------
# Public entry point
# --------------------------------------------------------------------------

def locate_installs(
    manual_paths: Iterable[str | Path] = (),
    *,
    steam_roots: Optional[list[Path]] = None,
    epic_manifest_dir: Optional[Path] = None,
    common_paths: Optional[list[Path]] = None,
    read_version: Callable[[Path], Optional[str]] = None,
) -> list[GameInstall]:
    """Return every Hello Neighbor install found, valid ones first.

    The keyword arguments exist so tests can point the search at fake folders;
    leave them as None to search the real PC.
    """
    if read_version is None:
        read_version = read_exe_version
    if steam_roots is None:
        steam_roots = find_steam_roots()
    if epic_manifest_dir is None:
        epic_manifest_dir = _default_epic_manifest_dir()
    if common_paths is None:
        common_paths = _default_common_paths()

    found: list[GameInstall] = []
    found += _from_steam(steam_roots)
    found += _from_epic(epic_manifest_dir)
    found += [GameInstall(root=p, source="Common folder") for p in common_paths if p.is_dir()]
    for p in manual_paths:
        found.append(_from_manual(Path(p)))

    unique: list[GameInstall] = []
    seen: set[str] = set()
    for inst in found:
        key = _path_key(inst.root)
        if key in seen:
            continue
        seen.add(key)
        _inspect(inst, read_version)
        unique.append(inst)

    unique.sort(key=lambda i: not i.is_valid)  # stable: keeps search order otherwise
    return unique


# --------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------

def _inspect(inst: GameInstall, read_version) -> None:
    root = inst.root
    if not root.is_dir():
        inst.problems.append("Folder does not exist.")
        return

    content = root / CONTENT_REL
    if content.is_dir():
        inst.content_dir = content
        inst.mods_dir = root / MODS_REL
        if inst.mods_dir.is_dir():
            inst.mod_folder_count = sum(1 for d in inst.mods_dir.iterdir() if d.is_dir())
        else:
            inst.notes.append(f"No {MODS_REL} folder yet (no Mod Kit mods installed).")
        if (root / PAKS_REL).is_dir():
            inst.paks_dir = root / PAKS_REL
    else:
        inst.problems.append(f"Missing {CONTENT_REL} - not a Hello Neighbor install, or files are missing.")

    for rel in EXE_CANDIDATES:
        exe = root / rel
        if exe.is_file():
            inst.exe_path = exe
            break
    if inst.exe_path is None:
        inst.problems.append("Game executable not found.")
    else:
        # The root launcher is often a tiny stub; prefer the shipping exe's version.
        for rel in EXE_CANDIDATES[1:] + EXE_CANDIDATES[:1]:
            exe = root / rel
            if exe.is_file():
                inst.exe_version = read_version(exe)
                if inst.exe_version:
                    break


def find_game_root(path: Path, max_up: int = 5) -> Optional[Path]:
    """Walk up from `path` to the folder that contains HelloNeighbor/Content."""
    p = path
    for _ in range(max_up + 1):
        if (p / CONTENT_REL).is_dir():
            return p
        if p.parent == p:
            break
        p = p.parent
    return None


def _from_manual(path: Path) -> GameInstall:
    root = find_game_root(path) if path.exists() else None
    inst = GameInstall(root=root or path, source="Manual")
    if root is not None and _path_key(root) != _path_key(path):
        inst.notes.append(f"You pointed at {path}; using the game folder above it.")
    return inst


# --------------------------------------------------------------------------
# Steam
# --------------------------------------------------------------------------

def find_steam_roots() -> list[Path]:
    """Steam install folders from the registry, plus the default location."""
    candidates: list[str] = []
    if sys.platform == "win32":
        import winreg

        for hive, key, value in (
            (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam", "SteamPath"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam", "InstallPath"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Valve\Steam", "InstallPath"),
        ):
            try:
                with winreg.OpenKey(hive, key) as k:
                    candidates.append(winreg.QueryValueEx(k, value)[0])
            except OSError:
                pass
        pf86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
        candidates.append(os.path.join(pf86, "Steam"))
    return _unique_dirs(Path(c) for c in candidates if c)


def steam_libraries(steam_root: Path) -> list[Path]:
    """Every Steam library folder listed by this Steam install (including itself)."""
    libs = [steam_root]
    for vdf_path in (steam_root / "steamapps" / "libraryfolders.vdf",
                     steam_root / "config" / "libraryfolders.vdf"):
        if not vdf_path.is_file():
            continue
        try:
            data = vdf.load(vdf_path)
        except (OSError, vdf.VdfError):
            continue
        block = vdf.get_ci(data, "libraryfolders") or vdf.get_ci(data, "LibraryFolders") or {}
        for key, entry in block.items():
            if isinstance(entry, dict):  # new format: "0" { "path" "D:\\SteamLibrary" ... }
                path = vdf.get_ci(entry, "path")
                if path:
                    libs.append(Path(path))
            elif isinstance(entry, str) and key.isdigit():  # old format: "1" "D:\\SteamLibrary"
                libs.append(Path(entry))
    return _unique_dirs(libs)


def _from_steam(steam_roots: list[Path]) -> list[GameInstall]:
    libs: list[Path] = []
    for root in steam_roots:
        libs += steam_libraries(root)

    results = []
    for lib in _unique_dirs(libs):
        steamapps = lib / "steamapps"
        manifest = steamapps / f"appmanifest_{HN_APP_ID}.acf"
        if manifest.is_file():
            try:
                state = vdf.get_ci(vdf.load(manifest), "AppState") or {}
            except (OSError, vdf.VdfError) as e:
                state = {}
                problem = f"Could not read Steam manifest: {e}"
            else:
                problem = None
            installdir = vdf.get_ci(state, "installdir") or DEFAULT_STEAM_FOLDER_NAME
            inst = GameInstall(
                root=steamapps / "common" / installdir,
                source="Steam",
                steam_build_id=vdf.get_ci(state, "buildid"),
                steam_library=lib,
            )
            if problem:
                inst.problems.append(problem)
            flags = vdf.get_ci(state, "StateFlags")
            if flags and flags.isdigit() and not int(flags) & STEAM_STATE_FULLY_INSTALLED:
                inst.problems.append(
                    f"Steam reports the game is not fully installed (StateFlags={flags}). "
                    "It may be updating or need 'Verify integrity of game files'."
                )
            results.append(inst)
        else:
            # Manifest gone but the folder is still there (e.g. copied in by hand).
            folder = steamapps / "common" / DEFAULT_STEAM_FOLDER_NAME
            if folder.is_dir():
                inst = GameInstall(root=folder, source="Steam", steam_library=lib)
                inst.problems.append("Game folder is in a Steam library but Steam has no manifest for it.")
                results.append(inst)
    return results


# --------------------------------------------------------------------------
# Epic + common folders
# --------------------------------------------------------------------------

def _default_epic_manifest_dir() -> Path:
    program_data = os.environ.get("PROGRAMDATA", r"C:\ProgramData")
    return Path(program_data, "Epic", "EpicGamesLauncher", "Data", "Manifests")


def _from_epic(manifest_dir: Path) -> list[GameInstall]:
    results = []
    if not manifest_dir.is_dir():
        return results
    for item in sorted(manifest_dir.glob("*.item")):
        try:
            data = json.loads(item.read_text(encoding="utf-8", errors="replace"))
        except (OSError, ValueError):
            continue
        name = data.get("DisplayName", "")
        location = data.get("InstallLocation")
        if location and _EPIC_NAME.match(name):
            results.append(GameInstall(root=Path(location), source="Epic"))
    return results


def _default_common_paths() -> list[Path]:
    # Unverified guesses for non-Steam copies; validation filters out misses.
    pf = os.environ.get("ProgramFiles", r"C:\Program Files")
    pf86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    return [
        Path(pf, "Hello Neighbor"),
        Path(pf86, "Hello Neighbor"),
        Path(pf86, "GOG Galaxy", "Games", "Hello Neighbor"),
        Path(r"C:\GOG Games\Hello Neighbor"),
        Path(r"C:\XboxGames\Hello Neighbor\Content"),
    ]


# --------------------------------------------------------------------------
# Executable version (Windows only)
# --------------------------------------------------------------------------

def read_exe_version(path: Path) -> Optional[str]:
    """File version from the exe's version resource, e.g. '4.8.3.0'. None if unavailable."""
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    try:
        ver = ctypes.WinDLL("version")
    except OSError:
        return None
    ver.GetFileVersionInfoSizeW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
    ver.GetFileVersionInfoSizeW.restype = wintypes.DWORD
    ver.GetFileVersionInfoW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
    ver.GetFileVersionInfoW.restype = wintypes.BOOL
    ver.VerQueryValueW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR,
                                   ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.UINT)]
    ver.VerQueryValueW.restype = wintypes.BOOL

    size = ver.GetFileVersionInfoSizeW(str(path), None)
    if not size:
        return None
    buf = ctypes.create_string_buffer(size)
    if not ver.GetFileVersionInfoW(str(path), 0, size, buf):
        return None
    ptr, length = ctypes.c_void_p(), wintypes.UINT()
    if not ver.VerQueryValueW(buf, "\\", ctypes.byref(ptr), ctypes.byref(length)) or not length.value:
        return None

    class VS_FIXEDFILEINFO(ctypes.Structure):
        _fields_ = [(name, wintypes.DWORD) for name in (
            "dwSignature", "dwStrucVersion", "dwFileVersionMS", "dwFileVersionLS",
            "dwProductVersionMS", "dwProductVersionLS", "dwFileFlagsMask", "dwFileFlags",
            "dwFileOS", "dwFileType", "dwFileSubtype", "dwFileDateMS", "dwFileDateLS")]

    info = VS_FIXEDFILEINFO.from_address(ptr.value)
    ms, ls = info.dwFileVersionMS, info.dwFileVersionLS
    return f"{ms >> 16}.{ms & 0xFFFF}.{ls >> 16}.{ls & 0xFFFF}"


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------

def _path_key(p: Path) -> str:
    try:
        p = p.resolve()
    except OSError:
        pass
    return os.path.normcase(os.path.normpath(str(p)))


def _unique_dirs(paths: Iterable[Path]) -> list[Path]:
    out, seen = [], set()
    for p in paths:
        key = _path_key(p)
        if key not in seen and p.is_dir():
            seen.add(key)
            out.append(p)
    return out
