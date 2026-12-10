"""Failure drills: show, on the real system, what the tests prove.

'crash_after_create' lets Notion create one page, then stops the run before MigrateOS records Notion's
answer, exactly what a dropped connection or a killed process does at the worst moment. The page now
exists in Notion but MigrateOS never learned its id. Running again must find that page and adopt it, not
create a second one; Verify then confirms one page per Jira key.

Drills run only when a person asks for one on the Write screen, and the run's result says so.
"""
from __future__ import annotations

from typing import Any


class DrillCrash(Exception):
    """Raised on purpose by a drill. Nothing catches it, so the run stops like a real crash."""


class CrashAfterCreate:
    """Wraps a Notion client: the first page creation succeeds in Notion, then the run is cut off."""

    def __init__(self, notion: Any):
        self._notion = notion
        self.fired = False

    def __getattr__(self, name: str) -> Any:
        return getattr(self._notion, name)

    def create_page(self, data_source_id: str, properties: Any) -> str:
        page_id = self._notion.create_page(data_source_id, properties)
        if not self.fired:
            self.fired = True
            key = "".join(t.get("text", {}).get("content", "") for t in
                          (properties.get("Jira key") or {}).get("rich_text", []))
            raise DrillCrash(
                f"Drill: Notion created the page for {key or 'the first issue'}, then the run was cut off before "
                "MigrateOS recorded Notion's answer. Run again: it must find that page, not create a second one.")
        return page_id


DRILLS = {"crash_after_create": CrashAfterCreate}


def wrap(notion: Any, drill: str) -> Any:
    if drill not in DRILLS:
        raise ValueError(f"Unknown drill '{drill}'")
    return DRILLS[drill](notion)
