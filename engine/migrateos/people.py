"""People matching: Jira users -> Notion workspace members. Pure code, then a person.

  1. Collect every Jira user that appears in a People field.
  2. List Notion members (guests are not listed by the API; bots are skipped).
  3. Exact email match (case-insensitive, unique) -> used automatically.
  4. Exact name match -> only a suggestion; used once a person confirms it.
  5. Everyone else stays as text. A person can set or clear any match.

No AI: an email either matches or it does not, and a guessed person is worse
than a name kept as text. Without this stage, people are written as text.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from .notion.client import AccessProblem
from .plan import load_plan
from .store import Store
from .transform import load_issues


@dataclass
class MatchResult:
    by_email: int
    suggested: int
    unmatched: int
    kept: int            # rows a person already decided, left as they were


def users_in(value: Any) -> List[Dict[str, Any]]:
    items = value if isinstance(value, list) else [value] if value else []
    return [u for u in items if isinstance(u, dict) and u.get("accountId")]


def jira_people(store: Store, mid: str) -> Dict[str, Dict[str, Any]]:
    plan = load_plan(store, mid, store.migration(mid)["plan_version"])
    fields = [e["field_id"] for e in plan["entries"] if e["notion_type"] == "people"]
    out: Dict[str, Dict[str, Any]] = {}
    counts: Counter = Counter()
    for issue in load_issues(store, mid):
        seen = set()
        for fid in fields:
            for u in users_in(issue["fields"].get(fid)):
                out.setdefault(u["accountId"], {"name": u.get("displayName") or u["accountId"],
                                                "email": u.get("emailAddress")})
                seen.add(u["accountId"])
        counts.update(seen)
    for aid in out:
        out[aid]["issues"] = counts[aid]
    return out


def match_people(store: Store, mid: str, notion: Any) -> MatchResult:
    if not store.migration(mid)["plan_version"]:
        raise RuntimeError("Approve a plan first: it says which fields hold people")
    try:
        members = [u for u in notion.list_users() if u.get("type") == "person"]
    except AccessProblem as e:
        raise RuntimeError("Notion would not list members. Give the integration the 'Read user information "
                           f"including email addresses' capability. ({e})") from e
    by_email: Dict[str, List[Dict[str, Any]]] = {}
    by_name: Dict[str, List[Dict[str, Any]]] = {}
    for u in members:
        email = ((u.get("person") or {}).get("email") or "").strip().casefold()
        if email:
            by_email.setdefault(email, []).append(u)
        by_name.setdefault((u.get("name") or "").strip().casefold(), []).append(u)

    decided = {r["jira_account_id"] for r in store.all(
        "SELECT jira_account_id FROM people_map WHERE migration_id = ? AND confirmed = 1", mid)}
    res = MatchResult(0, 0, 0, 0)
    rows = []
    for aid, j in sorted(jira_people(store, mid).items()):
        if aid in decided:
            res.kept += 1
            continue
        email_hits = by_email.get((j["email"] or "").strip().casefold(), []) if j["email"] else []
        name_hits = by_name.get(j["name"].strip().casefold(), [])
        if len(email_hits) == 1:
            hit, method = email_hits[0], "email"
            res.by_email += 1
        elif len(name_hits) == 1:
            hit, method = name_hits[0], "name"
            res.suggested += 1
        else:
            hit, method = None, "none"
            res.unmatched += 1
        rows.append((mid, aid, j["name"], j["email"], j["issues"], hit and hit["id"], hit and hit.get("name"),
                     method))
    with store.tx() as c:
        c.execute("DELETE FROM people_map WHERE migration_id = ? AND confirmed = 0", (mid,))
        c.executemany("INSERT INTO people_map (migration_id, jira_account_id, jira_name, jira_email, issues,"
                      " notion_user_id, notion_name, method) VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows)
    return res


def set_match(store: Store, mid: str, account_id: str, notion_user_id: Optional[str]) -> None:
    """A person's decision: a Notion user id, or None to keep this person as text."""
    with store.tx() as c:
        cur = c.execute("UPDATE people_map SET notion_user_id = ?, method = ?, confirmed = 1"
                        " WHERE migration_id = ? AND jira_account_id = ?",
                        (notion_user_id, "person" if notion_user_id else "none", mid, account_id))
        if cur.rowcount == 0:
            raise KeyError(f"No Jira user {account_id} in this migration; run `people` first")


def load_people(store: Store, mid: str) -> Optional[Dict[str, str]]:
    """{Jira account id: Notion user id} for matches in use, or None if matching was never run
    (then people are written as text, as before)."""
    rows = store.all("SELECT jira_account_id, notion_user_id, method, confirmed FROM people_map"
                     " WHERE migration_id = ?", mid)
    if not rows:
        return None
    return {r["jira_account_id"]: r["notion_user_id"] for r in rows
            if r["notion_user_id"] and (r["method"] == "email" or r["confirmed"])}
