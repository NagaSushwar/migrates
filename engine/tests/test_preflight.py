"""Pre-flight, permissions, credentials, data policy, parallel writes and the Notion record, end to end.

A synthetic project is seeded with what real enterprise Jira contains: credentials pasted into tickets
(certain, real-looking, and placeholders), comments restricted to a role, issues behind a security level,
a file type Notion refuses and a file over the workspace limit."""
import io
import json
import re
import urllib.error

import pytest

from migrateos import preflight
from migrateos.ai.llm import FakeLLM
from migrateos.control import publish
from migrateos.extract import run_extract
from migrateos.load import Loader
from migrateos.notion import client as notion_client
from migrateos.notion.fake import FakeNotion
from migrateos.permissions import LOCK_FINDING
from migrateos.plan import approve_plan, build_plan
from migrateos.profile import run_profile
from migrateos.sensitive import REMOVED
from migrateos.sources import LocalJsonSource
from migrateos.store import Store
from migrateos.synth.generator import Generator
from migrateos.verify import Verifier

AWS = "AKIAQWERTYUIOPASDFGH"
REAL = "Xk29fQp7Lm"
CAP = 10 * 1024 * 1024


def doc(text):
    return {"type": "doc", "version": 1, "content": [{"type": "paragraph", "content": [{"type": "text", "text": text}]}]}


def seed(out):
    Generator(issues=20, seed=3, big_file_mb=21).write(out)
    issues = [json.loads(l) for l in (out / "issues.jsonl").read_text().splitlines() if l.strip()]
    f0, f1, f2 = issues[0]["fields"], issues[1]["fields"], issues[2]["fields"]
    f0["description"] = doc(f"Prod access: {AWS}. Connect with mongodb://admin:{REAL}@10.0.4.12:27017 "
                            "(docs use mongodb://user:password@localhost).")
    f0["comment"]["comments"].append({"id": "90001", "author": {"displayName": "Asha Rao", "accountId": "asha"},
                                      "created": "2024-06-05T10:00:00.000+0000",
                                      "body": doc("Internal only: the customer is Acme, contract renews in May."),
                                      "visibility": {"type": "role", "value": "Developers"}})
    f0["comment"]["total"] = len(f0["comment"]["comments"])
    f1["security"] = {"id": "1", "name": "Internal only"}
    f2["attachment"] = [{"id": "88001", "filename": "server.log", "mimeType": "text/plain", "size": 12,
                         "created": "2024-06-05T10:00:00.000+0000", "author": {"displayName": "Asha Rao"}}]
    (out / "files" / "88001").write_bytes(b"started ok\n\n")
    (out / "issues.jsonl").write_text("".join(json.dumps(x) + "\n" for x in issues))
    return [i["key"] for i in issues[:3]]


def judge(system, user):
    """A fake reviewer that reads the masked excerpt like a person would."""
    answers = []
    for m in re.finditer(r"Item (\S+)\n- What rules found: .*\n- Value shape: .*\n- Excerpt: (.*)", user):
        iid, excerpt = m.group(1), m.group(2)
        real = "10.0.4.12" in excerpt
        quote = "Prod access" if "Prod access" in excerpt else excerpt.split("⟦")[0].strip()[-20:] or "Connect with"
        answers.append({"id": iid, "verdict": "real" if real else "example", "quote": quote, "reason": "context"})
    return json.dumps({"answers": answers})


@pytest.fixture
def mig(tmp_path):
    out = tmp_path / "synth"
    keys = seed(out)
    store = Store(tmp_path / "m.db")
    src = LocalJsonSource(out)
    store.create_migration("t", "t", src.kind, src.ref)
    run_extract(store, "t", src, tmp_path / "files")
    run_profile(store, "t")
    approve_plan(store, "t", build_plan(store, "t", llm=None)["version"], {})
    yield store, tmp_path, keys
    store.close()


def finding(st, fid):
    return next(f for f in st["report"]["findings"] if f["id"] == fid)


def run_preflight(store, tmp, llm=None, notion=None):
    return preflight.build(store, "t", notion or FakeNotion(file_cap=CAP), llm or FakeLLM(judge), tmp / "files")


def decide_all(store, by="Priya (migration lead)", **overrides):
    st = preflight.status(store, "t")
    for f in st["report"]["findings"]:
        if f["needs_decision"]:
            preflight.decide(store, "t", f["id"], overrides.get(f["id"], f["recommended"]), by)
    return preflight.approve(store, "t", st["version"], by)


# ---- the report ----------------------------------------------------------------------------------

def test_preflight_finds_every_risk_before_anything_is_written(mig):
    store, tmp, (k0, k1, k2) = mig
    fake = FakeNotion(file_cap=CAP)
    st = run_preflight(store, tmp, notion=fake)
    assert not any(m.startswith(("create", "append")) for m in fake.log)     # nothing written
    ids = {f["id"] for f in st["report"]["findings"]}
    assert {"files.renamed", "files.oversize", "sensitive.credentials", "permissions.comments:role:Developers",
            "permissions.issues:Internal only", LOCK_FINDING, "workspace.duration", "policy.data"} <= ids
    cred = finding(st, "sensitive.credentials")
    by = {i["value"]: i["certainty"] for i in cred["items"]}
    assert by[AWS] == "certain" and by[REAL] == "real" and "password" not in by   # placeholder dismissed by rule
    assert cred["dismissed"] >= 1
    assert finding(st, "files.oversize")["recommended"] == "split"
    assert st["undecided"] and st["status"] == "draft"


def test_the_ai_never_sees_a_credential(mig):
    store, tmp, _ = mig
    llm = FakeLLM(judge)
    run_preflight(store, tmp, llm=llm)
    sent = " ".join(u for _, u in llm.calls)
    assert llm.calls and REAL not in sent and AWS not in sent
    assert "⟦VALUE UNDER REVIEW: 10 characters" in sent


def test_a_made_up_quote_is_rejected_and_the_value_stays_unsure(mig):
    store, tmp, _ = mig
    liar = FakeLLM(lambda s, u: json.dumps({"answers": [
        {"id": m.group(1), "verdict": "example", "quote": "this was never in the text", "reason": "guess"}
        for m in re.finditer(r"Item (\S+)\n", u)]}))
    st = run_preflight(store, tmp, llm=liar)
    by = {i["value"]: i["certainty"] for i in finding(st, "sensitive.credentials")["items"]}
    assert by[REAL] == "unsure"                       # not waved through: a person decides
    assert len(liar.calls) == 2                        # batch, then the escalated single item


def test_local_only_sends_nothing(mig):
    store, tmp, _ = mig
    store.set_policy("t", "local_only")
    llm = FakeLLM(judge)
    st = run_preflight(store, tmp, llm=llm)
    assert llm.calls == []
    by = {i["value"]: i["certainty"] for i in finding(st, "sensitive.credentials")["items"]}
    assert by[REAL] == "unsure" and by[AWS] == "certain"
    assert finding(st, "policy.data")["title"] == "Nothing leaves this machine"


def test_approval_needs_every_decision_and_a_current_basis(mig):
    store, tmp, _ = mig
    st = run_preflight(store, tmp)
    with pytest.raises(ValueError, match="need a decision"):
        preflight.approve(store, "t", st["version"], "Priya")
    with pytest.raises(ValueError, match="not an option"):
        preflight.decide(store, "t", "files.oversize", "ignore_it", "Priya")
    assert preflight.ready_for_run(store, "t") == "Approve the pre-flight before writing"
    decide_all(store)
    assert preflight.ready_for_run(store, "t") is None
    store.set_policy("t", "local_only")                        # an input changed after approval
    assert "changed" in preflight.ready_for_run(store, "t")


# ---- the run applies the decisions -----------------------------------------------------------------

def run(store, tmp, fake, workers=1):
    return Loader(store, "t", fake, tmp / "files", fake.parent_page, workers=workers).run()


def page_id(fake, key):
    return next(p for p, v in fake.pages.items() if v.get("data_source_id")
                and "".join(t["text"]["content"] for t in v["properties"]["Jira key"]["rich_text"]) == key)


def all_text(fake, block_id):
    out = []
    for b in fake.tree(block_id):
        body = b.get(b["type"]) or {}
        out += [t.get("text", {}).get("content", "") for t in body.get("rich_text", [])]
        out += [t.get("text", {}).get("content", "") for cell in body.get("cells", []) for t in cell]
        out.append(all_text(fake, b["id"]))
    return " ".join(out)


def test_credentials_are_removed_and_verify_accepts_exactly_that(mig):
    store, tmp, (k0, _, _) = mig
    run_preflight(store, tmp)
    decide_all(store)
    fake = FakeNotion(file_cap=CAP)
    assert run(store, tmp, fake).failed == []
    text = all_text(fake, page_id(fake, k0))
    assert AWS not in text and REAL not in text and text.count(REMOVED) == 2
    assert "mongodb://user:password@localhost" in text            # the placeholder is left alone
    res = Verifier(store, "t", fake, files_root=tmp / "files").run()
    body = next(e for e in res.entries if e.issue_key == k0 and e.item_type == "body")
    assert body.status == "changed" and body.expected and "2 credentials removed by decision" in body.reason
    assert res.totals_ok and [e for e in res.entries if not e.expected and e.status != "preserved"] == []


def test_restricted_content_is_held_until_the_lock_is_confirmed(mig):
    store, tmp, (k0, k1, _) = mig
    run_preflight(store, tmp)
    decide_all(store)                                   # recommended: the locked Restricted area
    fake = FakeNotion(file_cap=CAP)
    res = run(store, tmp, fake)
    assert len(res.held) == 2                           # the secured issue and the restricted comment
    root = next(p for p, v in fake.pages.items() if v.get("parent") == fake.parent_page)
    assert fake.children[root] and "Acme" not in all_text(fake, root)   # the page exists, empty but for help
    main = [c for c in fake.comments.get(page_id(fake, k0), [])]
    assert not any("Acme" in "".join(t["text"]["content"] for t in c["rich_text"]) for c in main)
    with pytest.raises(StopIteration):
        page_id(fake, k1)                               # the secured issue is not in the main database
    v = Verifier(store, "t", fake, files_root=tmp / "files").run()
    held = [e for e in v.entries if "Held back" in (e.reason or "")]
    assert held and all(e.expected for e in held) and v.totals_ok

    preflight.decide(store, "t", LOCK_FINDING, "locked", "Ravi (workspace admin)")
    res = run(store, tmp, fake)
    assert res.held == [] and res.failed == []
    assert "Acme" in all_text(fake, root)               # restricted comment, on the locked page only
    restricted_db = next(d for d in fake.databases.values() if d["title"].endswith("(restricted)"))
    assert restricted_db["parent"] == root
    assert any(p["data_source_id"] == restricted_db["data_source_id"] for p in fake.pages.values())
    v = Verifier(store, "t", fake, files_root=tmp / "files").run()
    assert v.totals_ok and [e for e in v.entries if not e.expected and e.status != "preserved"] == []
    moved = next(e for e in v.entries if e.field_id == "comment:90001")
    assert moved.status == "changed" and "Restricted page" in moved.reason


def test_leave_out_means_left_out_and_listed(mig):
    store, tmp, (k0, k1, _) = mig
    run_preflight(store, tmp)
    decide_all(store, **{"permissions.comments:role:Developers": "leave_out",
                         "permissions.issues:Internal only": "leave_out"})
    fake = FakeNotion(file_cap=CAP)
    run(store, tmp, fake)
    assert not any("Acme" in all_text(fake, p) for p in fake.pages)
    v = Verifier(store, "t", fake, files_root=tmp / "files").run()
    gone = [e for e in v.entries if e.issue_key in (k0, k1) and "Left out by decision" in (e.reason or "")]
    assert gone and all(e.status == "lost" and e.expected for e in gone)
    assert v.totals_ok


# ---- parallel writes and metrics -----------------------------------------------------------------

def test_three_workers_write_the_same_result_as_one(mig):
    store, tmp, _ = mig
    run_preflight(store, tmp)
    decide_all(store, **{"permissions.comments:role:Developers": "move_normally",
                         "permissions.issues:Internal only": "move_normally"})
    one, three = FakeNotion(file_cap=CAP), FakeNotion(file_cap=CAP)
    store.conn.execute(f"VACUUM INTO '{tmp / 'copy.db'}'")   # same plan and decisions, for the parallel run
    run(store, tmp, one)
    other = Store(tmp / "copy.db")
    with other.tx() as c:                               # same plan and decisions, nothing written yet
        c.execute("DELETE FROM writes WHERE migration_id = 't'")
    loader = Loader(other, "t", three, tmp / "files", three.parent_page, workers=3)
    res = loader.run()
    assert res.failed == [] and len(three.pages) == len(one.pages)
    assert sum(len(c) for c in three.comments.values()) == sum(len(c) for c in one.comments.values())
    m = loader.metrics()
    assert m["workers"] == 3 and m["items_done"] == m["items_total"] > 0
    v = Verifier(other, "t", three, files_root=tmp / "files").run()
    assert v.totals_ok and [e for e in v.entries if not e.expected and e.status != "preserved"] == []
    other.close()


# ---- the record in Notion ----------------------------------------------------------------------------

def test_the_record_is_published_to_notion_and_replaced_on_republish(mig):
    store, tmp, _ = mig
    run_preflight(store, tmp)
    decide_all(store)
    fake = FakeNotion(file_cap=CAP)
    run(store, tmp, fake)
    Verifier(store, "t", fake, files_root=tmp / "files").run()
    first = publish(store, "t", fake, fake.parent_page)
    text = all_text(fake, first)
    for heading in ("Scope", "Pre-flight and decisions", "Restricted content", "Runs", "Validation (last verify)",
                    "Sign-off", "Runbook"):
        assert heading in text
    assert "Priya (migration lead)" in text and "Adds up" in text
    second = publish(store, "t", fake, fake.parent_page)
    assert second != first and first in fake.trash


# ---- Notion's documented errors ----------------------------------------------------------------------

def http_error(code, body):
    return urllib.error.HTTPError("https://api.notion.com", code, "x", {}, io.BytesIO(json.dumps(body).encode()))


def test_free_plan_block_limit_and_blocked_requests_are_named_not_retried(monkeypatch):
    c = notion_client.NotionClient("t", per_minute=6000)
    calls = []

    def blocked(req, timeout=0):
        calls.append(1)
        raise http_error(403, {"code": "restricted_resource", "message": "used all of its free blocks",
                               "additional_data": {"block_limit": "block_creation"}})

    monkeypatch.setattr(notion_client.urllib.request, "urlopen", blocked)
    with pytest.raises(notion_client.BlockLimitReached, match="Upgrade the workspace"):
        c.append_children("x", [{"type": "paragraph", "paragraph": {"rich_text": []}}])
    assert len(calls) == 1

    def banned(req, timeout=0):
        calls.append(1)
        raise http_error(429, {"code": "rate_limited", "additional_data": {"rate_limit_reason": "public_api_request_blocked"}})

    monkeypatch.setattr(notion_client.urllib.request, "urlopen", banned)
    with pytest.raises(notion_client.RequestBlocked):
        c.list_children("x")
    assert len(calls) == 2


def test_items_go_to_the_ai_with_short_ids(mig):
    """Seen live: a model cut ids like 'TOOLS-444|description|123' at the '|', so its answers were lost."""
    store, tmp, _ = mig
    llm = FakeLLM(judge)
    run_preflight(store, tmp, llm=llm)
    ids = re.findall(r"Item (\S+)\n", llm.calls[0][1])
    assert ids and all(re.fullmatch(r"c\d+", i) for i in ids)


def test_a_quote_that_skips_the_mask_marker_is_accepted():
    from migrateos.agents.sensitivity import SensitivityChecker
    from migrateos.ai.step import Item
    item = Item("c1", {"kind": "k", "shape": "s", "excerpt": "run mongodump --uri mongodb://root:⟦VALUE UNDER REVIEW: 8 chars⟧@metis.local:51627 now"})
    ok = {"verdict": "real", "quote": "mongodb://root:@metis.local:51627", "reason": "live host"}
    assert SensitivityChecker().check(item, ok) == []
    bad = dict(ok, quote="mongodb://root:hunter2@metis.local")
    assert SensitivityChecker().check(item, bad)


def test_illustrated_key_formats_are_not_credentials_and_copies_share_one_verdict():
    from migrateos.sensitive import Hit, consolidate, find
    skeleton = "here is the structure: -----BEGIN RSA PRIVATE KEY----- ...base64... -----END RSA PRIVATE KEY-----"
    real_key = "-----BEGIN RSA PRIVATE KEY-----\n" + ("MIIEow" * 60) + "\n-----END RSA PRIVATE KEY-----"
    issue = {"key": "T-1", "fields": {"summary": "", "description": doc(skeleton + " and " + real_key)}}
    kinds = sorted(h.certainty for h in find([issue]) if h.kind == "private key")
    assert kinds == ["certain", "placeholder"]
    a = Hit("1", "T-1", "description", "k", "s3cret!", "real", "", "live host")
    b = Hit("2", "T-1", "description", "k", "s3cret!", "example", "", "looks like docs")
    consolidate([a, b])
    assert b.certainty == "real" and "Same value" in b.reason
