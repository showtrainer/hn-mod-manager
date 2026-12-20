"""Mod folder that isn't in Mods (Workshop download, Downloads, elsewhere in the game) -> put it there.

Confirmed on the dev PC: the game only loads mods from HelloNeighbor\\Mods, not from the
Workshop folder. Copies are used for Workshop and outside folders (leave the user's and
Steam's files alone); a mod misplaced inside the game folder is moved.
"""
from __future__ import annotations

from ..fix_model import PHASE_PLACE, Action, Step
from ..mod_model import Kind, Location
from . import new_issue

CODES = {"WORKSHOP_NOT_IN_MODS", "NOT_IN_MODS"}


def plan(mod, finding, ctx):
    if mod.kind != Kind.FOLDER or mod.plugin is None:
        return None  # loose paks are handled by missing_companion
    move = mod.location == Location.GAME_OTHER
    title = {
        Location.WORKSHOP: "Downloaded from the Workshop but not copied into Mods",
        Location.GAME_OTHER: "In the wrong place inside the game folder",
        Location.OUTSIDE: "Not installed",
    }.get(mod.location, "Not in the Mods folder")
    issue = new_issue(mod, finding, title)
    dst = ctx.install_dir_for(mod.plugin.name)
    if not ctx.claim(dst, issue):
        issue.steps.append(Step(Action.MANUAL, src=mod.path, detail="Install it by hand; see notes."))
        return issue
    issue.steps.append(Step(Action.MOVE_FOLDER if move else Action.COPY_FOLDER, src=mod.path, dst=dst,
                            phase=PHASE_PLACE, detail=f"install as Mods\\{dst.name}"))
    ctx.final_dirs[id(mod)] = dst
    return issue
