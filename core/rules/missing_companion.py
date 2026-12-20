"""A mod is missing half of itself: the .pak, the .uplugin, or a readable .uplugin.

Where possible the missing file is copied from another copy of the same mod (usually the
Workshop download). A .uplugin can also be generated, since it's a small JSON file with the
same fields in every Mod Kit mod. A missing .pak can't be made up: that needs the user.
"""
from __future__ import annotations

from ..fix_model import PHASE_CLEANUP, PHASE_PLACE, PHASE_REPAIR, Action, Issue, Step
from ..mod_model import Kind, Location, Severity
from ..scanner import EXPECTED_PAK_DIR
from . import _key, manual, new_issue, uplugin_template

CODES = {"MISSING_PAK", "MISSING_UPLUGIN", "PAK_LOOSE_IN_MODS", "UPLUGIN_LOOSE_IN_MODS",
         "BAD_UPLUGIN", "EMPTY_FOLDER"}

_SOURCE_ORDER = [Location.WORKSHOP, Location.MODS, Location.GAME_OTHER, Location.OUTSIDE]


def plan(mod, finding, ctx):
    handler = {
        "MISSING_PAK": _missing_pak,
        "MISSING_UPLUGIN": _missing_uplugin,
        "UPLUGIN_LOOSE_IN_MODS": _loose_uplugin,
        "BAD_UPLUGIN": _bad_uplugin,
        "EMPTY_FOLDER": _empty_folder,
    }.get(finding.code)
    return handler(mod, finding, ctx) if handler else None  # PAK_LOOSE_IN_MODS: via MISSING_UPLUGIN


# --------------------------------------------------------------------------

_UNFINISHED = ("WORKSHOP_INCOMPLETE", "INCOMPLETE_DOWNLOAD", "PAK_TOO_NEW")


def _pak_sources(mod, ctx):
    good = [m for m in ctx.same_mod_elsewhere(mod) if any(p.error is None for p in m.paks)
            and not any(m.has(c) for c in _UNFINISHED)]
    return sorted(good, key=lambda m: _SOURCE_ORDER.index(m.location))


def _uplugin_source(mod, ctx):
    good = [m for m in ctx.same_mod_elsewhere(mod) if m.plugin and not m.plugin.error]
    good.sort(key=lambda m: _SOURCE_ORDER.index(m.location))
    return good[0].plugin.path if good else None


def _add_uplugin_steps(issue: Issue, mod, name: str, dst_dir, ctx, *, replace=False):
    src = _uplugin_source(mod, ctx)
    dst = dst_dir / f"{name}.uplugin"
    misnamed = next((f.path for f in mod.findings if f.code == "BAD_FILENAME" and f.path
                     and ".uplugin" in f.path.name.lower()), None)
    if misnamed and mod.location == Location.MODS and not replace:
        issue.steps.append(Step(Action.RENAME, src=ctx.after_place(mod, misnamed), dst=dst,
                                phase=PHASE_REPAIR, detail=f"it was named {misnamed.name}"))
    elif src:
        issue.steps.append(Step(Action.COPY_FILE, src=src, dst=dst, replace=replace, phase=PHASE_REPAIR,
                                detail="copy the .uplugin from another copy of this mod"))
    else:
        issue.steps.append(Step(Action.CREATE_UPLUGIN, dst=dst, replace=replace, phase=PHASE_REPAIR,
                                data=uplugin_template(name, ctx.engine_version()),
                                detail="no copy to take it from; generate one"))
        issue.notes.append("The .uplugin will be generated; generated ones are not yet tested in game.")


def _missing_pak(mod, finding, ctx):
    if mod.plugin is None:
        return None
    name = mod.plugin.name
    sources = _pak_sources(mod, ctx)
    if sources:
        src_mod = sources[0]
        issue = new_issue(mod, finding, "Missing its .pak file")
        for pak in src_mod.paks:
            if pak.error is None:
                issue.steps.append(Step(Action.COPY_FILE, src=pak.path,
                                        dst=ctx.expected_pak_path(mod, pak.path.name), phase=PHASE_REPAIR,
                                        detail=f"copy from the {src_mod.location.value} copy"))
        return issue

    if mod.location == Location.WORKSHOP:
        return manual(mod, finding, "Workshop download is missing its .pak",
                      "In Steam, unsubscribe from this mod and subscribe again to download it fresh.")

    folder = mod.top_folder or mod.path
    fix = manual(mod, finding, "Missing its .pak file",
                 f"No copy of {name}.pak was found anywhere. Download the mod again.")
    disable = new_issue(mod, finding, "Disable it until it's fixed", optional=True, steps=[
        Step(Action.DISABLE, src=folder, dst=ctx.disabled_dir / folder.name, phase=PHASE_CLEANUP,
             detail="move it out of Mods so it doesn't clutter the mod list")])
    return [fix, disable]


def _missing_uplugin(mod, finding, ctx):
    if mod.kind != Kind.LOOSE_PAK or not mod.paks:
        return None
    if f"loose:{mod.key}" in ctx.done_groups:
        return None  # already planned together with a loose .uplugin of the same name
    pak = mod.paks[0]
    if pak.error:
        return None  # BAD_PAK covers it
    name = pak.info.plugin_names[0] if pak.info and pak.info.plugin_names else pak.path.stem
    issue = new_issue(mod, finding, "A .pak on its own, without its mod folder")

    in_place = mod.location == Location.MODS and mod.top_folder is not None
    if in_place:
        dst_dir = mod.top_folder  # keep the user's folder, just complete it
        if not ctx.claim(dst_dir, issue, allow_existing=dst_dir):
            return _give_up(issue, mod)
    else:
        dst_dir = ctx.install_dir_for(name)
        if not ctx.claim(dst_dir, issue):
            return _give_up(issue, mod)

    target = dst_dir / EXPECTED_PAK_DIR / pak.path.name
    if _key(target) != _key(pak.path):
        copy = mod.location in (Location.OUTSIDE, Location.WORKSHOP)
        issue.steps.append(Step(Action.COPY_FILE if copy else Action.MOVE_FILE, src=pak.path, dst=target,
                                phase=PHASE_PLACE, detail=f"put it in Mods\\{dst_dir.name}\\{EXPECTED_PAK_DIR}"))

    loose_up = _find_loose_uplugin(ctx, mod.key) if mod.location == Location.MODS else None
    if loose_up is not None:
        ctx.done_groups.add(f"loose:{mod.key}")
        issue.steps.append(Step(Action.MOVE_FILE, src=loose_up.plugin.path,
                                dst=dst_dir / loose_up.plugin.path.name, phase=PHASE_PLACE,
                                detail="its .uplugin was loose in Mods too"))
    else:
        _add_uplugin_steps(issue, mod, name, dst_dir, ctx)
    if not (pak.info and pak.info.plugin_names):
        issue.notes.append(f"Plugin name '{name}' was guessed from the file name.")
    return issue


def _loose_uplugin(mod, finding, ctx):
    if mod.plugin is None or f"loose:{mod.key}" in ctx.done_groups:
        return None
    ctx.done_groups.add(f"loose:{mod.key}")
    name = mod.plugin.name
    issue = new_issue(mod, finding, ".uplugin sitting directly in Mods")
    dst_dir = ctx.install_dir_for(name)
    if not ctx.claim(dst_dir, issue):
        return _give_up(issue, mod)
    issue.steps.append(Step(Action.MOVE_FILE, src=mod.plugin.path, dst=dst_dir / mod.plugin.path.name,
                            phase=PHASE_PLACE, detail=f"give it its own folder, Mods\\{dst_dir.name}"))
    loose_pak = next((m for m in ctx.scan.mods if m.kind == Kind.LOOSE_PAK and m.key == mod.key
                      and m.location == Location.MODS and m.top_folder is None), None)
    if loose_pak:
        issue.steps.append(Step(Action.MOVE_FILE, src=loose_pak.path,
                                dst=dst_dir / EXPECTED_PAK_DIR / loose_pak.path.name, phase=PHASE_PLACE,
                                detail="its .pak was loose in Mods too"))
    else:
        sources = _pak_sources(mod, ctx)
        if sources:
            for pak in sources[0].paks:
                if pak.error is None:
                    issue.steps.append(Step(Action.COPY_FILE, src=pak.path,
                                            dst=dst_dir / EXPECTED_PAK_DIR / pak.path.name,
                                            phase=PHASE_REPAIR, detail="copy the .pak from another copy"))
        else:
            issue.notes.append("No .pak was found for it; it will still be broken. Download it again.")
    return issue


def _bad_uplugin(mod, finding, ctx):
    if mod.plugin is None:
        return None
    issue = new_issue(mod, finding, "The .uplugin file is damaged")
    _add_uplugin_steps(issue, mod, mod.plugin.name, ctx.final_dir(mod), ctx, replace=True)
    return issue


def _empty_folder(mod, finding, ctx):
    if mod.location == Location.WORKSHOP:
        return manual(mod, finding, "Workshop download is empty",
                      "In Steam, unsubscribe from this mod and subscribe again.")
    if mod.location != Location.MODS:
        return None
    return new_issue(mod, finding, "Empty folder in Mods", optional=True, steps=[
        Step(Action.REMOVE, src=mod.path, phase=PHASE_CLEANUP, detail="nothing in it")])


def _find_loose_uplugin(ctx, key):
    return next((m for m in ctx.scan.mods if m.has("UPLUGIN_LOOSE_IN_MODS") and m.key == key), None)


def _give_up(issue, mod):
    issue.automatic = False
    issue.steps.append(Step(Action.MANUAL, src=mod.path, detail="Install it by hand; see notes."))
    return issue
