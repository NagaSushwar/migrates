"""Pre-flight: what will happen to every item, decided before anything is written.

Migrations go wrong when limits and risks are discovered halfway through a run. Pre-flight runs the same
rules the write uses (transform.py), against the frozen snapshot, without sending anything, and turns
every consequence into a finding:

    what will happen by default  ->  options  ->  a recommendation  ->  a person's decision

Areas covered: files Notion refuses or cannot hold, text that changes form, values over Notion's limits,
scope (hidden issues, fields not moved), people, credentials in the text, permissions, the workspace's
block budget and the expected duration, and what data leaves the machine.

A report is computed from a basis (snapshot, plan, people, data policy, workspace limit). If any of them
changes, the report is stale and must be run again before the full run: approval always refers to what
will actually be written. Decisions are kept per finding id, so re-running keeps what people chose.

AI is used for one question only (is this credential-like value real or an example?), on masked excerpts,
and only when the data policy allows it. Everything else is counting and rules.
"""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set, Tuple

from . import permissions, sensitive
from .extract import blob_path
from .notion.blocks import count_blocks
from .people import load_people
from .plan import load_plan
from .store import Store, canonical_json, content_hash, now
from .transform import (DEFAULT_FILE_CAP, Transformer, effective_plan, load_issues, looks_like_text, split_ranges,
                        upload_forms)

FREE_PLAN_FILE_CAP = 5 * 1024 * 1024     # Notion reports 5 MB uploads on the Free plan (read live)
FREE_BLOCKS_TEAM = 1000                  # Free workspace with 2+ members (Notion's block-limit reference)
FREE_BLOCKS_SOLO = 5000                  # single-member Free workspace created on/after 23 Nov 2026
NOTION_PER_MINUTE = 150                  # what MigrateOS uses of the 180/min non-Business limit
URL_MAX, EMAIL_MAX, OPTIONS_MAX, RELATIONS_MAX, RICH_ITEMS_MAX = 2000, 200, 100, 100, 100

SEVERITY = {"info": 0, "low": 1, "medium": 2, "high": 3}


@dataclass
class RunRules:
    """What approved decisions mean for one run (defaults: move everything, change nothing)."""
    redactions: Dict[Tuple[str, str], List[str]] = field(default_factory=dict)  # (issue, where) -> values
    comment_action: Dict[str, str] = field(default_factory=dict)                # 'role:Developers' -> choice
    issue_action: Dict[str, str] = field(default_factory=dict)                  # security level -> choice
    restricted_locked: bool = False
    oversize: str = "split"                                                     # split | leave_out
    preflight_version: Optional[int] = None

    @property
    def any_restricted(self) -> bool:
        return "restricted_area" in self.comment_action.values() or "restricted_area" in self.issue_action.values()


# ---- the basis a report is computed from ---------------------------------------------------------

def basis(store: Store, mid: str, cap: int) -> Dict[str, Any]:
    m = store.migration(mid)
    snap = [r["content_hash"] for r in store.all("SELECT content_hash FROM snapshot_issues WHERE migration_id = ?"
                                                 " ORDER BY issue_key", mid)]
    files = [r["content_hash"] or "" for r in store.all("SELECT content_hash FROM snapshot_files WHERE"
                                                        " migration_id = ? ORDER BY attachment_id", mid)]
    people = [tuple(r) for r in store.all("SELECT jira_account_id, notion_user_id, confirmed FROM people_map"
                                          " WHERE migration_id = ? ORDER BY jira_account_id", mid)]
    plan_row = store.one("SELECT plan_hash FROM plans WHERE migration_id = ? AND version = ?", mid,
                         m["plan_version"]) if m["plan_version"] else None
    return {"snapshot": content_hash([snap, files]), "plan_version": m["plan_version"],
            "plan": plan_row["plan_hash"] if plan_row else None, "people": content_hash(people),
            "policy": store.policy(mid), "file_cap": cap}


def stored_cap(store: Store, mid: str) -> Optional[int]:
    row = store.one("SELECT notion_id FROM writes WHERE migration_id = ? AND item_kind = 'workspace'"
                    " AND item_key = 'file_cap'", mid)
    return int(row["notion_id"]) if row else None


def jira_url(store: Store, mid: str) -> Optional[str]:
    try:
        return json.loads(store.migration(mid)["source_ref"]).get("url")
    except (ValueError, TypeError, AttributeError):
        return None


# ---- building a report -------------------------------------------------------------------------------

def build(store: Store, mid: str, notion: Any = None, llm: Any = None, files_root: Any = None,
          progress=None) -> Dict[str, Any]:
    """Compute a fresh report, save it as a new draft version, and return it (with decisions merged in)."""
    tick = progress or (lambda done, total, label: None)
    m = store.migration(mid)
    if not m["plan_version"]:
        raise ValueError("Approve a plan first: pre-flight checks what the approved plan will do")
    plan = effective_plan(load_plan(store, mid, m["plan_version"]))
    issues = load_issues(store, mid)
    people = load_people(store, mid)
    members: Optional[int] = None
    cap = stored_cap(store, mid)
    if notion is not None:
        try:
            cap = notion.file_cap() or cap
            members = sum(1 for u in notion.list_users() if u.get("type") == "person")
        except Exception:  # pre-flight still works offline; the limits are then reported as unknown
            pass
    known_cap = cap
    cap = cap or DEFAULT_FILE_CAP
    scan = json.loads((store.one("SELECT findings_json FROM scan_findings WHERE migration_id = ?", mid)
                       or {"findings_json": "{}"})["findings_json"])
    tf = Transformer(plan, issues, people, cap, jira_url(store, mid))
    tick(0, 5, "Running the write rules on every issue")
    pages = [tf.page(i) for i in issues]

    findings: List[Dict[str, Any]] = []
    findings += _scope(issues, plan, scan, people)
    findings += _files(store, mid, issues, plan, cap, files_root)
    tick(1, 5, "Checking files and text")
    findings += _text(pages)
    findings += _values(issues, plan)
    tick(2, 5, "Looking for credentials in the text")
    hits = sensitive.find(issues)
    hits = sensitive.review(hits, llm, store, mid, allowed=store.policy(mid) == "ai_allowed")
    findings += _credentials(hits)
    tick(3, 5, "Checking permissions")
    findings += permissions.findings(issues, scan)
    findings += _workspace(pages, issues, plan, cap, known_cap, members)
    findings += _policy(store, mid, llm)
    tick(4, 5, "Saving the report")

    findings.sort(key=lambda f: (-SEVERITY[f["severity"]], f["area"], f["id"]))
    report = {"generated_at": now(), "issues": len(issues), "plan_version": m["plan_version"],
              "workspace": {"file_cap": known_cap, "members": members},
              "findings": findings}
    b = basis(store, mid, cap)
    with store.tx() as c:
        v = (c.execute("SELECT MAX(version) FROM preflight WHERE migration_id = ?", (mid,)).fetchone()[0] or 0) + 1
        c.execute("INSERT INTO preflight (migration_id, version, status, basis_hash, report_json, created_at)"
                  " VALUES (?, ?, 'draft', ?, ?, ?)", (mid, v, content_hash(b), canonical_json(report), now()))
    tick(5, 5, "Done")
    return status(store, mid)


def _finding(fid: str, area: str, severity: str, title: str, happens: str, count: Optional[int] = None,
             examples: Optional[List[str]] = None, options: Optional[List[Dict[str, str]]] = None,
             recommended: Optional[str] = None, needs_decision: bool = False, **extra: Any) -> Dict[str, Any]:
    return {"id": fid, "area": area, "severity": severity, "title": title, "happens": happens, "count": count,
            "examples": examples or [], "options": options or [], "recommended": recommended,
            "needs_decision": needs_decision, **extra}


def _scope(issues, plan, scan, people) -> List[Dict[str, Any]]:
    out = []
    hidden = scan.get("hidden_referenced") or {}
    if hidden and scan.get("subset"):
        out.append(_finding("scope.outside_selection", "Scope", "info",
                            f"{len(hidden)} linked issues are outside this selection ({scan['subset']})",
                            "Links to them are kept as text with their keys.", len(hidden), list(hidden)[:10]))
        hidden = {}
    if hidden:
        out.append(_finding(
            "scope.hidden_issues", "Scope", "medium",
            f"{len(hidden)} issues are referenced but this account cannot see them",
            "Links to them are kept as text with their keys; the issues themselves are not moved.",
            len(hidden), list(hidden)[:10],
            [{"id": "rescan", "label": "Rescan with an account that can see them",
              "effect": "They are then moved and linked like every other issue."},
             {"id": "accept", "label": "Accept: keep the links as text",
              "effect": "The ledger and the record list them."}], "accept", True))
    missing = scan.get("missing_keys") or []
    if missing:
        out.append(_finding("scope.missing_numbers", "Scope", "info",
                            f"{len(missing)} issue numbers do not exist in the project",
                            "Deleted, moved to another project, or hidden. Nothing to move for them.",
                            len(missing), missing[:10]))
    internal = [e for e in plan["entries"] if e.get("internal")]
    if internal:
        out.append(_finding("scope.jira_values", "Scope", "low",
                            f"{len(internal)} values Jira calculates are not moved",
                            "Rank, counters, script fields and similar are recalculated by Jira. Tick 'Jira's own "
                            "values' in the plan to keep a frozen copy of them.",
                            len(internal), [e["jira_name"] for e in internal][:10]))
    if not any(e["notion_type"] == "page_history" for e in plan["entries"]):
        with_history = sum(1 for i in issues if i["fields"].get("_changelog"))
        if with_history:
            out.append(_finding("scope.history", "Scope", "low", f"Change history of {with_history} issues is not moved",
                                "Tick 'Change history' in the plan to bring it over.", with_history))
    if people is None:
        out.append(_finding("people.not_matched", "People", "low", "People are written as names",
                            "Matching was not run, so people appear as text. Run People to match Notion members."))
    else:
        names = set()
        for i in issues:
            for v in i["fields"].values():
                for u in _users(v):
                    if u not in people:
                        names.add(u)
        if names:
            out.append(_finding("people.unmatched", "People", "low", f"{len(names)} people are not Notion members",
                                "They are kept as names in text, next to the matched people.", len(names)))
    return out


def _users(v: Any) -> List[str]:
    if isinstance(v, dict) and "accountId" in v and "displayName" in v:
        return [v["accountId"]]
    if isinstance(v, list):
        return [u for x in v for u in _users(x)]
    return []


def _files(store, mid, issues, plan, cap, files_root) -> List[Dict[str, Any]]:
    if not plan["options"].get("include_attachments", True):
        n = sum(len(i["fields"].get("attachment") or []) for i in issues)
        return [_finding("files.excluded", "Files", "medium", f"{n} attachments are left out by the plan",
                         "Attachments are not moved. Change the plan to include them.", n)] if n else []
    hashes = {r["attachment_id"]: r["content_hash"] for r in store.all(
        "SELECT attachment_id, content_hash FROM snapshot_files WHERE migration_id = ?", mid)}
    renamed, zipped, over = [], [], []
    for i in issues:
        for a in i["fields"].get("attachment") or []:
            if a["size"] > cap:
                over.append((i["key"], a))
                continue
            digest = hashes.get(a["id"])
            src = blob_path(files_root, digest) if files_root and digest else None
            form = upload_forms(a, lambda: bool(src and src.exists() and looks_like_text(src)))[0]
            if form.wrap == "zip":
                zipped.append((i["key"], a))
            elif form.renamed(a["filename"]):
                renamed.append((i["key"], a))
    out = []
    if renamed:
        out.append(_finding("files.renamed", "Files", "low", f"{len(renamed)} text files are of a type Notion refuses",
                            "Sent with '.txt' added to the name; content unchanged; the original name is in the "
                            "caption. Verify downloads each and compares the bytes.", len(renamed),
                            [f"{k}: {a['filename']}" for k, a in renamed[:10]]))
    if zipped:
        out.append(_finding("files.zipped", "Files", "low", f"{len(zipped)} files are of a type Notion refuses",
                            "Sent inside a .zip holding the original file unchanged. Verify opens each zip and "
                            "compares the file inside.", len(zipped), [f"{k}: {a['filename']}" for k, a in zipped[:10]]))
    if over:
        parts = sum(len(split_ranges(a["size"], cap)) for _, a in over)
        mb = sum(a["size"] for _, a in over) / 1048576
        out.append(_finding(
            "files.oversize", "Files", "medium",
            f"{len(over)} files ({mb:.0f} MB) are above this workspace's {cap // 1048576} MB file limit",
            f"Sent in {parts} numbered zip parts that each fit; joined in order they are the original. Verify "
            "checks every part byte for byte.", len(over),
            [f"{k}: {a['filename']} ({a['size'] / 1048576:.1f} MB)" for k, a in over[:10]],
            [{"id": "split", "label": "Send in parts", "effect": "Every byte arrives; people join the parts to open it."},
             {"id": "leave_out", "label": "Leave them out",
              "effect": "Not moved; listed in the ledger. Upgrade the plan and run again to add them whole."}],
            "split", True))
    return out


NOTE_AREAS = [("Text colour", "Text"), ("Panel", "Text"), ("Heading", "Text"), ("Embedded", "Text"),
              ("Superscript", "Text"), ("Long text split", "Text"), ("Status lozenge", "Text"),
              ("Mention", "Text"), ("Inline", "Text"), ("Block '", "Text"), ("Expand", "Text"),
              ("Linked outside", "Links"), ("Points to issues", "Links"), ("merged into option", "Values"),
              ("Comma removed", "Values"), ("is not a number", "Values"), ("Person kept as a name", "People"),
              ("Attachment ", "Files"), ("Very long table cell", "Text")]


def _text(pages) -> List[Dict[str, Any]]:
    """Every change note the write rules produce, counted by kind (the same notes the ledger shows)."""
    counts: Counter = Counter()
    examples: Dict[str, List[str]] = defaultdict(list)
    for pp in pages:
        seen: Set[str] = set()
        for notes in pp.notes.values():
            for n in notes:
                kind = _note_kind(n)
                if kind in seen:
                    continue
                seen.add(kind)
                counts[kind] += 1
                if len(examples[kind]) < 10:
                    examples[kind].append(pp.key)
    out = []
    for kind, n in counts.most_common():
        if kind.startswith(("Attachment ", "Person kept", "Not matched to a Notion member")):
            continue  # reported by the file and people findings
        area = next((a for prefix, a in NOTE_AREAS if kind.startswith(prefix)), "Text")
        out.append(_finding(f"text.{content_hash(kind)[:10]}", area, "info", f"{kind}: {n} pages",
                            "Recorded per item in the ledger as an expected change.", n, examples[kind]))
    return out


def _note_kind(note: str) -> str:
    if note.startswith("'") and "merged into option" in note:
        return "Options differing only in case or spaces are merged"
    if note.startswith("Option cut to"):
        return "Dropdown values cut to Notion's 100-character limit"
    if note.startswith("Comma removed"):
        return "Commas removed from option names (Notion does not allow them)"
    if note.startswith("'") and "is not a number" in note:
        return "Values that are not numbers in a number field are left empty"
    return note.split(":")[0].strip()


def _values(issues, plan) -> List[Dict[str, Any]]:
    """Values over Notion's per-request limits (from Notion's request-limits reference)."""
    from .profile import value_texts
    from .transform import relation_keys
    problems: Dict[str, List[str]] = defaultdict(list)
    for i in issues:
        f = i["fields"]
        for e in plan["entries"]:
            v = f.get(e["field_id"])
            texts = value_texts(v)
            kind = e["notion_type"]
            if kind == "url" and any(len(t) > URL_MAX for t in texts):
                problems["URL longer than 2,000 characters"].append(i["key"])
            elif kind == "email" and any(len(t) > EMAIL_MAX for t in texts):
                problems["Email longer than 200 characters"].append(i["key"])
            elif kind == "multi_select" and len(set(texts)) > OPTIONS_MAX:
                problems["More than 100 options in one value"].append(i["key"])
            elif kind == "relation" and len(relation_keys(e["field_id"], v)) > RELATIONS_MAX:
                problems["More than 100 links in one field"].append(i["key"])
            elif kind in ("rich_text", "people") and len(", ".join(texts)) > 2000 * RICH_ITEMS_MAX:
                problems["Text longer than 200,000 characters in one property"].append(i["key"])
    out = []
    for what, keys in problems.items():
        out.append(_finding(f"values.{content_hash(what)[:10]}", "Values", "medium", f"{what}: {len(keys)} issues",
                            "Notion accepts at most this much in one request. The value is kept in full in the "
                            "page's 'Link details' or text, and the property holds what fits; the ledger marks it.",
                            len(keys), keys[:10]))
    return out


def _credentials(hits: List[sensitive.Hit]) -> List[Dict[str, Any]]:
    flagged = [h for h in hits if h.certainty in ("certain", "real", "unsure")]
    if not flagged:
        return []
    by = Counter(h.certainty for h in flagged)
    examples = sorted({h.issue_key for h in flagged})
    return [_finding(
        "sensitive.credentials", "Security", "high",
        f"{len(flagged)} possible credentials in the text of {len(examples)} issues",
        f"{by['certain']} certain (formats only used for credentials), {by['real']} judged real and {by['unsure']} "
        "unsure. If moved, everyone who can open the pages sees them. Removed values are replaced by "
        f"'{sensitive.REMOVED}', and Verify accepts exactly those words as missing.",
        len(flagged), examples[:10],
        [{"id": "remove_all", "label": "Remove all flagged values",
          "effect": "Certain, judged-real and unsure values are replaced in Notion. Jira keeps the originals."},
         {"id": "remove_confirmed", "label": "Remove only certain and judged-real values",
          "effect": "Unsure values are moved as they are."},
         {"id": "keep", "label": "Move them unchanged", "effect": "Choose only if the credentials are already revoked."}],
        "remove_all", True,
        items=[{**h.to_dict(), "value": h.value} for h in hits if h.certainty != "placeholder"],
        dismissed=sum(1 for h in hits if h.certainty in ("placeholder", "example")))]


def _workspace(pages, issues, plan, cap, known_cap, members) -> List[Dict[str, Any]]:
    blocks = sum(1 + count_blocks(pp.body) + len(pp.files) + count_blocks(pp.history) for pp in pages) + 1
    out = []
    free = known_cap is not None and known_cap <= FREE_PLAN_FILE_CAP
    if free:
        limit = FREE_BLOCKS_TEAM if (members or 1) >= 2 else FREE_BLOCKS_SOLO
        who = f"{members} members" if members else "unknown member count"
        over = blocks > limit
        out.append(_finding(
            "workspace.blocks", "Workspace", "high" if over else "low",
            f"About {blocks:,} blocks will be created; this looks like a Free workspace ({who})",
            f"Free workspaces have a lifetime block limit: {FREE_BLOCKS_TEAM:,} with two or more members, "
            f"{FREE_BLOCKS_SOLO:,} for a single member (none for single-member workspaces created before "
            "23 Nov 2026). When it is reached, Notion refuses new content and the run pauses. Notion's API does "
            "not report usage, so this is an estimate.",
            blocks, [],
            [{"id": "upgrade_first", "label": "Upgrade the workspace before running",
              "effect": "No limit on paid plans; larger files too."},
             {"id": "proceed", "label": "Proceed",
              "effect": "Fine for an older single-member workspace; otherwise the run pauses at the limit."}],
            "upgrade_first" if over else "proceed", over))
    requests = sum(2 + len(pp.comments) + 3 * len(pp.files) + (2 if pp.relations else 0) + (2 if pp.history else 0)
                   + count_blocks(pp.body) // 90 for pp in pages)
    hours = requests / NOTION_PER_MINUTE / 60
    out.append(_finding(
        "workspace.duration", "Workspace", "info",
        f"About {requests:,} Notion requests: at least {hours:.1f} hours",
        f"Notion allows 180 requests a minute on non-Business plans; MigrateOS uses {NOTION_PER_MINUTE}. Writing "
        "2-3 issues at a time keeps close to that pace; one at a time is limited by each reply (about 1 s).",
        requests))
    return out


def _policy(store: Store, mid: str, llm: Any) -> List[Dict[str, Any]]:
    if store.policy(mid) == "local_only":
        return [_finding("policy.data", "Data handling", "info", "Nothing leaves this machine",
                         "AI is off for this migration. Unclear fields become Text and are flagged; possible "
                         "credentials that need judgement are marked unsure for a person.")]
    model = getattr(llm, "name", None) or "an AI provider"
    calls = store.one("SELECT COUNT(*) n FROM ai_calls WHERE migration_id = ?", mid)["n"]
    return [_finding("policy.data", "Data handling", "low", f"AI may receive prepared excerpts ({model})",
                     "Sent: field names with a few sample values (plan), masked excerpts around possible "
                     "credentials with the value replaced by its shape (pre-flight), and short excerpts of changed "
                     f"text (verify). Every call is logged ({calls} so far). Switch to 'local only' to send nothing.")]


# ---- reading, deciding, approving --------------------------------------------------------------------

def latest(store: Store, mid: str, approved: bool = False):
    sql = "SELECT * FROM preflight WHERE migration_id = ?" + (" AND status = 'approved'" if approved else "") + \
          " ORDER BY version DESC LIMIT 1"
    return store.one(sql, mid)


def decisions(store: Store, mid: str) -> Dict[str, Dict[str, Any]]:
    return {r["finding_id"]: dict(r) for r in store.all("SELECT * FROM decisions WHERE migration_id = ?", mid)}


def status(store: Store, mid: str, current_cap: Optional[int] = None) -> Dict[str, Any]:
    """The latest report with decisions merged in, whether it is current, and what still blocks approval."""
    row = latest(store, mid)
    if row is None:
        return {"report": None}
    report = json.loads(row["report_json"])
    chosen = decisions(store, mid)
    open_items = []
    for f in report["findings"]:
        d = chosen.get(f["id"])
        f["decision"] = {k: d[k] for k in ("choice", "note", "decided_by", "decided_at")} if d else None
        if f["needs_decision"] and not d:
            open_items.append(f["id"])
    cap = current_cap or stored_cap(store, mid) or report["workspace"].get("file_cap") or DEFAULT_FILE_CAP
    current = content_hash(basis(store, mid, cap)) == row["basis_hash"]
    return {"version": row["version"], "status": row["status"], "approved_at": row["approved_at"],
            "approved_by": row["approved_by"], "current": current, "undecided": open_items, "report": report}


def decide(store: Store, mid: str, finding_id: str, choice: str, by: str, note: str = "") -> None:
    row = latest(store, mid)
    if row is None:
        raise ValueError("Run pre-flight first")
    f = next((x for x in json.loads(row["report_json"])["findings"] if x["id"] == finding_id), None)
    if f is None:
        raise ValueError(f"No finding {finding_id} in the latest pre-flight")
    if choice not in {o["id"] for o in f["options"]}:
        raise ValueError(f"'{choice}' is not an option for this finding")
    if not by.strip():
        raise ValueError("Say who is deciding")
    with store.tx() as c:
        c.execute("INSERT OR REPLACE INTO decisions (migration_id, finding_id, choice, note, decided_by, decided_at)"
                  " VALUES (?, ?, ?, ?, ?, ?)", (mid, finding_id, choice, note or None, by.strip(), now()))


def approve(store: Store, mid: str, version: int, by: str) -> Dict[str, Any]:
    st = status(store, mid)
    if st.get("version") != version:
        raise ValueError("A newer pre-flight exists; review that one")
    if not st["current"]:
        raise ValueError("The snapshot, plan, people or data policy changed since this pre-flight; run it again")
    if st["undecided"]:
        raise ValueError(f"{len(st['undecided'])} findings still need a decision")
    if not by.strip():
        raise ValueError("Say who is approving")
    with store.tx() as c:
        c.execute("UPDATE preflight SET status = 'approved', approved_at = ?, approved_by = ? WHERE migration_id = ?"
                  " AND version = ?", (now(), by.strip(), mid, version))
    return status(store, mid)


def ready_for_run(store: Store, mid: str) -> Optional[str]:
    """None when a full run may start; otherwise what is missing, in plain words."""
    st = status(store, mid)
    if st.get("report") is None:
        return "Run pre-flight and approve it before writing"
    if st["status"] != "approved":
        return "Approve the pre-flight before writing"
    if not st["current"]:
        return "Something changed since the pre-flight was approved; run it again and approve it"
    return None


def rules(store: Store, mid: str) -> RunRules:
    """The decisions of the latest approved pre-flight, as the transform and loader apply them."""
    row = latest(store, mid, approved=True)
    out = RunRules()
    chosen = decisions(store, mid)
    lock = chosen.get(permissions.LOCK_FINDING)
    out.restricted_locked = bool(lock and lock["choice"] == "locked")
    if row is None:
        return out
    out.preflight_version = row["version"]
    report = json.loads(row["report_json"])
    for f in report["findings"]:
        d = chosen.get(f["id"])
        if not d:
            continue
        if f["id"] == "sensitive.credentials":
            for h in sensitive.to_remove(f.get("items", []), d["choice"]):
                out.redactions.setdefault((h["issue_key"], h["where"]), []).append(h["value"])
        elif f["id"].startswith("permissions.comments:"):
            out.comment_action[f["id"].split(":", 1)[1]] = d["choice"]
        elif f["id"].startswith("permissions.issues:"):
            out.issue_action[f["id"].split(":", 1)[1]] = d["choice"]
        elif f["id"] == "files.oversize":
            out.oversize = d["choice"]
    return out
