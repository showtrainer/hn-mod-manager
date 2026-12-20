"""Minimal parser for Valve's text KeyValues format (.vdf / .acf files).

Steam stores its library list (libraryfolders.vdf) and per-game install info
(appmanifest_<appid>.acf) in this format:

    "AppState"
    {
        "appid"       "521890"
        "installdir"  "Hello Neighbor"
    }

Only what Steam actually writes is supported: quoted or bare strings, nested
blocks, // comments, and backslash escapes. Platform tags like [$WIN32] are
skipped.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

_ESCAPES = {"\\": "\\", '"': '"', "n": "\n", "t": "\t", "r": "\r"}


class VdfError(ValueError):
    """Raised when a file is not valid KeyValues text."""


def loads(text: str) -> dict[str, Any]:
    tokens = _tokenize(text)
    result, pos = _parse_block(tokens, 0, top_level=True)
    return result


def load(path: str | Path) -> dict[str, Any]:
    with open(path, encoding="utf-8", errors="replace") as f:
        return loads(f.read())


def get_ci(d: dict[str, Any], key: str, default: Any = None) -> Any:
    """Case-insensitive lookup. Steam is not consistent about key case."""
    if key in d:
        return d[key]
    lowered = key.lower()
    for k, v in d.items():
        if k.lower() == lowered:
            return v
    return default


def _tokenize(text: str) -> list[tuple[str, str]]:
    tokens: list[tuple[str, str]] = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c.isspace():
            i += 1
        elif c == "/" and text.startswith("//", i):
            end = text.find("\n", i)
            i = n if end == -1 else end + 1
        elif c in "{}":
            tokens.append((c, c))
            i += 1
        elif c == '"':
            i += 1
            buf = []
            while i < n and text[i] != '"':
                if text[i] == "\\" and i + 1 < n:
                    buf.append(_ESCAPES.get(text[i + 1], "\\" + text[i + 1]))
                    i += 2
                else:
                    buf.append(text[i])
                    i += 1
            if i >= n:
                raise VdfError("unterminated quoted string")
            i += 1  # closing quote
            tokens.append(("str", "".join(buf)))
        else:
            start = i
            while i < n and not text[i].isspace() and text[i] not in '{}"':
                i += 1
            word = text[start:i]
            if not (word.startswith("[") and word.endswith("]")):  # skip [$WIN32] etc.
                tokens.append(("str", word))
    return tokens


def _parse_block(tokens, pos, top_level=False):
    result: dict[str, Any] = {}
    while pos < len(tokens):
        kind, value = tokens[pos]
        if kind == "}":
            if top_level:
                raise VdfError("unexpected '}'")
            return result, pos + 1
        if kind == "{":
            raise VdfError("block opened without a key")
        key = value
        pos += 1
        if pos >= len(tokens):
            raise VdfError(f"key {key!r} has no value")
        kind, value = tokens[pos]
        if kind == "{":
            result[key], pos = _parse_block(tokens, pos + 1)
        elif kind == "str":
            result[key] = value
            pos += 1
        else:
            raise VdfError(f"key {key!r} followed by '}}'")
    if not top_level:
        raise VdfError("missing '}'")
    return result, pos
