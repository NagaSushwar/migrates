"""Stage 5: Transform (pure code).

Snapshot issue + approved plan -> everything needed to write one Notion page:
properties, body blocks, relations, comments, files, and change notes for the
Loss Ledger. Same inputs always give the same output and the same hash, which
is how reruns know what is already written.
"""
from __future__ import annotations

import copy
import json
import math
import mimetypes
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from .notion.blocks import Converter, adf_to_blocks, fit_rich, merge_runs, simple, text_items
from .profile import value_texts
from .store import Store, content_hash

KEY_PROP = "Jira key"
LINKS_PROP = "Link details"
EXACT_PROP = "Exact times (Jira)"     # Notion date properties keep minutes; the full timestamp lives here
WEB_LINKS_PROP = "Web links"
HISTORY_TITLE = "Jira history"
FROZEN_SUFFIX = " (Jira value)"
DEFAULT_FILE_CAP = 5 * 1024 ** 3   # paid-plan limit per Notion's docs; the run reads the real one
ATTACHMENT_CAPTION = "Jira attachment "

# Without people matching, people are written as text. With it, a People property holds the
# matched members and "<name> (Jira)" keeps every name as text, so nobody is dropped.
SCHEMA_TYPES = {"title": "title", "rich_text": "rich_text", "number": "number", "select": "select",
                "multi_select": "multi_select", "date": "date", "url": "url", "email": "email",
                "checkbox": "checkbox", "people": "rich_text"}


@dataclass
class PagePlan:
    key: str
    properties: Dict[str, Any]
    body: List[Dict[str, Any]]
    relations: Dict[str, List[str]] = field(default_factory=dict)
    comments: List[Dict[str, Any]] = field(default_factory=list)
    files: List[Dict[str, Any]] = field(default_factory=list)
    history: List[Dict[str, Any]] = field(default_factory=list)   # one toggle block, or nothing
    left_out: Optional[str] = None            # why the whole issue is not moved (a person's decision)
    restricted: Optional[str] = None          # security level: goes to the locked Restricted area
    restricted_comments: List[Dict[str, Any]] = field(default_factory=list)
    left_out_comments: Dict[str, str] = field(default_factory=dict)   # comment id -> why
    notes: Dict[str, List[str]] = field(default_factory=lambda: defaultdict(list))

    @property
    def page_hash(self) -> str:
        return content_hash({"p": self.properties})

    @property
    def body_hash(self) -> str:
        return content_hash({"b": self.body})


def property_entries(plan: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [e for e in plan["entries"] if e["notion_type"] in SCHEMA_TYPES]


def effective_plan(plan: Dict[str, Any]) -> Dict[str, Any]:
    """The approved plan as a run applies it: the person's choices of what to bring over become entries.
      include_jira_values: every value Jira calculates or keeps for itself (Rank, Votes, Watchers, Last
          commenter, script fields...) is copied as text, frozen as it was at the scan;
      include_web_links: links Jira keeps outside the fields become a 'Web links' property;
      include_history: every change ever made goes on the page, under 'Jira history'."""
    p = copy.deepcopy(plan)
    opts = p.get("options") or {}
    taken = {(e.get("notion_name") or "").casefold() for e in p["entries"]}
    taken |= {KEY_PROP.casefold(), LINKS_PROP.casefold(), EXACT_PROP.casefold()}

    def unique(name: str, fid: str) -> str:
        out = name if name.casefold() not in taken else f"{name} [{fid}]"
        taken.add(out.casefold())
        return out

    if opts.get("include_jira_values"):
        for e in p["entries"]:
            if e.get("internal"):
                e.update(notion_type="rich_text", frozen=True, internal=False,
                         notion_name=unique(f"{e['jira_name']}{FROZEN_SUFFIX}", e["field_id"]),
                         reason=f"Frozen copy of Jira's value at the scan ({e.get('reason', '')})")
    if opts.get("include_web_links", True):
        p["entries"].append({"field_id": "_remotelinks", "jira_name": "Web links", "notion_type": "rich_text",
                             "notion_name": unique(WEB_LINKS_PROP, "_remotelinks"), "decided_by": "code",
                             "reason": "Links Jira keeps outside the fields (Confluence pages, web pages)"})
    if opts.get("include_history"):
        p["entries"].append({"field_id": "_changelog", "jira_name": "History", "notion_type": "page_history",
                             "notion_name": None, "decided_by": "code",
                             "reason": "Every change made to the issue, under 'Jira history' on its page"})
    return p


def people_text_name(name: str) -> str:
    return f"{name} (Jira)"


def is_attachment_block(b: Dict[str, Any]) -> bool:
    if b.get("type") != "file":
        return False
    cap = "".join(i.get("plain_text") or (i.get("text") or {}).get("content", "")
                  for i in (b.get("file") or {}).get("caption", []))
    return cap.startswith(ATTACHMENT_CAPTION)


def is_history_block(b: Dict[str, Any]) -> bool:
    if b.get("type") != "toggle":
        return False
    title = "".join(i.get("plain_text") or (i.get("text") or {}).get("content", "")
                    for i in (b.get("toggle") or {}).get("rich_text", []))
    return title.startswith(HISTORY_TITLE)


def is_not_page_text(b: Dict[str, Any]) -> bool:
    """Blocks a run adds after the page text (attachments, the history section): page-text rewrites and
    checks leave them alone."""
    return is_attachment_block(b) or is_history_block(b)


def database_schema(plan: Dict[str, Any], people_mode: bool = False) -> Dict[str, Any]:
    """Properties of the database. Relations are added after, once the data source exists."""
    props: Dict[str, Any] = {}
    for e in property_entries(plan):
        if e["notion_type"] == "people" and people_mode:
            props[e["notion_name"]] = {"people": {}}
            props[people_text_name(e["notion_name"])] = {"rich_text": {}}
        else:
            props[e["notion_name"]] = {SCHEMA_TYPES[e["notion_type"]]: {}}
    props[KEY_PROP] = {"rich_text": {}}
    if any(e["notion_type"] == "relation" for e in plan["entries"]):
        props[LINKS_PROP] = {"rich_text": {}}
    if any(e["notion_type"] == "date" for e in plan["entries"]):
        props[EXACT_PROP] = {"rich_text": {}}
    return props


def relation_schema(names: List[str], data_source_id: str) -> Dict[str, Any]:
    """Relation properties (Parent, Epic Link, one per issue-link type), all pointing at this database.
    VERIFY on first live run: relation request shape for the 2025-09-03+ API."""
    return {n: {"relation": {"data_source_id": data_source_id, "single_property": {}}} for n in names}


def link_phrase(link: Dict[str, Any]) -> str:
    """How Jira reads a link from this issue's side: 'blocks', 'is blocked by', 'relates to'."""
    t = link.get("type") or {}
    phrase = (t.get("outward") if "outwardIssue" in link else t.get("inward")) or t.get("name") or "links to"
    phrase = " ".join(phrase.split())
    return phrase[:1].upper() + phrase[1:]


RENAMED_NOTE = "uploaded as"
SECONDS_NOTE = "Notion keeps dates to the minute; seconds dropped"

# File types Notion's File Upload API accepts: Notion's published list, plus what a live probe
# confirmed (zip, gz, tar, json, md, csv, html, xml). Refused live: bin, js, py, log, out, diff,
# patch, bson, tgz, vcf, unusual extensions and no extension. Anything not listed here is sent as
# .txt (text) or inside a .zip (binary), so its content always arrives unchanged.
SAFE_EXT = {
    "pdf", "txt", "json", "csv", "md", "html", "htm", "xml", "rtf",
    "doc", "dot", "docx", "dotx", "xls", "xlt", "xla", "xlsx", "xltx", "ppt", "pot", "pps", "ppa", "pptx", "potx",
    "gif", "heic", "jpeg", "jpg", "png", "svg", "tif", "tiff", "webp", "ico", "bmp",
    "aac", "adts", "mid", "midi", "mp3", "mpga", "m4a", "m4b", "oga", "ogg", "wav", "wma",
    "amv", "asf", "wmv", "avi", "f4v", "flv", "gifv", "m4v", "mp4", "mkv", "webm", "mov", "qt", "mpeg",
    "zip", "gz", "tar",
}
STD_MIME = {"md": "text/markdown", "csv": "text/csv", "json": "application/json", "gz": "application/gzip",
            "tar": "application/x-tar", "zip": "application/zip", "txt": "text/plain", "heic": "image/heic"}


@dataclass(frozen=True)
class UploadForm:
    """How one attachment is sent to Notion. wrap 'zip': the original file, unchanged, inside a zip."""
    name: str
    mime: str
    wrap: str = ""

    def renamed(self, original: str) -> bool:
        return self.name != original


def file_ext(name: str) -> str:
    return name.rsplit(".", 1)[1].lower() if "." in name.strip(".") else ""


def zip_member(a: Dict[str, Any]) -> str:
    return re.sub(r"[\\/]", "_", a["filename"]) or "file"


def upload_forms(a: Dict[str, Any], is_text) -> List[UploadForm]:
    """The ways to send one attachment, best first. The loader tries the next one if Notion still
    refuses (its list is not fully published). is_text() is only called when a rename is needed."""
    name = a["filename"]
    ext = file_ext(name)
    out: List[UploadForm] = []
    if ext in SAFE_EXT:
        mime = STD_MIME.get(ext) or mimetypes.guess_type(f"x.{ext}")[0] or a.get("mimeType") \
            or "application/octet-stream"
        out.append(UploadForm(name, mime))
        if ext == "txt":
            return out + [UploadForm(f"{name}.zip", "application/zip", "zip")]
    if is_text():
        out.append(UploadForm(f"{name}.txt", "text/plain"))
    out.append(UploadForm(f"{name}.zip", "application/zip", "zip"))
    return out


def looks_like_text(path) -> bool:
    """UTF-8 throughout and no NUL bytes: safe to show as a .txt file."""
    import codecs
    dec = codecs.getincrementaldecoder("utf-8")()
    try:
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                if b"\x00" in chunk:
                    return False
                dec.decode(chunk)
            dec.decode(b"", final=True)
    except UnicodeDecodeError:
        return False
    return True


def has_seconds(iso: str) -> bool:
    m = re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:(\d{2})(\.\d+)?", iso or "")
    return bool(m) and (m.group(1) != "00" or bool(m.group(2) and m.group(2).strip(".0")))


def attachment_marker(a: Dict[str, Any]) -> str:
    return f"{ATTACHMENT_CAPTION}{a['id']}:"


def attachment_caption(a: Dict[str, Any], form: Optional[UploadForm] = None) -> str:
    """'Jira attachment 9001: log.txt, uploaded by Asha Rao on 2024-06-05'. The marker finds it again.
    When Notion does not take the file as it is, the caption says exactly how it was sent."""
    who = (a.get("author") or {}).get("displayName")
    when = (a.get("created") or "")[:10]
    extra = ", uploaded" + (f" by {who}" if who else "") + (f" on {when}" if when else "") if who or when else ""
    caption = f"{attachment_marker(a)} {a['filename']}{extra}"
    if form and form.wrap == "zip":
        caption += (f" ({RENAMED_NOTE} {form.name}: a zip holding the original file unchanged, because Notion"
                    " does not accept this file type)")
    elif form and form.renamed(a["filename"]):
        caption += (f" ({RENAMED_NOTE} {form.name}: same content, because Notion does not accept this"
                    " file type)")
    return caption


class Transformer:
    def __init__(self, plan: Dict[str, Any], issues: List[Dict[str, Any]],
                 people: Optional[Dict[str, str]] = None, file_cap: Optional[int] = None,
                 jira_url: Optional[str] = None, rules: Any = None):
        from .preflight import RunRules
        from .permissions import issue_level
        self.plan = plan
        self.rules = rules or RunRules()
        # Issues kept out of the main database by a permissions decision: links to them stay text.
        self.walled = {i["key"] for i in issues
                       if self.rules.issue_action.get(issue_level(i) or "") in ("leave_out", "restricted_area")}
        self.jira_url = (jira_url or "").rstrip("/") or None   # issue keys link back to Jira when known
        self.people = people            # None = people as text
        self.file_cap = file_cap or DEFAULT_FILE_CAP
        self.keys = {i["key"] for i in issues}
        self.prefixes = {k.rsplit("-", 1)[0] for k in self.keys}
        self.link_names = self._link_names(issues)  # phrase -> property name, one per link type and direction
        self.canonical = self._canonical_options(issues)

    def _link_names(self, issues: List[Dict[str, Any]]) -> Dict[str, str]:
        """One relation property per link type and direction that links two issues of this project,
        e.g. 'Blocks' and 'Is blocked by', so links stay filterable in Notion."""
        if not any(e["notion_type"] == "relation" and e["field_id"] == "issuelinks" for e in self.plan["entries"]):
            return {}
        taken = {(e.get("notion_name") or "").casefold() for e in self.plan["entries"]}
        taken |= {KEY_PROP.casefold(), LINKS_PROP.casefold()}
        taken |= {people_text_name(e["notion_name"]).casefold() for e in self.plan["entries"]
                  if e["notion_type"] == "people" and e.get("notion_name")}
        out: Dict[str, str] = {}
        for issue in issues:
            for link in issue["fields"].get("issuelinks") or []:
                other = link.get("outwardIssue") or link.get("inwardIssue") or {}
                phrase = link_phrase(link)
                if other.get("key") in self.keys and phrase not in out:
                    name = phrase if phrase.casefold() not in taken else f"{phrase} (link)"
                    out[phrase] = name
                    taken.add(name.casefold())
        return dict(sorted(out.items()))

    def relation_names(self) -> List[str]:
        """Every relation property this database needs."""
        names = [e["notion_name"] for e in self.plan["entries"]
                 if e["notion_type"] == "relation" and e["field_id"] != "issuelinks"]
        return names + list(self.link_names.values())

    def _canonical_options(self, issues: List[Dict[str, Any]]) -> Dict[str, Dict[str, str]]:
        """Values differing only by case/spaces share one option, spelled the most common way."""
        out: Dict[str, Dict[str, str]] = {}
        for e in self.plan["entries"]:
            if e["notion_type"] not in ("select", "multi_select"):
                continue
            counts: Counter = Counter()
            for issue in issues:
                for t in value_texts(issue["fields"].get(e["field_id"])):
                    counts[t.strip()] += 1
            groups: Dict[str, List[str]] = defaultdict(list)
            for v in counts:
                groups[v.casefold()].append(v)
            out[e["field_id"]] = {}
            for variants in groups.values():
                best = sorted(variants, key=lambda v: (-counts[v], v))[0]
                for v in variants:
                    out[e["field_id"]][v] = best
        return out

    def page(self, issue: Dict[str, Any]) -> PagePlan:
        from .permissions import comment_tag, issue_level
        issue = self.redacted(issue)
        f = issue["fields"]
        pp = PagePlan(issue["key"], {}, [])
        level = issue_level(issue)
        action = self.rules.issue_action.get(level or "")
        v = self.rules.preflight_version
        if action == "leave_out":
            pp.left_out = f"Left out by decision (pre-flight v{v}): security level '{level}' in Jira"
        elif action == "restricted_area":
            pp.restricted = level
        for e in self.plan["entries"]:
            kind, fid = e["notion_type"], e["field_id"]
            value = f.get(fid)
            if kind == "people" and self.people is not None:
                self.people_value(e, value, pp)
            elif kind in SCHEMA_TYPES:
                prop = self.prop_value(e, value, pp.notes[fid])
                if prop is not None:
                    pp.properties[e["notion_name"]] = prop
            elif kind == "relation":
                self.relations(e, value, pp)
            elif kind == "page_body":
                blocks, changes = adf_to_blocks(value, {a["filename"]: a for a in f.get("attachment") or []})
                pp.body.extend(blocks)
                pp.notes[fid].extend(changes)
            elif kind == "page_comments" and self.plan["options"].get("include_comments", True):
                for c in (value or {}).get("comments", []):
                    tag = comment_tag(c)
                    choice = self.rules.comment_action.get(tag) if tag else None
                    if choice == "leave_out":
                        pp.left_out_comments[c["id"]] = (f"Left out by decision (pre-flight v{v}): visible only to "
                                                         f"{tag.replace(':', ' ')} in Jira")
                    elif choice == "restricted_area":
                        pp.restricted_comments.append(dict(self.comment(c), tag=tag))
                    else:
                        pp.comments.append(self.comment(c))
            elif kind == "page_files" and self.plan["options"].get("include_attachments", True):
                for a in value or []:
                    if a["size"] > self.file_cap and self.rules.oversize == "leave_out":
                        pp.notes[fid].append(f"Attachment {a['filename']} is above this workspace's file limit "
                                             f"and was left out by decision (pre-flight v{v})")
                        continue
                    if a["size"] > self.file_cap:
                        n = len(split_ranges(a["size"], self.file_cap))
                        pp.notes[fid].append(f"Attachment {a['filename']} ({a['size'] / 1048576:.1f} MB) is above "
                                             f"this workspace's {self.file_cap // 1048576} MB file limit, so it is "
                                             f"sent in {n} parts; joined in order they are the original file")
                    pp.files.append(a)
            elif kind == "page_history" and value:
                pp.history = history_toggle(value)
        pp.properties[KEY_PROP] = {"rich_text": text_items(issue["key"])}
        if any(e["notion_type"] == "relation" for e in self.plan["entries"]):
            pp.properties[LINKS_PROP] = {"rich_text": self.link_details_rich(f)}
        exact = self.exact_times(f)
        if exact:
            pp.properties[EXACT_PROP] = {"rich_text": text_items(exact)}
        for where, n in (issue.get("_redacted") or {}).items():
            if not where.startswith("comment:"):
                pp.notes[where].append(f"{n} credential{'s' if n > 1 else ''} removed by decision "
                                       f"(pre-flight v{self.rules.preflight_version})")
        pp.notes = {k: v for k, v in pp.notes.items() if v}
        return pp

    def prop_value(self, e: Dict[str, Any], value: Any, notes: List[str]) -> Optional[Dict[str, Any]]:
        kind = e["notion_type"]
        texts = value_texts(value)
        if kind == "title":
            return {"title": text_items(texts[0] if texts else "(no summary)")}
        if not texts:
            return None
        if kind == "rich_text" and e["field_id"] == "_remotelinks":
            return {"rich_text": web_link_items(value)}
        if kind in ("rich_text", "people"):
            if kind == "people":
                notes.append("Person kept as a name; Notion member matching comes later")
            items = text_items(", ".join(texts))
            if len(items) > 100:  # Notion: at most 100 rich text items in one request
                notes.append(f"Text longer than Notion accepts in one property ({len(items) * 2000:,}+ characters); "
                             "the first 200,000 characters are kept")
                items = items[:100]
            return {"rich_text": items}
        if kind == "number":
            try:
                return {"number": float(texts[0])}
            except ValueError:
                notes.append(f"'{texts[0]}' is not a number and was left empty")
                return None
        if kind in ("select", "multi_select"):
            names = []
            for t in texts:
                name = self.canonical.get(e["field_id"], {}).get(t.strip(), t.strip())
                if name != t:
                    notes.append(f"'{t}' merged into option '{name}'")
                if "," in name:
                    name = name.replace(",", " ")
                    notes.append(f"Comma removed from option '{t}'")
                if len(name) > 100:
                    notes.append(f"Option cut to Notion's 100-character limit; the full value is: {name}")
                names.append(name[:100])
            if kind == "select":
                return {"select": {"name": names[0]}}
            unique = list(dict.fromkeys(names))
            if len(unique) > 100:
                notes.append(f"{len(unique)} options; Notion accepts 100 in one value, the first 100 are kept")
                unique = unique[:100]
            return {"multi_select": [{"name": n} for n in unique]}
        if kind == "date":
            # Notion date properties keep minutes (seen live); the exact time goes to EXACT_PROP
            return {"date": {"start": iso_date(texts[0])}}
        if kind in ("url", "email"):
            limit = 2000 if kind == "url" else 200
            if len(texts[0].strip()) > limit:
                notes.append(f"Too long for a Notion {kind} property ({limit:,} characters); kept in the page text")
                return None
            return {kind: texts[0].strip()}
        if kind == "checkbox":
            return {"checkbox": texts[0].strip().casefold() in ("true", "yes", "y", "1")}
        return None

    def people_value(self, e: Dict[str, Any], value: Any, pp: PagePlan) -> None:
        from .people import users_in
        users = users_in(value)
        if not users:
            return
        ids = [self.people[u["accountId"]] for u in users if u["accountId"] in self.people]
        left = [u.get("displayName") or u["accountId"] for u in users if u["accountId"] not in self.people]
        pp.properties[e["notion_name"]] = {"people": [{"id": i} for i in dict.fromkeys(ids)]}
        pp.properties[people_text_name(e["notion_name"])] = {
            "rich_text": text_items(", ".join(u.get("displayName") or u["accountId"] for u in users))}
        if left:
            pp.notes[e["field_id"]].append("Not matched to a Notion member, kept as text: " + ", ".join(left))

    def relations(self, e: Dict[str, Any], value: Any, pp: PagePlan) -> None:
        targets = relation_keys(e["field_id"], value)
        walled = [k for k in targets if k in self.walled]
        if walled:
            pp.notes[e["field_id"]].append("Points to issues kept out of this database by a permissions decision, "
                                           "kept as text: " + ", ".join(walled))
        targets = [k for k in targets if k not in self.walled]
        inside = [k for k in targets if k in self.keys]
        outside = [k for k in targets if k not in self.keys]
        hidden = [k for k in outside if k.rsplit("-", 1)[0] in self.prefixes]
        other = [k for k in outside if k not in hidden]
        if other:
            pp.notes[e["field_id"]].append("Linked outside this project, kept as text: " + ", ".join(other))
        if hidden:
            pp.notes[e["field_id"]].append("Points to issues in this project the scan could not see (hidden from "
                                           "this account, or deleted), kept as text: " + ", ".join(hidden))
        if not inside:
            return
        if e["field_id"] == "issuelinks":  # grouped by link type: Blocks, Is blocked by, Duplicates, ...
            for link in value or []:
                other = (link.get("outwardIssue") or link.get("inwardIssue") or {}).get("key")
                if other in self.keys:
                    name = self.link_names[link_phrase(link)]
                    pp.relations.setdefault(name, [])
                    if other not in pp.relations[name]:
                        pp.relations[name].append(other)
        else:
            pp.relations[e["notion_name"]] = list(dict.fromkeys(inside))
        for name, keys in pp.relations.items():
            if len(keys) > 100:  # Notion: a relation takes at most 100 pages per request; each write replaces all
                pp.notes[e["field_id"]].append(f"{len(keys)} links in '{name}'; Notion accepts 100 in one request, "
                                               "so the first 100 are relations and all are listed in Link details")
                pp.relations[name] = keys[:100]

    def redacted(self, issue: Dict[str, Any]) -> Dict[str, Any]:
        """The issue with credentials removed where a person decided so (pre-flight). Jira keeps originals."""
        from .sensitive import redact_adf, redact_text
        todo = {where: vals for (key, where), vals in self.rules.redactions.items() if key == issue["key"]}
        if not todo:
            return issue
        f = dict(issue["fields"])
        wiki = dict(f.get("_wiki") or {})
        for where, vals in todo.items():
            if where == "summary" and isinstance(f.get("summary"), str):
                f["summary"] = redact_text(f["summary"], vals)
            elif where in ("description", "environment"):
                if isinstance(f.get(where), dict):
                    f[where] = redact_adf(f[where], vals)
                elif isinstance(f.get(where), str):
                    f[where] = redact_text(f[where], vals)
                if where in wiki:
                    wiki[where] = redact_text(wiki[where], vals)
        comments = []
        for c in (f.get("comment") or {}).get("comments", []):
            vals = todo.get(f"comment:{c['id']}")
            if vals:
                c = dict(c, body=redact_adf(c.get("body"), vals))
                if "body_wiki" in c:
                    c["body_wiki"] = redact_text(c["body_wiki"], vals)
            comments.append(c)
        if "comment" in f:
            f["comment"] = dict(f["comment"], comments=comments)
        if wiki:
            f["_wiki"] = wiki
        return dict(issue, fields=f, _redacted={w: len(vs) for w, vs in todo.items()})

    def exact_times(self, f: Dict[str, Any]) -> str:
        """'Created: 2011-09-01T03:30:25.000+0000; Resolved: ...' for every date with seconds."""
        parts = []
        for e in self.plan["entries"]:
            if e["notion_type"] == "date":
                texts = value_texts(f.get(e["field_id"]))
                if texts and has_seconds(iso_date(texts[0])):
                    parts.append(f"{e['notion_name']}: {texts[0]}")
        return "; ".join(parts)

    def link_details_rich(self, f: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Link details with every issue key linked to its Jira page (when the Jira address is known)."""
        text = self.link_details(f)
        if not self.jira_url or not text:
            return text_items(text)
        out: List[Dict[str, Any]] = []
        pos = 0
        for m in re.finditer(r"\b[A-Z][A-Z0-9_]+-\d+\b", text):
            out += text_items(text[pos:m.start()])
            out += text_items(m.group(0), [{"type": "link", "attrs": {"href": f"{self.jira_url}/browse/{m.group(0)}"}}])
            pos = m.end()
        out += text_items(text[pos:])
        return out if len(out) <= 100 else text_items(text)

    def link_details(self, f: Dict[str, Any]) -> str:
        parts = []
        if f.get("parent"):
            parts.append(f"parent {f['parent']['key']}")
        for e in self.plan["entries"]:  # other relation fields, such as Epic Link
            if e["notion_type"] == "relation" and e["field_id"] not in ("parent", "issuelinks"):
                for k in relation_keys(e["field_id"], f.get(e["field_id"])):
                    parts.append(f"{(e['notion_name'] or e['field_id']).lower()} {k}")
        for link in f.get("issuelinks") or []:
            if "outwardIssue" in link:
                parts.append(f"{link['type']['outward']} {link['outwardIssue']['key']}")
            else:
                parts.append(f"{link['type']['inward']} {link['inwardIssue']['key']}")
        return "; ".join(parts)

    def comment(self, c: Dict[str, Any]) -> Dict[str, Any]:
        """Notion comments are plain rich text, so every block is flattened in reading order:
        nested list items, table rows and code included."""
        blocks, _ = adf_to_blocks(c.get("body"))
        text = "\n".join(comment_lines(blocks))
        header = f"{c['author']['displayName']} on {c['created'][:10]} (Jira comment {c['id']}):\n"
        return {"id": c["id"], "marker": f"(Jira comment {c['id']})",
                "author": (c.get("author") or {}).get("displayName") or "Jira",
                "rich_text": text_items(header + text)}


def comment_lines(blocks: List[Dict[str, Any]], depth: int = 0) -> List[str]:
    out: List[str] = []
    for b in blocks:
        body = b[b["type"]]
        if b["type"] == "table_row":
            line = " | ".join("".join(i["text"]["content"] for i in cell) for cell in body.get("cells", []))
        else:
            line = "".join(i["text"]["content"] for i in body.get("rich_text", []))
        bullet = "• " if b["type"] in ("bulleted_list_item", "numbered_list_item") else ""
        if line or bullet:
            out.append("  " * depth + bullet + line)
        out.extend(comment_lines(body.get("children", []), depth + (1 if bullet else 0)))
    return out


ISSUE_KEY = re.compile(r"^[A-Z][A-Z0-9_]+-\d+$")


def relation_keys(fid: str, value: Any) -> List[str]:
    """Issue keys a relation field points to: parent, issue links, or a field holding keys (Epic Link)."""
    out: List[str] = []
    if fid == "issuelinks":
        for link in value or []:
            other = link.get("outwardIssue") or link.get("inwardIssue")
            if other:
                out.append(other["key"])
    else:
        for v in value if isinstance(value, list) else [value]:
            if isinstance(v, dict) and v.get("key"):
                out.append(v["key"])
            elif isinstance(v, str) and ISSUE_KEY.match(v.strip()):
                out.append(v.strip())
    return list(dict.fromkeys(out))


def iso_date(s: str) -> str:
    s = s.strip()
    m = re.match(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?)([+-]\d{2})(\d{2})$", s)
    if m:
        return f"{m.group(1)}{m.group(2)}:{m.group(3)}"
    return s


def load_issues(store: Store, mid: str) -> List[Dict[str, Any]]:
    from .sources import issue_sort_key
    rows = store.all("SELECT raw_json FROM snapshot_issues WHERE migration_id = ?", mid)
    return sorted((current_text(json.loads(r["raw_json"])) for r in rows), key=lambda i: issue_sort_key(i["key"]))


def current_text(issue: Dict[str, Any]) -> Dict[str, Any]:
    """Data Center text is converted again from Jira's original markup, which the snapshot keeps, so a fix to
    the converter reaches migrations that were already scanned."""
    from .wiki import wiki_to_adf
    f = issue["fields"]
    for fid, raw in (f.get("_wiki") or {}).items():
        f[fid] = wiki_to_adf(raw)
    for c in (f.get("comment") or {}).get("comments", []):
        if isinstance(c.get("body_wiki"), str):
            c["body"] = wiki_to_adf(c["body_wiki"])
    return issue


def split_ranges(size: int, cap: int) -> List[Tuple[int, int]]:
    """(start, end) byte ranges of the parts a file over the workspace limit is sent in. Each part is
    zipped (stored, not compressed), so it stays a little under the limit."""
    part = max(1024 * 1024, cap - max(64 * 1024, cap // 50))
    return [(i, min(i + part, size)) for i in range(0, max(size, 1), part)]


def part_name(a: Dict[str, Any], n: int, total: int) -> str:
    return f"{a['filename']}.part{n:0{len(str(total))}d}-of-{total}"


def web_link_items(links: Any) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for n, r in enumerate(links or []):
        if n:
            out += text_items(", ")
        title, url = (r.get("title") or "").strip(), (r.get("url") or "").strip()
        if title:
            out += text_items(f"{title}: ")
        out += text_items(url, [{"type": "link", "attrs": {"href": url}}] if url.startswith(("http://", "https://")) else [])
    return merge_runs(out)


def history_line(h: Dict[str, Any], it: Dict[str, Any]) -> List[Dict[str, Any]]:
    """'2011-09-01 03:30:25.000+0000 · Eliot Horowitz · Fix Version: (empty) → features we're not sure of'"""
    def show(v: Any) -> str:
        return "(empty)" if v in (None, "") else str(v)
    who = (h.get("author") or {}).get("displayName") or "Jira"
    when = (h.get("created") or "").replace("T", " ")
    frm = it.get("fromString") if it.get("fromString") not in (None, "") else it.get("from")
    to = it.get("toString") if it.get("toString") not in (None, "") else it.get("to")
    return merge_runs(text_items(f"{when} · {who} · ")
                      + text_items(it.get("field") or it.get("fieldId") or "Field", [{"type": "strong"}])
                      + text_items(f": {show(frm)} → {show(to)}"))


def history_toggle(changes: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """One toggle, 'Jira history (N changes)', holding one line per field change, oldest first."""
    lines = [simple("bulleted_list_item", history_line(h, it)) for h in changes for it in h.get("items") or []]
    if not lines:
        return []
    lines = fit_rich(lines, Converter())
    return [simple("toggle", text_items(f"{HISTORY_TITLE} ({len(lines)} changes)"), lines)]


def history_texts(changes: List[Dict[str, Any]]) -> List[str]:
    """The plain text of every history line, for verify."""
    return ["".join(i["text"]["content"] for i in history_line(h, it))
            for h in changes for it in h.get("items") or []]
