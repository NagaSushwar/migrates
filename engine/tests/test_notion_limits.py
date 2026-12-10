"""Notion limits found on the live 3,572-issue run, end to end against the fake (which refuses the same
things live Notion did): file types the upload API rejects, tables inside callouts, and paragraphs with
more than 100 rich text pieces. Each must arrive complete and be proven so by Verify."""
import io
import json
import zipfile

import pytest

from migrateos.extract import run_extract
from migrateos.load import Loader, first_batch
from migrateos.notion.blocks import RICH_LIMIT, SPLIT_NOTE, adf_to_blocks, children_of
from migrateos.notion.fake import FakeNotion
from migrateos.plan import approve_plan, build_plan
from migrateos.profile import run_profile
from migrateos.sources import LocalJsonSource
from migrateos.store import Store
from migrateos.synth.generator import Generator
from migrateos.verify import Verifier

BSON = bytes(range(256)) * 40                  # binary: has NUL bytes
FILES = {  # name, declared type, bytes
    "91001": ("dump.bson", "application/octet-stream", BSON),
    "91002": ("jstests.js", "application/x-javascript", b"db.c.find({a: 1}).count();\n"),
    "91003": ("fix.patch", "text/plain", b"--- a/x\n+++ b/x\n@@ -1 +1 @@\n-old\n+new\n"),
    "91004": ("report.md_ODATA", "application/octet-stream", b"# report\n"),
    "91005": ("archive.tgz", "application/x-compressed-tar", b"\x1f\x8b\x08\x00" + BSON[:500]),
    "91006": ("notes.txt", "text/plain", b"plain notes\n"),
}


def text(t, marks=None):
    n = {"type": "text", "text": t}
    if marks:
        n["marks"] = marks
    return n


def long_paragraph(pieces):
    """Alternating plain and code runs: merge_runs cannot join them, as in TOOLS-2813."""
    return {"type": "paragraph", "content": [text(f"word{i} ", [{"type": "code"}] if i % 2 else None)
                                             for i in range(pieces)]}


def table(rows):
    return {"type": "table", "content": [{"type": "tableRow", "content": [
        {"type": "tableCell", "content": [{"type": "paragraph", "content": [text(f"r{r}c{c}")]}]}
        for c in range(2)]} for r in range(rows)]}


DESCRIPTION = {"type": "doc", "version": 1, "content": [
    long_paragraph(219),
    {"type": "panel", "attrs": {"panelType": "info"}, "content": [   # as in TOOLS-4143
        {"type": "paragraph", "content": [text("Before the table")]},
        table(3),
        {"type": "paragraph", "content": [text("Between tables")]},
        table(2),
        {"type": "paragraph", "content": [text("After the tables")]},
    ]},
    {"type": "blockquote", "content": [long_paragraph(150)]},
]}


def build(tmp_path, fake):
    out = tmp_path / "synth"
    Generator(issues=20, seed=3, big_file_mb=1).write(out)
    issues = [json.loads(l) for l in (out / "issues.jsonl").read_text().splitlines() if l.strip()]
    target = issues[0]
    target["fields"]["description"] = DESCRIPTION
    target["fields"]["attachment"] = [
        {"id": i, "filename": n, "mimeType": m, "size": len(b), "created": "2026-07-19T00:44:51.000+0000",
         "author": {"displayName": "Dana Levi"}} for i, (n, m, b) in FILES.items()]
    for i, (_, _, b) in FILES.items():
        (out / "files" / i).write_bytes(b)
    (out / "issues.jsonl").write_text("".join(json.dumps(x) + "\n" for x in issues))
    store = Store(tmp_path / "m.db")
    src = LocalJsonSource(out)
    store.create_migration("t", "t", src.kind, src.ref)
    run_extract(store, "t", src, tmp_path / "files")
    run_profile(store, "t")
    approve_plan(store, "t", build_plan(store, "t", llm=None)["version"], {})
    res = Loader(store, "t", fake, tmp_path / "files", fake.parent_page).run()
    return store, fake, res, target["key"]


@pytest.fixture
def run(tmp_path):
    store, fake, res, key = build(tmp_path, FakeNotion())
    yield store, fake, res, key
    store.close()


def page_blocks(fake, key):
    pid = next(p for p, v in fake.pages.items()
               if "".join(t["text"]["content"] for t in v["properties"]["Jira key"]["rich_text"]) == key)
    return fake.tree(pid)


def test_nothing_is_refused(run):
    _, _, res, _ = run
    assert res.failed == []


def test_refused_file_types_arrive_with_the_same_content(run):
    store, fake, _, key = run
    files = [b for b in page_blocks(fake, key) if b["type"] == "file"]
    by_id = {}
    for b in files:
        cap = "".join(i["text"]["content"] for i in b["file"]["caption"])
        att = cap.split(":")[0].rsplit(" ", 1)[1]
        by_id[att] = (cap, fake.uploads[b["file"]["file_upload"]["id"]])
    assert set(FILES) <= set(by_id)
    for att, (name, _, data) in FILES.items():
        cap, up = by_id[att]
        if up["filename"].endswith(".zip") and not name.endswith(".zip"):
            with zipfile.ZipFile(io.BytesIO(up["content"])) as z:
                assert z.namelist() == [name] and z.read(name) == data
            assert f"uploaded as {name}.zip: a zip holding the original file unchanged" in cap
        else:
            assert up["content"] == data
    names = {att: by_id[att][1]["filename"] for att in FILES}
    assert names == {"91001": "dump.bson.zip", "91002": "jstests.js.txt", "91003": "fix.patch.txt",
                     "91004": "report.md_ODATA.txt", "91005": "archive.tgz.zip", "91006": "notes.txt"}


def test_zips_are_byte_identical_every_time(run, tmp_path):
    """A resumed upload must send the same bytes as the first try, so the zip is rebuilt identically."""
    from migrateos.transform import UploadForm
    store, fake, _, _ = run
    ld = Loader(store, "t", fake, tmp_path / "files", fake.parent_page)
    for name in ("dump.bson", "archive.tgz"):
        digest = store.one("SELECT content_hash FROM snapshot_files WHERE filename = ?", name)["content_hash"]
        form = UploadForm(name + ".zip", "application/zip", "zip")
        path = ld.source_for(digest, {"filename": name}, form)
        first = path.read_bytes()
        path.unlink()
        assert ld.source_for(digest, {"filename": name}, form).read_bytes() == first


def test_tables_stay_inside_their_callout_in_order(run):
    _, fake, _, key = run
    callout = next(b for b in page_blocks(fake, key) if b["type"] == "callout")
    kids = callout.get("children", [])   # the first paragraph is the callout's own text
    assert "".join(i["text"]["content"] for i in callout["callout"]["rich_text"]) == "Before the table"
    assert [k["type"] for k in kids] == ["table", "paragraph", "table", "paragraph"]
    assert [len(k.get("children", [])) for k in kids if k["type"] == "table"] == [3, 2]


def test_long_paragraphs_are_split_not_trimmed(run):
    _, fake, _, key = run
    blocks = page_blocks(fake, key)
    paras = [b for b in blocks if b["type"] == "paragraph"][:3]
    assert [len(p["paragraph"]["rich_text"]) for p in paras[:3]] == [100, 100, 19]
    quotes = [b for b in blocks if b["type"] == "quote"]
    assert sum(len(q["quote"]["rich_text"]) for q in quotes) == 150 and len(quotes) == 2
    _, notes = adf_to_blocks(DESCRIPTION)
    assert SPLIT_NOTE in notes


def test_verify_proves_everything_arrived(run):
    store, fake, _, key = run
    res = Verifier(store, "t", fake).run()
    mine = [e for e in res.entries if e.issue_key == key]
    files = {e.source.split(" (")[0]: e for e in mine if e.item_type == "file"}
    assert files["notes.txt"].status == "preserved"
    for name in ("dump.bson", "archive.tgz"):
        assert files[name].status == "changed" and files[name].expected and files[name].severity == "low"
        assert "the file inside was opened and is identical" in files[name].reason
    for name in ("jstests.js", "fix.patch", "report.md_ODATA"):
        assert files[name].status == "changed" and files[name].expected
    body = next(e for e in mine if e.item_type == "body")
    assert body.status != "lost" and "missing in Notion" not in (body.reason or "")
    assert not [e for e in mine if e.status == "lost"]


def test_first_batch_stops_before_a_table():
    t = {"type": "table", "table": {}}
    p = {"type": "paragraph", "paragraph": {}}
    assert first_batch([p, p, t, p]) == 2
    assert first_batch([t]) == 0
    assert first_batch([p] * 150) == 100


def test_a_refused_upload_moves_to_the_next_way(tmp_path):
    """If Notion refuses a type we thought it accepts, the file is sent the next way, not failed."""
    fake = FakeNotion()
    fake.REFUSED_EXT = fake.REFUSED_EXT | {"txt"}
    store, fake, res, key = build(tmp_path, fake)
    assert res.failed == []
    ups = {u["filename"] for u in fake.uploads.values() if u["status"] == "uploaded"}
    assert {"notes.txt.zip", "fix.patch.zip"} <= ups
    e = next(e for e in Verifier(store, "t", fake).run().entries
             if e.issue_key == key and e.source.startswith("notes.txt"))
    assert e.status == "changed" and e.expected
    store.close()


def test_a_page_refused_under_old_rules_is_rewritten_whole(tmp_path, monkeypatch):
    """Live: TOOLS-4143 was refused (table in a callout) and marked done. After the fix, the next run
    must notice and write the page text again, complete and in order."""
    from migrateos.notion.blocks import without_children

    def old_shallow(b):  # the rule before the fix: children always ride along, a table without its rows
        out = without_children(b)
        kids = children_of(b)
        if kids:
            out[b["type"]]["children"] = [without_children(k) for k in kids[:100]]
        return out

    monkeypatch.setattr(Loader, "shallow", staticmethod(old_shallow))
    store, fake, res, key = build(tmp_path, FakeNotion())
    assert any("table needs its rows" in f for f in res.failed)
    monkeypatch.undo()
    res2 = Loader(store, "t", fake, tmp_path / "files", fake.parent_page).run()
    assert res2.failed == [] and res2.bodies_rewritten == 1
    blocks = [b for b in page_blocks(fake, key) if b["type"] != "file"]
    assert [b["type"] for b in blocks][:4] == ["paragraph", "paragraph", "paragraph", "callout"]
    assert [k["type"] for k in blocks[3]["children"]] == ["table", "paragraph", "table", "paragraph"]
    body = next(e for e in Verifier(store, "t", fake).run().entries if e.issue_key == key and e.item_type == "body")
    assert body.status != "lost" and "missing in Notion" not in (body.reason or "")
    store.close()
