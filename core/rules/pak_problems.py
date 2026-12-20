"""Problems with a mod's .pak: wrong subfolder, damaged, built for another plugin name, not HN."""
from __future__ import annotations

from ..fix_model import PHASE_REPAIR, Action, Step
from ..mod_model import Kind, Location
from ..scanner import EXPECTED_PAK_DIR
from . import _key, manual, new_issue

CODES = {"PAK_MISPLACED", "BAD_PAK", "PLUGIN_NAME_MISMATCH", "NOT_HN_PAK",
         "PAK_INDEX_UNREADABLE", "MULTIPLE_PAKS"}


def plan(mod, finding, ctx):
    handler = {
        "PAK_MISPLACED": _misplaced,
        "BAD_PAK": _bad_pak,
        "PLUGIN_NAME_MISMATCH": _name_mismatch,
        "NOT_HN_PAK": _not_hn,
    }.get(finding.code)
    return handler(mod, finding, ctx) if handler else None


def _misplaced(mod, finding, ctx):
    group = f"misplaced:{id(mod)}"  # one finding per pak; plan them all once
    if mod.kind != Kind.FOLDER or group in ctx.done_groups:
        return None
    ctx.done_groups.add(group)
    issue = new_issue(mod, finding, ".pak is not where the game looks for it")
    for pak in mod.paks:
        if pak.path.parent == mod.path / EXPECTED_PAK_DIR:
            continue
        src = ctx.after_place(mod, pak.path)
        dst = ctx.expected_pak_path(mod, pak.path.name)
        if _key(src) != _key(dst):
            issue.steps.append(Step(Action.MOVE_FILE, src=src, dst=dst, phase=PHASE_REPAIR,
                                    detail=f"move into {EXPECTED_PAK_DIR}"))
    return issue if issue.steps else None


def _bad_pak(mod, finding, ctx):
    bad = [p for p in mod.paks if p.error]
    if not bad or mod.has("WORKSHOP_INCOMPLETE"):
        return None  # the Workshop rule already says "let Steam finish the download"
    group = f"badpak:{id(mod)}"
    if group in ctx.done_groups:
        return None
    ctx.done_groups.add(group)
    issue = new_issue(mod, finding, ".pak file is damaged or only partly downloaded")
    for pak in bad:
        source = next((p for m in ctx.same_mod_elsewhere(mod) for p in m.paks
                       if p.error is None and p.path.name.lower() == pak.path.name.lower()), None)
        if source:
            dst = (ctx.after_place(mod, pak.path) if mod.kind == Kind.FOLDER else pak.path)
            issue.steps.append(Step(Action.COPY_FILE, src=source.path, dst=dst, replace=True,
                                    phase=PHASE_REPAIR, detail="replace with a good copy"))
        else:
            what = ("In Steam, unsubscribe from this mod and subscribe again."
                    if mod.location == Location.WORKSHOP else "Download the mod again.")
            issue.automatic = False
            issue.steps.append(Step(Action.MANUAL, src=pak.path, detail=f"{pak.path.name}: {what}"))
    return issue


def _name_mismatch(mod, finding, ctx):
    if mod.plugin is None or len(mod.paks) != 1 or not mod.paks[0].info:
        return None
    expected = mod.paks[0].info.plugin_names[0]
    issue = new_issue(mod, finding, f".uplugin name doesn't match the .pak (expects '{expected}')")
    issue.steps.append(Step(Action.RENAME, src=ctx.after_place(mod, mod.plugin.path),
                            dst=ctx.final_dir(mod) / f"{expected}.uplugin", phase=PHASE_REPAIR,
                            detail="the pak's files live under this plugin name"))
    return issue


def _not_hn(mod, finding, ctx):
    return manual(mod, finding, "Doesn't look like a Hello Neighbor mod",
                  "This .pak has no Hello Neighbor files. If it's from another game, remove it.")
