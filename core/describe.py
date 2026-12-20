"""Plain-English text for steps, paths and mods, shared by the CLI and the window."""
from __future__ import annotations

from pathlib import Path
from typing import Callable, Optional

from .fix_model import Action, Step
from .mod_model import DISABLED_DIR_NAME, Location, Mod

Shortener = Callable[[Optional[Path]], str]


def shortener(result) -> Shortener:
    """Make paths readable: Mods\\..., Workshop\\..., <Game>\\..., ~\\..."""
    game = result.game
    bases = [(game.mods_dir, "Mods")]
    bases += [(p, "Workshop") for loc, p in result.scanned if loc == Location.WORKSHOP]
    bases += [(game.mods_dir.parent / DISABLED_DIR_NAME, DISABLED_DIR_NAME),
              (game.root, "<Game>"), (Path.home(), "~")]

    def short(p: Optional[Path]) -> str:
        if p is None:
            return "?"
        for base, label in bases:
            try:
                rel = Path(p).relative_to(base)
            except ValueError:
                continue
            return label if str(rel) == "." else f"{label}\\{rel}"
        return str(p)
    return short


def describe_step(step: Step, short: Shortener) -> str:
    a = step.action
    if a == Action.MANUAL:
        return f"YOU: {step.detail}"
    if a == Action.STEAM_VALIDATE:
        return f"Steam: {step.detail}"
    if a == Action.EXTRACT:
        what = f"{short(step.src)} : {step.member}" if step.member else short(step.src)
        text = f"extract  {what}  ->  {short(step.dst)}"
    elif a == Action.REMOVE:
        text = f"remove (to backup)  {short(step.src)}"
    elif a == Action.CREATE_UPLUGIN:
        text = f"create  {short(step.dst)}"
    elif step.src and step.dst:
        text = f"{a.value}  {short(step.src)}  ->  {short(step.dst)}"
    else:
        text = f"{a.value}  {short(step.src or step.dst)}"
    if step.replace:
        text += "  (backs up the old one)"
    return text + (f"   [{step.detail}]" if step.detail else "")


_USER_FOLDERS = ("Downloads", "Desktop", "Documents", "OneDrive")


def where_label(mod: Mod) -> str:
    """Short 'source' column text: Mods, Workshop 123, Downloads, Desktop, game folder, Disabled."""
    if mod.location == Location.MODS:
        return "Mods"
    if mod.location == Location.DISABLED:
        return "Disabled"
    if mod.location == Location.WORKSHOP:
        return f"Workshop {mod.workshop_id}" if mod.workshop_id else "Workshop"
    if mod.location == Location.GAME_OTHER:
        return "Game folder (wrong place)"
    try:
        rel = Path(mod.path).relative_to(Path.home())
        if rel.parts and rel.parts[0] in _USER_FOLDERS:
            return rel.parts[0]
    except ValueError:
        pass
    return str(Path(mod.path).parent)


def size_text(n: int) -> str:
    if n <= 0:
        return ""
    if n < 1_048_576:
        return f"{n / 1024:.0f} KB"
    if n < 1_073_741_824:
        return f"{n / 1_048_576:.1f} MB"
    return f"{n / 1_073_741_824:.2f} GB"
