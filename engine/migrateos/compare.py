"""Comparison rules for the Loss Ledger (SPEC 7.2-7.4). Pure code, no network.

Two independent checks are made on every page body:

  * Words: the words of the *Jira source* must all appear in Notion, in order.
    This is read from the original ADF, not from our converter's output, so a
    converter bug that drops text is caught instead of being compared away.
  * Structure: the block list read back from Notion must equal the block list
    the approved rules produced (types, nesting, text). This catches anything
    Notion silently altered, truncated or dropped.

Normalizing (7.3) ignores repeated spaces, curly vs straight quotes and
equivalent Unicode forms. It never ignores words, numbers, dates, addresses,
code or order.
"""
from __future__ import annotations

import difflib
import re
import unicodedata
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence, Tuple

QUOTES = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"'})

Element = Tuple[str, int, str]   # (block type, depth, text)


def normalize(s: str) -> str:
    s = unicodedata.normalize("NFC", s or "").translate(QUOTES)
    return re.sub(r"\s+", " ", s).strip()


def words(s: str) -> List[str]:
    """Words and numbers, in order. Letters, digits and combining marks form words; emoji and other
    pictographs count as words of their own; punctuation and operators (+ | [ ] { } < > =) only
    separate words. So "Ubuntu 20+." and "Translate[TDocument,TOutput]" compare by their words,
    and a missing word or number is still caught (SPEC 7.3)."""
    out: List[str] = []
    cur: List[str] = []
    for ch in normalize(s):
        cat = unicodedata.category(ch)
        if ch.isalnum() or cat in ("Mn", "Mc") or ch == "\u200d":
            cur.append(ch)
            continue
        if cur:
            out.append("".join(cur))
            cur = []
        if cat == "So":
            out.append(ch)
    if cur:
        out.append("".join(cur))
    return out


def _strip_punct(w: str) -> str:
    start, end = 0, len(w)
    while start < end and unicodedata.category(w[start]).startswith("P"):
        start += 1
    while end > start and unicodedata.category(w[end - 1]).startswith("P"):
        end -= 1
    return w[start:end]


def missing_words(source: Sequence[str], dest: Sequence[str]) -> List[str]:
    """Source words not matched, in order, by the destination. Words split or joined differently but with
    exactly the same characters count as matched ('g it' where markup split 'git')."""
    sm = difflib.SequenceMatcher(None, list(source), list(dest), autojunk=False)
    matched = [False] * len(source)
    for op, a1, a2, b1, b2 in sm.get_opcodes():
        if op == "equal" or (op == "replace" and "".join(source[a1:a2]) == "".join(dest[b1:b2])):
            for i in range(a1, a2):
                matched[i] = True
    return [w for w, ok in zip(source, matched) if not ok]


# ---- source side (Jira ADF) ----------------------------------------------------

def adf_text(node: Any) -> str:
    """Every piece of visible text in an ADF document, block boundaries as spaces."""
    if isinstance(node, list):
        return " ".join(adf_text(n) for n in node)
    if not isinstance(node, dict):
        return ""
    kind = node.get("type")
    attrs = node.get("attrs") or {}
    if kind == "text":
        return node.get("text", "")
    if kind in ("mention", "status", "emoji"):
        return attrs.get("text") or attrs.get("shortName", "")
    if kind == "inlineCard":
        return attrs.get("url", "")
    if kind == "hardBreak":
        return " "
    inner = "".join(adf_text(c) if c.get("type") in INLINE else " " + adf_text(c) + " "
                    for c in node.get("content", []) if isinstance(c, dict))
    return inner


INLINE = {"text", "mention", "status", "emoji", "inlineCard", "hardBreak"}


# ---- Notion side (blocks, as written or as read back) ----------------------------

def rich_plain(items: List[Dict[str, Any]]) -> str:
    out = []
    for i in items or []:
        if i.get("type") == "equation":  # our superscript/subscript: '^{\text{2}}' reads as '2'
            expr = (i.get("equation") or {}).get("expression") or i.get("plain_text", "")
            m = re.fullmatch(r"[\^_]\{\\text\{(.*)\}\}", expr)
            out.append(m.group(1) if m else expr)
        elif "plain_text" in i:
            out.append(i["plain_text"])
        elif i.get("type", "text") == "text":
            out.append((i.get("text") or {}).get("content", ""))
        else:
            out.append(i.get("plain_text", ""))
    return "".join(out)


def block_text(b: Dict[str, Any]) -> str:
    t = b["type"]
    body = b.get(t) or {}
    if t == "table_row":
        return " | ".join(rich_plain(c) for c in body.get("cells", []))
    if t == "table":
        return f"{body.get('table_width')} columns" + (", header row" if body.get("has_column_header") else "")
    return rich_plain(body.get("rich_text", []))


def elements(blocks: List[Dict[str, Any]], depth: int = 0, skip=None) -> List[Element]:
    """Flatten a block tree (children under block[type]['children']) to comparable elements."""
    out: List[Element] = []
    for b in blocks:
        if skip and skip(b):
            continue
        t = b["type"]
        text = block_text(b)
        out.append((t, depth, text if t == "code" else normalize(text)))  # code: exact, spaces included
        out.extend(elements((b.get(t) or {}).get("children", []), depth + 1, skip))
    return out


def element_words(els: List[Element]) -> List[str]:
    out: List[str] = []
    for t, _, text in els:
        if t == "table":
            continue  # "3 columns" is our label, not page text
        out.extend(words(text.replace(" | ", " ")))
    return out


def diff_elements(want: List[Element], got: List[Element], limit: int = 3) -> List[str]:
    """Plain-language differences between expected and read-back structure."""
    sm = difflib.SequenceMatcher(None, want, got, autojunk=False)
    out = []
    for op, a1, a2, b1, b2 in sm.get_opcodes():
        if op == "equal":
            continue
        if op == "delete":
            out.append(f"missing in Notion: {_show(want[a1:a2])}")
        elif op == "insert":
            out.append(f"extra in Notion: {_show(got[b1:b2])}")
        else:
            out.append(f"expected {_show(want[a1:a2])}, found {_show(got[b1:b2])}")
        if len(out) >= limit:
            break
    return out


def _show(els: List[Element]) -> str:
    first = els[0]
    text = first[2] if len(first[2]) <= 40 else first[2][:37] + "..."
    more = f" (+{len(els) - 1} more)" if len(els) > 1 else ""
    return f"{first[0]} at depth {first[1]} \"{text}\"{more}"


# ---- property values ---------------------------------------------------------------

def prop_plain(p: Optional[Dict[str, Any]]) -> str:
    if not p:
        return ""
    t = p.get("type") or next((k for k in ("title", "rich_text") if k in p), None)
    return rich_plain(p.get(t) or []) if t in ("title", "rich_text") else ""


def prop_items(p: Optional[Dict[str, Any]]) -> int:
    if not p:
        return 0
    t = p.get("type") or next((k for k in ("title", "rich_text", "relation") if k in p), "")
    v = p.get(t)
    return len(v) if isinstance(v, list) else 0


def same_instant(a: str, b: str) -> bool:
    """Dates compare by moment, so '+0000' and '+00:00' or '.000' differences do not count."""
    if a == b:
        return True
    pa, pb = _parse_dt(a), _parse_dt(b)
    return pa is not None and pb is not None and pa == pb


def same_minute(a: str, b: str) -> bool:
    pa, pb = _parse_dt(a), _parse_dt(b)
    return pa is not None and pb is not None and pa.replace(second=0, microsecond=0) == pb.replace(second=0, microsecond=0)


def _parse_dt(s: str) -> Optional[datetime]:
    s = (s or "").strip().replace("Z", "+00:00")
    m = re.match(r"^(.*[T ]\d{2}:\d{2}:\d{2})(\.\d+)?([+-]\d{2}):?(\d{2})$", s)
    if m:
        frac = (m.group(2) or "")[:7].ljust(7, "0") if m.group(2) else ""
        s = f"{m.group(1)}{frac}{m.group(3)}:{m.group(4)}"
    try:
        return datetime.fromisoformat(s)
    except ValueError:
        return None


def same_number(a: Any, b: Any) -> bool:
    try:
        return float(a) == float(b)
    except (TypeError, ValueError):
        return False
