"""Jira wiki markup (Data Center / Server, REST v2) -> ADF. Pure code.

Jira Data Center stores descriptions and comments as wiki markup, while Jira
Cloud uses ADF. Converting wiki markup to ADF here means every later stage
(transform, load, verify) handles one format.

`wiki_plain` is a deliberately separate, much simpler reading of the same text
(markup stripped, words kept). Verify compares Notion against it, so a bug in
this parser that drops words is caught instead of being compared away.

Covered: headings, paragraphs and line breaks, bold/italic/strike/underline/
monospace/sup/sub/citation, colour, links, user mentions, images, nested
bullet and numbered lists, tables, {code}, {noformat}, {quote}, bq., {panel},
horizontal rules. Unknown {macros} keep their text.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

Node = Dict[str, Any]

BLOCK_MACRO = re.compile(r"^\s*\{(code|noformat|quote|panel)(?::([^}]*))?\}\s*(.*)$")
MID_MACRO = re.compile(r"^(.*?\S.*?)(?<!\\)\{(?:code|noformat|quote|panel)(?::[^}]*)?\}")
HEADING = re.compile(r"^\s*h([1-6])\.\s+(.*)$")
LIST = re.compile(r"^\s*([*#-]+)\s+(.*)$")
TABLE = re.compile(r"^\s*\|")
RULE = re.compile(r"^\s*-{4,}\s*$")
BQ = re.compile(r"^\s*bq\.\s+(.*)$")


def wiki_to_adf(text: Optional[str]) -> Optional[Node]:
    if text is None:
        return None
    if not text.strip():
        return {"type": "doc", "version": 1, "content": []}
    return {"type": "doc", "version": 1, "content": _blocks(text.replace("\r\n", "\n").split("\n"))}


# ---- blocks -----------------------------------------------------------------------

def _blocks(lines: List[str]) -> List[Node]:
    lines = list(lines)  # text sharing a line with a macro is split onto lines of its own below
    out: List[Node] = []
    para: List[str] = []
    i = 0

    def flush() -> None:
        if para:
            out.append({"type": "paragraph", "content": _inline("\n".join(para))})
            para.clear()

    while i < len(lines):
        line = lines[i]
        mid = MID_MACRO.match(line)
        if mid and not TABLE.match(line):     # 'For example:{code}...': the text first, then the block
            lines[i:i + 1] = [mid.group(1), line[mid.end(1):]]
            line = lines[i]
        m = BLOCK_MACRO.match(line)
        if m:
            flush()
            name, params, rest = m.group(1), m.group(2) or "", m.group(3)
            body, i, after = _until_close(lines, i, name, rest)
            out.append(_macro(name, params, body))
            if after.strip():                 # '{code}We should also...': text after the closing tag
                lines.insert(i, after)
            continue
        if not line.strip():
            flush()
        elif RULE.match(line):
            flush()
            out.append({"type": "rule"})
        elif HEADING.match(line):
            flush()
            hm = HEADING.match(line)
            out.append({"type": "heading", "attrs": {"level": int(hm.group(1))}, "content": _inline(hm.group(2))})
        elif BQ.match(line):
            flush()
            out.append({"type": "blockquote", "content": [{"type": "paragraph",
                                                            "content": _inline(BQ.match(line).group(1))}]})
        elif LIST.match(line) and not _is_strike_line(line):
            flush()
            items = []
            while i < len(lines) and LIST.match(lines[i]) and not _is_strike_line(lines[i]):
                lm = LIST.match(lines[i])
                items.append((lm.group(1), lm.group(2)))
                i += 1
            out.extend(_lists(items))
            continue
        elif TABLE.match(line):
            flush()
            rows = []
            while i < len(lines) and TABLE.match(lines[i]):
                rows.append(lines[i])
                i += 1
            out.append(_table(rows))
            continue
        else:
            para.append(line)
        i += 1
    flush()
    return out


def _is_strike_line(line: str) -> bool:
    """'-struck text-' is strikethrough, not a '-' bullet."""
    s = line.strip()
    return s.startswith("-") and not s.startswith("- ") and not s.startswith("--")


def _until_close(lines: List[str], i: int, name: str, rest: str) -> Tuple[List[str], int, str]:
    """(lines inside the macro, next line, text after the closing tag on the same line)."""
    close = "{" + name + "}"
    body: List[str] = []
    if close in rest:  # {code}x{code} on one line
        at = rest.index(close)
        return [rest[:at]], i + 1, rest[at + len(close):]
    if rest:
        body.append(rest)
    i += 1
    while i < len(lines):
        if close in lines[i]:
            at = lines[i].index(close)
            before = lines[i][:at]
            if before.strip():
                body.append(before)
            return body, i + 1, lines[i][at + len(close):]
        body.append(lines[i])
        i += 1
    return body, i, ""  # unclosed: everything to the end


def _params(params: str) -> Dict[str, str]:
    out = {}
    for part in params.split("|"):
        k, eq, v = part.partition("=")
        if eq:
            out[k.strip()] = v.strip()
        elif k.strip():
            out.setdefault("_", k.strip())
    return out


def _macro(name: str, params: str, body: List[str]) -> Node:
    if name in ("code", "noformat"):
        lang = _params(params).get("_", "") if name == "code" else ""
        node: Node = {"type": "codeBlock", "content": [{"type": "text", "text": "\n".join(body)}]}
        if lang:
            node["attrs"] = {"language": lang.lower()}
        return node
    if name == "quote":
        return {"type": "blockquote", "content": _blocks(body) or [{"type": "paragraph", "content": []}]}
    p = _params(params)
    content = _blocks(body)
    if p.get("title"):
        content.insert(0, {"type": "paragraph", "content": [
            {"type": "text", "text": p["title"], "marks": [{"type": "strong"}]}]})
    return {"type": "panel", "attrs": {"panelType": "info"}, "content": content}


def _lists(items: List[Tuple[str, str]]) -> List[Node]:
    """Markers like '*', '**', '#', '*#' -> nested bulletList / orderedList."""
    root: List[Node] = []
    stack: List[Tuple[str, Node]] = []  # (marker prefix, list node)
    for marker, text in items:
        depth = len(marker)
        while stack and (len(stack[-1][0]) > depth or len(stack[-1][0]) == depth and
                         _kind(stack[-1][0]) != _kind(marker)):
            stack.pop()
        while len(stack) < depth:
            prefix = marker[:len(stack) + 1]
            lst = {"type": _kind(prefix), "content": []}
            if stack:
                parent_list = stack[-1][1]
                if not parent_list["content"]:
                    parent_list["content"].append({"type": "listItem", "content": [{"type": "paragraph",
                                                                                     "content": []}]})
                parent_list["content"][-1]["content"].append(lst)
            else:
                root.append(lst)
            stack.append((prefix, lst))
        stack[-1][1]["content"].append({"type": "listItem",
                                        "content": [{"type": "paragraph", "content": _inline(text)}]})
    return root


def _kind(marker: str) -> str:
    return "orderedList" if marker[-1] == "#" else "bulletList"


def _table(rows: List[str]) -> Node:
    out = []
    for row in rows:
        s = row.strip()
        cells: List[Tuple[bool, str]] = []
        for m in re.finditer(r"(\|\|?)([^|]*)", s):
            sep, text = m.group(1), m.group(2)
            if not text.strip() and m.end() == len(s):
                continue  # trailing separator
            cells.append((sep == "||", text.strip()))
        out.append({"type": "tableRow", "content": [
            {"type": "tableHeader" if head else "tableCell",
             "content": [{"type": "paragraph", "content": _inline(text)}]} for head, text in cells]})
    return {"type": "table", "content": out}


# ---- inline ---------------------------------------------------------------------------

def _wrap(sym: str) -> str:
    s = re.escape(sym)
    return rf"(?<![\w{s}]){s}(?=\S)(.+?)(?<=\S){s}(?![\w{s}])"


INLINE = re.compile("|".join([
    r"(?P<br>\\\\)",
    r"(?P<esc>\\[*_+\-^~?{}\[\]!|])",
    r"\[~(?P<mention>[^\]]+)\]",
    r"\[(?P<link>[^\]\n]+)\]",
    r"!(?P<image>[^!\s][^!\n]*)!",
    r"\{\{(?P<mono>.+?)\}\}",
    r"\{color(?::(?P<color>[^}]*))?\}(?P<colored>.*?)\{color\}",
    r"\?\?(?P<cite>.+?)\?\?",
    "(?P<strong>" + _wrap("*") + ")",
    "(?P<em>" + _wrap("_") + ")",
    "(?P<strike>" + _wrap("-") + ")",
    "(?P<under>" + _wrap("+") + ")",
    r"(?P<sup>\^(?=\S)(?:[^^\n]+?)(?<=\S)\^)",     # may sit inside a word: x^2^
    r"(?P<sub>~(?=\S)(?:[^~\n]+?)(?<=\S)~)",       # H~2~O
]), re.S)

WRAPPED = {"strong": "strong", "em": "em", "strike": "strike", "under": "underline", "sup": "sup", "sub": "sub"}


def _inline(text: str, marks: Optional[List[Node]] = None) -> List[Node]:
    marks = marks or []
    out: List[Node] = []

    def add(t: str, extra: Optional[List[Node]] = None) -> None:
        if not t:
            return
        parts = t.split("\n")
        for n, part in enumerate(parts):
            if n:
                out.append({"type": "hardBreak"})
            if part:
                node: Node = {"type": "text", "text": part}
                m = marks + (extra or [])
                if m:
                    node["marks"] = m
                out.append(node)

    pos = 0
    for m in INLINE.finditer(text):
        add(text[pos:m.start()])
        pos = m.end()
        g = m.groupdict()
        if g["br"]:
            out.append({"type": "hardBreak"})
        elif g["esc"]:
            add(g["esc"][1])
        elif g["mention"]:
            out.append({"type": "mention", "attrs": {"id": g["mention"], "text": "@" + g["mention"]}})
        elif g["link"]:
            label, _, target = g["link"].partition("|")
            target = (target or label).strip()
            label = label if label.strip() else target     # [|https://...]: an empty label shows the address
            if target.startswith("^"):
                add(label.lstrip("^"))  # link to an attachment: keep its name
            elif re.match(r"^(https?://|mailto:)", target):
                out.extend(_inline(label if _ else target, marks + [{"type": "link", "attrs": {"href": target}}]))
            elif _ or re.match(r"^[A-Z][A-Z0-9_]+-\d+$", target):
                add(label)  # [text|page] or [ISSUE-1]: Jira shows the text
            else:
                add(f"[{g['link']}]")  # not a link (e.g. Translate[TDocument,TOutput] in a stack trace): keep as typed
        elif g["image"]:
            out.append({"type": "mediaInline", "attrs": {"alt": g["image"].split("|")[0]}})
        elif g["mono"] is not None:
            add(g["mono"], [{"type": "code"}])
        elif g["colored"] is not None:
            out.extend(_inline(g["colored"], marks + [{"type": "textColor", "attrs": {"color": g["color"] or ""}}]))
        elif g["cite"]:
            out.extend(_inline("— " + g["cite"], marks + [{"type": "em"}]))
        else:
            for name, mark in WRAPPED.items():
                if g[name]:
                    body = g[name][1:-1]
                    mk = {"type": "subsup", "attrs": {"type": mark}} if mark in ("sup", "sub") else {"type": mark}
                    out.extend(_inline(body, marks + [mk]))
                    break
    add(text[pos:])
    return out


# ---- independent plain reading (for verify) --------------------------------------------

def wiki_plain(text: Optional[str]) -> str:
    """Visible words of wiki markup, read with simple substitutions (not the parser above)."""
    if not text:
        return ""
    s = text
    s = re.sub(r"\{(code|noformat|quote|panel|color)(:[^}]*)?\}", " ", s)
    s = re.sub(r"^\s*(h[1-6]|bq)\.\s", " ", s, flags=re.M)
    s = re.sub(r"^\s*[*#-]+\s", " ", s, flags=re.M)
    s = re.sub(r"!\S[^!\n]*!", " ", s)                         # images move as attachments
    s = re.sub(r"\[~([^\]]+)\]", r" @\1 ", s)
    s = re.sub(r"\[([^\]|\n]+)\|[^\]\n]+\]", r" \1 ", s)       # [label|target] -> label
    s = re.sub(r"\[\^?([^\]\n]+)\]", r" \1 ", s)
    s = re.sub(r"\\\\", " ", s)
    s = re.sub(r"\\([^\w\s])", r"\1", s)                       # \* is an escape; C:\Users is not
    s = re.sub(r"\?\?", " ", s)
    s = re.sub(r"(?<!\w)\+(?=\S)|(?<=\S)\+(?!\w)", " ", s)
    s = re.sub(r"([\^~])([^\s^~]+)\1", r"\2", s)               # x^2^ -> x2; '50~60' keeps both numbers
    s = s.replace("|", " ").replace("{{", " ").replace("}}", " ")
    s = re.sub(r"^\s*-{4,}\s*$", " ", s, flags=re.M)
    return s
