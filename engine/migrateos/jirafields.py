"""Which Jira fields hold data people entered, and which Jira (or an app) calculates for itself.

Shared by Scan (calculated fields are left out of an issue's fingerprint, because some change on
every read, e.g. the Development field embeds a Java object address) and by the plan rules
(calculated fields are not moved, and the ledger says why). Keyed on Jira's type system, so it
works on any Jira site.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

# System fields Jira computes or uses for itself. Skipped, and recorded in the ledger as predicted.
INTERNAL_SYSTEM = {
    "project": "Every issue is in this project; the Notion database stands for it",
    "votes": "Vote counter kept by Jira",
    "watches": "Watcher list kept by Jira",
    "progress": "Calculated by Jira from time tracking",
    "aggregateprogress": "Calculated by Jira from sub-tasks",
    "aggregatetimeoriginalestimate": "Total calculated by Jira from sub-tasks",
    "aggregatetimeestimate": "Total calculated by Jira from sub-tasks",
    "aggregatetimespent": "Total calculated by Jira from sub-tasks",
    "timetracking": "Same values as the estimate and time-spent fields, which are moved",
    "workratio": "Calculated by Jira from time tracking",
    "worklog": "Work log entries are not moved in MVP 1",
    "subtasks": "The reverse of Parent, which is moved",
    "lastViewed": "When the scanning account last viewed the issue",
    "statuscategorychangedate": "Kept by Jira for its own reports",
    "archivedby": "Archive bookkeeping kept by Jira",
    "archiveddate": "Archive bookkeeping kept by Jira",
    "issuerestriction": "Access rules are not moved; Notion's API cannot set them",
    "thumbnail": "Display image kept by Jira",
}

# Custom field plugins whose values Jira or an app calculates. Skipped, recorded as predicted.
INTERNAL_CUSTOM = {
    "com.pyxis.greenhopper.jira:gh-lexo-rank": "Board ordering used by Jira only",
    "com.pyxis.greenhopper.jira:gh-global-rank": "Board ordering used by Jira only",
    "com.pyxis.greenhopper.jira:gh-epic-color": "Display colour used by Jira only",
    "com.atlassian.jira.plugins.jira-development-integration-plugin:devsummary":
        "Summary of linked code, recalculated by Jira",
    "com.atlassian.servicedesk:sd-sla-field": "SLA timer calculated by Jira Service Management",
    "com.atlassian.servicedesk.approvals-plugin:sd-approvals": "Approval records are not moved in MVP 1",
    "com.atlassian.servicedesk.incident-management-plugin:sd-incidents-link": "Incident links kept by Jira",
}
INTERNAL_CUSTOM_PREFIX = {  # whole app families that only calculate values from other data
    "com.atlassian.jira.ext.charting:": "Calculated by Jira's charting add-on from the issue's history",
    "com.atlassian.jira.toolkit:": "Calculated by Jira from other data (comments, updates)",
    "com.onresolve.jira.groovy.groovyrunner:": "Calculated by a ScriptRunner script when shown; not stored data",
    "com.fca.jira.plugins.workflowToolbox.workflow-toolbox:calculated": "Calculated by Workflow Toolbox",
}



def calculated_reason(schema: Dict[str, Any]) -> Optional[str]:
    """Why a field is Jira's own bookkeeping or a calculated value; None if people enter it."""
    system = schema.get("system")
    key = schema.get("custom") or ""
    if system in INTERNAL_SYSTEM:
        return INTERNAL_SYSTEM[system]
    if key in INTERNAL_CUSTOM:
        return INTERNAL_CUSTOM[key]
    for prefix, reason in INTERNAL_CUSTOM_PREFIX.items():
        if key.startswith(prefix):
            return reason
    return None
