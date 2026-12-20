"""Mod folder nested too deep (Mods\\Foxy\\Foxy\\Foxy.uplugin) or several mods in one folder
-> move each plugin folder up to Mods\\<Plugin>.

Every working mod on the dev PC has its .uplugin directly in Mods\\<Folder>\\, so flattening
matches the known-good layout (whether the game tolerates nesting is not tested).
"""
from __future__ import annotations

from ..fix_model import PHASE_CLEANUP, PHASE_PLACE, Action, Step
from ..mod_model import Location
from . import _key, new_issue

CODES = {"NESTED_FOLDER", "MULTIPLE_MODS_IN_FOLDER"}


def plan(mod, finding, ctx):
    if finding.code != "NESTED_FOLDER" or mod.location != Location.MODS or mod.plugin is None:
        return None  # Workshop items are copied flat by wrong_folder; MULTIPLE_* is covered here
    top = mod.top_folder
    issue = new_issue(mod, finding, "Mod folder is nested too deep")
    dst = ctx.install_dir_for(mod.plugin.name)
    if not ctx.claim(dst, issue, allow_existing=top):
        issue.steps.append(Step(Action.MANUAL, src=mod.path, detail="Move the folder up by hand; see notes."))
        return issue
    flatten = _key(dst) == _key(top)
    issue.steps.append(Step(Action.MOVE_FOLDER, src=mod.path, dst=dst, phase=PHASE_PLACE,
                            detail=("flatten: the folder's contents replace its parent"
                                    if flatten else f"move up to Mods\\{dst.name}")))
    ctx.final_dirs[id(mod)] = dst

    # Once every mod in the top folder is moved out, what's left there (readmes etc.) is clutter.
    siblings = [m for m in ctx.scan.mods if m.top_folder is not None and _key(m.top_folder) == _key(top)]
    all_moving = all(id(m) in ctx.final_dirs for m in siblings)
    any_into_top = any(_key(ctx.final_dirs[id(m)]) == _key(top) for m in siblings if id(m) in ctx.final_dirs)
    if all_moving and not any_into_top and top.name not in ctx.done_groups:
        ctx.done_groups.add(top.name)
        issue.steps.append(Step(Action.REMOVE, src=top, phase=PHASE_CLEANUP,
                                detail="leftover folder after moving the mod(s) out"))
    return issue
