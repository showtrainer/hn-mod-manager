"""Files the engine skips because of their name ("Foo.pak.txt", "Foo.pak (1)"), and unfinished downloads."""
from __future__ import annotations

from ..fix_model import PHASE_REPAIR, Action, Step
from ..scanner import _MISNAMED
from . import _inside_mods, manual, new_issue

CODES = {"BAD_FILENAME", "INCOMPLETE_DOWNLOAD"}


def plan(mod, finding, ctx):
    if finding.code == "INCOMPLETE_DOWNLOAD":
        name = finding.path.name if finding.path else "A file"
        what = ("Let Steam finish downloading it; if it's stuck, unsubscribe and subscribe again."
                if mod.workshop_id else "Download the mod again and wait for the download to finish.")
        return manual(mod, finding, "Unfinished download", f"{name} never finished downloading. {what}")

    path = finding.path
    m = _MISNAMED.match(path.name) if path else None
    if finding.severity.value == "info" or m is None or m.group("ext").lower() != "pak":
        return None  # a misnamed .uplugin is renamed by the missing .uplugin rule
    clean = f"{m.group('stem')}.pak"
    src = ctx.after_place(mod, path)
    if not (_inside_mods(src, ctx) and _inside_mods(ctx.final_dir(mod), ctx)):
        return manual(mod, finding, ".pak has the wrong file name",
                      f"Rename {path.name} to {clean} (in {path.parent}).")
    issue = new_issue(mod, finding, ".pak has the wrong file name")
    issue.steps.append(Step(Action.RENAME, src=src, dst=ctx.expected_pak_path(mod, clean),
                            phase=PHASE_REPAIR, detail=f"the game only loads files ending in .pak"))
    return issue
