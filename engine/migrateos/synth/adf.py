"""Tiny builders for Atlassian Document Format (ADF), the JSON Jira Cloud uses
for rich text (descriptions, comments)."""
from __future__ import annotations

from typing import Any, Dict, List

Node = Dict[str, Any]


def doc(*content: Node) -> Node:
    return {"type": "doc", "version": 1, "content": list(content)}


def text(value: str, *marks: str, href: str = "") -> Node:
    node: Node = {"type": "text", "text": value}
    mk: List[Node] = [{"type": m} for m in marks]
    if href:
        mk.append({"type": "link", "attrs": {"href": href}})
    if mk:
        node["marks"] = mk
    return node


def p(*parts: Any) -> Node:
    return {"type": "paragraph", "content": [text(x) if isinstance(x, str) else x for x in parts]}


def heading(level: int, value: str) -> Node:
    return {"type": "heading", "attrs": {"level": level}, "content": [text(value)]}


def bullets(*items: Any) -> Node:
    """Each item is a string or (string, [sub items]) for nesting."""
    out = []
    for item in items:
        if isinstance(item, tuple):
            label, children = item
            out.append({"type": "listItem", "content": [p(label), bullets(*children)]})
        else:
            out.append({"type": "listItem", "content": [p(item)]})
    return {"type": "bulletList", "content": out}


def code(value: str, language: str = "") -> Node:
    node: Node = {"type": "codeBlock", "content": [text(value)]}
    if language:
        node["attrs"] = {"language": language}
    return node


def table(rows: List[List[str]]) -> Node:
    def cell(kind: str, value: str) -> Node:
        return {"type": kind, "content": [p(value)]}

    out = []
    for i, row in enumerate(rows):
        kind = "tableHeader" if i == 0 else "tableCell"
        out.append({"type": "tableRow", "content": [cell(kind, v) for v in row]})
    return {"type": "table", "content": out}


def panel(kind: str, value: str) -> Node:
    return {"type": "panel", "attrs": {"panelType": kind}, "content": [p(value)]}


def expand(title: str, value: str) -> Node:
    return {"type": "expand", "attrs": {"title": title}, "content": [p(value)]}


def mention(account_id: str, name: str) -> Node:
    return {"type": "mention", "attrs": {"id": account_id, "text": "@" + name}}


def status(value: str, color: str = "neutral") -> Node:
    return {"type": "status", "attrs": {"text": value, "color": color}}


def plain_text(node: Any) -> str:
    """Flatten ADF to plain text (used by profiling and checks)."""
    if isinstance(node, list):
        return "".join(plain_text(n) for n in node)
    if not isinstance(node, dict):
        return ""
    kind = node.get("type")
    if kind == "text":
        return node.get("text", "")
    if kind in ("mention", "status"):
        return node.get("attrs", {}).get("text", "")
    inner = plain_text(node.get("content", []))
    if kind in ("paragraph", "heading", "listItem", "codeBlock", "tableRow", "panel", "expand"):
        return inner + "\n"
    return inner
