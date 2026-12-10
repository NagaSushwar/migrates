"""Stage 3: Profile (pure code, no AI).

Turns raw snapshot values into one small "field card" per Jira field. A card
is the pre-processed understanding an agent (or a person) needs to decide how
the field should look in Notion, without ever reading raw issues:

    how often it is filled, how many distinct values, the most common values,
    which values parse as numbers / dates / URLs / emails, values that differ
    only by case or spaces, and plain-language notes about all of that.
"""
from __future__ import annotations

import json
import re
from collections import Counter
from datetime import datetime
from typing import Any, Dict, List, Optional

from .store import Store, canonical_json
from .synth.adf import plain_text

SAMPLE_COUNT = 5
SAMPLE_CHARS = 80

_NUMBER = re.compile(r"^[+-]?(\d+(\.\d*)?|\.\d+)$")
_URL = re.compile(r"^https?://[^\s/$.?#].[^\s]*$", re.I)
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def value_texts(value: Any) -> List[str]:
    """One field value -> list of display strings (empty list = not filled)."""
    if value is None or value == "" or value == []:
        return []
    if isinstance(value, list):
        out: List[str] = []
        for v in value:
            out.extend(value_texts(v))
        return out
    if isinstance(value, dict):
        if not value or "errorMessage" in value:  # Jira could not compute this value for the scanning account
            return []
        # Jira sends "nothing here" as structured objects; read them as empty, not as data.
        if "worklogs" in value:
            n = len(value["worklogs"]) or int(value.get("total") or 0)
            return [f"{n} work log entries"] if n else []
        if value.get("watchers"):  # names, when the scanning account could see them
            return [u.get("displayName") or u.get("accountId") or "?" for u in value["watchers"]]
        if value.get("voters") and "votes" in value:
            return [u.get("displayName") or u.get("accountId") or "?" for u in value["voters"]]
        if "watchCount" in value:
            return [f"{value['watchCount']} watchers"] if value["watchCount"] else []
        if "hasVoted" in value and "votes" in value:
            return [f"{value['votes']} votes"] if value["votes"] else []
        if set(value) >= {"progress", "total"}:
            return [f"{value['progress']}/{value['total']}"] if value["total"] else []
        if value.get("type") == "doc":
            t = plain_text(value).strip()
            return [t] if t else []
        if "comments" in value:
            return [f"{len(value['comments'])} comments"] if value["comments"] else []
        for k in ("value", "name", "displayName", "key", "filename"):
            if k in value and value[k] not in (None, ""):
                return [str(value[k])]
        if "url" in value and "relationship" in value:  # a web link (Jira remote link)
            return [f"{value['title']}: {value['url']}" if value.get("title") else str(value["url"] or "")]
        if "outwardIssue" in value or "inwardIssue" in value:
            other = value.get("outwardIssue") or value.get("inwardIssue")
            return [f"{value['type']['name']} {other['key']}"]
        return [canonical_json(value)]
    if isinstance(value, bool):
        return ["true" if value else "false"]
    if isinstance(value, float) and value.is_integer():
        return [str(int(value))]
    return [str(value)]


def _is_date(s: str) -> bool:
    for fmt in ("%Y-%m-%d", "%Y-%m-%dT%H:%M:%S.%f%z", "%d/%m/%Y", "%d %b %Y"):
        try:
            datetime.strptime(s.strip(), fmt)
            return True
        except ValueError:
            continue
    return False


CHECKS = {
    "number": lambda s: bool(_NUMBER.match(s.strip())),
    "date": _is_date,
    "url": lambda s: bool(_URL.match(s.strip())),
    "email": lambda s: bool(_EMAIL.match(s.strip())),
}


def _a(kind: str) -> str:
    return {"number": "a number", "date": "a date", "url": "a URL", "email": "an email address"}[kind]


def _short(s: str) -> str:
    s = s.replace("\n", " ").strip()
    return s if len(s) <= SAMPLE_CHARS else s[: SAMPLE_CHARS - 1] + "…"


def build_card(field: Dict[str, Any], values: List[Any], total: int) -> Dict[str, Any]:
    schema = field["schema"]
    filled = 0
    multi = False
    texts: List[str] = []
    for v in values:
        ts = value_texts(v)
        if ts:
            filled += 1
            texts.extend(ts)
            if isinstance(v, list):
                multi = True
    counts = Counter(texts)
    top = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:SAMPLE_COUNT]

    parse: Dict[str, Dict[str, Any]] = {}
    for name, test in CHECKS.items():
        bad = sorted({t for t in counts if not test(t)})
        parse[name] = {"ok": sum(counts[t] for t in counts if test(t)), "of": len(texts),
                       "failures": [_short(b) for b in bad[:3]]}

    folded: Dict[str, List[str]] = {}
    for t in counts:
        folded.setdefault(t.strip().casefold(), []).append(t)
    near_dupes = sorted([sorted(v) for v in folded.values() if len(v) > 1])

    card = {
        "field_id": field["id"],
        "name": field["name"],
        "custom": bool(field["custom"]),
        "jira_type": schema.get("type"),
        "jira_items": schema.get("items"),
        "jira_custom_type": (schema.get("custom") or "").rsplit(":", 1)[-1] or None,
        "jira_custom_key": schema.get("custom"),
        "system": schema.get("system"),
        "filled": filled,
        "total": total,
        "multi_valued": multi,
        "distinct": len(counts),
        "distinct_folded": len(folded),
        "top_values": [{"value": _short(v), "count": c} for v, c in top],
        "longest": max((len(t) for t in counts), default=0),
        "parse": parse,
        "near_duplicates": near_dupes,
    }
    card["notes"] = card_notes(card)
    return card


def card_notes(card: Dict[str, Any]) -> List[str]:
    """Plain-language facts, so the agent reads conclusions, not statistics."""
    notes: List[str] = []
    f, t = card["filled"], card["total"]
    if f == 0:
        return ["Never filled in this project."]
    notes.append(f"Filled on {f} of {t} issues.")
    if card["distinct"] <= 10:
        notes.append(f"Only {card['distinct']} distinct value{'' if card['distinct'] == 1 else 's'}.")
    for kind, p in card["parse"].items():
        if p["of"] and p["ok"] == p["of"]:
            notes.append(f"Every value parses as {_a(kind)}.")
        elif p["of"] and p["ok"] >= 0.8 * p["of"]:
            notes.append(f"{p['of'] - p['ok']} of {p['of']} values do not parse as {_a(kind)}: "
                         + ", ".join(repr(x) for x in p["failures"]) + ".")
    for group in card["near_duplicates"]:
        notes.append("Values differ only by case or spaces: " + " / ".join(repr(g) for g in group) + ".")
    if card["longest"] > 200:
        notes.append(f"Longest value is {card['longest']} characters.")
    if card["multi_valued"]:
        notes.append("Holds a list of values per issue.")
    return notes


def run_profile(store: Store, mid: str) -> List[Dict[str, Any]]:
    from .extract import declare_missing_fields
    declare_missing_fields(store, mid)  # e.g. 'parent', which Data Center leaves out of its field list
    fields = [dict(r, schema=json.loads(r["schema_json"]))
              for r in store.all("SELECT field_id AS id, name, custom, schema_json FROM snapshot_fields"
                                 " WHERE migration_id = ? ORDER BY field_id", mid)]
    issues = [json.loads(r["raw_json"]) for r in
              store.all("SELECT raw_json FROM snapshot_issues WHERE migration_id = ?", mid)]
    cards = [build_card(f, [i["fields"].get(f["id"]) for i in issues], len(issues)) for f in fields]
    with store.tx() as c:
        c.execute("DELETE FROM field_cards WHERE migration_id = ?", (mid,))
        c.executemany("INSERT INTO field_cards (migration_id, field_id, card_json) VALUES (?, ?, ?)",
                      [(mid, card["field_id"], canonical_json(card)) for card in cards])
    return cards


def load_cards(store: Store, mid: str) -> List[Dict[str, Any]]:
    return [json.loads(r["card_json"]) for r in
            store.all("SELECT card_json FROM field_cards WHERE migration_id = ? ORDER BY field_id", mid)]


def find_card(cards: List[Dict[str, Any]], field_id: str) -> Optional[Dict[str, Any]]:
    return next((c for c in cards if c["field_id"] == field_id), None)
