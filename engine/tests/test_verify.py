"""Verify: the ledger must match the planted-defect answer key, and must catch
damage nobody planned (Notion edited, truncated or missing things after the run)."""
import copy
import json

import pytest

from migrateos.ai.llm import FakeLLM
from migrateos.load import Loader
from migrateos.notion.client import UncertainWrite
from migrateos.notion.fake import FakeNotion
from migrateos.verify import Verifier, check_expectations

READS = {"query", "list_children", "list_comments", "file_fingerprint"}


@pytest.fixture
def loaded(env):
    store, files = env
    fake = FakeNotion()
    Loader(store, "t", fake, files, fake.parent_page).run()
    return store, fake


def defects(store):
    return {d["kind"]: d for d in json.loads((store.synth / "defects.json").read_text())}


def page_of(fake, key):
    for pid, p in fake.pages.items():
        if "".join(t["text"]["content"] for t in p["properties"]["Jira key"]["rich_text"]) == key:
            return pid
    raise KeyError(key)


def verify(store, fake, llm=None):
    return Verifier(store, "t", fake, llm).run()


def entry(res, key, field_id):
    return next(e for e in res.entries if e.issue_key == key and e.field_id == field_id)


# ---- the answer key ------------------------------------------------------------

def test_ledger_matches_every_planted_defect_and_totals_add_up(loaded):
    store, fake = loaded
    before = len(fake.log)
    res = verify(store, fake)
    assert set(fake.log[before:]) <= READS                          # verify never writes
    assert check_expectations(store, "t", list(defects(store).values())) == []
    assert res.totals_ok and res.count("unverified") == 0
    assert res.unexpected == []                                      # nothing went wrong that no rule predicted
    assert store.migration("t")["state"] == "verified"
    rows = store.one("SELECT COUNT(*) AS n FROM ledger WHERE migration_id = 't'")["n"]
    assert rows == sum(res.source_totals.values())


# ---- damage nobody planned ----------------------------------------------------------

def test_missing_block_is_caught_by_the_word_check(loaded):
    store, fake = loaded
    key = defects(store)["long_text"]["issue_key"]
    pid = page_of(fake, key)
    gone = fake.children[pid].pop(5)                                 # "Step 4." vanishes from Notion
    assert fake.blocks[gone]["paragraph"]["rich_text"][0]["text"]["content"] == "Step 4."
    e = entry(verify(store, fake), key, "description")
    assert (e.status, e.expected, e.needs_review) == ("changed", False, True)
    assert e.reason == "2 of 1020 words missing. Missing in Notion: paragraph at depth 0 \"Step 4.\""


def test_altered_number_is_critical(loaded):
    store, fake = loaded
    pid, p = next((pid, p) for pid, p in fake.pages.items() if "Story Points" in p["properties"])
    p["properties"]["Story Points"]["number"] += 1
    key = "".join(t["text"]["content"] for t in p["properties"]["Jira key"]["rich_text"])
    e = entry(verify(store, fake), key, "customfield_10016")
    assert (e.status, e.severity, e.expected) == ("changed", "critical", False)


def test_deleted_comment_is_lost_and_corrupt_file_is_changed(loaded):
    store, fake = loaded
    pid = next(pid for pid, c in fake.comments.items() if c)
    fake.comments[pid].pop(0)
    upl = next(u for u, v in fake.uploads.items() if not v["filename"].endswith(".zip"))
    fake.uploads[upl]["sha256"] = "0" * 64
    res = verify(store, fake)
    lost = [e for e in res.entries if e.item_type == "comment" and e.status == "lost"]
    bad = [e for e in res.entries if e.item_type == "file" and e.status == "changed" and not e.expected]
    assert len(lost) == 1 and not lost[0].expected
    assert len(bad) == 1 and bad[0].reason == "File content differs from Jira"
    assert res.totals_ok


def test_damaged_file_inside_a_zip_is_caught(loaded):
    store, fake = loaded
    upl = next(u for u, v in fake.uploads.items() if v["filename"].endswith(".log.zip"))
    fake.uploads[upl]["content"] = b"PK not really a zip"
    bad = [e for e in verify(store, fake).entries if e.item_type == "file" and e.status != "preserved"
           and not e.expected]
    assert len(bad) == 1 and bad[0].status == "unverified"


def test_missing_page_marks_everything_on_it_lost(loaded):
    store, fake = loaded
    pid = page_of(fake, "DEMO-5")
    del fake.pages[pid]
    res = verify(store, fake)
    mine = [e for e in res.entries if e.issue_key == "DEMO-5"]
    assert entry(res, "DEMO-5", "page").severity == "critical"
    assert "deleted or moved in Notion" in entry(res, "DEMO-5", "page").reason
    assert all(e.status == "lost" for e in mine) and len(mine) > 5
    assert res.totals_ok


def test_duplicate_page_is_flagged(loaded):
    store, fake = loaded
    pid = page_of(fake, "DEMO-7")
    fake.pages["page-copy"] = copy.deepcopy(fake.pages[pid])
    res = verify(store, fake)
    assert res.duplicates == {"DEMO-7": [pid, "page-copy"]}
    assert entry(res, "DEMO-7", "page").status == "changed"


def test_relation_to_wrong_page_is_caught(loaded):
    store, fake = loaded
    other = page_of(fake, "DEMO-1")
    pid, p = next((pid, p) for pid, p in fake.pages.items() if pid != other and
                  p["properties"].get("Parent", {}).get("relation") not in (None, [], [{"id": other}]))
    p["properties"]["Parent"]["relation"] = [{"id": other}]
    key = "".join(t["text"]["content"] for t in p["properties"]["Jira key"]["rich_text"])
    e = entry(verify(store, fake), key, "parent")
    assert (e.status, e.severity) == ("changed", "high")


def test_failed_read_is_unverified_never_lost(loaded):
    store, fake = loaded
    target = page_of(fake, defects(store)["table"]["issue_key"])
    real = fake.list_children

    def flaky(block_id):
        if block_id == target:
            raise UncertainWrite("server error", 502)
        return real(block_id)

    fake.list_children = flaky
    res = verify(store, fake)
    mine = [e for e in res.entries if e.issue_key == defects(store)["table"]["issue_key"]
            and e.item_type in ("body", "file")]
    assert mine and all(e.status == "unverified" for e in mine)


def test_unsupported_block_is_unverified(loaded):
    store, fake = loaded
    key = defects(store)["table"]["issue_key"]
    pid = page_of(fake, key)
    fake.blocks["blk-x"] = {"id": "blk-x", "type": "unsupported", "unsupported": {}}
    fake.children[pid].append("blk-x")
    fake.children["blk-x"] = []
    assert entry(verify(store, fake), key, "description").status == "unverified"


def test_person_resolutions_survive_a_new_verify(loaded):
    store, fake = loaded
    verify(store, fake)
    with store.tx() as c:
        c.execute("UPDATE ledger SET user_review = 'accepted' WHERE issue_key = '*'")
    verify(store, fake)
    assert store.one("SELECT user_review FROM ledger WHERE issue_key = '*'")["user_review"] == "accepted"


def test_test_run_leaves_the_rest_lost_with_a_reason(env):
    store, files = env
    fake = FakeNotion()
    Loader(store, "t", fake, files, fake.parent_page).run(limit=10)
    res = verify(store, fake)
    e = entry(res, "DEMO-11", "page")
    assert e.status == "lost" and "never written" in e.reason
    assert res.totals_ok


# ---- A11 meaning checker ----------------------------------------------------------------

def test_only_changed_page_text_reaches_the_agent_and_quotes_are_checked(loaded):
    store, fake = loaded
    key = defects(store)["unsupported_nodes"]["issue_key"]
    answers = iter([
        # first try quotes text that is not in the excerpt -> rejected, asked again alone, zoomed
        {"verdict": "same", "quote_jira": "deploy on Mondays", "quote_notion": "AT RISK", "reason": "x"},
        {"verdict": "same", "quote_jira": "Do not deploy on Fridays", "quote_notion": "Do not deploy on Fridays",
         "reason": "Warning text kept in a callout"},
    ])

    def responder(system, user):
        return json.dumps({"answers": [dict(next(answers), id=f"{key}/description")]})

    llm = FakeLLM(responder)
    e = entry(verify(store, fake, llm), key, "description")
    assert len(llm.calls) == 2
    assert "Item " + key + "/description" in llm.calls[0][1] and "Fridays" in llm.calls[0][1]
    assert "Assignee" not in llm.calls[0][1]                     # people/comments never sent
    assert "not in the excerpt" in llm.calls[1][1]               # escalation carries the error
    assert e.verdict["verdict"] == "same" and e.verdict["source"] == "ai-escalated"
    assert e.status == "changed" and not e.needs_review           # AI advises; status unchanged


def test_ai_off_leaves_changed_text_for_a_person(loaded):
    store, fake = loaded
    key = defects(store)["unsupported_nodes"]["issue_key"]
    e = entry(verify(store, fake), key, "description")
    assert e.verdict["verdict"] == "unchecked" and e.needs_review


def test_refused_page_is_lost_with_notions_reason(env):
    store, files = env
    fake = FakeNotion(reject_on=lambda m, p: m == "create_page" and
                      p["Name"]["title"][0]["text"]["content"].startswith("QQQQ"))
    Loader(store, "t", fake, files, fake.parent_page).run()
    key = defects(store)["long_title"]["issue_key"]
    res = verify(store, fake)
    e = entry(res, key, "page")
    assert e.status == "lost" and "Notion refused it" in e.reason
    assert check_expectations(store, "t", [defects(store)["long_title"]]) == \
        [f"long_title: {key} summary is lost, expected preserved"]


def test_an_attachment_deleted_in_notion_is_caught_as_lost(loaded):
    """The demo's second half: the write succeeded, then a file went missing. Verify must not take the
    successful write as proof; it reads the page and flags the file."""
    store, fake = loaded
    pid, block = next((p, b) for p, kids in fake.children.items() for b in kids
                      if fake.blocks.get(b, {}).get("type") == "file" and p in fake.pages)
    fake.delete_block(block)
    res = verify(store, fake)
    lost = [e for e in res.entries if e.item_type == "file" and e.status == "lost"]
    assert len(lost) == 1 and not lost[0].expected and lost[0].reason == "File not found on the page"
    assert res.totals_ok


def test_flag_repair_rerun_verify_closes_the_loop(env):
    """Deleted in Notion -> Verify flags it -> a person plans a repair -> the next run sends it again ->
    Verify finds it and records the repair."""
    from migrateos.load import reset_for_repair
    from migrateos.report import decide, decision_of
    store, files = env
    fake = FakeNotion()
    Loader(store, "t", fake, files, fake.parent_page).run()
    block = next(b for p, kids in fake.children.items() for b in kids
                 if fake.blocks.get(b, {}).get("type") == "file" and p in fake.pages)
    fake.delete_block(block)
    lost = [e for e in verify(store, fake).entries if e.item_type == "file" and e.status == "lost"]
    assert len(lost) == 1
    assert reset_for_repair(store, "t") == []                       # nothing happens without a decision
    decide(store, "t", [(lost[0].issue_key, lost[0].field_id)], "repair_planned", "Demo lead", "put it back")
    assert reset_for_repair(store, "t") == [f"{lost[0].issue_key} {lost[0].field_id}"]
    assert Loader(store, "t", fake, files, fake.parent_page).run().files == 1
    after = verify(store, fake)
    e = next(x for x in after.entries if (x.issue_key, x.field_id) == (lost[0].issue_key, lost[0].field_id))
    assert e.status == "preserved" or (e.status == "changed" and e.expected)
    row = store.one("SELECT user_review FROM ledger WHERE issue_key = ? AND field_id = ?", e.issue_key, e.field_id)
    assert decision_of(row)["decision"] == "repaired"
