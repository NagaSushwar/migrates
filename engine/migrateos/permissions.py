"""Who may see what: Jira restrictions found in the snapshot, before anything is written.

Jira restricts at two levels a migration must respect:
  * a comment can be visible only to a project role or a group ("Developers", "jira-internal");
  * an issue can carry a security level ("Internal only"), hiding the whole issue and everything on it.

Notion cannot reproduce either exactly. Access is set per page and teamspace, never per comment, and
Notion's API cannot change access at all (only people can, in Notion). So every restriction becomes a
decision a person makes, with three options:
  leave_out       not moved; the ledger lists each item as left out by decision
  restricted_area moved into a separate 'Restricted' page that a workspace admin locks in Notion first;
                  MigrateOS holds that content back until the person confirms the page is locked
  move_normally   moved with everything else (the person accepts the wider access)

An anonymous scan never sees restricted items at all, so 'no restrictions found' would be a false
comfort: the scan account is reported first.
"""
from __future__ import annotations

from collections import defaultdict
from typing import Any, Dict, List, Optional

from .profile import value_texts

OPTIONS = [
    {"id": "restricted_area", "label": "Move to a locked Restricted page",
     "effect": "Written to a separate page that an admin locks in Notion first; held back until you confirm it is locked."},
    {"id": "leave_out", "label": "Leave out",
     "effect": "Not moved. Each item is listed in the ledger as left out by this decision."},
    {"id": "move_normally", "label": "Move with everything else",
     "effect": "Visible to everyone who can see the migrated database. Choose only if that access is acceptable."},
]
LOCK_FINDING = "permissions.restricted_area_locked"


def comment_restrictions(issues: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """'role:Developers' -> {comments: n, issues: [keys]}"""
    out: Dict[str, Dict[str, Any]] = defaultdict(lambda: {"comments": 0, "issues": []})
    for i in issues:
        for c in (i["fields"].get("comment") or {}).get("comments", []):
            v = c.get("visibility")
            if v:
                tag = f"{v.get('type', 'role')}:{v.get('value') or v.get('identifier') or '?'}"
                out[tag]["comments"] += 1
                if i["key"] not in out[tag]["issues"]:
                    out[tag]["issues"].append(i["key"])
    return dict(out)


def issue_restrictions(issues: List[Dict[str, Any]]) -> Dict[str, List[str]]:
    """'Internal only' -> [keys]"""
    out: Dict[str, List[str]] = defaultdict(list)
    for i in issues:
        level = value_texts(i["fields"].get("security"))
        if level:
            out[level[0]].append(i["key"])
    return dict(out)


def comment_tag(c: Dict[str, Any]) -> Optional[str]:
    v = c.get("visibility")
    return f"{v.get('type', 'role')}:{v.get('value') or v.get('identifier') or '?'}" if v else None


def issue_level(issue: Dict[str, Any]) -> Optional[str]:
    level = value_texts(issue["fields"].get("security"))
    return level[0] if level else None


def findings(issues: List[Dict[str, Any]], scan: Dict[str, Any]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    account = scan.get("account", "not applicable")
    if account == "anonymous":
        out.append({
            "id": "permissions.scan_account", "area": "Permissions", "severity": "high",
            "title": "Scanned without signing in",
            "count": None, "examples": [],
            "happens": "Jira shows anonymous visitors only public content, so restricted comments and issues were "
                       "not scanned: they are neither checked here nor moved. The migration covers public content only.",
            "options": [{"id": "rescan", "label": "Rescan with an account that can see everything",
                         "effect": "Set JIRA_PAT (Data Center) or JIRA_EMAIL and JIRA_API_TOKEN (Cloud), then rescan."},
                        {"id": "public_only", "label": "Accept: migrate public content only",
                         "effect": "Restricted content stays in Jira; the record says so."}],
            "recommended": "rescan", "needs_decision": True})
    for what in scan.get("hidden_lists", []):
        out.append({
            "id": f"permissions.hidden_list:{what}", "area": "Permissions", "severity": "low",
            "title": {"watchers": "Watcher names are hidden from this account",
                      "votes": "Voter names are hidden from this account",
                      "remotelink": "Web links are hidden from this account"}.get(what, f"'{what}' is hidden"),
            "count": None, "examples": [],
            "happens": "Jira gives this account the count but not the names, so only the count can be kept.",
            "options": [], "recommended": None, "needs_decision": False})
    for tag, info in sorted(comment_restrictions(issues).items()):
        kind, name = tag.split(":", 1)
        out.append({
            "id": f"permissions.comments:{tag}", "area": "Permissions", "severity": "high",
            "title": f"{info['comments']} comments visible only to {kind} '{name}' in Jira",
            "count": info["comments"], "examples": info["issues"][:10],
            "happens": "Notion cannot limit who sees a single comment; on a page, every comment is visible to "
                       "everyone who can open the page.",
            "options": OPTIONS, "recommended": "restricted_area", "needs_decision": True})
    for level, keys in sorted(issue_restrictions(issues).items()):
        out.append({
            "id": f"permissions.issues:{level}", "area": "Permissions", "severity": "high",
            "title": f"{len(keys)} issues with the security level '{level}'",
            "count": len(keys), "examples": keys[:10],
            "happens": "In Jira, only people allowed by this security level can see these issues at all.",
            "options": OPTIONS, "recommended": "restricted_area", "needs_decision": True})
    if any(f["id"].startswith(("permissions.comments:", "permissions.issues:")) for f in out):
        out.append({
            "id": LOCK_FINDING, "area": "Permissions", "severity": "high",
            "title": "Lock the Restricted page in Notion (a manual step)",
            "count": None, "examples": [],
            "happens": "Notion's API cannot change who can open a page, so a workspace admin must restrict the "
                       "'Restricted' page by hand. The run creates it empty; restricted content is written only "
                       "after you confirm here that it is locked.",
            "options": [{"id": "locked", "label": "I have locked the Restricted page",
                         "effect": "Restricted content is written on the next run."},
                        {"id": "not_yet", "label": "Not yet", "effect": "Restricted content is held back."}],
            "recommended": "locked", "needs_decision": False, "manual": True})
    return out
