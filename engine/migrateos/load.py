"""Stages 6-7: Load pages, then extras, with safe writes.

Every Notion write goes through `SafeWriter.write`:

  1. Row done with the same payload hash -> skip.
  2. Otherwise save the row as 'sent' BEFORE calling Notion (committed to disk).
  3. Call Notion. Success -> record the Notion id, mark 'done'.
  4. If the reply is lost (5xx, timeout, crash), the row stays 'sent'. Next
     time, before sending again, the writer asks Notion "did this land?" using
     a finder made for that kind of write (Jira key property, child count,
     comment marker, file caption). Found -> record it. Not found -> resend.

So a run can be killed at any point and simply started again.

Reruns also bring Notion up to date with Jira: changed properties are updated,
a changed description replaces the page text (attachments stay; the new text
goes above them), edited comments are updated, and comments or attachments
removed in Jira are removed. Files above 20 MB are sent in parts, and each part
is recorded, so a crash in the middle of a large file resumes from that part.
"""
from __future__ import annotations

import json
import math
import os
import threading
from concurrent.futures import ThreadPoolExecutor
import re
import shutil
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .extract import blob_path
from .compare import rich_plain
from .notion.blocks import children_of, text_items, without_children
from .notion.client import AccessProblem, Rejected, UncertainWrite
from .people import load_people
from .plan import load_plan
from .store import Store, canonical_json, content_hash, now
from .transform import (DEFAULT_FILE_CAP, HISTORY_TITLE, KEY_PROP, PagePlan, Transformer, attachment_caption,
                        attachment_marker, database_schema, effective_plan, is_attachment_block, is_not_page_text, load_issues,
                        part_name, relation_schema, split_ranges, UploadForm, looks_like_text, upload_forms,
                        zip_member)

MAX_BLOCKS_PER_CALL = 100
MAX_NESTED_PER_CALL = 900       # under Notion's 1000 blocks per payload
MAX_PAYLOAD_BYTES = 450_000     # under Notion's 500 KB per payload
MAX_ATTEMPTS = 5
SINGLE_PART_MAX = 20 * 1024 * 1024   # Notion: single-part uploads up to 20 MB
PART_SIZE = 10 * 1024 * 1024         # Notion: parts of 5-20 MB except the last; 10 MB recommended


class RunPaused(Exception):
    """Needs a person (token, sharing, permissions). Resume after fixing."""


@dataclass
class LoadResult:
    pages_created: int = 0
    pages_updated: int = 0
    pages_skipped: int = 0
    chunks: int = 0
    relations: int = 0
    comments: int = 0
    files: int = 0
    recovered: int = 0          # writes found already landed after a lost reply or crash
    bodies_rewritten: int = 0
    comments_updated: int = 0
    comments_removed: int = 0
    files_removed: int = 0
    histories: int = 0
    held: List[str] = field(default_factory=list)   # restricted items waiting for the Restricted page lock
    failed: List[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        self._lock = threading.Lock()

    def add(self, name: str, n: Any = 1) -> None:
        """Counters are shared by a run's worker threads."""
        with self._lock:
            setattr(self, name, getattr(self, name) + int(n))

    def to_dict(self) -> Dict[str, Any]:
        return {k: v for k, v in self.__dict__.items() if not k.startswith("_")}


class SafeWriter:
    def __init__(self, store: Store, mid: str, result: LoadResult):
        self.store, self.mid, self.res = store, mid, result
        self._local = threading.local()

    @property
    def last(self) -> str:
        """What this thread's last write() did: skipped, updated, sent, recovered, failed."""
        return getattr(self._local, "last", "")

    @last.setter
    def last(self, value: str) -> None:
        self._local.last = value

    def row(self, kind: str, key: str):
        return self.store.one("SELECT * FROM writes WHERE migration_id = ? AND item_kind = ? AND item_key = ?",
                              self.mid, kind, key)

    def _save(self, kind: str, key: str, h: str, state: str, notion_id: Optional[str] = None,
              error: Optional[str] = None, bump: bool = False) -> None:
        with self.store.tx() as c:
            c.execute(
                "INSERT INTO writes (migration_id, item_kind, item_key, payload_hash, state, notion_id, attempts,"
                " last_error, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(migration_id, item_kind, item_key) DO UPDATE SET payload_hash=excluded.payload_hash,"
                " state=excluded.state, notion_id=COALESCE(excluded.notion_id, writes.notion_id),"
                " attempts=writes.attempts + ?, last_error=excluded.last_error, updated_at=excluded.updated_at",
                (self.mid, kind, key, h, state, notion_id, int(bump), error, now(), int(bump)),
            )

    def write(self, kind: str, key: str, h: str, send: Callable[[], str],
              find: Callable[[], Optional[str]],
              update: Optional[Callable[[str], None]] = None) -> Optional[str]:
        """Returns the Notion id, or None if the item failed permanently."""
        row = self.row(kind, key)
        self.last = "skipped"
        if row and row["state"] == "done":
            if row["payload_hash"] == h:
                return row["notion_id"]
            if update:  # content changed since it was written: update in place (or replace: new id)
                new_id = update(row["notion_id"])
                self._save(kind, key, h, "done", new_id if isinstance(new_id, str) else None)
                self.last = "updated"
                return new_id if isinstance(new_id, str) else row["notion_id"]
            return row["notion_id"]
        if row and row["state"] == "failed" and row["payload_hash"] == h:
            self.last = "failed"
            return None  # same payload already refused; "retry failed" resets these

        check_first = bool(row and row["state"] == "sent")
        attempts = 0
        while True:
            if check_first:
                found = find()
                if found:
                    self._save(kind, key, h, "done", found)
                    self.res.add("recovered", 1)
                    self.last = "recovered"
                    return found
            attempts += 1
            self._save(kind, key, h, "sent", bump=True)
            try:
                notion_id = send()
            except UncertainWrite as e:
                if e.committed_id:
                    self._save(kind, key, h, "done", e.committed_id)
                    self.res.add("recovered", 1)
                    self.last = "recovered"
                    return e.committed_id
                if attempts >= MAX_ATTEMPTS:
                    self._save(kind, key, h, "sent", error=str(e))
                    raise
                check_first = True
                continue
            except Rejected as e:
                self.last = "failed"
                self._save(kind, key, h, "failed", error=str(e))
                self.res.failed.append(f"{key}: {e}")
                return None
            except AccessProblem as e:
                self._save(kind, key, h, "sent", error=str(e))
                raise RunPaused(str(e)) from e
            self._save(kind, key, h, "done", notion_id)
            self.last = "sent"
            return notion_id


class Loader:
    def __init__(self, store: Store, mid: str, notion: Any, files_root: Path, parent_page_id: str,
                 progress: Optional[Callable[[int, int, str], None]] = None, workers: int = 1):
        """progress(done, total, label) is called after each page; raising inside it stops the run safely.
        workers: issues written at the same time. Each issue's own writes stay in order in one worker;
        all workers share the client's pacing, so Notion's rate limit is respected whatever the number."""
        self.store, self.mid, self.notion = store, mid, notion
        self.progress = progress or (lambda done, total, label: None)
        self.workers = max(1, int(workers))
        self._progress_lock = threading.Lock()
        self.done_items = 0
        self.total_items = 0
        self.relation_names: List[str] = []
        self.files_root, self.parent = files_root, parent_page_id
        self.res = LoadResult()
        self.w = SafeWriter(store, mid, self.res)

    # ---- entry point ---------------------------------------------------------

    def run(self, limit: Optional[int] = None) -> LoadResult:
        from .preflight import rules as approved_rules
        m = self.store.migration(self.mid)
        if not m["plan_version"]:
            raise RuntimeError("Approve a plan before running")
        plan = effective_plan(load_plan(self.store, self.mid, m["plan_version"]))
        issues = load_issues(self.store, self.mid)
        people = load_people(self.store, self.mid)
        self.rules = approved_rules(self.store, self.mid)
        self.attachments = {a["id"]: (i["key"], a) for i in issues for a in i["fields"].get("attachment") or []}

        self.store.set_state(self.mid, "running")
        try:
            self.cap = self.workspace_file_cap()
            tf = Transformer(plan, issues, people, self.cap, jira_url_of(m), self.rules)
            pages = [tf.page(i) for i in issues]
            todo = [pp for pp in (pages[:limit] if limit else pages) if not pp.left_out]
            self.relation_names = tf.relation_names()
            self.plan = plan
            ds = self.ensure_database(plan, people is not None)
            restricted = [pp for pp in todo if pp.restricted]
            if self.rules.any_restricted:
                self.ensure_restricted_root()
            rds = self.ensure_restricted_database(plan, people is not None) \
                if restricted and self.rules.restricted_locked else None
            self.total_items = sum(self.items_of(pp) for pp in todo)
            self.done_items = 0
            ids: Dict[str, str] = {}

            def first_pass(pp: PagePlan) -> None:
                if pp.restricted and rds is None:
                    self.res.held.append(f"{pp.key} (security level '{pp.restricted}')")
                    self.advance(self.items_of(pp), f"Held back: {pp.key} waits for the Restricted page lock")
                    return
                pid = self.write_page(rds if pp.restricted else ds, pp)
                if pid:
                    ids[pp.key] = pid
                    self.write_body(pid, pp)
                self.advance(1 + bool(pp.body), f"Pages and text ({pp.key})")

            self.each(todo, first_pass)
            walled = {pp.key for pp in pages if pp.left_out or pp.restricted}
            known = {k: v for k, v in self.page_ids().items() if k not in walled}

            def second_pass(pp: PagePlan) -> None:
                if pp.key in ids:
                    self.write_extras(ids[pp.key], pp, known)
                    self.write_restricted_comments(pp)
                self.advance(self.items_of(pp) - 1 - bool(pp.body), f"Links, comments and files ({pp.key})")

            self.each([pp for pp in todo if pp.key in ids], second_pass)
        except RunPaused:
            self.store.set_state(self.mid, "paused")
            raise
        except BaseException:
            self.store.set_state(self.mid, "interrupted")
            raise
        self.store.set_state(self.mid, "loaded" if not limit else "tested")
        return self.res

    @staticmethod
    def items_of(pp: PagePlan) -> int:
        """Progress counts every write a page needs, so issues with many comments do not look stuck."""
        return (1 + bool(pp.body) + bool(pp.relations) + len(pp.comments) + len(pp.files) + bool(pp.history)
                + bool(pp.restricted_comments))

    def advance(self, n: int, label: str) -> None:
        with self._progress_lock:
            self.done_items += max(0, n)
            done = self.done_items
        self.progress(done, self.total_items, label)

    def each(self, pages: List[PagePlan], fn: Callable[[PagePlan], None]) -> None:
        """Run fn for every page, one at a time or in parallel. The first error stops new work, lets the
        writes in flight finish, and is raised; every write is recorded, so a rerun resumes cleanly."""
        if self.workers == 1:
            for pp in pages:
                fn(pp)
            return
        stop = threading.Event()

        def guarded(pp: PagePlan) -> None:
            if not stop.is_set():
                try:
                    fn(pp)
                except BaseException:
                    stop.set()
                    raise

        with ThreadPoolExecutor(max_workers=self.workers, thread_name_prefix="migrate") as pool:
            futures = [pool.submit(guarded, pp) for pp in pages]
            errors = []
            for f in futures:
                try:
                    f.result()
                except BaseException as e:  # noqa: BLE001 - re-raised below, first one wins
                    errors.append(e)
        if errors:
            raise errors[0]

    def metrics(self) -> Dict[str, Any]:
        """For the live view: Notion traffic plus what has been written."""
        stats = getattr(self.notion, "stats", None)
        out = stats.snapshot() if stats else {}
        r = self.res.to_dict()
        out.update(items_done=self.done_items, items_total=self.total_items, workers=self.workers,
                   pages=r["pages_created"] + r["pages_updated"], comments=r["comments"] + r["comments_updated"],
                   files=r["files"], failed=len(r["failed"]), held=len(r["held"]), recovered=r["recovered"])
        return out

    # ---- workspace -----------------------------------------------------------------

    def workspace_file_cap(self) -> int:
        """Read the workspace's file limit once per run and remember it (verify uses the same value)."""
        try:
            cap = self.notion.file_cap() or DEFAULT_FILE_CAP
        except UncertainWrite:
            row = self.w.row("workspace", "file_cap")
            cap = int(row["notion_id"]) if row else DEFAULT_FILE_CAP
        self._put("workspace", "file_cap", str(cap), "done", str(cap))
        return cap

    def _put(self, kind: str, key: str, h: str, state: str, notion_id: Optional[str]) -> None:
        """Overwrite a bookkeeping row exactly (unlike SafeWriter._save, which keeps old ids)."""
        with self.store.tx() as c:
            c.execute("INSERT OR REPLACE INTO writes (migration_id, item_kind, item_key, payload_hash, state,"
                      " notion_id, attempts, last_error, updated_at) VALUES (?, ?, ?, ?, ?, ?, 0, NULL, ?)",
                      (self.mid, kind, key, h, state, notion_id, now()))

    def _drop(self, kind: str, pattern: str) -> None:
        with self.store.tx() as c:
            c.execute("DELETE FROM writes WHERE migration_id = ? AND item_kind = ? AND item_key LIKE ?",
                      (self.mid, kind, pattern))

    # ---- database ----------------------------------------------------------------

    def ensure_restricted_root(self) -> str:
        """The page restricted content goes under. Notion's API cannot limit access, so it is created with
        instructions and a workspace admin restricts it by hand; nothing restricted is written until a person
        confirms that in pre-flight."""
        title = f"🔒 Restricted from Jira: {self.mid}"
        intro = [{"type": "callout", "callout": {"rich_text": text_items(
            "Lock this page before anything is written here: Share → limit access to the people allowed to see "
            "restricted Jira content, then confirm in MigrateOS (pre-flight). Restricted comments and issues are "
            "held back until then."), "icon": {"type": "emoji", "emoji": "🔒"}, "color": "red_background"}}]

        def find() -> Optional[str]:
            for b in self.notion.list_children(self.parent):
                if b.get("type") == "child_page" and b["child_page"].get("title") == title:
                    return b["id"]
            return None

        root = self.w.write("restricted", "root", title, send=lambda: self.notion.create_child_page(
            self.parent, title, intro), find=find)
        if root is None:
            raise RuntimeError("Notion refused to create the Restricted page: " + "; ".join(self.res.failed))
        return root

    def ensure_restricted_database(self, plan: Dict[str, Any], people_mode: bool = False) -> str:
        """Issues behind a Jira security level, in their own database under the locked page. It has no
        relation properties: links to and from it stay as text in Link details."""
        root = self.ensure_restricted_root()
        return self.ensure_database(plan, people_mode, parent=root, title=f"Jira {self.mid} (restricted)",
                                    prefix="restricted_", relations=False)

    def write_restricted_comments(self, pp: PagePlan) -> None:
        """Comments Jira showed only to a role or group: one toggle per issue on the locked page."""
        if not pp.restricted_comments:
            return
        if not self.rules.restricted_locked:
            self.res.held.append(f"{pp.key}: {len(pp.restricted_comments)} restricted comments")
            return
        root = self.ensure_restricted_root()
        from .notion.blocks import Converter, fit_rich, merge_runs
        kids = fit_rich([{"type": "paragraph", "paragraph": {"rich_text": merge_runs(text_items(
            f"[visible to {c['tag'].replace(':', ' ')} in Jira] ") + c["rich_text"])}}
            for c in pp.restricted_comments], Converter())   # long comments continue, never cut
        toggle = {"type": "toggle", "toggle": {"rich_text": text_items(
            f"{pp.key} · {len(kids)} restricted comment{'s' if len(kids) > 1 else ''}"), "children": kids}}
        self.write_toggle(root, "restricted_comments", pp.key, toggle, f"{pp.key} · ")

    def ensure_database(self, plan: Dict[str, Any], people_mode: bool = False, parent: Optional[str] = None,
                        title: Optional[str] = None, prefix: str = "", relations: bool = True) -> str:
        parent = parent or self.parent
        title = title or f"Jira {self.mid}"
        schema = database_schema(plan, people_mode)
        h = content_hash(schema)
        fresh = (self.w.row("database", f"{prefix}db") or {"state": None})["state"] != "done"

        def find() -> Optional[str]:
            for b in self.notion.list_children(parent):
                if b.get("type") == "child_database" and b["child_database"].get("title") == title:
                    return b["id"]
            return None

        created: Dict[str, str] = {}

        def send() -> str:
            out = self.notion.create_database(parent, title, schema)
            created.update(out)
            return out["database_id"]

        db_id = self.w.write("database", f"{prefix}db", h, send, find)
        if db_id is None:
            raise RuntimeError("Notion refused to create the database: " + "; ".join(self.res.failed))
        ds = self.w.write("database", f"{prefix}data_source", db_id,
                          send=lambda: created.get("data_source_id") or self.notion.data_source_of(db_id),
                          find=lambda: None)
        # The plan or people matching can change the properties after the database exists.
        if fresh and created:
            self.w._save("schema", f"{prefix}properties", h, "done", ds)
        else:
            def send_schema() -> str:
                self.notion.update_data_source(ds, schema)
                return ds
            self.w.write("schema", f"{prefix}properties", h, send=send_schema, find=lambda: None,
                         update=lambda _: self.notion.update_data_source(ds, schema))
        if not relations:
            return ds
        rel = relation_schema(self.relation_names, ds)
        if rel:
            def send_rel() -> str:
                self.notion.update_data_source(ds, rel)
                return ds
            self.w.write("schema", "relations", content_hash(rel), send=send_rel, find=lambda: None,
                         update=lambda _: self.notion.update_data_source(ds, rel))
        return ds

    # ---- pages --------------------------------------------------------------------

    def write_page(self, ds: str, pp: PagePlan) -> Optional[str]:
        row = self.w.row("page", pp.key)

        def find() -> Optional[str]:
            hits = self.notion.query(ds, {"property": KEY_PROP, "rich_text": {"equals": pp.key}})
            return hits[0]["id"] if hits else None

        pid = self.w.write("page", pp.key, pp.page_hash,
                           send=lambda: self.notion.create_page(ds, pp.properties), find=find,
                           update=lambda page_id: self.notion.update_page(page_id, pp.properties))
        if row is None or row["state"] != "done":
            if self.w.last == "sent" and pid:
                self.res.add("pages_created", 1)
        elif row["payload_hash"] != pp.page_hash:
            self.res.add("pages_updated", 1)
        else:
            self.res.add("pages_skipped", 1)
        return pid

    def page_ids(self) -> Dict[str, str]:
        return {r["item_key"]: r["notion_id"] for r in
                self.store.all("SELECT item_key, notion_id FROM writes WHERE migration_id = ?"
                               " AND item_kind = 'page' AND state = 'done'", self.mid)}

    # ---- body ---------------------------------------------------------------------

    def write_body(self, page_id: str, pp: PagePlan) -> None:
        """Write the page text, or replace it if the Jira description changed since it was written.

        The 'body' row holds the hash of the text Notion should have, and a phase:
          clearing -> old text is being removed (attachment blocks are kept)
          writing  -> new text is being written; notion_id 'rewrite' means insert above attachments
          done     -> Notion has this text
        Each phase is safe to repeat, so a crash anywhere resumes cleanly.
        """
        key, h = pp.key, pp.body_hash
        row = self.w.row("body", key)
        # A part Notion refused leaves the page incomplete; once the rules that refused it are fixed,
        # the page text is cleared and written again whole, so nothing lands out of order.
        refused = row is not None and self.chunks_changed(pp)
        if row and row["state"] == "done" and row["payload_hash"] == h and not refused:
            return
        if row is None:
            self._put("body", key, h, "writing", None)
        elif row["payload_hash"] != h or row["state"] == "clearing" or refused:
            self._put("body", key, h, "clearing", "rewrite")
            self.clear_body(page_id, key, h)
            self.res.add("bodies_rewritten", 1)
        rewrite = (self.w.row("body", key)["notion_id"] == "rewrite")
        self.write_children(page_id, pp.body, f"{key}#body", h, top=True, positioned=rewrite)
        self._put("body", key, h, "done", None)

    def chunks_changed(self, pp: PagePlan) -> bool:
        """True if a refused chunk of this page would now be sent differently (so retrying can help)."""
        failed = {r["item_key"]: r["payload_hash"] for r in self.store.all(
            "SELECT item_key, payload_hash FROM writes WHERE migration_id = ? AND item_kind = 'chunk'"
            " AND item_key LIKE ? AND state = 'failed'", self.mid, f"{pp.key}#body/%")}
        if not failed:
            return False
        for i, chunk in enumerate(self.chunks(pp.body)):
            k = f"{pp.key}#body/{i}"
            if k in failed and failed[k] != content_hash([pp.body_hash, i, [self.shallow(b) for b in chunk]]):
                return True
        return False

    def clear_body(self, page_id: str, key: str, h: str) -> None:
        for _ in range(MAX_ATTEMPTS):
            left = [b for b in self.notion.list_children(page_id) if not is_not_page_text(b)]
            if not left:
                break
            for b in left:
                try:
                    self.notion.delete_block(b["id"])
                except UncertainWrite:
                    pass  # listed again on the next pass
        else:
            raise UncertainWrite(f"{key}: could not clear the old page text")
        with self.store.tx() as c:  # old chunk records describe blocks that are gone now
            c.execute("DELETE FROM writes WHERE migration_id = ? AND item_kind = 'chunk' AND item_key LIKE ?",
                      (self.mid, f"{key}#body/%"))
            c.execute("UPDATE writes SET state = 'writing' WHERE migration_id = ? AND item_kind = 'body'"
                      " AND item_key = ?", (self.mid, key))

    def write_children(self, parent_id: str, blocks: List[Dict[str, Any]], key: str, h: str,
                       base: int = 0, top: bool = False, positioned: bool = False) -> None:
        """Append blocks under parent in safe chunks; deeper levels follow in later calls.

        top: these are the page's own blocks, so attachment blocks are ignored when counting.
        positioned: insert from the start of the page (above the attachments) instead of at the end."""
        offset = base
        last_id: Optional[str] = None
        for i, chunk in enumerate(self.chunks(blocks)):
            ckey = f"{key}/{i}"
            payload = [self.shallow(b) for b in chunk]
            expected_before = offset
            position = None
            if positioned:
                position = {"type": "after_block", "after_block": {"id": last_id}} if last_id else {"type": "start"}

            def find(chunk=chunk, before=expected_before) -> Optional[str]:
                existing = self.notion.list_children(parent_id)
                if top:
                    existing = [b for b in existing if not is_not_page_text(b)]
                if len(existing) >= before + len(chunk):
                    return json.dumps([b["id"] for b in existing[before:before + len(chunk)]])
                if len(existing) == before:
                    return None
                raise RuntimeError(f"{ckey}: page has {len(existing)} blocks, expected {before} or "
                                   f"{before + len(chunk)}; reset this page's body")

            ids_json = self.w.write("chunk", ckey, content_hash([h, i, payload]),
                                    send=lambda payload=payload, position=position: json.dumps(
                                        self.notion.append_children(parent_id, self.resolve(payload), position)
                                        if position else self.notion.append_children(parent_id, self.resolve(payload))),
                                    find=find)
            offset += len(chunk)
            if ids_json is None:
                continue
            self.res.add("chunks", self.w.last in ("sent", "recovered"))
            last_id = json.loads(ids_json)[-1]
            for j, (b, bid) in enumerate(zip(chunk, json.loads(ids_json))):
                kids = children_of(b)
                first = first_batch(kids)
                if len(kids) > first:  # more than 100, or a table: the rest follow in their own calls
                    self.write_children(bid, kids[first:], f"{ckey}.{j}+", h, base=first)
                sent = kids[:first]
                if any(children_of(k) for k in sent):
                    kid_ids = [c["id"] for c in self.notion.list_children(bid)][:len(sent)]
                    for n, (k, kid) in enumerate(zip(sent, kid_ids)):
                        if children_of(k):
                            self.write_children(kid, children_of(k), f"{ckey}.{j}.{n}", h)

    @staticmethod
    def shallow(b: Dict[str, Any]) -> Dict[str, Any]:
        """Block with at most 100 children, those children without their own children."""
        kids = children_of(b)
        out = without_children(b)
        if kids:
            out[b["type"]]["children"] = [without_children(k) for k in kids[:first_batch(kids)]]
            if not out[b["type"]]["children"]:
                del out[b["type"]]["children"]
        return out

    def chunks(self, blocks: List[Dict[str, Any]]):
        cur: List[Dict[str, Any]] = []
        count = size = 0
        for b in blocks:
            s = self.shallow(b)
            n = 1 + len(children_of(s))
            sz = len(canonical_json(s))
            if cur and (len(cur) >= MAX_BLOCKS_PER_CALL or count + n > MAX_NESTED_PER_CALL
                        or size + sz > MAX_PAYLOAD_BYTES):
                yield cur
                cur, count, size = [], 0, 0
            cur.append(b)
            count += n
            size += sz
        if cur:
            yield cur

    # ---- extras -------------------------------------------------------------------

    def write_extras(self, page_id: str, pp: PagePlan, known: Dict[str, str]) -> None:
        # Every relation property is set on each linked page (empty when none), so a link removed in Jira
        # is cleared on the next run. Pages that never had links are not touched.
        if not pp.restricted and (pp.relations or self.w.row("relation", pp.key)):
            props = {name: {"relation": [{"id": known[k]} for k in pp.relations.get(name, []) if k in known]}
                     for name in self.relation_names}
            # Setting the full list is safe to repeat, so no finder is needed.
            if self.w.write("relation", pp.key, content_hash(props),
                            send=lambda: self.notion.update_page(page_id, props) or page_id,
                            find=lambda: None,
                            update=lambda _: self.notion.update_page(page_id, props)) and \
                    self.w.last in ("sent", "updated", "recovered"):
                self.res.add("relations", 1)

        current = {c["id"] for c in pp.comments}
        on_page: Dict[str, Any] = {}

        def page_comments() -> List[Dict[str, Any]]:  # read once per page, only when needed
            if "list" not in on_page:
                on_page["list"] = self.notion.list_comments(page_id)
            return on_page["list"]

        for c in pp.comments:
            def find_comment(c=c) -> Optional[str]:
                for existing in self.notion.list_comments(page_id):
                    if c["marker"] in rich_plain(existing.get("rich_text", [])):
                        return existing["id"]
                return None

            def replace(old_id: str, c=c) -> str:
                """Notion keeps a comment's author name once posted (a new name is ignored, seen live), so a
                comment is replaced: the old one deleted, the new one posted under the Jira author's name.
                Safe to repeat: a copy already posted with the right name is kept, never duplicated."""
                old = next((ex for ex in page_comments() if ex["id"] == old_id), None)
                if old and (old.get("display_name") or {}).get("resolved_name") == c["author"]:
                    self.notion.update_comment(old_id, c["rich_text"])   # right author: edit the text in place
                    return old_id
                keep = None
                for ex in page_comments():
                    if c["marker"] not in rich_plain(ex.get("rich_text", [])):
                        continue
                    named = (ex.get("display_name") or {}).get("resolved_name") == c["author"]
                    same = rich_plain(ex.get("rich_text", [])) == rich_plain(c["rich_text"])
                    if keep is None and named and same and ex["id"] != old_id:
                        keep = ex["id"]
                    else:
                        self.notion.delete_comment(ex["id"])
                on_page.pop("list", None)
                return keep or self.notion.create_comment(page_id, c["rich_text"], c["author"])

            if self.w.write("comment", f"{pp.key}#{c['id']}", content_hash([c["rich_text"], c["author"]]),
                            send=lambda c=c: self.notion.create_comment(page_id, c["rich_text"], c["author"]),
                            find=find_comment, update=replace):
                self.res.add("comments", self.w.last in ("sent", "recovered"))
                self.res.add("comments_updated", self.w.last == "updated")
        for r in self.done_rows("comment", pp.key):
            if r["item_key"].split("#", 1)[1] not in current:  # deleted in Jira (or excluded by the plan)
                self.notion.delete_comment(r["notion_id"])
                self._drop("comment", r["item_key"])
                self.res.add("comments_removed", 1)

        current_files = {a["id"] for a in pp.files}
        for a in pp.files:
            if a["size"] > self.cap:
                self.write_parts(page_id, pp.key, a)
            else:
                self.write_file(page_id, pp.key, a)
        for r in self.done_rows("file", pp.key):
            aid = r["item_key"].split("#", 1)[1].split("/", 1)[0]
            whole = "/" not in r["item_key"].split("#", 1)[1]
            a = next((x for x in pp.files if x["id"] == aid), None)
            if a is None or (whole and a["size"] > self.cap) or (not whole and a["size"] <= self.cap):
                self.notion.delete_block(r["notion_id"])   # gone from Jira, or now sent the other way
                self._drop("file", r["item_key"])
                self.res.add("files_removed", a is None)
        self.write_history(page_id, pp)

    def done_rows(self, kind: str, issue_key: str):
        return self.store.all("SELECT item_key, notion_id FROM writes WHERE migration_id = ? AND item_kind = ?"
                              " AND item_key LIKE ? AND state = 'done'", self.mid, kind, f"{issue_key}#%")

    def digest_of(self, a: Dict[str, Any]) -> str:
        return self.store.one("SELECT content_hash FROM snapshot_files WHERE migration_id = ? AND attachment_id = ?",
                              self.mid, a["id"])["content_hash"]

    def upload_any(self, key: str, a: Dict[str, Any], forms: List[UploadForm], digest: str,
                   src: Optional[Path] = None, byte_range=None):
        """Upload in the first form Notion accepts. Returns (upload id, form used)."""
        for n, form in enumerate(forms):
            try:
                return self.upload(key, a, digest, form, src, byte_range), form
            except Rejected as e:
                if n + 1 < len(forms) and refused_file_type(e):
                    self._drop("upload", key)
                    self._drop("upload_part", f"{key}/%")
                    continue  # Notion refused this name or type: send it the next way
                raise
        raise Rejected(f"{key}: no accepted way to upload this file")

    def write_file(self, page_id: str, issue_key: str, a: Dict[str, Any]) -> None:
        digest = self.digest_of(a)
        src = blob_path(self.files_root, digest)
        forms = upload_forms(a, lambda: looks_like_text(src))
        marker = attachment_marker(a)
        key = f"{issue_key}#{a['id']}"
        # Files Notion takes as they are keep the plain content hash; renamed or zipped ones include the
        # form, so a file refused under an older rule is tried again on the next run without a reset.
        first = forms[0]
        h = digest if not first.renamed(a["filename"]) else content_hash([digest, first.name, first.wrap])

        def send() -> str:
            upload_id, form = self.upload_any(key, a, forms, digest)
            return self.append_file(page_id, upload_id, attachment_caption(a, form))

        if self.w.write("file", key, h, send=send, find=lambda: self.find_file(page_id, marker)):
            self.res.add("files", self.w.last in ("sent", "recovered"))
            self._drop("upload", key)
            self._drop("upload_part", f"{key}/%")

    def write_parts(self, page_id: str, issue_key: str, a: Dict[str, Any]) -> None:
        """A file above the workspace's limit, sent as numbered zip parts that each fit. Joined in order,
        the files inside are the original, byte for byte (verify checks every part)."""
        digest = self.digest_of(a)
        ranges = split_ranges(a["size"], self.cap)
        total = len(ranges)
        for n, rng in enumerate(ranges, 1):
            member = part_name(a, n, total)
            form = UploadForm(f"{member}.zip", "application/zip", "zip")
            key = f"{issue_key}#{a['id']}/{n}"
            marker = part_marker(a, n, total)
            caption = (f"{marker} {a['filename']}, part {n} of {total}. The file is "
                       f"{a['size'] / 1048576:.1f} MB, above this workspace's {self.cap // 1048576} MB limit, so it "
                       f"was split; unzip every part and join them in order to get the original "
                       f"(for example: cat {a['filename']}.part* > {a['filename']}).")

            def send(key=key, form=form, rng=rng, caption=caption, member=member) -> str:
                part_a = dict(a, filename=member)
                upload_id = self.upload(key, part_a, digest, form, None, rng)
                return self.append_file(page_id, upload_id, caption)

            if self.w.write("file", key, content_hash([digest, n, total]), send=send,
                            find=lambda marker=marker: self.find_file(page_id, marker)):
                self.res.add("files", self.w.last in ("sent", "recovered"))
                self._drop("upload", key)
                self._drop("upload_part", f"{key}/%")

    def find_file(self, page_id: str, marker: str) -> Optional[str]:
        for b in self.notion.list_children(page_id):
            if b.get("type") == "file" and rich_plain(b["file"].get("caption", [])).startswith(marker):
                return b["id"]
        return None

    def append_file(self, page_id: str, upload_id: str, caption: str) -> str:
        block = {"type": "file", "file": {"type": "file_upload", "file_upload": {"id": upload_id},
                 "caption": [{"type": "text", "text": {"content": caption}}]}}
        return self.notion.append_children(page_id, [block])[0]

    def resolve(self, payload: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Blocks as Notion takes them: an embedded image is uploaded from its attachment and placed."""
        out = []
        for b in payload:
            t = b["type"]
            body = b.get(t) or {}
            if body.get("type") == "jira_attachment":
                b = self.embedded(body["jira_attachment"]["id"], t)
            elif body.get("children"):
                b = {"type": t, t: dict(body, children=self.resolve(body["children"]))}
            out.append(b)
        return out

    def embedded(self, aid: str, kind: str) -> Dict[str, Any]:
        issue_key, a = self.attachments[aid]
        if a["size"] > self.cap:
            return {"type": "paragraph", "paragraph": {"rich_text": [{"type": "text", "text": {
                "content": f"[Embedded file: {a['filename']}, too large for this workspace; see the parts below]"},
                "annotations": {"italic": True}}]}}
        digest = self.digest_of(a)
        src = blob_path(self.files_root, digest)
        forms = upload_forms(a, lambda: looks_like_text(src))
        upload_id, form = self.upload_any(f"{issue_key}#embed{aid}", a, forms, digest)
        self._drop("upload", f"{issue_key}#embed{aid}")
        kind = kind if not form.renamed(a["filename"]) else "file"
        return {"type": kind, kind: {"type": "file_upload", "file_upload": {"id": upload_id}}}

    # ---- history ------------------------------------------------------------------

    def write_history(self, page_id: str, pp: PagePlan) -> None:
        """'Jira history (N changes)': one toggle at the end of the page."""
        if self.write_toggle(page_id, "history", pp.key, pp.history[0] if pp.history else None, HISTORY_TITLE):
            self.res.add("histories", 1)

    def write_toggle(self, parent_id: str, kind: str, key: str, toggle: Optional[Dict[str, Any]],
                     title_prefix: str) -> bool:
        """One toggle block under parent, with any number of children. When its content changes (or it is no
        longer wanted), the old toggle is removed whole and written again. Returns True if it was written.

        Rows: '<kind>_block' = the toggle exists (with its first children); '<kind>' = complete."""
        h = content_hash(toggle)
        done = self.w.row(kind, key)
        if toggle and done and done["state"] == "done" and done["payload_hash"] == h:
            return False
        block = self.w.row(f"{kind}_block", key)
        if block and block["notion_id"] and (not toggle or block["payload_hash"] != h):
            self.notion.delete_block(block["notion_id"])
            block = None
        if not toggle or block is None:
            self._drop(kind, key)
            self._drop(f"{kind}_block", key)
            self._drop("chunk", f"{key}#{kind}%")
            if not toggle:
                return False
        kids = children_of(toggle)
        first = first_batch(kids)
        if any(children_of(k) for k in kids[:first]):
            first = 0  # deeper levels need their own calls

        def find() -> Optional[str]:
            for b in self.notion.list_children(parent_id):
                if b.get("type") == "toggle" and rich_plain(b["toggle"].get("rich_text", [])).startswith(title_prefix):
                    return b["id"]
            return None

        def send() -> str:
            head = without_children(toggle)
            if first:
                head["toggle"]["children"] = [without_children(k) for k in kids[:first]]
            return self.notion.append_children(parent_id, [head])[0]

        tid = self.w.write(f"{kind}_block", key, h, send=send, find=find)
        if not tid:
            return False
        if len(kids) > first:
            self.write_children(tid, kids[first:], f"{key}#{kind}", h, base=first)
        self._put(kind, key, h, "done", tid)
        return True

    def source_for(self, digest: str, a: Dict[str, Any], form: UploadForm, byte_range=None) -> Path:
        """The bytes to send: the stored file, or a zip holding it (or one byte range of it). The zip is
        deterministic (fixed date, fixed order), so a resumed upload sends the same bytes."""
        src = blob_path(self.files_root, digest)
        if form.wrap != "zip":
            return src
        tag = content_hash([zip_member(a), byte_range])[:12]
        dest = self.files_root / "wrapped" / f"{digest}-{tag}.zip"
        if dest.exists():
            return dest
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(".part")
        info = zipfile.ZipInfo(zip_member(a), date_time=(1980, 1, 1, 0, 0, 0))
        # parts are stored as they are, so their size is known in advance and stays under the limit
        info.compress_type = zipfile.ZIP_STORED if byte_range else zipfile.ZIP_DEFLATED
        info.external_attr = 0o644 << 16
        start, end = byte_range or (0, src.stat().st_size)
        with zipfile.ZipFile(tmp, "w") as z, src.open("rb") as fh, \
                z.open(info, "w", force_zip64=end - start > 2 ** 31) as out:
            fh.seek(start)
            left = end - start
            while left > 0:
                chunk = fh.read(min(1 << 20, left))
                if not chunk:
                    break
                out.write(chunk)
                left -= len(chunk)
        os.replace(tmp, dest)
        return dest

    def upload(self, key: str, a: Dict[str, Any], digest: str, form: UploadForm,
               src: Optional[Path] = None, byte_range=None) -> str:
        """Upload one file (or one byte range of it, zipped), resuming a half-finished upload when
        possible. Returns the upload id."""
        path = self.source_for(digest, a, form, byte_range)
        name, mime = form.name, form.mime
        uh = content_hash([digest, form.name, form.wrap, byte_range])
        size = path.stat().st_size
        parts = math.ceil(size / PART_SIZE) if size > SINGLE_PART_MAX else None
        prog = self.w.row("upload", key)
        uid: Optional[str] = None
        if prog and prog["payload_hash"] == uh and prog["notion_id"]:
            try:
                status = self.notion.get_upload(prog["notion_id"]).get("status")
            except (AccessProblem, Rejected):
                status = None
            if status == "uploaded":
                return prog["notion_id"]
            if status == "pending":
                uid = prog["notion_id"]
        if uid is None:  # nothing to resume (new, expired or failed): start a fresh upload
            self._drop("upload_part", f"{key}/%")
            uid = self.notion.create_upload(name, mime, parts)
            self._put("upload", key, uh, "sent", uid)

        with path.open("rb") as fh:
            if not parts:
                self.notion.send_upload(uid, name, mime, fh.read())
                return uid
            for n in range(1, parts + 1):
                if self.w.row("upload_part", f"{key}/{n}"):
                    continue
                fh.seek((n - 1) * PART_SIZE)
                self.notion.send_upload(uid, name, mime, fh.read(PART_SIZE), part=n)
                self._put("upload_part", f"{key}/{n}", uh, "done", uid)
        self.notion.complete_upload(uid)
        return uid


def first_batch(kids: List[Dict[str, Any]]) -> int:
    """How many children go in the same request as their parent. This loader sends two
    levels per request (Notion refuses a fourth), and a table must be created with its rows, so a table inside a callout, toggle or list item is sent
    in a follow-up call to that parent (with its rows), keeping it exactly where it was."""
    n = min(len(kids), MAX_BLOCKS_PER_CALL)
    for i, k in enumerate(kids[:n]):
        if k.get("type") == "table":
            return i
    return n


def part_marker(a: Dict[str, Any], n: int, total: int) -> str:
    return f"{attachment_marker(a)[:-1]} part {n} of {total}:"


def jira_url_of(m: Any) -> Optional[str]:
    try:
        return json.loads(m["source_ref"]).get("url")
    except (ValueError, TypeError, KeyError, AttributeError):
        return None


def refused_file_type(e: Exception) -> bool:
    """Notion's refusals of a file name or content type (seen live), as opposed to size or other errors."""
    return bool(re.search(r"extension that is not supported|content type .* is not supported", str(e)))


def reset_for_repair(store: Store, mid: str) -> List[str]:
    """Items a person marked 'Repair planned' in the ledger are written again on the next run.

    Every delivery is remembered so reruns skip it; when Verify finds a delivered item missing or wrong in
    Notion (deleted, edited by hand), its record is cleared here so the next run sends it again.
    Returns what will be repaired, in words."""
    rows = store.all("SELECT issue_key, field_id, item_type, user_review FROM ledger WHERE migration_id = ?"
                     " AND user_review IS NOT NULL AND status != 'preserved'", mid)
    picked = [r for r in rows if (json.loads(r["user_review"]) if r["user_review"].startswith("{")
                                  else {}).get("decision") == "repair_planned"]
    out: List[str] = []
    with store.tx() as c:
        def drop(kind: str, pattern: str) -> None:
            c.execute("DELETE FROM writes WHERE migration_id = ? AND item_kind = ? AND item_key LIKE ?",
                      (mid, kind, pattern))

        def redo(kind: str, key: str) -> None:  # a changed hash makes the next run update it in place
            c.execute("UPDATE writes SET payload_hash = 'repair' WHERE migration_id = ? AND item_kind = ?"
                      " AND item_key = ?", (mid, kind, key))

        for r in picked:
            key, fid, kind = r["issue_key"], r["field_id"], r["item_type"]
            if kind == "file":
                aid = fid.split(":", 1)[1]
                for k in ("file", "upload", "upload_part"):
                    drop(k, f"{key}#{aid}")
                    drop(k, f"{key}#{aid}/%")
            elif kind == "comment":
                drop("comment", f"{key}#{fid.split(':', 1)[1]}")
            elif kind == "body":
                redo("body", key)
            elif kind == "page":
                c.execute("DELETE FROM writes WHERE migration_id = ? AND (item_key = ? OR item_key LIKE ?)",
                          (mid, key, f"{key}#%"))
            elif kind in ("property", "calculated"):
                redo("page", key)
            elif kind == "relation":
                redo("relation", key)
            elif kind == "history":
                drop("history", key)
                drop("history_block", key)
                drop("chunk", f"{key}#history%")
            else:
                continue
            out.append(f"{key} {fid}")
    return out


def reset_failed(store: Store, mid: str) -> int:
    """'Retry failed': let refused items be attempted again on the next run."""
    with store.tx() as c:
        cur = c.execute("UPDATE writes SET state = 'sent', last_error = NULL WHERE migration_id = ?"
                        " AND state = 'failed'", (mid,))
        return cur.rowcount
