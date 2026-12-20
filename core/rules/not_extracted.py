"""Archive (.zip/.rar/.7z) that was never extracted -> extract each mod inside into Mods\\<Plugin>."""
from __future__ import annotations

from pathlib import PurePosixPath

from ..fix_model import PHASE_CLEANUP, PHASE_PLACE, PHASE_REPAIR, Action, Step
from ..mod_model import Location
from ..scanner import EXPECTED_PAK_DIR
from . import manual, new_issue, uplugin_template

CODES = {"NOT_EXTRACTED", "ARCHIVE_UNREADABLE", "MULTIPLE_MODS_IN_ARCHIVE"}
_EXPECTED = PurePosixPath(*EXPECTED_PAK_DIR.parts)


def plan(mod, finding, ctx):
    if finding.code != "NOT_EXTRACTED":
        return None  # the other codes are covered by the NOT_EXTRACTED issue
    title = "Archive was never extracted"
    members = [m.replace("\\", "/") for m in mod.archive_members]
    if not members:
        return manual(mod, finding, title,
                      "Extract it yourself (it may need 7-Zip or a password), then scan again.")

    issue = new_issue(mod, finding, title)
    uplugins = sorted(m for m in members if m.lower().endswith(".uplugin"))
    paks = [m for m in members if m.lower().endswith(".pak")]
    roots = sorted({str(PurePosixPath(u).parent) for u in uplugins}, key=len, reverse=True)

    def owner(pak: str):
        for r in roots:
            if r == "." or pak.startswith(r + "/"):
                return r
        return None

    for u in uplugins:
        root = str(PurePosixPath(u).parent)
        name = PurePosixPath(u).stem
        dst = ctx.install_dir_for(name)
        if not ctx.claim(dst, issue):
            continue
        issue.steps.append(Step(Action.EXTRACT, src=mod.path, dst=dst, member="" if root == "." else root,
                                phase=PHASE_PLACE, detail=f"extract {name} into Mods"))
        mine = [p for p in paks if owner(p) == root]
        if not mine:
            issue.notes.append(f"{name}: the archive has no .pak for it, so it will still be broken.")
        for p in mine:
            rel = PurePosixPath(p) if root == "." else PurePosixPath(p).relative_to(root)
            if rel.parent != _EXPECTED:
                issue.steps.append(Step(Action.MOVE_FILE, src=dst.joinpath(*rel.parts),
                                        dst=dst / EXPECTED_PAK_DIR / rel.name, phase=PHASE_REPAIR,
                                        detail="put the .pak where the game looks for it"))

    for p in paks:
        if owner(p) is not None:
            continue
        name = PurePosixPath(p).stem  # can't read the pak's index without extracting it
        dst = ctx.install_dir_for(name)
        if not ctx.claim(dst, issue):
            continue
        issue.steps.append(Step(Action.EXTRACT, src=mod.path, dst=dst / EXPECTED_PAK_DIR, member=p,
                                phase=PHASE_PLACE, detail=f"extract {PurePosixPath(p).name}"))
        issue.steps.append(Step(Action.CREATE_UPLUGIN, dst=dst / f"{name}.uplugin",
                                data=uplugin_template(name, ctx.engine_version()), phase=PHASE_REPAIR,
                                detail="the archive has no .uplugin; make one"))
        issue.notes.append(f"{name}: no .uplugin in the archive, so one will be generated "
                           "(not yet tested in game).")

    if not any(s.action == Action.EXTRACT for s in issue.steps):
        issue.automatic = False
        issue.steps.append(Step(Action.MANUAL, src=mod.path, detail="Nothing could be planned; see notes."))
        return issue

    if mod.location == Location.MODS:
        issue.steps.append(Step(Action.REMOVE, src=mod.path, phase=PHASE_CLEANUP,
                                detail="the archive isn't needed in Mods once extracted"))
    return issue
