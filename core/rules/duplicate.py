"""Same mod installed twice, or the Mods copy is older than the Workshop download."""
from __future__ import annotations

from ..fix_model import PHASE_CLEANUP, PHASE_PLACE, Action, Step
from ..mod_model import Location, Severity
from . import new_issue

CODES = {"DUPLICATE", "MODS_COPY_OUTDATED"}


def plan(mod, finding, ctx):
    if finding.code == "DUPLICATE":
        return _duplicate(mod, finding, ctx)
    return _outdated(mod, finding, ctx)


def _duplicate(mod, finding, ctx):
    group = f"dup:{mod.key}"
    if group in ctx.done_groups:
        return None
    ctx.done_groups.add(group)
    copies = [m for m in ctx.scan.mods if m.location == Location.MODS and m.key == mod.key and m.plugin]

    def score(m):
        broken = any(f.severity == Severity.ERROR for f in m.findings)
        folder = m.top_folder or m.path
        newest = max((p.path.stat().st_mtime for p in m.paks if p.path.exists()), default=0)
        return (broken, folder.name.lower() != m.plugin.name.lower(), -newest)

    copies.sort(key=score)
    keep, extra = copies[0], copies[1:]
    issue = new_issue(keep, finding, f"Installed {len(copies)} times")
    issue.notes.append(f"Keeping {(keep.top_folder or keep.path).name}.")
    for m in extra:
        folder = m.top_folder or m.path
        issue.steps.append(Step(Action.DISABLE, src=folder, dst=ctx.disabled_dir / folder.name,
                                phase=PHASE_CLEANUP, detail="extra copy"))
    return issue


def _outdated(mod, finding, ctx):
    newer = next((m for m in ctx.same_mod_elsewhere(mod) if m.location == Location.WORKSHOP), None)
    if newer is None:
        return None
    folder = mod.top_folder or mod.path
    issue = new_issue(mod, finding, "Older than the Workshop download")
    issue.steps.append(Step(Action.COPY_FOLDER, src=newer.path, dst=folder, replace=True, phase=PHASE_PLACE,
                            detail="update from the Workshop (the old copy is backed up)"))
    return issue
