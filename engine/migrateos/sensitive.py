"""Credentials in Jira text: found before anything is written, so a person decides what reaches Notion.

Tickets collect pasted passwords, API keys and connection strings. Moving them into a new tool spreads
them to everyone with access. The scan runs in three stages, and only the middle one can need AI:

  1. Rules find candidates, and settle the certain ones: an AWS key, a private key block, a GitHub or
     Slack token is a credential whatever the surrounding text says; "password=<your password>" or
     "user:pass@localhost" is a placeholder by rule.
  2. What is left is a real question of meaning: is 'mongodb://admin:Xk29fQ@10.0.4.12' a working
     credential or an example in a bug report? That goes to the sensitivity agent (agents/sensitivity.py)
     as a masked excerpt: the value itself is never sent, only its shape ("10 characters, letters and
     digits") and the words around it. With the migration's data policy set to local only, nothing is
     sent and these stay 'unsure' for a person.
  3. Code applies the decision: credentials are replaced in the Notion copy by "[credential removed]",
     and Verify accepts exactly those words as missing, nothing else.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import asdict, dataclass
from typing import Any, Dict, Iterator, List, Optional, Tuple

from .compare import adf_text
from .wiki import wiki_plain

REMOVED = "[credential removed]"

# Certain by shape: these formats are only ever issued as credentials.
CERTAIN = [
    ("AWS access key", re.compile(r"\b(AKIA[0-9A-Z]{16})\b")),
    ("private key", re.compile(r"(-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY(?: BLOCK)?-----"
                               r"(?:(?!-----BEGIN)[\s\S]){1,20000}?-----END (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY(?: BLOCK)?-----)")),
    ("GitHub token", re.compile(r"\b(gh[pousr]_[A-Za-z0-9]{36,255})\b")),
    ("Slack token", re.compile(r"\b(xox[baprs]-[A-Za-z0-9-]{10,})\b")),
    ("Google API key", re.compile(r"\b(AIza[0-9A-Za-z_\-]{35})\b")),
    ("Stripe live key", re.compile(r"\b(sk_live_[0-9A-Za-z]{24,})\b")),
    ("JSON web token", re.compile(r"\b(eyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,})\b")),
]
# Candidates: may be real or an example; rules settle the obvious placeholders, AI the rest.
CANDIDATE = [
    ("password in a connection string",
     re.compile(r"\b(?:mongodb(?:\+srv)?|postgres(?:ql)?|mysql|mariadb|redis|rediss|amqp|amqps|mssql|sqlserver|"
                r"ftp|sftp|https?)://[^\s:/@\"'<>]+:([^\s@/\"'<>]+)@[^\s\"'<>]+", re.I)),
    ("password or secret setting",
     re.compile(r"\b(?:password|passwd|pwd|secret|client_secret|api[_-]?key|apikey|access[_-]?key|auth[_-]?token|"
                r"token)\b[\"']?\s*(?:=|:|=>)\s*[\"']?([^\s\"',;)}\]]{4,})", re.I)),
]
PLACEHOLDER_WORDS = {
    "password", "passwd", "pass", "pwd", "secret", "token", "apikey", "api_key", "key", "changeme", "change_me",
    "example", "test", "testing", "foo", "bar", "baz", "admin", "root", "user", "username", "mypassword",
    "yourpassword", "your_password", "pa55word", "123456", "1234", "12345678", "qwerty", "none", "null", "true",
    "false", "xxx", "xxxx", "xxxxx", "redacted", "hidden", "dummy", "sample", "abc", "abc123", "secret123",
}
PLACEHOLDER_SHAPES = [re.compile(p) for p in (
    r"^<[^>]*>$", r"^\$\{", r"^%\(", r"EXAMPLE$", r"^\$[A-Z_][A-Z0-9_]*$", r"^\{\{[^}]*\}\}$", r"^%[^%]+%$", r"^\*+$", r"^x+$",
    r"^\.+$", r"^\[[^\]]*\]$", r"^(your|my|the)[_-]", r"^<", r"^\$\(", r"^#+$")]


@dataclass
class Hit:
    id: str                 # stable: issue key, where, kind and value position
    issue_key: str
    where: str              # description, environment, summary, comment:<id>
    kind: str
    value: str              # kept only in the local store, never sent anywhere
    certainty: str          # certain, placeholder, candidate (then: real, example, unsure after review)
    excerpt: str            # masked: the value replaced by its shape
    reason: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def shape(value: str) -> str:
    """'10 characters: letters, digits' - what the agent sees instead of the value."""
    kinds = [n for n, ok in (("upper-case letters", any(c.isupper() for c in value)),
                             ("lower-case letters", any(c.islower() for c in value)),
                             ("digits", any(c.isdigit() for c in value)),
                             ("symbols", any(not c.isalnum() for c in value))) if ok]
    return f"{len(value)} characters: {', '.join(kinds)}; randomness {entropy(value):.1f} bits per character"


def entropy(value: str) -> float:
    counts = Counter(value)
    return -sum(n / len(value) * math.log2(n / len(value)) for n in counts.values()) if value else 0.0


def is_placeholder(value: str) -> bool:
    v = value.strip().strip("\"'`").strip()
    if v.lower() in PLACEHOLDER_WORDS or len(v) < 4:
        return True
    if any(p.search(v) for p in PLACEHOLDER_SHAPES):
        return True
    if len(set(v.lower())) <= 2:           # aaaa, 1111, abab
        return True
    return False


def certain_or_placeholder(kind: str, value: str) -> str:
    """A format match is certain, except for documented samples and illustrations of the format."""
    if value.endswith("EXAMPLE"):                       # AWS's documented sample keys
        return "placeholder"
    if kind == "private key":                           # a real key body is hundreds of base64 characters;
        body = re.sub(r"-----[^-]+-----|\s", "", value)  # 'here is the structure: -----BEGIN…' is not one
        if len(re.findall(r"[A-Za-z0-9+/=]", body)) < 200:
            return "placeholder"
    return "certain"


def mask(text: str, spans: List[Tuple[int, int]], target: Tuple[int, int]) -> str:
    """The text with every candidate value replaced by its shape; the one under review marked ⟦…⟧."""
    out, pos = [], 0
    for s, e in sorted(spans):
        out.append(text[pos:s])
        label = shape(text[s:e])
        out.append(f"⟦VALUE UNDER REVIEW: {label}⟧" if (s, e) == target else f"⟦other value: {len(text[s:e])} chars⟧")
        pos = e
    out.append(text[pos:])
    return "".join(out)


def excerpt(text: str, spans: List[Tuple[int, int]], target: Tuple[int, int], radius: int) -> str:
    s, e = target
    lo, hi = max(0, s - radius), min(len(text), e + radius)
    inner = [(a - lo, b - lo) for a, b in spans if a >= lo and b <= hi]
    body = mask(text[lo:hi], inner, (s - lo, e - lo))
    return ("…" if lo else "") + " ".join(body.split()) + ("…" if hi < len(text) else "")


def texts_of(issue: Dict[str, Any]) -> Iterator[Tuple[str, str]]:
    """(where, plain text) for every place a person writes free text on an issue."""
    f = issue["fields"]
    wiki = f.get("_wiki") or {}
    yield "summary", str(f.get("summary") or "")
    for fid in ("description", "environment"):
        if fid in wiki:
            yield fid, wiki_plain(wiki[fid])
        elif isinstance(f.get(fid), dict):
            yield fid, adf_text(f[fid])
        elif isinstance(f.get(fid), str):
            yield fid, f[fid]
    for c in (f.get("comment") or {}).get("comments", []):
        yield f"comment:{c['id']}", wiki_plain(c["body_wiki"]) if "body_wiki" in c else adf_text(c.get("body"))


def find(issues: List[Dict[str, Any]], radius: int = 120) -> List[Hit]:
    """Stage 1: every candidate, with the certain ones and the obvious placeholders settled by rule."""
    out: List[Hit] = []
    for issue in issues:
        for where, text in texts_of(issue):
            if not text:
                continue
            found: List[Tuple[int, int, str, str]] = []
            for kind, rx in CERTAIN:
                found += [(m.start(1), m.end(1), kind, certain_or_placeholder(kind, m.group(1)))
                          for m in rx.finditer(text)]
            taken = [(s, e) for s, e, _, _ in found]
            for kind, rx in CANDIDATE:
                for m in rx.finditer(text):
                    s, e = m.start(1), m.end(1)
                    if any(s < te and ts < e for ts, te in taken):
                        continue
                    taken.append((s, e))
                    found.append((s, e, kind, "placeholder" if is_placeholder(text[s:e]) else "candidate"))
            spans = [(s, e) for s, e, _, _ in found]
            for s, e, kind, certainty in found:
                out.append(Hit(f"{issue['key']}|{where}|{s}", issue["key"], where, kind, text[s:e], certainty,
                               excerpt(text, spans, (s, e), radius),
                               {"certain": f"{kind}: a format only used for credentials",
                                "placeholder": "an obvious placeholder (rule)"}.get(certainty, "")))
    return out


def review(hits: List[Hit], llm: Any, store: Any = None, mid: str = "", allowed: bool = True) -> List[Hit]:
    """Stage 2: candidates go to the sensitivity agent, masked. Each comes back real, example or unsure."""
    from .agents.sensitivity import SensitivityChecker
    from .ai.step import Item, StepRunner
    todo = [h for h in hits if h.certainty == "candidate"]
    if not todo:
        return hits
    if not allowed:
        for h in todo:
            h.certainty, h.reason = "unsure", "Not sent to AI: this migration's data policy is local only"
        return hits
    # Short neutral ids: seen live, models cut ids like 'TOOLS-444|description|123' at the '|'.
    items = [Item(f"c{n}", {"kind": h.kind, "excerpt": h.excerpt, "shape": shape(h.value)})
             for n, h in enumerate(todo, 1)]
    outcomes = StepRunner(llm, store, mid).run(SensitivityChecker(), items)
    for h, o in zip(todo, outcomes):
        v = o.answer.get("verdict")
        h.certainty = {"real": "real", "example": "example"}.get(v, "unsure")
        h.reason = (o.answer.get("reason") or "") if o.source != "fallback" else \
            "Not decided by AI (" + "; ".join(o.errors[:1]) + "); a person should look"
    return consolidate(hits)


CAUTION = {"certain": 4, "real": 3, "unsure": 2, "example": 1, "placeholder": 0}


def consolidate(hits: List[Hit]) -> List[Hit]:
    """The same value in the same issue gets one verdict, the most cautious of its copies. (Seen live: two
    copies of one password in a ticket judged 'real' and 'example'; removing only one would leak it.)"""
    worst: Dict[Tuple[str, str], Hit] = {}
    for h in hits:
        k = (h.issue_key, h.value)
        if k not in worst or CAUTION[h.certainty] > CAUTION[worst[k].certainty]:
            worst[k] = h
    for h in hits:
        w = worst[(h.issue_key, h.value)]
        if w is not h and CAUTION[w.certainty] > CAUTION[h.certainty]:
            h.certainty, h.reason = w.certainty, f"Same value as another copy in this issue: {w.reason}"
    return hits


def to_remove(hits: List[Dict[str, Any]], choice: str) -> List[Dict[str, Any]]:
    """Which values a decision removes. remove_all: everything not a placeholder or confirmed example;
    remove_confirmed: certain and AI-confirmed real only; keep: nothing."""
    if choice == "remove_all":
        return [h for h in hits if h["certainty"] in ("certain", "real", "unsure")]
    if choice == "remove_confirmed":
        return [h for h in hits if h["certainty"] in ("certain", "real")]
    return []


def redact_text(text: str, values: List[str]) -> str:
    for v in sorted(set(values), key=len, reverse=True):
        text = text.replace(v, REMOVED)
    return text


def redact_adf(node: Any, values: List[str]) -> Any:
    """The same document with every listed value replaced in its text nodes (structure untouched)."""
    if not values:
        return node
    if isinstance(node, list):
        return [redact_adf(n, values) for n in node]
    if not isinstance(node, dict):
        return node
    out = dict(node)
    if out.get("type") == "text" and isinstance(out.get("text"), str):
        out["text"] = redact_text(out["text"], values)
    if isinstance(out.get("attrs"), dict):  # links can carry the credential too
        out["attrs"] = {k: (redact_text(v, values) if isinstance(v, str) else v) for k, v in out["attrs"].items()}
    if isinstance(out.get("marks"), list):
        out["marks"] = [dict(m, attrs={k: (redact_text(v, values) if isinstance(v, str) else v)
                                       for k, v in (m.get("attrs") or {}).items()}) if m.get("attrs") else m
                        for m in out["marks"]]
    if "content" in out:
        out["content"] = redact_adf(out["content"], values)
    return out
