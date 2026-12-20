"""Compatibility problems only the user can resolve: wrong engine version, pak too new."""
from __future__ import annotations

from ..fix_model import PHASE_CLEANUP, Action, Step
from ..mod_model import Location
from . import manual, new_issue

CODES = {"ENGINE_MISMATCH", "ALSO_IN_MODS", "PAK_TOO_NEW"}


def plan(mod, finding, ctx):
    if finding.code == "ENGINE_MISMATCH":
        return manual(mod, finding, "Made for a different game version",
                      f"{finding.message} It may not load or may crash. Look for a version made for "
                      f"{ctx.engine_version()}.")
    if finding.code != "PAK_TOO_NEW":
        return None
    fix = manual(mod, finding, "Can't be loaded by this version of the game",
                 "This mod was made with a newer Unreal Engine than Hello Neighbor uses, so the game "
                 "can't read it. Check that it's really a Hello Neighbor 1 mod, or ask the author for a "
                 f"version made with the Hello Neighbor Mod Kit (engine {ctx.engine_version()}).")
    if mod.location != Location.MODS or mod.top_folder is None:
        return fix
    folder = mod.top_folder
    disable = new_issue(mod, finding, "Disable it", optional=True, steps=[
        Step(Action.DISABLE, src=folder, dst=ctx.disabled_dir / folder.name, phase=PHASE_CLEANUP,
             detail="it can't load anyway")])
    return [fix, disable]
