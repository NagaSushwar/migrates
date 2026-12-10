"""Jira rich text (ADF) -> Notion blocks. Pure code.

Every conversion that is not exact is reported as a change note, which the
Loss Ledger uses later ("panel became a callout", "mention kept as text").
Rich text is split so no item exceeds Notion's 2000-character limit.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

TEXT_LIMIT = 2000
RICH_LIMIT = 100       # Notion: at most 100 rich text items in one block

Block = Dict[str, Any]

CODE_LANGUAGES = {"python", "java", "javascript", "typescript", "go", "sql", "bash", "json", "yaml",
                  "ruby", "rust", "kotlin", "c", "c++", "c#", "html", "css", "markdown", "shell"}


class Converter:
    def __init__(self, files: Dict[str, Dict[str, Any]] = None) -> None:
        self.changes: List[str] = []
        self.files = files or {}          # attachment filename -> attachment, to place embedded images
        self.pending: List[Block] = []    # images embedded inside text, placed right after their block

    def note(self, msg: str) -> None:
        if msg not in self.changes:
            self.changes.append(msg)

    # ---- inline -------------------------------------------------------------

    def rich(self, nodes: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for n in nodes or []:
            kind = n.get("type")
            if kind == "text":
                marks = list(n.get("marks", []))
                for m in marks:
                    if m.get("type") == "textColor":
                        color = notion_color((m.get("attrs") or {}).get("color", ""))
                        if color is None:
                            self.note("Text colour dropped (no close Notion colour)")
                        elif color != "default":
                            self.note("Text colour matched to the nearest Notion colour")
                sub = next((m for m in marks if m.get("type") == "subsup"), None)
                if sub:
                    eq = equation_item(n.get("text", ""), (sub.get("attrs") or {}).get("type", "sup"))
                    if eq:
                        out.append(eq)
                        continue
                    self.note("Superscript or subscript shown as normal text")
                out.extend(text_items(n.get("text", ""), marks))
            elif kind == "mediaInline":
                alt = (n.get("attrs") or {}).get("alt") or "file"
                placed = self.media_block(n)
                if placed:
                    self.pending.append(placed)
                    self.note("Embedded image placed right after its paragraph")
                else:
                    self.note("Embedded image or file shown as a note; the file itself moves as an attachment")
                    out.extend(text_items(f"[Embedded file: {alt}]", [{"type": "em"}]))
            elif kind == "hardBreak":
                out.extend(text_items("\n"))
            elif kind == "mention":
                out.extend(text_items(n.get("attrs", {}).get("text", "@someone"), [{"type": "strong"}]))
                self.note("Mention kept as plain text")
            elif kind == "status":
                out.extend(text_items(f"[{n.get('attrs', {}).get('text', '')}]", [{"type": "code"}]))
                self.note("Status lozenge kept as text")
            elif kind == "emoji":
                attrs = n.get("attrs", {})
                out.extend(text_items(attrs.get("text") or attrs.get("shortName", "")))
            elif kind == "inlineCard":
                url = n.get("attrs", {}).get("url", "")
                out.extend(text_items(url, [{"type": "link", "attrs": {"href": url}}]))
            else:
                self.note(f"Inline '{kind}' kept as plain text")
                out.extend(text_items(plain(n)))
        return merge_runs(out)

    # ---- blocks -------------------------------------------------------------

    def blocks(self, nodes: List[Dict[str, Any]]) -> List[Block]:
        out: List[Block] = []
        for n in nodes or []:
            waiting, self.pending = self.pending, []
            out.extend(self.block(n))
            out.extend(self.pending)          # images embedded in this block's text
            self.pending = waiting
        return out

    def media_block(self, n: Dict[str, Any]) -> Optional[Block]:
        """An image or file block for embedded media, when the attachment it shows is known."""
        attrs = n.get("attrs") or {}
        a = self.files.get(attrs.get("alt") or "") or self.files.get(attrs.get("id") or "")
        if not a:
            return None
        kind = "image" if (a.get("mimeType") or "").startswith("image/") else "file"
        return {"type": kind, kind: {"type": "jira_attachment", "jira_attachment": {"id": a["id"]}}}

    def media(self, n: Dict[str, Any]) -> List[Block]:
        nodes = [n] if n.get("type") == "media" else [c for c in n.get("content", []) if c.get("type") == "media"]
        out, missing = [], False
        for m in nodes:
            b = self.media_block(m)
            if b:
                out.append(b)
            else:
                missing = True
        if missing or not nodes:
            self.note("Embedded image or file shown as a note; the file itself moves as an attachment")
            out.append(simple("paragraph", text_items("[Embedded file: see attachments]", [{"type": "em"}])))
        else:
            self.note("Embedded image placed in the text")
        return out

    def block(self, n: Dict[str, Any]) -> List[Block]:
        kind = n.get("type")
        content = n.get("content", [])
        if kind == "paragraph":
            return [simple("paragraph", self.rich(content))]
        if kind == "heading":
            level = int(n.get("attrs", {}).get("level", 1))
            if level > 4:  # Notion has heading levels 1-4 (heading_5 and heading_6 refused live)
                self.note("Heading level 5-6 shown as level 4")
            return [simple(f"heading_{min(level, 4)}", self.rich(content))]
        if kind in ("bulletList", "orderedList"):
            item_type = "bulleted_list_item" if kind == "bulletList" else "numbered_list_item"
            return [self.list_item(item_type, li) for li in content]
        if kind == "codeBlock":
            lang = (n.get("attrs") or {}).get("language", "").lower()
            block = simple("code", self.rich(content))
            block["code"]["language"] = lang if lang in CODE_LANGUAGES else "plain text"
            return [block]
        if kind == "blockquote":
            inline, rest = _split_first(content)
            return [simple("quote", self.rich(inline), self.blocks(rest))]
        if kind == "rule":
            return [{"type": "divider", "divider": {}}]
        if kind == "panel":
            self.note("Panel became a callout")
            inline, rest = _split_first(content)
            block = simple("callout", self.rich(inline), self.blocks(rest))
            ptype = (n.get("attrs") or {}).get("panelType", "info")
            block["callout"]["icon"] = {"type": "emoji", "emoji": PANEL_ICONS.get(ptype, "ℹ️")}
            block["callout"]["color"] = PANEL_COLORS.get(ptype, "gray_background")
            return [block]
        if kind in ("expand", "nestedExpand"):
            self.note("Expand became a toggle")
            title = (n.get("attrs") or {}).get("title") or "Details"
            return [simple("toggle", text_items(title), self.blocks(content))]
        if kind == "table":
            return [self.table(n)]
        if kind in ("mediaSingle", "mediaGroup", "media"):
            return self.media(n)
        self.note(f"Block '{kind}' kept as plain text")
        return [simple("paragraph", text_items(plain(n).strip()))]

    def list_item(self, item_type: str, li: Dict[str, Any]) -> Block:
        content = li.get("content", [])
        first = content[0] if content else {"type": "paragraph", "content": []}
        rest = content[1:]
        if first.get("type") != "paragraph":
            rest, first = content, {"type": "paragraph", "content": []}
        return simple(item_type, self.rich(first.get("content", [])), self.blocks(rest))

    def table(self, n: Dict[str, Any]) -> Block:
        rows = []
        width = 0
        for row in n.get("content", []):
            cells = []
            for cell in row.get("content", []):
                inline: List[Dict[str, Any]] = []
                for para in cell.get("content", []):
                    if inline:
                        inline.extend(text_items("\n"))
                    inline.extend(self.rich(para.get("content", [])) if para.get("type") == "paragraph"
                                  else text_items(plain(para)))
                cells.append(inline)
            width = max(width, len(cells))
            rows.append(cells)
        for cells in rows:
            cells.extend([[] for _ in range(width - len(cells))])
        has_header = bool(n.get("content")) and all(
            c.get("type") == "tableHeader" for c in n["content"][0].get("content", []))
        return {"type": "table", "table": {
            "table_width": width, "has_column_header": has_header, "has_row_header": False,
            "children": [{"type": "table_row", "table_row": {"cells": c}} for c in rows]}}


PANEL_COLORS = {"info": "blue_background", "note": "purple_background", "warning": "yellow_background",
                "error": "red_background", "success": "green_background"}

# Notion's text colours (as shown in light mode) and common CSS names, for the nearest match.
NOTION_RGB = {"gray": (120, 119, 116), "brown": (159, 107, 83), "orange": (217, 115, 13),
              "yellow": (203, 145, 47), "green": (68, 131, 97), "blue": (51, 126, 169),
              "purple": (144, 101, 176), "pink": (193, 76, 138), "red": (212, 76, 71)}
CSS_RGB = {"red": (255, 0, 0), "green": (0, 128, 0), "blue": (0, 0, 255), "yellow": (255, 255, 0),
           "orange": (255, 165, 0), "purple": (128, 0, 128), "pink": (255, 192, 203), "brown": (165, 42, 42),
           "gray": (128, 128, 128), "grey": (128, 128, 128), "black": (0, 0, 0), "white": (255, 255, 255),
           "navy": (0, 0, 128), "maroon": (128, 0, 0), "olive": (128, 128, 0), "teal": (0, 128, 128),
           "lime": (0, 255, 0), "aqua": (0, 255, 255), "cyan": (0, 255, 255), "magenta": (255, 0, 255),
           "fuchsia": (255, 0, 255), "silver": (192, 192, 192), "darkred": (139, 0, 0),
           "darkgreen": (0, 100, 0), "darkblue": (0, 0, 139), "darkorange": (255, 140, 0)}


def notion_color(value: str) -> Optional[str]:
    """Nearest Notion text colour for a Jira colour (hex or name). 'default' for black and near-black
    (normal text); None when it cannot be read."""
    v = (value or "").strip().lower()
    rgb = CSS_RGB.get(v)
    if rgb is None:
        m = re.fullmatch(r"#?([0-9a-f]{3}|[0-9a-f]{6})", v)
        if not m:
            return None
        h = m.group(1)
        if len(h) == 3:
            h = "".join(c * 2 for c in h)
        rgb = tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))
    if max(rgb) < 70:
        return "default"
    if min(rgb) > 200 and max(rgb) - min(rgb) < 30:
        return "gray"  # near-white text has no Notion equivalent; gray keeps it visible
    return min(NOTION_RGB, key=lambda k: sum((a - b) ** 2 for a, b in zip(NOTION_RGB[k], rgb)))


EQ_SAFE = re.compile(r"[A-Za-z0-9 .,:;!?()+\-=/'*]+")


def equation_item(text: str, kind: str) -> Optional[Dict[str, Any]]:
    """Superscript / subscript as a small inline equation ('x' + '^{\\text{2}}'). Notion's text has no
    such style; an equation keeps both the characters and their position."""
    if not text or not EQ_SAFE.fullmatch(text):
        return None
    return {"type": "equation", "equation": {"expression": ("^" if kind == "sup" else "_") + "{\\text{" + text + "}}"}}


PANEL_ICONS = {"info": "ℹ️", "note": "\U0001F4DD", "warning": "⚠️",
               "error": "⛔", "success": "✅"}

MARKS = {"strong": "bold", "em": "italic", "code": "code", "strike": "strikethrough", "underline": "underline"}


def text_items(value: str, marks: List[Dict[str, Any]] = ()) -> List[Dict[str, Any]]:
    """One run of text -> rich text items of at most TEXT_LIMIT characters each."""
    if value == "":
        return []
    ann: Dict[str, Any] = {MARKS[m["type"]]: True for m in marks if m.get("type") in MARKS}
    for m in marks:
        if m.get("type") == "textColor":
            color = notion_color((m.get("attrs") or {}).get("color", ""))
            if color and color != "default":
                ann["color"] = color
    link = next((m["attrs"]["href"] for m in marks if m.get("type") == "link"), None)
    out = []
    for i in range(0, len(value), TEXT_LIMIT):
        item: Dict[str, Any] = {"type": "text", "text": {"content": value[i:i + TEXT_LIMIT]}}
        if link:
            item["text"]["link"] = {"url": link}
        if ann:
            item["annotations"] = dict(ann)
        out.append(item)
    return out


def merge_runs(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Join neighbouring runs with the same style, then re-split at the limit."""
    out: List[Dict[str, Any]] = []
    for it in items:
        prev = out[-1] if out else None
        if prev and prev.get("type", "text") == "text" and it.get("type", "text") == "text" and \
                prev.get("annotations") == it.get("annotations") and \
                prev["text"].get("link") == it["text"].get("link") and \
                len(prev["text"]["content"]) + len(it["text"]["content"]) <= TEXT_LIMIT:
            prev["text"]["content"] += it["text"]["content"]
        else:
            out.append({**it, "text": dict(it["text"])} if "text" in it else dict(it))
    return out


def simple(kind: str, rich: List[Dict[str, Any]], children: List[Block] = None) -> Block:
    body: Dict[str, Any] = {"rich_text": rich}
    if children:
        body["children"] = children
    return {"type": kind, kind: body}


def plain(n: Any) -> str:
    if isinstance(n, list):
        return "".join(plain(x) for x in n)
    if not isinstance(n, dict):
        return ""
    if n.get("type") == "text":
        return n.get("text", "")
    if n.get("type") in ("mention", "status"):
        return n.get("attrs", {}).get("text", "")
    return plain(n.get("content", []))


def _split_first(content: List[Dict[str, Any]]):
    """(inline of a leading paragraph, remaining blocks)."""
    if content and content[0].get("type") == "paragraph":
        return content[0].get("content", []), content[1:]
    return [], content


def adf_to_blocks(doc: Any, files: Dict[str, Dict[str, Any]] = None) -> Tuple[List[Block], List[str]]:
    if not doc:
        return [], []
    c = Converter(files)
    return fit_rich(c.blocks(doc.get("content", [])), c), c.changes


SPLIT_NOTE = "Long text split into more than one block (Notion allows 100 text pieces per block)"
SAME_TYPE_SPLIT = {"paragraph", "quote", "code"}
CHILD_SPLIT = {"bulleted_list_item", "numbered_list_item", "callout", "toggle", "to_do"}


def split_rich(rich: List[Dict[str, Any]]) -> List[List[Dict[str, Any]]]:
    """Pieces of at most RICH_LIMIT items, cut after a line break where one is near, so each part
    reads as whole lines. Every item is kept, in order."""
    parts, start = [], 0
    while len(rich) - start > RICH_LIMIT:
        end = start + RICH_LIMIT
        for i in range(end - 1, start + RICH_LIMIT // 2 - 1, -1):
            if (rich[i].get("text") or {}).get("content", "").endswith("\n"):
                end = i + 1
                break
        parts.append(rich[start:end])
        start = end
    parts.append(rich[start:])
    return parts


def fit_rich(blocks: List[Block], c: "Converter") -> List[Block]:
    """Blocks with more than 100 rich text items are split, never trimmed: a paragraph, quote or code
    block continues in blocks of the same type; a list item, callout or toggle keeps the first part
    and the rest go first among its children; other blocks continue in paragraphs. Table cells over
    the limit are joined into plain runs (formatting dropped, every character kept)."""
    out: List[Block] = []
    for b in blocks:
        t = b["type"]
        body = b[t]
        if body.get("children"):
            body["children"] = fit_rich(body["children"], c)
        if t == "table_row":
            cells = body["cells"]
            for n, cell in enumerate(cells):
                if len(cell) > RICH_LIMIT:
                    cells[n] = text_items("".join((i.get("text") or {}).get("content", "") for i in cell))
                    c.note("Very long table cell kept as plain text (Notion allows 100 text pieces per cell)")
        rich = body.get("rich_text")
        if rich is None or len(rich) <= RICH_LIMIT:
            out.append(b)
            continue
        c.note(SPLIT_NOTE)
        first, *rest = split_rich(rich)
        body["rich_text"] = first
        out.append(b)
        if t in SAME_TYPE_SPLIT:
            kids = body.pop("children", None)
            extra = {k: v for k, v in body.items() if k != "rich_text"}
            for part in rest:
                out.append({"type": t, t: {**extra, "rich_text": part}})
            if kids:  # nested blocks stay after the whole text
                out[-1][t]["children"] = kids
        elif t in CHILD_SPLIT:
            body["children"] = [simple("paragraph", p) for p in rest] + body.get("children", [])
        else:
            out.extend(simple("paragraph", p) for p in rest)
    return out


def children_of(block: Block) -> List[Block]:
    return block[block["type"]].get("children", [])


def without_children(block: Block) -> Block:
    body = {k: v for k, v in block[block["type"]].items() if k != "children"}
    return {"type": block["type"], block["type"]: body}


def count_blocks(blocks: List[Block]) -> int:
    return sum(1 + count_blocks(children_of(b)) for b in blocks)
