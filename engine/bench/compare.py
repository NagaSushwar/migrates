"""A fair before/after: the same Jira snapshot moved by a plain script and by MigrateOS, graded identically.

    python bench/compare.py --db copy.db --files data/files --mid tools-notion --out result.json

Run it on a COPY of the database: it clears that migration's delivery records. Nothing reaches Notion; both
sides write to the simulated Notion, which refuses what live Notion refused (see notion/fake.py).

The plain script is meant to be decent, not a straw man:
  * it uses MigrateOS's own field mapping and text conversion, so only DELIVERY differs;
  * it saves a checkpoint after every issue and resumes from it;
  * it logs each refusal and carries on; comments carry the Jira author's name; links go in a second pass.
What it lacks is what MigrateOS adds: it sends files and nested text as they are, and after a crash it trusts
its checkpoint instead of looking in Notion.

Both sides get the same two accidents: the run is cut off right after Notion created one page, and one
attachment is deleted in Notion after the run. Both are graded by the same Verify.
"""
from __future__ import annotations

import argparse
import gc
import json
import sys
import tempfile
import time
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from migrateos.compare import rich_plain  # noqa: E402
from migrateos.drill import DrillCrash  # noqa: E402
from migrateos.extract import blob_path  # noqa: E402
from migrateos.load import Loader, jira_url_of, reset_for_repair  # noqa: E402
from migrateos.notion.blocks import children_of  # noqa: E402
from migrateos.notion.client import Rejected  # noqa: E402
from migrateos.notion.fake import FakeNotion  # noqa: E402
from migrateos.people import load_people  # noqa: E402
from migrateos.plan import load_plan  # noqa: E402
from migrateos.store import Store, canonical_json, now  # noqa: E402
from migrateos.transform import (Transformer, attachment_caption, attachment_marker, database_schema,  # noqa: E402
                                 effective_plan, load_issues, relation_schema)
from migrateos.verify import Verifier  # noqa: E402

CAP = 5 * 1024 * 1024   # the live workspace's file limit


class SimNotion(FakeNotion):
    """Refuses two more extensions live Notion refused on this project (.ar and .999)."""
    REFUSED_EXT = FakeNotion.REFUSED_EXT | {"ar", "999"}


class CutOff:
    """Cuts the run right after Notion created the page for one issue, once."""

    def __init__(self, notion, key):
        self._notion, self.key, self.fired = notion, key, False

    def __getattr__(self, name):
        return getattr(self._notion, name)

    def create_page(self, ds, properties):
        pid = self._notion.create_page(ds, properties)
        if not self.fired and rich_plain(properties["Jira key"]["rich_text"]) == self.key:
            self.fired = True
            raise DrillCrash(f"cut off after creating {self.key}")
        return pid


class PlainScript:
    def __init__(self, tf, plan, issues, people, files, hashes):
        self.pages = [tf.page(i) for i in issues]
        self.schema = database_schema(plan, people is not None)
        self.relations = tf.relation_names()
        self.files, self.hashes = files, hashes
        self.attachments = {a["id"]: a for i in issues for a in i["fields"].get("attachment") or []}
        self.ds = None
        self.done, self.errors = {}, []          # the checkpoint and the log

    def run(self, n):
        if not self.ds:
            self.ds = n.create_database(n.parent_page, "Jira (plain script)", self.schema)["data_source_id"]
            n.update_data_source(self.ds, relation_schema(self.relations, self.ds))
        for pp in self.pages:
            if pp.key not in self.done:
                self.done[pp.key] = self.issue(n, pp)      # checkpoint: after the issue is finished
        for pp in self.pages:
            props = {k: {"relation": [{"id": self.done[t]} for t in ts if t in self.done]}
                     for k, ts in pp.relations.items()}
            if props:
                self.attempt("links", pp.key, lambda: n.update_page(self.done[pp.key], props))

    def attempt(self, what, where, fn):
        try:
            return fn()
        except Rejected as e:
            self.errors.append((what, where, str(e)))
            return None

    def issue(self, n, pp):
        pid = n.create_page(self.ds, pp.properties)
        for i in range(0, len(pp.body), 100):
            blocks = [b for b in (self.place(n, pp.key, x) for x in pp.body[i:i + 100]) if b]
            self.attempt("text", pp.key, lambda: n.append_children(pid, blocks))
        for c in pp.comments:
            self.attempt("comment", pp.key, lambda: n.create_comment(pid, c["rich_text"], c["author"]))
        for a in pp.files:
            up = self.upload(n, pp.key, a)
            if up:
                cap = [{"type": "text", "text": {"content": attachment_caption(a)}}]
                n.append_children(pid, [{"type": "file", "file": {
                    "type": "file_upload", "file_upload": {"id": up}, "caption": cap}}])
        return pid

    def upload(self, n, key, a):
        def go():
            mime = a.get("mimeType") or "application/octet-stream"
            up = n.create_upload(a["filename"], mime)
            n.send_upload(up, a["filename"], mime, blob_path(self.files, self.hashes[a["id"]]).read_bytes())
            return up
        return self.attempt("file", f"{key}: {a['filename']}", go)

    def place(self, n, key, b):
        body = b.get(b["type"]) or {}
        if body.get("type") == "jira_attachment":
            up = self.upload(n, key, self.attachments[body["jira_attachment"]["id"]])
            return {"type": b["type"], b["type"]: {"type": "file_upload", "file_upload": {"id": up}}} if up else None
        if children_of(b):
            return {"type": b["type"], b["type"]: dict(body, children=[
                k for k in (self.place(n, key, x) for x in children_of(b)) if k])}
        return b


def grade(store, mid, notion, files):
    v = Verifier(store, mid, notion, None, files_root=files).run()
    by = defaultdict(Counter)
    for e in v.entries:
        by[e.item_type]["total"] += 1
        bad = e.status != "preserved" and not e.expected
        by[e.item_type]["bad" if bad else "ok"] += 1
        if bad:
            by[e.item_type]["lost"] += e.status == "lost"
    problems = [{"issue": e.issue_key, "type": e.item_type, "status": e.status, "field": e.field_id,
                 "reason": e.reason[:160]} for e in v.entries if e.status != "preserved" and not e.expected]
    return {"adds_up": v.totals_ok, "items": {k: dict(c) for k, c in by.items()}, "problems": problems,
            "duplicates": {k: len(p) for k, p in v.duplicates.items()}}


def delete_attachment(n, marker):
    for bid, b in list(n.blocks.items()):
        if b.get("type") == "file" and rich_plain(b["file"].get("caption", [])).startswith(marker):
            n.delete_block(bid)
            return True
    return False


def main():
    ap = argparse.ArgumentParser()
    for x in ("--db", "--files", "--mid", "--out"):
        ap.add_argument(x, required=True)
    ap.add_argument("--cut", default="TOOLS-176")
    ap.add_argument("--delete", default="TOOLS-1844")
    a = ap.parse_args()
    say = lambda m: print(time.strftime("%H:%M:%S"), m, flush=True)  # noqa: E731
    store, mid = Store(a.db), a.mid
    # Work in a scratch folder: zips are built next to the files, and the real folder must not change.
    files = Path(tempfile.mkdtemp(prefix="bench-files-"))
    for d in Path(a.files).resolve().iterdir():
        if d.is_dir() and len(d.name) == 2:
            (files / d.name).symlink_to(d)
    version = store.migration(mid)["plan_version"]
    plan = load_plan(store, mid, version)
    plan["options"].update(include_history=False, include_jira_values=False)   # same scope for both sides
    plan.pop("version"), plan.pop("status")
    with store.tx() as c:
        c.execute("UPDATE plans SET plan_json = ? WHERE migration_id = ? AND version = ?",
                  (canonical_json(plan), mid, version))
        for t in ("writes", "ledger", "preflight", "decisions"):
            c.execute(f"DELETE FROM {t} WHERE migration_id = ?", (mid,))

    def forget():
        with store.tx() as c:
            c.execute("DELETE FROM writes WHERE migration_id = ?", (mid,))
            c.execute("DELETE FROM ledger WHERE migration_id = ?", (mid,))

    def row(kind, key, nid):
        with store.tx() as c:
            c.execute("INSERT OR REPLACE INTO writes VALUES (?, ?, ?, '', 'done', ?, 1, NULL, ?)",
                      (mid, kind, key, nid, now()))

    eff, issues, people = effective_plan(plan), load_issues(store, mid), load_people(store, mid)
    hashes = {r["attachment_id"]: r["content_hash"] for r in store.all(
        "SELECT attachment_id, content_hash FROM snapshot_files WHERE migration_id = ?", mid)}
    target = next(x for i in issues if i["key"] == a.delete for x in i["fields"]["attachment"])
    tf = Transformer(eff, issues, people, CAP, jira_url_of(store.migration(mid)))
    out = {"project": mid, "issues": len(issues), "date": now()[:10], "cut_at": a.cut,
           "deleted": {"issue": a.delete, "file": target["filename"]},
           "comments": sum(len(i["fields"]["comment"]["comments"]) for i in issues),
           "files": sum(len(i["fields"].get("attachment") or []) for i in issues)}

    say("plain script: running")
    n = SimNotion(file_cap=CAP)
    script = PlainScript(tf, eff, issues, people, files, hashes)
    try:
        script.run(CutOff(n, a.cut))
    except DrillCrash as e:
        say(f"plain script: {e}; resuming from its checkpoint")
    script.run(n)
    row("database", "data_source", script.ds)
    row("workspace", "file_cap", str(CAP))
    say("plain script: grading")
    p = {"pages": len(n.pages), "calls": n.calls, "log": Counter(w for w, _, _ in script.errors),
         "log_examples": [list(x) for x in script.errors[:60]], "after_run": grade(store, mid, n, files)}
    assert delete_attachment(n, attachment_marker(target))
    p["after_delete"] = grade(store, mid, n, files)
    out["plain"] = p
    del n, script
    gc.collect()
    forget()

    say("MigrateOS: running")
    n = SimNotion(file_cap=CAP)
    try:
        Loader(store, mid, CutOff(n, a.cut), files, n.parent_page).run()
    except DrillCrash as e:
        say(f"MigrateOS: {e}; running again")
    res = Loader(store, mid, n, files, n.parent_page).run()
    say("MigrateOS: grading")
    q = {"pages": sum(1 for v in n.pages.values() if v.get("data_source_id")), "calls": n.calls,
         "recovered": res.recovered, "refused": len(res.failed), "after_run": grade(store, mid, n, files)}
    assert delete_attachment(n, attachment_marker(target))
    q["after_delete"] = grade(store, mid, n, files)
    with store.tx() as c:   # what a person does on the Verify screen
        c.execute("UPDATE ledger SET user_review = ? WHERE migration_id = ? AND issue_key = ? AND field_id = ?",
                  (json.dumps({"decision": "repair_planned", "note": "", "by": "benchmark", "at": now()}), mid,
                   a.delete, f"attachment:{target['id']}"))
    q["repaired_items"] = len(reset_for_repair(store, mid))
    Loader(store, mid, n, files, n.parent_page).run()
    q["after_repair"] = grade(store, mid, n, files)
    out["migrateos"] = q
    Path(a.out).write_text(json.dumps(out, indent=1))
    say(f"wrote {a.out}")


if __name__ == "__main__":
    main()
