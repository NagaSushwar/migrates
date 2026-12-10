"""Stage 4: Plan.

Builds a draft field plan (code decisions + A5 suggestions), then lets a person
approve it. Edits made by the person are saved as examples, which A5 reads
next time: the feedback half of the loop.
"""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from .agents.field_designer import FieldDesigner, code_decision
from .ai.llm import LLM
from .ai.step import StepRunner
from .profile import load_cards
from .store import Store, canonical_json, content_hash, now

DEFAULT_OPTIONS = {
    "include_comments": True, "include_attachments": True, "jira_link_on_page": True,
    "include_web_links": True,      # links Jira keeps outside the fields (Confluence, GitHub, ...)
    "include_history": False,       # every change ever made, on each page (ticked by the person)
    "include_jira_values": False,   # Jira's own calculated values (Rank, Votes, Last commenter...) as a frozen copy
}
OPTION_KEYS = set(DEFAULT_OPTIONS)


def build_plan(store: Store, mid: str, llm: Optional[LLM]) -> Dict[str, Any]:
    cards = load_cards(store, mid)
    if not cards:
        raise RuntimeError("No field cards yet; run the profile stage first")
    designer = FieldDesigner(cards, store)
    outcomes = {o.item_id: o for o in StepRunner(llm, store, mid).run(designer, designer.items())}

    entries: List[Dict[str, Any]] = []
    for card in cards:
        decided = code_decision(card)
        if decided is not None:
            entry = dict(decided, decided_by="code", confidence="high", needs_review=False, errors=[])
        else:
            o = outcomes[card["field_id"]]
            entry = {k: o.answer.get(k) for k in ("notion_type", "notion_name", "reason", "confidence")}
            entry.update(decided_by=o.source, needs_review=o.needs_review, errors=o.errors)
        entry.update(field_id=card["field_id"], jira_name=card["name"])
        entries.append(entry)

    _dedupe_names(entries)
    order = {"fallback": 0, "ai-escalated": 1, "ai": 2, "code": 3}
    entries.sort(key=lambda e: (not e["needs_review"], order.get(e["decided_by"], 9), e["jira_name"]))
    plan = {"entries": entries, "options": dict(DEFAULT_OPTIONS)}
    version = _save(store, mid, plan, "draft")
    store.set_state(mid, "planning")
    return dict(plan, version=version)


def _dedupe_names(entries: List[Dict[str, Any]]) -> None:
    """Two properties cannot share a name: code renames deterministically and says so."""
    seen: Dict[str, int] = {}
    for e in sorted(entries, key=lambda e: e["field_id"]):
        name = e.get("notion_name")
        if not name:
            continue
        key = name.strip().casefold()
        if key in seen:
            seen[key] += 1
            e["notion_name"] = f"{name} ({seen[key]})"
            e["needs_review"] = True
            e["errors"] = list(e["errors"]) + [f"Renamed: another property is already called '{name}'"]
        else:
            seen[key] = 1


def _save(store: Store, mid: str, plan: Dict[str, Any], status: str) -> int:
    row = store.one("SELECT COALESCE(MAX(version), 0) AS v FROM plans WHERE migration_id = ?", mid)
    version = row["v"] + 1
    with store.tx() as c:
        c.execute("INSERT INTO plans (migration_id, version, status, plan_json, plan_hash, created_at)"
                  " VALUES (?, ?, ?, ?, ?, ?)",
                  (mid, version, status, canonical_json(plan), content_hash(plan), now()))
    return version


def load_plan(store: Store, mid: str, version: Optional[int] = None) -> Dict[str, Any]:
    if version is None:
        row = store.one("SELECT * FROM plans WHERE migration_id = ? ORDER BY version DESC LIMIT 1", mid)
    else:
        row = store.one("SELECT * FROM plans WHERE migration_id = ? AND version = ?", mid, version)
    if row is None:
        raise KeyError("No plan yet")
    plan = json.loads(row["plan_json"])
    plan["options"] = {**DEFAULT_OPTIONS, **(plan.get("options") or {})}  # plans saved before an option existed
    return dict(plan, version=row["version"], status=row["status"])


def approve_plan(store: Store, mid: str, version: int,
                 edits: Optional[Dict[str, Dict[str, Any]]] = None,
                 options: Optional[Dict[str, bool]] = None) -> Dict[str, Any]:
    """Apply a person's edits (field_id -> changes) and choices of what to bring over, freeze the plan,
    learn from the edits."""
    plan = load_plan(store, mid, version)
    if plan["status"] != "draft":
        raise ValueError(f"Plan version {version} is already {plan['status']}")
    unknown = set(options or {}) - OPTION_KEYS
    if unknown:
        raise ValueError(f"Unknown plan options: {', '.join(sorted(unknown))}")
    plan["options"].update({k: bool(v) for k, v in (options or {}).items()})
    cards = {c["field_id"]: c for c in load_cards(store, mid)}
    learned = []
    for e in plan["entries"]:
        change = (edits or {}).get(e["field_id"])
        if change:
            before = {"notion_type": e["notion_type"], "notion_name": e["notion_name"]}
            e.update(change, decided_by="person", needs_review=False, errors=[])
            e.pop("internal", None)  # a person chose this; it is no longer a rule's internal skip
            if e["field_id"] in cards and e.get("notion_type") != "skip":
                learned.append((cards[e["field_id"]], before,
                                {"notion_type": e["notion_type"], "notion_name": e["notion_name"]}))
        e["needs_review"] = False
    plan.pop("version"), plan.pop("status")
    ts = now()
    with store.tx() as c:
        c.execute("UPDATE plans SET status = 'approved', plan_json = ?, plan_hash = ?, approved_at = ?"
                  " WHERE migration_id = ? AND version = ?",
                  (canonical_json(plan), content_hash(plan), ts, mid, version))
        c.execute("UPDATE migrations SET plan_version = ?, state = 'planned', updated_at = ? WHERE id = ?",
                  (version, ts, mid))
        c.executemany("INSERT INTO examples (agent, item_json, suggested_json, chosen_json, created_at)"
                      " VALUES (?, ?, ?, ?, ?)",
                      [(FieldDesigner.name, canonical_json(card), canonical_json(b), canonical_json(a), ts)
                       for card, b, a in learned])
    return load_plan(store, mid, version)
