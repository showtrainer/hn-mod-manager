"""Two enabled mods change the same gameplay files in different ways. Only the user can pick."""
from __future__ import annotations

from . import _key, manual

CODES = {"CONFLICT"}


def plan(mod, finding, ctx):
    other = next((m for m in ctx.scan.mods if finding.path and _key(m.path) == _key(finding.path)), None)
    if other is None:
        return None
    group = "conflict:" + "|".join(sorted((_key(mod.path), _key(other.path))))
    if group in ctx.done_groups:
        return None  # one issue per pair
    ctx.done_groups.add(group)
    issue = manual(mod, finding, f"Clashes with {other.name}",
                   f"Decide which of the two you want to play. Select the other one and click "
                   f"Disable; you can Enable it again any time.")
    issue.notes.append(finding.message)
    return issue
