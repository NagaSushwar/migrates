"""Stage 8: Verify and fill the Loss Ledger (read-only; never writes to Notion).

Reads everything back from Notion and checks it against the Jira snapshot, not
against what we meant to send. Every source item gets exactly one status:

  preserved   compared, and equal under the rules in compare.py
  changed     present, but different
  lost        expected in Notion and absent, after a complete successful read
  unverified  the read failed, or the API does not expose enough to compare

Failed reads are never "lost". Each entry also records severity, whether an
approved rule predicted it ("expected"), and a short summary of both sides.
Totals per item type must add up to the independently counted source items.

Only changed text goes to the AI (A11), which suggests whether the meaning
survived and must quote both sides. The status itself never comes from AI.
"""
from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

from .ai.llm import LLM
from .ai.step import Item, StepRunner
from .compare import (adf_text, diff_elements, element_words, elements, missing_words, normalize,
                      prop_items, prop_plain, rich_plain, same_instant, same_minute, same_number, words)
from .notion.client import NotionError
from .plan import load_plan
from .profile import value_texts
from .store import Store, now
from .wiki import wiki_plain
from .people import load_people, users_in
from .transform import (DEFAULT_FILE_CAP, EXACT_PROP, HISTORY_TITLE, KEY_PROP, LINKS_PROP, PagePlan, Transformer,
                        effective_plan, history_texts, is_attachment_block, is_not_page_text, load_issues, part_name,
                        people_text_name, relation_keys, split_ranges, attachment_caption, attachment_marker,
                        RENAMED_NOTE, SECONDS_NOTE, zip_member)

STATUSES = ("preserved", "changed", "lost", "unverified")
WORST = {"preserved": 0, "changed": 1, "unverified": 2, "lost": 3}
TEXT_KINDS = ("title", "rich_text", "people")
CRITICAL_KINDS = ("number", "date", "url", "email")   # SPEC 7.2: any difference is critical
TRUNCATION_AT = 25  # Notion returns at most 25 items of a text/relation property on a page object


class VerifyError(RuntimeError):
    pass


@dataclass
class Entry:
    issue_key: str
    field_id: str
    item_type: str
    status: str
    severity: Optional[str] = None
    expected: bool = False
    source: str = ""
    notion: str = ""
    reason: str = ""
    verdict: Optional[Dict[str, Any]] = None
    full_source: str = field(default="", repr=False)   # not stored; given to A11
    full_notion: str = field(default="", repr=False)

    @property
    def needs_review(self) -> bool:
        if self.status == "preserved":
            return False
        if not self.expected or self.status == "unverified":
            return True
        return bool(self.verdict) and self.verdict.get("verdict") != "same"


@dataclass
class VerifyResult:
    entries: List[Entry]
    totals: Dict[str, Dict[str, int]]
    source_totals: Dict[str, int]
    duplicates: Dict[str, List[str]] = field(default_factory=dict)
    added: List[str] = field(default_factory=list)

    @property
    def totals_ok(self) -> bool:
        return {k: sum(v.values()) for k, v in self.totals.items()} == self.source_totals

    def count(self, status: str) -> int:
        return sum(1 for e in self.entries if e.status == status)

    @property
    def unexpected(self) -> List[Entry]:
        return [e for e in self.entries if e.status != "preserved" and not e.expected]


def _short(s: Any, n: int = 120) -> str:
    s = normalize(str(s))
    return s if len(s) <= n else s[:n - 3] + "..."


class Readback:
    """Everything read from Notion, with per-page failures kept as errors instead of raised."""

    def __init__(self, notion: Any):
        self.notion = notion

    def tree(self, block_id: str) -> List[Dict[str, Any]]:
        out = []
        for b in self.notion.list_children(block_id):
            b = dict(b)
            t = b["type"]
            if b.get("has_children") and t not in ("child_page", "child_database"):
                b[t] = dict(b.get(t) or {}, children=self.tree(b["id"]))
            out.append(b)
        return out


class Verifier:
    def __init__(self, store: Store, mid: str, notion: Any, llm: Optional[LLM] = None,
                 progress: Optional[Callable[[int, int, str], None]] = None, files_root: Any = None):
        self.store, self.mid, self.notion, self.llm = store, mid, notion, llm
        self.files_root = files_root   # the scanned files, to check split parts byte for byte
        self.progress = progress or (lambda done, total, label: None)
        self.read = Readback(notion)

    # ---- entry point ---------------------------------------------------------

    def run(self) -> VerifyResult:
        m = self.store.migration(self.mid)
        if not m["plan_version"]:
            raise VerifyError("Approve a plan and run it before verifying")
        ds_row = self.store.one("SELECT notion_id FROM writes WHERE migration_id = ? AND item_kind = 'database'"
                                " AND item_key = 'data_source' AND state = 'done'", self.mid)
        if not ds_row:
            raise VerifyError("Nothing has been written to Notion yet; run the migration first")
        self.plan = effective_plan(load_plan(self.store, self.mid, m["plan_version"]))
        issues = load_issues(self.store, self.mid)
        self.people = load_people(self.store, self.mid)
        cap_row = self.store.one("SELECT notion_id FROM writes WHERE migration_id = ? AND item_kind = 'workspace'"
                                 " AND item_key = 'file_cap'", self.mid)
        self.cap = int(cap_row["notion_id"]) if cap_row else DEFAULT_FILE_CAP
        from .load import jira_url_of
        from .preflight import rules as approved_rules
        self.rules = approved_rules(self.store, self.mid)
        tf = Transformer(self.plan, issues, self.people, self.cap, jira_url_of(m), self.rules)
        self.tf = tf
        self.source_keys = {i["key"] for i in issues}

        before = m["state"]
        self.store.set_state(self.mid, "checking")
        try:
            try:
                found = self.notion.query(ds_row["notion_id"])
                rds = self.store.one("SELECT notion_id FROM writes WHERE migration_id = ? AND item_kind = 'database'"
                                     " AND item_key = 'restricted_data_source' AND state = 'done'", self.mid)
                if rds:  # issues behind a security level live in the locked Restricted database
                    found += self.notion.query(rds["notion_id"])
                root = self.store.one("SELECT notion_id FROM writes WHERE migration_id = ? AND item_kind ="
                                      " 'restricted' AND item_key = 'root' AND state = 'done'", self.mid)
                self.restricted_root = root["notion_id"] if root else None
                self._restricted_toggles: Optional[Dict[str, Dict[str, Any]]] = None
            except NotionError as e:
                raise VerifyError(f"Could not read the Notion database, so nothing was marked: {e}") from e
            by_key: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
            for p in found:
                by_key[normalize(prop_plain(p["properties"].get(KEY_PROP)))].append(p)
            self.id_to_key = {p["id"]: k for k, ps in by_key.items() for p in ps}

            entries: List[Entry] = []
            for n, issue in enumerate(issues, 1):
                entries.extend(IssueCheck(self, tf.redacted(issue), tf.page(issue), by_key.get(issue["key"], [])).run())
                self.progress(n, len(issues), f"Reading back {issue['key']}")
            entries.extend(calculated_entries(issues, self.plan))
            entries.extend(history_project_entry(issues, self.plan))
            self.meaning(entries)
        except BaseException:
            self.store.set_state(self.mid, before)
            raise

        totals: Dict[str, Dict[str, int]] = defaultdict(lambda: {s: 0 for s in STATUSES})
        for e in entries:
            totals[e.item_type][e.status] += 1
        result = VerifyResult(entries, dict(totals), count_source_items(issues, self.plan),
                              duplicates={k: [p["id"] for p in ps] for k, ps in by_key.items()
                                          if k in self.source_keys and len(ps) > 1},
                              added=sorted(k for k in by_key if k not in self.source_keys))
        self.save(entries)
        self.store.set_state(self.mid, "verified")
        return result

    # ---- A11: does changed text still mean the same? ----------------------------

    def meaning(self, entries: List[Entry]) -> None:
        from .agents.meaning_checker import MeaningChecker, candidates
        todo = candidates(entries)
        if not todo:
            return
        checker = MeaningChecker()
        items = [Item(f"{e.issue_key}/{e.field_id}", data) for e, data in todo]
        for (e, _), o in zip(todo, StepRunner(self.llm, self.store, self.mid).run(checker, items)):
            e.verdict = dict(o.answer, source=o.source)
            if o.errors:
                e.verdict["errors"] = o.errors

    # ---- ledger ---------------------------------------------------------------------

    def save(self, entries: List[Entry]) -> None:
        """Replace this migration's ledger in one transaction; people's resolutions are kept."""
        kept = {(r["issue_key"], r["field_id"]): r["user_review"] for r in self.store.all(
            "SELECT issue_key, field_id, user_review FROM ledger WHERE migration_id = ?"
            " AND user_review IS NOT NULL", self.mid)}
        at = now()
        with self.store.tx() as c:
            c.execute("DELETE FROM ledger WHERE migration_id = ?", (self.mid,))
            c.executemany(
                "INSERT INTO ledger (migration_id, issue_key, field_id, item_type, status, severity, expected,"
                " needs_review, source_summary, notion_summary, reason, meaning_verdict, user_review, verified_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [(self.mid, e.issue_key, e.field_id, e.item_type, e.status,
                  None if e.status == "preserved" else e.severity, int(e.expected), int(e.needs_review),
                  e.source, e.notion, e.reason, json.dumps(e.verdict, ensure_ascii=False) if e.verdict else None,
                  repaired(kept.get((e.issue_key, e.field_id)), e, at), at) for e in entries])

    def restricted_toggles(self) -> Dict[str, Dict[str, Any]]:
        """Issue key -> its toggle of restricted comments on the locked page (read once)."""
        if self._restricted_toggles is None:
            self._restricted_toggles = {}
            if self.restricted_root:
                for b in self.read.tree(self.restricted_root):
                    if b["type"] == "toggle":
                        title = rich_plain(b["toggle"].get("rich_text", []))
                        self._restricted_toggles[title.split(" · ", 1)[0]] = b
        return self._restricted_toggles

    def write_error(self, kind: str, key: str) -> Optional[str]:
        row = self.store.one("SELECT state, last_error FROM writes WHERE migration_id = ? AND item_kind = ?"
                             " AND item_key = ?", self.mid, kind, key)
        if not row:
            return "never written (a test run, or the run stopped before it)"
        if row["state"] == "done":
            return "it was written, so it was deleted or moved in Notion afterwards"
        if row["state"] == "failed":
            return f"Notion refused it: {row['last_error']}"
        return f"the write did not finish ({row['last_error'] or row['state']}); run again to resume"


class IssueCheck:
    """All ledger entries for one issue."""

    def __init__(self, v: Verifier, issue: Dict[str, Any], pp: PagePlan, hits: List[Dict[str, Any]]):
        self.v, self.issue, self.pp, self.hits = v, issue, pp, hits
        self.key = issue["key"]
        self.f = issue["fields"]
        self._tree: Optional[Tuple[Optional[List[Dict[str, Any]]], str]] = None
        self._comments: Optional[Tuple[Optional[List[Dict[str, Any]]], str]] = None

    def entry(self, field_id: str, item_type: str, status: str, severity: Optional[str] = None,
              expected: bool = False, source: Any = "", notion: Any = "", reason: str = "") -> Entry:
        return Entry(self.key, field_id, item_type, status, severity, expected, _short(source), _short(notion), reason)

    def notes(self, fid: str) -> List[str]:
        return self.pp.notes.get(fid, [])

    # ---- reads (lazy, failures kept) -------------------------------------------------

    def tree(self):
        if self._tree is None:
            try:
                self._tree = (self.v.read.tree(self.hits[0]["id"]), "")
            except NotionError as e:
                self._tree = (None, f"Could not read the page body: {e}")
        return self._tree

    def comments(self):
        if self._comments is None:
            try:
                self._comments = (self.v.notion.list_comments(self.hits[0]["id"]), "")
            except NotionError as e:
                self._comments = (None, f"Could not read comments: {e}")
        return self._comments

    # ---- items ---------------------------------------------------------------------------

    def run(self) -> List[Entry]:
        items = source_items(self.issue, self.v.plan)
        held = self.pp.restricted and not self.v.rules.restricted_locked
        if self.pp.left_out or held:  # a person's decision: every item says why, none counts as a surprise
            why = self.pp.left_out or (f"Held back until the Restricted page is locked (security level "
                                       f"'{self.pp.restricted}'); confirm the lock in pre-flight and run again")
            out = [self.entry("page", "page", "lost", "high", True, self.key, "", why)]
            out += [self.entry(fid, kind, "lost", SEVERITY_LOST.get(kind, "high"), True, "", "", why)
                    for fid, kind, _ in items]
            return out
        if not self.hits:
            why = "No page with this Jira key in Notion; " + self.v.write_error("page", self.key)
            out = [self.entry("page", "page", "lost", "critical", False, self.key, "", why)]
            out += [self.entry(fid, kind, "lost", SEVERITY_LOST.get(kind, "high"), False, "", "",
                               "Page is missing") for fid, kind, _ in items]
            return out
        out = [self.entry("page", "page", "preserved", source=self.key, notion=self.hits[0]["id"])]
        if len(self.hits) > 1:
            out[0] = self.entry("page", "page", "changed", "high", False, self.key,
                                f"{len(self.hits)} pages", f"{len(self.hits)} Notion pages share this Jira key; "
                                "the first is compared")
        props = self.hits[0]["properties"]
        for fid, kind, e in items:
            if kind == "property":
                out.append(self.prop(e, props) if e["notion_type"] != "skip" else
                           self.entry(fid, kind, "lost", "low" if e.get("internal") else "medium", True,
                                      ", ".join(value_texts(self.f.get(fid)))[:120],
                                      "", e.get("reason") if e.get("internal") else "Skipped in the approved plan"))
                if e.get("frozen"):
                    out[-1].item_type = "calculated"
            elif kind == "history":
                out.append(self.history(fid))
            elif kind == "relation" and self.pp.restricted:
                out.append(self.entry(fid, "relation", "changed", "low", True,
                                      ", ".join(relation_targets(fid, self.f.get(fid))),
                                      prop_plain(props.get(LINKS_PROP)),
                                      "Restricted database has no links; kept as text in Link details"))
            elif kind == "relation":
                out.append(self.relation(e, props))
            elif kind == "body":
                out.append(self.body(fid))
            elif kind == "comment":
                out.append(self.comment(fid, e))
            elif kind == "file":
                out.append(self.file(fid, e))
        return out

    # ---- properties ------------------------------------------------------------------

    def prop(self, e: Dict[str, Any], props: Dict[str, Any]) -> Entry:
        fid, kind = e["field_id"], e["notion_type"]
        texts = value_texts(self.f.get(fid))
        p = props.get(e["notion_name"])
        notes = self.notes(fid)
        expected = bool(notes)
        E = lambda status, sev=None, src=texts, dst="", why="": self.entry(  # noqa: E731
            fid, "property", status, sev, expected, ", ".join(src) if isinstance(src, list) else src, dst,
            why or "; ".join(notes))

        if kind == "people" and self.v.people is not None:
            return self.people_prop(e, props, notes)

        if kind in TEXT_KINDS:
            if prop_items(p) >= TRUNCATION_AT:
                return E("unverified", "medium", why="Notion returns at most 25 text pieces on a page; "
                                                    "reading the full property is not wired yet")
            want = texts[0] if kind == "title" else ", ".join(texts)
            got = prop_plain(p)
            if not got:
                return E("lost", "medium", why="; ".join(notes) or "Empty in Notion")
            if normalize(want) != normalize(got):
                return E("changed", "medium", dst=got, why="; ".join(notes) or "Text differs from Jira")
            if notes:
                return E("changed", "low", dst=got)
            return E("preserved", dst=got)

        if kind == "number":
            got = (p or {}).get("number")
            try:
                want = float(texts[0])
            except ValueError:
                return E("lost" if got is None else "changed", "critical", dst=got)
            if got is None:
                return E("lost", "critical", dst="", why="Number missing in Notion")
            return E("preserved", dst=got) if same_number(want, got) else \
                E("changed", "critical", dst=got, why="Number differs")

        if kind in ("select", "multi_select"):
            want = [t.strip() for t in texts]
            if kind == "select":
                got = [((p or {}).get("select") or {}).get("name")] if (p or {}).get("select") else []
                want = want[:1]
            else:
                got = [o["name"] for o in (p or {}).get("multi_select") or []]
            if not got:
                return E("lost", "medium", dst="", why="; ".join(notes) or "Empty in Notion")
            if sorted(set(want)) == sorted(set(got)):
                return E("preserved", dst=", ".join(got))
            folded = lambda xs: sorted({x.casefold().replace(",", " ") for x in xs})  # noqa: E731
            if folded(want) == folded(got):
                return E("changed", "low", dst=", ".join(got))
            return E("changed", "medium", dst=", ".join(got), why="; ".join(notes) or "Options differ")

        if kind == "date":
            got = ((p or {}).get("date") or {}).get("start")
            if not got:
                return E("lost", "critical", why="Date missing in Notion")
            if same_instant(texts[0], got):
                return E("preserved", dst=got)
            if same_minute(texts[0], got):
                exact = prop_plain(props.get(EXACT_PROP))
                if f"{e['notion_name']}: {texts[0]}" in exact:
                    return E("preserved", dst=f"{got}; exact time in '{EXACT_PROP}'")
                expected = True  # read by E: Notion keeps minutes, a known limit
                return E("changed", "low", dst=got, why=SECONDS_NOTE)
            return E("changed", "critical", dst=got, why="Date differs")

        if kind in ("url", "email"):
            got = (p or {}).get(kind)
            if not got:
                return E("lost", "critical", why=f"{kind} missing in Notion")
            return E("preserved", dst=got) if got.strip() == texts[0].strip() else \
                E("changed", "critical", dst=got, why=f"{kind} differs")

        if kind == "checkbox":
            got = (p or {}).get("checkbox")
            want_b = texts[0].strip().casefold() in ("true", "yes", "y", "1")
            return E("preserved", dst=got) if got == want_b else E("changed", "medium", dst=got)

        return E("unverified", "medium", why=f"No comparison rule for '{kind}' yet")

    def people_prop(self, e: Dict[str, Any], props: Dict[str, Any], notes: List[str]) -> Entry:
        fid = e["field_id"]
        users = users_in(self.f.get(fid))
        names = ", ".join(u.get("displayName") or u["accountId"] for u in users)
        want = sorted({self.v.people[u["accountId"]] for u in users if u["accountId"] in self.v.people})
        p = props.get(e["notion_name"]) or {}
        got = sorted({x["id"] for x in p.get("people") or []})
        text = prop_plain(props.get(people_text_name(e["notion_name"])))
        mk = lambda status, sev=None, exp=False, why="": self.entry(  # noqa: E731
            fid, "property", status, sev, exp, names, f"{len(got)} member(s); text: {text}", why)
        if len(got) >= TRUNCATION_AT:
            return mk("unverified", "medium", why="Notion returns at most 25 people on a page; "
                                                  "reading the full property is not wired yet")
        if normalize(text) != normalize(names):
            return mk("lost" if not text else "changed", "medium", why="Jira names not kept as text")
        if got != want:
            return mk("changed", "medium", why="People in Notion differ from the approved matches")
        if notes:
            return mk("changed", "low", True, "; ".join(notes))
        return mk("preserved")

    # ---- relations ----------------------------------------------------------------------

    def relation(self, e: Dict[str, Any], props: Dict[str, Any]) -> Entry:
        fid = e["field_id"]
        targets = relation_targets(fid, self.f.get(fid))
        walled = [k for k in targets if k in self.v.tf.walled]   # kept out by a permissions decision: text only
        if walled and len(walled) == len(targets):
            return self.entry(fid, "relation", "changed", "low", True, ", ".join(targets),
                              prop_plain(props.get(LINKS_PROP)),
                              "Points to issues kept out of this database by a permissions decision; kept as text")
        targets = [k for k in targets if k not in walled]
        inside = [k for k in targets if k in self.v.source_keys]
        outside = [k for k in targets if k not in self.v.source_keys]
        mk = lambda status, sev=None, exp=False, dst="", why="": self.entry(  # noqa: E731
            fid, "relation", status, sev, exp, ", ".join(targets), dst, why)
        # Which property each target belongs in: one per link type for issue links, else the field's own.
        names = list(self.v.tf.link_names.values()) if fid == "issuelinks" else [e["notion_name"]]
        want = {n: set(self.pp.relations.get(n, [])) for n in names}
        if set().union(*want.values()) != set(inside):
            return mk("changed", "high", why="Links were grouped wrongly before writing")
        got_all, wrong = [], []
        for n in names:
            p = props.get(n) or {}
            rel = p.get("relation") or []
            if want[n] and (p.get("has_more") or len(rel) >= TRUNCATION_AT):
                return mk("unverified", "high", why=f"Notion returns at most 25 relations on a page ('{n}'); "
                                                    "reading the full list is not wired yet")
            got = {self.v.id_to_key.get(r["id"], f"unknown page {r['id']}") for r in rel}
            got_all += [f"{n}: {k}" for k in sorted(got)]
            if got != want[n]:
                wrong.append(n)
        if inside and not got_all:
            return mk("lost", "high", why="Relation empty in Notion")
        if wrong:
            return mk("changed", "high", dst="; ".join(got_all), why="Relation points to different pages in: "
                                                                     + ", ".join(wrong))
        got = got_all
        if outside:
            details = prop_plain(props.get(LINKS_PROP))
            gone = [k for k in outside if k not in details]
            if gone:
                return mk("lost", "high", dst=details, why=f"Outside-project link not kept as text: {', '.join(gone)}")
            return mk("changed", "medium", True, ", ".join(got + [f"{k} (text)" for k in outside]),
                      "; ".join(self.notes(fid)))
        return mk("preserved", dst=", ".join(got))

    # ---- page body ----------------------------------------------------------------------

    def body(self, fid: str) -> Entry:
        e = self._body(fid)
        tree, _ = self.tree()
        e.full_source = self.source_text(fid)
        e.full_notion = " ".join(t for _, _, t in elements(tree or [], skip=is_not_page_text))
        return e

    def source_text(self, fid: str) -> str:
        """Jira's visible text: from the original wiki markup when the source was Data Center
        (read independently of the converter), otherwise from the ADF."""
        raw = (self.f.get("_wiki") or {}).get(fid)
        return normalize(wiki_plain(raw) if raw is not None else adf_text(self.f.get(fid)))

    def _body(self, fid: str) -> Entry:
        tree, err = self.tree()
        src_text = self.source_text(fid)
        if tree is None:
            return self.entry(fid, "body", "unverified", "high", False, src_text, "", err)
        got = elements(tree, skip=is_not_page_text)
        want = elements(self.pp.body)
        got_text = " ".join(t for _, _, t in got)
        if any(t == "unsupported" for t, _, _ in got):
            return self.entry(fid, "body", "unverified", "medium", False, src_text, got_text,
                              "Notion returned a block of type 'unsupported', whose content it does not expose")
        if not got:
            return self.entry(fid, "body", "lost", "critical", False, src_text, "", "Page body is empty in Notion")
        src_words = words(src_text)
        gone = missing_words(src_words, element_words(got))
        notes = self.notes(fid)
        if gone:
            share = len(gone) / max(1, len(src_words))
            sev = "critical" if share >= 0.5 else "high" if share >= 0.2 else "medium"  # (starting value)
            where = "; ".join(diff_elements(want, got)) if want != got else "e.g. " + " ".join(gone[:8])
            return self.entry(fid, "body", "changed", sev, False, src_text, got_text,
                              f"{len(gone)} of {len(src_words)} words missing. {where[0].upper() + where[1:]}")
        if want != got:
            touched = {t for t, _, _ in want + got}
            sev = "high" if touched & {"table", "table_row", "code"} else "medium"
            return self.entry(fid, "body", "changed", sev, False, src_text, got_text,
                              "Structure differs from the approved conversion: " + "; ".join(diff_elements(want, got)))
        if notes:
            return self.entry(fid, "body", "changed", "low", True, src_text, got_text, "; ".join(notes))
        return self.entry(fid, "body", "preserved", source=src_text, notion=got_text)

    # ---- comments and files ---------------------------------------------------------------

    def comment(self, fid: str, c: Dict[str, Any]) -> Entry:
        src = normalize(wiki_plain(c["body_wiki"]) if "body_wiki" in c else adf_text(c.get("body")))
        if not self.v.plan["options"].get("include_comments", True):
            return self.entry(fid, "comment", "lost", "medium", True, src, "", "Comments excluded in the plan")
        marker = f"(Jira comment {c['id']})"
        if c["id"] in self.pp.left_out_comments:
            return self.entry(fid, "comment", "lost", "medium", True, src, "", self.pp.left_out_comments[c["id"]])
        if any(r["id"] == c["id"] for r in self.pp.restricted_comments):
            return self.restricted_comment(fid, c, src, marker)
        removed = (self.issue.get("_redacted") or {}).get(f"comment:{c['id']}")
        found, err = self.comments()
        if found is None:
            return self.entry(fid, "comment", "unverified", "medium", False, src, "", err)
        texts = [rich_plain(x.get("rich_text", [])) for x in found]
        hits = [t for t in texts if marker in t]
        if not hits:
            return self.entry(fid, "comment", "lost", "medium", False, src, "", "Comment not found in Notion")
        gone = missing_words(words(src), words(hits[0]))
        if gone:
            return self.entry(fid, "comment", "changed", "high", False, src, hits[0],
                              f"{len(gone)} words missing, e.g. {' '.join(gone[:8])}")
        if len(hits) > 1:
            return self.entry(fid, "comment", "changed", "medium", False, src, hits[0],
                              f"Posted {len(hits)} times in Notion")
        hit = next(x for x in found if marker in rich_plain(x.get("rich_text", [])))
        shown = (hit.get("display_name") or {}).get("resolved_name")
        author = (c.get("author") or {}).get("displayName")
        extra = f"; {removed} credential{'s' if removed > 1 else ''} removed by decision" if removed else ""
        if author and shown == author:
            return self.entry(fid, "comment", "changed", "low", True, src, hits[0],
                              f"Shown under {author}'s name; the original date is written at the start "
                              "(Notion sets comment dates itself)" + extra)
        return self.entry(fid, "comment", "changed", "low", True, src, hits[0],
                          "Posted by the integration; the original author and date are written at the start")

    def restricted_comment(self, fid: str, c: Dict[str, Any], src: str, marker: str) -> Entry:
        tag = next(r["tag"] for r in self.pp.restricted_comments if r["id"] == c["id"])
        if not self.v.rules.restricted_locked:
            return self.entry(fid, "comment", "lost", "medium", True, src, "",
                              f"Held back until the Restricted page is locked (visible to {tag.replace(':', ' ')} "
                              "in Jira); confirm the lock in pre-flight and run again")
        toggle = self.v.restricted_toggles().get(self.key)
        texts = [rich_plain((k.get(k["type"]) or {}).get("rich_text", []))
                 for k in ((toggle or {}).get("toggle") or {}).get("children", [])]
        joined = " ".join(texts)
        if marker not in joined:
            return self.entry(fid, "comment", "lost", "high", False, src, "",
                              "Not found on the Restricted page; " + self.v.write_error("restricted_comments", self.key))
        gone = missing_words(words(src), words(joined))
        if gone:
            return self.entry(fid, "comment", "changed", "high", False, src, "", f"{len(gone)} words missing on the "
                              f"Restricted page, e.g. {' '.join(gone[:8])}")
        return self.entry(fid, "comment", "changed", "low", True, src, "Restricted page",
                          f"Moved to the locked Restricted page by decision (visible to {tag.replace(':', ' ')} in Jira)")

    def history(self, fid: str) -> Entry:
        want = [normalize(t) for t in history_texts(self.f.get("_changelog") or [])]
        label = f"{len(want)} changes"
        tree, err = self.tree()
        if tree is None:
            return self.entry(fid, "history", "unverified", "medium", False, label, "", err)
        toggles = [b for b in tree if b["type"] == "toggle"
                   and rich_plain(b["toggle"].get("rich_text", [])).startswith(HISTORY_TITLE)]
        if not toggles:
            return self.entry(fid, "history", "lost", "medium", False, label, "",
                              "No 'Jira history' section on the page; " + self.v.write_error("history", self.key))
        got = []
        for b in toggles[0]["toggle"].get("children", []):
            t = b["type"]
            text = rich_plain((b.get(t) or {}).get("rich_text", []))
            text += "".join(rich_plain((k.get(k["type"]) or {}).get("rich_text", []))
                            for k in (b.get(t) or {}).get("children", []))   # a very long line continues below
            got.append(normalize(text))
        if got == want:
            return self.entry(fid, "history", "preserved", source=label, notion=f"{len(got)} lines")
        missing = [w for w in want if w not in set(got)]
        why = f"{len(missing)} of {len(want)} changes missing or different" + (
            f", e.g. \"{missing[0][:80]}\"" if missing else "; order differs")
        return self.entry(fid, "history", "changed" if got else "lost", "medium", False, label,
                          f"{len(got)} lines", why)

    def parts(self, fid: str, a: Dict[str, Any], tree: List[Dict[str, Any]], label: str) -> Entry:
        """A file above the workspace's limit, sent as zip parts: every part must be there, and the file
        inside each must equal that byte range of the original."""
        import hashlib
        from .extract import blob_path
        from .load import part_marker
        ranges = split_ranges(a["size"], self.v.cap)
        total = len(ranges)
        row = self.v.store.one("SELECT content_hash FROM snapshot_files WHERE migration_id = ? AND attachment_id = ?",
                               self.v.mid, a["id"])
        found = 0
        for n, (start, end) in enumerate(ranges, 1):
            marker = part_marker(a, n, total)
            blocks = [b for b in tree if b["type"] == "file"
                      and rich_plain(b["file"].get("caption", [])).startswith(marker)]
            if not blocks:
                continue
            found += 1
            if self.v.files_root is None or not row or not row["content_hash"]:
                continue
            with blob_path(self.v.files_root, row["content_hash"]).open("rb") as fh:
                fh.seek(start)
                want = hashlib.sha256(fh.read(end - start)).hexdigest()
            try:
                got = self.v.notion.file_fingerprint(blocks[0], member=part_name(a, n, total))
            except NotionError:
                got = None
            if got is None:
                return self.entry(fid, "file", "unverified", "medium", False, label, f"{found} of {total} parts",
                                  f"Part {n} could not be downloaded to compare")
            if got != want:
                return self.entry(fid, "file", "changed", "high", False, label, f"{total} parts",
                                  f"Part {n} differs from the original")
        if found < total:
            return self.entry(fid, "file", "lost" if not found else "changed", "high", False, label,
                              f"{found} of {total} parts", f"{total - found} of {total} parts missing in Notion")
        if self.v.files_root is None:
            return self.entry(fid, "file", "unverified", "low", False, label, f"{total} parts",
                              "All parts found; the original was not available here to compare bytes")
        return self.entry(fid, "file", "changed", "low", True, label, f"{total} parts",
                          f"Above this workspace's {self.v.cap // 1048576} MB limit, so sent in {total} zip parts; "
                          "every part was opened and matches the original, byte for byte")

    def file(self, fid: str, a: Dict[str, Any]) -> Entry:
        label = f"{a['filename']} ({a['size']:,} bytes)"
        if not self.v.plan["options"].get("include_attachments", True):
            return self.entry(fid, "file", "lost", "high", True, label, "", "Attachments excluded in the plan")
        tree, err = self.tree()
        if tree is None:
            return self.entry(fid, "file", "unverified", "high", False, label, "", err)
        marker = attachment_marker(a)
        caption = attachment_caption(a)
        if a["size"] > self.v.cap:
            return self.parts(fid, a, tree, label)
        blocks = [b for b in tree if b["type"] == "file" and rich_plain(b["file"].get("caption", [])).startswith(marker)]
        if not blocks:
            return self.entry(fid, "file", "lost", "high", False, label, "", "File not found on the page")
        row = self.v.store.one("SELECT content_hash FROM snapshot_files WHERE migration_id = ? AND attachment_id = ?",
                               self.v.mid, a["id"])
        shown = rich_plain(blocks[0]["file"].get("caption", []))
        sent_as = sent_name(a["filename"], shown)
        zipped = sent_as is not None and sent_as.endswith(".zip") and not a["filename"].lower().endswith(".zip")
        try:  # a zipped file is opened and the file inside is compared, not the zip
            fp = self.v.notion.file_fingerprint(blocks[0], member=zip_member(a) if zipped else None)
        except NotionError:
            fp = None
        if fp is None or not row or not row["content_hash"]:
            return self.entry(fid, "file", "unverified", "medium", False, label, caption,
                              "File found, but its content could not be downloaded to compare")
        if fp != row["content_hash"]:
            return self.entry(fid, "file", "changed", "high", False, label, caption, "File content differs from Jira")
        if len(blocks) > 1:
            return self.entry(fid, "file", "changed", "medium", False, label, caption,
                              f"Attached {len(blocks)} times")
        if zipped:
            return self.entry(fid, "file", "changed", "low", True, label, shown,
                              f"Sent inside {sent_as} because Notion does not accept this file type; the file "
                              "inside was opened and is identical to Jira's (original name kept in the caption)")
        if sent_as:
            return self.entry(fid, "file", "changed", "low", True, label, shown,
                              f"Same content, named {sent_as} because Notion does not accept this file type "
                              "(original name kept in the caption)")
        return self.entry(fid, "file", "preserved", source=label, notion=caption)


def sent_name(original: str, caption: str):
    """The name a renamed or zipped file was sent under, read from its caption; None if sent as is."""
    for name in (f"{original}.zip", f"{original}.txt"):
        if f"{RENAMED_NOTE} {name}" in caption:
            return name
    m = re.search(re.escape(RENAMED_NOTE) + r" (.+?)(?::| because)", caption)
    return m.group(1) if m else None


def repaired(review: Optional[str], e: "Entry", at: str) -> Optional[str]:
    """A 'Repair planned' decision on an item that now checks out (preserved, or changed only as expected)
    becomes 'Repaired', so the loop closes in the record."""
    if not review or not (e.status == "preserved" or (e.status == "changed" and e.expected)):
        return review
    try:
        d = json.loads(review)
    except ValueError:
        return review
    if d.get("decision") != "repair_planned":
        return review
    return json.dumps({**d, "decision": "repaired", "note": (d.get("note") or "") + " · verified after repair",
                       "at": at})


def history_project_entry(issues: List[Dict[str, Any]], plan: Dict[str, Any]) -> List[Entry]:
    """History is checked per page when the plan includes it; otherwise one project-wide entry says why not."""
    if any(e["notion_type"] == "page_history" for e in plan["entries"]):
        return []
    scanned = sum(1 for i in issues if "_changelog" in i["fields"])
    with_history = sum(1 for i in issues if i["fields"].get("_changelog"))
    if scanned and not with_history:
        return []
    why = ("Not chosen in the plan: tick 'Change history' to bring it over" if scanned else
           "The scan did not read history from this source; rescan to include it")
    return [Entry("*", "changelog", "history", "lost", "low", True, f"History of {with_history or len(issues)} issues",
                  "Not in Notion", why)]


SEVERITY_LOST = {"property": "medium", "relation": "high", "body": "critical", "comment": "medium",
                 "file": "high"}


def relation_targets(fid: str, value: Any) -> List[str]:
    return relation_keys(fid, value)


def source_items(issue: Dict[str, Any], plan: Dict[str, Any]) -> List[Tuple[str, str, Any]]:
    """(ledger field id, item type, context) for every source item this issue has."""
    f = issue["fields"]
    out: List[Tuple[str, str, Any]] = []
    for e in plan["entries"]:
        kind, fid = e["notion_type"], e["field_id"]
        value = f.get(fid)
        if kind == "relation":
            if relation_targets(fid, value):
                out.append((fid, "relation", e))
        elif kind == "page_body":
            if value and value.get("content"):
                out.append((fid, "body", e))
        elif kind == "page_comments":
            out += [(f"comment:{c['id']}", "comment", c) for c in (value or {}).get("comments", [])]
        elif kind == "page_files":
            out += [(f"attachment:{a['id']}", "file", a) for a in value or []]
        elif kind == "page_history":
            if value:
                out.append((fid, "history", e))
        elif e.get("internal"):
            continue  # calculated by Jira: one project-wide ledger entry, see calculated_entries
        elif value_texts(value):
            out.append((fid, "property", e))
    return out


def calculated_entries(issues: List[Dict[str, Any]], plan: Dict[str, Any]) -> List[Entry]:
    """One entry per field Jira calculates (Rank, Votes, script fields...): not moved, by rule.
    Recorded once for the project, not once per issue, so the ledger stays readable."""
    out = []
    for e in plan["entries"]:
        if not e.get("internal"):
            continue
        n = sum(1 for i in issues if value_texts(i["fields"].get(e["field_id"])))
        if n:
            out.append(Entry("*", e["field_id"], "calculated", "lost", "low", True,
                             f"{e['jira_name']}: values on {n} of {len(issues)} issues", "", e["reason"]))
    return out


def count_source_items(issues: List[Dict[str, Any]], plan: Dict[str, Any]) -> Dict[str, int]:
    """Counted straight from the snapshot, so the ledger totals have something to add up to."""
    c: Counter = Counter()
    kinds = {e["field_id"]: e["notion_type"] for e in plan["entries"]}
    internal = {e["field_id"]: bool(e.get("internal")) for e in plan["entries"]}
    frozen = {e["field_id"] for e in plan["entries"] if e.get("frozen")}
    for issue in issues:
        f = issue["fields"]
        c["page"] += 1
        for fid, kind in kinds.items():
            v = f.get(fid)
            if kind == "page_comments":
                c["comment"] += len((v or {}).get("comments", []))
            elif kind == "page_files":
                c["file"] += len(v or [])
            elif kind == "page_body":
                c["body"] += bool(v and v.get("content"))
            elif kind == "relation":
                c["relation"] += bool(relation_targets(fid, v))
            elif kind == "page_history":
                c["history"] += bool(v)
            elif fid in frozen:
                c["calculated"] += bool(value_texts(v))
            elif not internal.get(fid):
                c["property"] += bool(value_texts(v))
    calc = [fid for fid, flag in internal.items() if flag]
    c["calculated"] += sum(1 for fid in calc if any(value_texts(i["fields"].get(fid)) for i in issues))
    c["history"] += len(history_project_entry(issues, plan))
    return {k: n for k, n in c.items() if n}


def check_expectations(store: Store, mid: str, defects: List[Dict[str, Any]]) -> List[str]:
    """Compare the ledger with an answer key (synthetic defects.json). Returns mismatches."""
    problems = []
    for d in defects:
        rows = store.all("SELECT status FROM ledger WHERE migration_id = ? AND issue_key = ?"
                         " AND (field_id = ? OR field_id LIKE ?)", mid, d["issue_key"], d["field_id"],
                         d["field_id"] + ":%")
        if not rows:
            problems.append(f"{d['kind']}: no ledger entry for {d['issue_key']} {d['field_id']}")
            continue
        worst = max((r["status"] for r in rows), key=WORST.get)
        if worst != d["expect"]:
            problems.append(f"{d['kind']}: {d['issue_key']} {d['field_id']} is {worst}, expected {d['expect']}")
    return problems
