"""Read the file index of an Unreal Engine 4 .pak file (no extraction).

Hello Neighbor runs on UE 4.20, whose paks are version 5. The layout is:

    [file data ...][index][footer]
    footer (last 44 bytes, plus 1 byte before it for v4+):
        bEncryptedIndex u8 (v4+) | magic u32 | version i32 | index_offset i64 | index_size i64 | sha1[20]
    index:
        mount_point FString | entry_count i32 | entries...
    entry:
        filename FString | offset i64 | size i64 | uncompressed i64 | compression i32
        | timestamp i64 (v1 only) | sha1[20]
        | (if compressed and v3+) block_count i32 + blocks (2 x i64 each)
        | (v3+) encrypted u8 | block_size u32

Only reading is needed, so newer index formats (v10+, UE 4.25+) report
just the version. All mod paks seen on the dev PC are v5.
"""
from __future__ import annotations

import collections
import os
import re
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

PAK_MAGIC = 0x5A6F12E1
_MAGIC_BYTES = struct.pack("<I", PAK_MAGIC)
_TAIL_BYTES = 512  # footer is < 250 bytes in every version
_MAX_INDEX = 64 * 1024 * 1024
_MODS_PATH = re.compile(r"^HelloNeighbor/Mods/([^/]+)/", re.IGNORECASE)


class PakError(ValueError):
    pass


@dataclass
class PakInfo:
    version: int
    mount_point: str = ""
    files: list[str] = field(default_factory=list)  # e.g. "HelloNeighbor/Mods/Foo/Content/Bar.uasset"
    encrypted_index: bool = False
    index_error: Optional[str] = None  # footer was fine but the index couldn't be listed
    hashes: dict[str, str] = field(default_factory=dict)  # file -> SHA-1 of its stored data (hex)

    @property
    def is_hello_neighbor(self) -> bool:
        if self.files:
            return any(f.lower().startswith("helloneighbor/") for f in self.files)
        return "helloneighbor" in self.mount_point.lower()

    @property
    def plugin_names(self) -> list[str]:
        """Plugin folders the pak puts files in (HelloNeighbor/Mods/<name>/), most files first."""
        counts = collections.Counter()
        for f in self.files:
            m = _MODS_PATH.match(f)
            if m:
                counts[m.group(1)] += 1
        return [name for name, _ in counts.most_common()]

    @property
    def base_overrides(self) -> list[str]:
        """Files that replace base-game or engine assets (possible conflicts between mods)."""
        return [f for f in self.files if not _MODS_PATH.match(f)]


def read_pak(path: str | Path) -> PakInfo:
    """Parse footer and index. Raises PakError if the file isn't a readable pak."""
    path = Path(path)
    size = path.stat().st_size
    with open(path, "rb") as f:
        f.seek(max(0, size - _TAIL_BYTES))
        tail = f.read()
        i = tail.rfind(_MAGIC_BYTES)
        if i < 0 or i + 24 > len(tail):
            raise PakError("not a .pak file, or the download is incomplete (no pak footer)")
        version, index_offset, index_size = struct.unpack_from("<iqq", tail, i + 4)
        if not 1 <= version <= 20:
            raise PakError(f"unknown pak version {version}")
        encrypted = version >= 4 and i > 0 and tail[i - 1] == 1
        info = PakInfo(version=version, encrypted_index=encrypted)
        if index_offset < 0 or index_size <= 0 or index_offset + index_size > size:
            raise PakError("pak index points outside the file (truncated or corrupt)")
        if encrypted:
            info.index_error = "index is encrypted"
            return info
        if index_size > _MAX_INDEX:
            info.index_error = "index too large to read"
            return info
        f.seek(index_offset)
        index = f.read(index_size)

    try:
        _parse_index(index, info)
    except (struct.error, UnicodeDecodeError, PakError) as e:
        info.index_error = f"could not read file list: {e}"
    return info


def _parse_index(data: bytes, info: PakInfo) -> None:
    pos = 0

    def fstring() -> str:
        nonlocal pos
        (n,) = struct.unpack_from("<i", data, pos)
        pos += 4
        if n == 0:
            return ""
        if abs(n) > 4096:
            raise PakError("bad string length")
        if n > 0:
            s = data[pos:pos + n].rstrip(b"\0").decode("utf-8", "replace")
            pos += n
        else:
            s = data[pos:pos - 2 * n].decode("utf-16-le").rstrip("\0")
            pos += -2 * n
        return s

    info.mount_point = fstring()
    if info.version >= 10:
        info.index_error = f"pak v{info.version} file list not supported"
        return
    (count,) = struct.unpack_from("<i", data, pos)
    pos += 4
    if count < 0 or count > 1_000_000:
        raise PakError("bad entry count")
    prefix = _clean_mount(info.mount_point)
    for _ in range(count):
        name = fstring()
        _, _, _, compression = struct.unpack_from("<qqqi", data, pos)
        pos += 28
        if info.version == 1:
            pos += 8  # timestamp
        sha1 = data[pos:pos + 20].hex()
        pos += 20
        if info.version >= 3:
            if compression != 0:
                (blocks,) = struct.unpack_from("<i", data, pos)
                pos += 4 + 16 * blocks
            pos += 5  # encrypted flag + block size
        info.files.append(prefix + name)
        info.hashes[prefix + name] = sha1
    if pos > len(data):
        raise PakError("index ended early")


def _clean_mount(mount: str) -> str:
    m = mount.replace("\\", "/")
    while m.startswith("../"):
        m = m[3:]
    m = m.lstrip("/")
    if m and not m.endswith("/"):
        m += "/"
    return m


def file_size(path: Path) -> int:
    try:
        return os.path.getsize(path)
    except OSError:
        return 0
