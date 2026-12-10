"""A5 Jira field designer.

Decides how each Jira field appears in Notion. Most fields are decided by code
from their Jira type (summary -> title, a number field -> Number, ...). Only
fields whose Jira type does not say what they mean - free text fields such as
"Cust Impact" or "Effort (days)" - go to the agent, as pre-processed cards.
"""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from ..ai.step import AgentStep, Item
from ..jirafields import calculated_reason
from ..store import Store

# Settings, not facts about Notion: confirm against Notion's docs before relying on them.
MAX_SELECT_OPTIONS = 100
MAX_OPTION_CHARS = 100
MAX_NAME_CHARS = 100

AI_TYPES = {
    "rich_text": "Text. Always safe; keeps any value exactly. Use when nothing else fits every value.",
    "number": "Number. Only if every value is a number.",
    "select": "Select (one option per issue). For a small fixed set of values.",
    "multi_select": "Multi-select. For a small fixed set where an issue can hold several.",
    "date": "Date. Only if every value is a date.",
    "url": "URL. Only if every value is a web link.",
    "email": "Email. Only if every value is an email address.",
    "checkbox": "Checkbox. Only for yes/no values.",
}

# ---- Rules, keyed on Jira's own type system (works on any Jira, not just one company's) ----
#
# Every Jira field reports schema.system (system fields), schema.custom (the plugin key of a custom
# field) and schema.type / schema.items. Rules use those, never field names, which differ per company.

# System fields that hold business data.
SYSTEM_MAP = {
    "summary": ("title", "Name"),
    "issuetype": ("select", "Type"),
    "status": ("select", "Status"),
    "priority": ("select", "Priority"),
    "resolution": ("select", "Resolution"),
    "security": ("select", "Security level"),
    "assignee": ("people", "Assignee"),
    "reporter": ("people", "Reporter"),
    "creator": ("people", "Creator"),
    "labels": ("multi_select", "Labels"),
    "components": ("multi_select", "Components"),
    "fixVersions": ("multi_select", "Fix versions"),
    "versions": ("multi_select", "Affects versions"),
    "created": ("date", "Created"),
    "updated": ("date", "Updated"),
    "resolutiondate": ("date", "Resolved"),
    "duedate": ("date", "Due date"),
    "environment": ("rich_text", "Environment"),
    "timeoriginalestimate": ("number", "Original estimate (seconds)"),
    "timeestimate": ("number", "Remaining estimate (seconds)"),
    "timespent": ("number", "Time spent (seconds)"),
    "parent": ("relation", "Parent"),
    "issuelinks": ("relation", "Linked issues"),
    "description": ("page_body", None),
    "comment": ("page_comments", None),
    "attachment": ("page_files", None),
}

# Custom field plugins, by full plugin key.
CUSTOM_KEY_MAP = {
    "com.pyxis.greenhopper.jira:gh-sprint": "multi_select",
    "com.pyxis.greenhopper.jira:gh-epic-link": "relation",
    "com.pyxis.greenhopper.jira:gh-epic-label": "rich_text",
    "com.pyxis.greenhopper.jira:gh-epic-status": "select",
    "com.atlassian.servicedesk:vp-origin": "select",
    "com.atlassian.servicedesk:sd-request-participants": "people",
    "com.atlassian.servicedesk:sd-customer-organizations": "multi_select",
    "com.atlassian.servicedesk:sd-request-groups": "multi_select",
    "com.atlassian.teams:rm-teams-custom-field-team": "select",
    "com.atlassian.jpo:jpo-custom-field-original-story-points": "number",
    "com.atlassian.jpo:jpo-custom-field-baseline-start": "date",
    "com.atlassian.jpo:jpo-custom-field-baseline-end": "date",
    "com.atlassian.jpo:jpo-custom-field-parent": "rich_text",
    "com.okapya.jira.checklist:checklist": "rich_text",
}

# Atlassian's built-in custom field types, by the last part of the plugin key.
CUSTOM_TYPE_MAP = {
    "float": "number",
    "datepicker": "date",
    "datetime": "date",
    "select": "select",
    "radiobuttons": "select",
    "multiselect": "multi_select",
    "multicheckboxes": "multi_select",
    "labels": "multi_select",
    "userpicker": "people",
    "multiuserpicker": "people",
    "url": "url",
    "gh-sprint": "multi_select",
    "textarea": "rich_text",
    "version": "select",
    "multiversion": "multi_select",
    "grouppicker": "multi_select",
    "multigrouppicker": "multi_select",
    "project": "select",
    "cascadingselect": "rich_text",
    "readonlyfield": "rich_text",
}

# Any other plugin: Jira's declared value type still says enough for most fields.
SCHEMA_TYPE_MAP = {
    ("user", None): "people", ("array", "user"): "people",
    ("date", None): "date", ("datetime", None): "date",
    ("number", None): "number",
    ("option", None): "select", ("array", "option"): "multi_select",
    ("version", None): "select", ("array", "version"): "multi_select",
    ("array", "string"): "multi_select", ("group", None): "multi_select", ("array", "group"): "multi_select",
    ("project", None): "select",
}


def _internal(card: Dict[str, Any], reason: str) -> Dict[str, Any]:
    return {"notion_type": "skip", "notion_name": None, "internal": True,
            "reason": f"Not moved: {reason[0].lower()}{reason[1:]}"}


def code_decision(card: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The deterministic path. None means: meaning is unclear, ask the agent."""
    system = card.get("system")
    key = card.get("jira_custom_key") or ""
    if system == "summary":
        return {"notion_type": "title", "notion_name": "Name", "reason": "Standard Jira field"}
    if card["filled"] == 0:
        return {"notion_type": "skip", "notion_name": None, "reason": "Never filled in this project"}
    reason = calculated_reason({"system": system, "custom": key})
    if reason:
        return _internal(card, reason)
    if system in SYSTEM_MAP:
        kind, name = SYSTEM_MAP[system]
        reason = ("Standard Jira field; one relation per link type and direction (e.g. 'Blocks', "
                  "'Is blocked by'), links outside the project kept as text" if system == "issuelinks"
                  else "Standard Jira field")
        return {"notion_type": kind, "notion_name": name, "reason": reason}
    if key in CUSTOM_KEY_MAP:
        return {"notion_type": CUSTOM_KEY_MAP[key], "notion_name": card["name"],
                "reason": f"Jira app field '{key.rsplit(':', 1)[-1]}' maps directly"}
    suffix = card.get("jira_custom_type") or ""
    if key.startswith("com.atlassian.jira.plugin.system.customfieldtypes:") and suffix in CUSTOM_TYPE_MAP \
            or suffix == "gh-sprint":
        return {"notion_type": CUSTOM_TYPE_MAP[suffix], "notion_name": card["name"],
                "reason": f"Jira type '{suffix}' maps directly"}
    kind = SCHEMA_TYPE_MAP.get((card.get("jira_type"), card.get("jira_items")))
    if kind:
        return {"notion_type": kind, "notion_name": card["name"],
                "reason": f"Jira declares the values as '{card.get('jira_type')}'"
                          + (f" of '{card['jira_items']}'" if card.get("jira_items") else "")}
    return None  # free text, or an app field we cannot read the meaning of: ask the agent


class FieldDesigner(AgentStep):
    name = "A5-field-designer"

    def __init__(self, cards: List[Dict[str, Any]], store: Optional[Store] = None):
        self.cards = {c["field_id"]: c for c in cards}
        self.store = store

    def items(self) -> List[Item]:
        return [Item(c["field_id"], c) for c in self.cards.values() if code_decision(c) is None]

    # ---- prompts ------------------------------------------------------------

    def system_prompt(self) -> str:
        types = "\n".join(f"- {k}: {v}" for k, v in AI_TYPES.items())
        return (
            "You design Notion database properties for Jira fields being migrated.\n"
            "You get a short brief per field, prepared from the real data. Trust the brief's facts.\n"
            "Rules:\n"
            "1. Choose notion_type only from this list:\n" + types + "\n"
            "2. Never choose a type that would lose or change any listed value. If the brief says some values "
            "do not parse as a number/date/url/email, do not choose that type.\n"
            "3. Values that differ only by case or spaces will be merged into one option; select is still fine.\n"
            "4. notion_name: a clear property name for business users, usually the Jira name tidied up.\n"
            "5. confidence: high, medium or low. Use low when the brief does not make the meaning clear.\n"
            "6. Reply with JSON only, no other text."
        )

    def render_item(self, item: Item, level: int, errors: List[str]) -> str:
        c = item.data
        kind = c.get("jira_custom_type") or c.get("jira_type")
        lines = [f'Field id {c["field_id"]}: "{c["name"]}" (Jira {kind})']
        lines += [f"- {n}" for n in c["notes"]]
        tops = ", ".join(f'"{v["value"]}" x{v["count"]}' for v in c["top_values"])
        lines.append(f"- Most common values: {tops}")
        if level > 0:  # zoom in: the earlier answer failed its checks
            lines.append("- Parse results: " + "; ".join(
                f"{k} {p['ok']}/{p['of']}" + (f" (fails: {', '.join(p['failures'])})" if p["failures"] else "")
                for k, p in c["parse"].items()))
            lines.append(f"- Distinct values: {c['distinct']} ({c['distinct_folded']} after ignoring case and spaces);"
                         f" longest {c['longest']} characters")
            lines.append("- Your previous answer was rejected because: " + " ".join(errors))
            lines.append("- Choose a type that keeps every value above.")
        return "\n".join(lines)

    def task_prompt(self, briefs: List[str], examples: List[str]) -> str:
        parts = ["Decide a Notion property for each field below.", ""]
        if examples:
            parts += ["Earlier decisions made by people on similar fields (follow their reasoning):"]
            parts += [f"- {e}" for e in examples] + [""]
        parts += ["\n\n".join(briefs), ""]
        parts.append('Answer format: {"answers": [{"id": "<field id>", "notion_type": "...", '
                     '"notion_name": "...", "reason": "<one line>", "confidence": "high|medium|low"}]}')
        return "\n".join(parts)

    def examples(self) -> List[str]:
        if not self.store:
            return []
        rows = self.store.all("SELECT item_json, chosen_json FROM examples WHERE agent = ?"
                              " ORDER BY id DESC LIMIT 5", self.name)
        out = []
        for r in rows:
            card, chosen = json.loads(r["item_json"]), json.loads(r["chosen_json"])
            out.append(f'"{card["name"]}" ({"; ".join(card["notes"][:3])}) -> '
                       f'{chosen["notion_type"]} named "{chosen["notion_name"]}"')
        return out

    # ---- checks and fallback --------------------------------------------------

    def check(self, item: Item, answer: Dict[str, Any]) -> List[str]:
        c = item.data
        errs: List[str] = []
        kind = answer.get("notion_type")
        name = answer.get("notion_name")
        if kind not in AI_TYPES:
            return [f"'{kind}' is not one of the allowed types: {', '.join(AI_TYPES)}."]
        if not isinstance(name, str) or not name.strip():
            errs.append("notion_name is empty.")
        elif len(name) > MAX_NAME_CHARS:
            errs.append(f"notion_name is longer than {MAX_NAME_CHARS} characters.")
        if answer.get("confidence") not in ("high", "medium", "low"):
            errs.append("confidence must be high, medium or low.")
        if not str(answer.get("reason") or "").strip():
            errs.append("reason is empty.")

        if kind in ("number", "date", "url", "email"):
            p = c["parse"][kind]
            if p["ok"] != p["of"]:
                errs.append(f"{kind} would lose {p['of'] - p['ok']} of {p['of']} values that are not a {kind}, "
                            f"for example {', '.join(repr(x) for x in p['failures'])}.")
        if kind == "checkbox":
            allowed = {"true", "false", "yes", "no", "1", "0", "y", "n"}
            bad = [v["value"] for v in c["top_values"] if v["value"].strip().casefold() not in allowed]
            if bad or c["distinct_folded"] > 2:
                errs.append(f"checkbox needs yes/no values only; found {', '.join(repr(b) for b in bad[:3])}.")
        if kind in ("select", "multi_select"):
            if c["distinct_folded"] > MAX_SELECT_OPTIONS:
                errs.append(f"{kind} would need {c['distinct_folded']} options; the limit is {MAX_SELECT_OPTIONS}.")
            if c["longest"] > MAX_OPTION_CHARS:
                errs.append(f"{kind} options are capped at {MAX_OPTION_CHARS} characters; "
                            f"the longest value has {c['longest']}.")
        return errs

    def fallback(self, item: Item) -> Dict[str, Any]:
        return {"notion_type": "rich_text", "notion_name": item.data["name"],
                "reason": "Safe default: text keeps every value", "confidence": "low"}
