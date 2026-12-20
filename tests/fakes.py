"""Helpers that build fake game folders, mods and .pak files for tests."""
import hashlib
import json
import struct
from pathlib import Path

from core.pak import PAK_MAGIC


def fstring(s: str) -> bytes:
    b = s.encode("utf-8") + b"\0"
    return struct.pack("<i", len(b)) + b


def make_pak(path: Path, files=(), mount="../../../", version=5, plugin=None) -> Path:
    """Write a minimal valid v5 pak whose index lists `files` (paths below the mount point).

    files may be a dict {path: content tag}: files with different tags get different SHA-1s
    in the index (that's how mods that change the same game file differently are told apart).
    plugin="Foo" adds HelloNeighbor/Mods/Foo/Content/Thing.uasset to the file list.
    """
    tags = dict(files) if isinstance(files, dict) else {f: "" for f in files}
    if plugin:
        tags[f"HelloNeighbor/Mods/{plugin}/Content/Thing.uasset"] = ""
    data = b"\0" * 64  # pretend file data
    index = fstring(mount) + struct.pack("<i", len(tags))
    for name, tag in tags.items():
        index += fstring(name)
        sha1 = hashlib.sha1(tag.encode()).digest() if tag else b"\0" * 20
        index += struct.pack("<qqqi", 0, 1, 1, 0) + sha1  # offset,size,usize,compression,sha1
        index += b"\0" + struct.pack("<I", 0)  # encrypted, block size
    footer = b"\0" + struct.pack("<Iiqq", PAK_MAGIC, version, len(data), len(index)) + b"\0" * 20
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data + index + footer)
    return path


def make_uplugin(path: Path, friendly=None, engine="4.20.0", version="1.0", author="tester") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "FileVersion": 3, "VersionName": version, "FriendlyName": friendly or path.stem,
        "CreatedBy": author, "EngineVersion": engine, "CanContainContent": True,
    }, indent="\t"), encoding="utf-8")
    return path


def make_mod_folder(folder: Path, plugin: str, *, pak=True, uplugin=True, files=(), pak_version=5,
                    **kw) -> Path:
    """A correctly laid out mod: <folder>/<plugin>.uplugin + Content/Paks/WindowsNoEditor/<plugin>.pak"""
    if uplugin:
        make_uplugin(folder / f"{plugin}.uplugin", **kw)
    if pak:
        make_pak(folder / "Content" / "Paks" / "WindowsNoEditor" / f"{plugin}.pak", files=files,
                 plugin=plugin, version=pak_version)
    return folder


def make_game(root: Path) -> Path:
    (root / "HelloNeighbor" / "Content").mkdir(parents=True)
    (root / "HelloNeighbor" / "Mods").mkdir(parents=True)
    (root / "HelloNeighbor.exe").write_bytes(b"")
    # browser paks that must never be reported as mods
    make_pak(root / "Engine" / "Binaries" / "ThirdParty" / "CEF3" / "Win64" / "Resources" / "cef.pak")
    return root
