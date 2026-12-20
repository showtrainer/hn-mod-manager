"""Workshop items Steam hasn't (fully) downloaded. Only Steam can fetch them, so these need the user."""
from __future__ import annotations

from . import manual

CODES = {"WORKSHOP_NOT_DOWNLOADED", "WORKSHOP_INCOMPLETE", "WORKSHOP_UPDATE_PENDING"}

_RESUBSCRIBE = ("If nothing happens, open the mod's Workshop page, click Unsubscribe, then Subscribe "
                "again.")


def plan(mod, finding, ctx):
    if finding.code == "WORKSHOP_NOT_DOWNLOADED":
        return manual(mod, finding, "Subscribed, but not downloaded",
                      f"Start Steam and let it download your Workshop items (Steam > Downloads). "
                      f"{_RESUBSCRIBE} Then run Fix again to copy it into Mods.")
    if finding.code == "WORKSHOP_INCOMPLETE":
        return manual(mod, finding, "Workshop download is incomplete",
                      f"Start Steam and let it finish the download. {_RESUBSCRIBE}")
    return manual(mod, finding, "An update is waiting in Steam",
                  "Start Steam so it downloads the update, then run Fix again to copy the new "
                  "version into Mods.")
