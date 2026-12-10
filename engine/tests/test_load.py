from collections import Counter

import pytest

from migrateos.load import Loader, reset_failed
from migrateos.notion.blocks import TEXT_LIMIT, adf_to_blocks, count_blocks
from migrateos.notion.fake import Crash, FakeNotion
from migrateos.plan import load_plan
from migrateos.store import Store
from migrateos.synth import adf
from migrateos.transform import KEY_PROP, Transformer, load_issues


def loader(env, fake):
    store, files = env
    return Loader(store, "t", fake, files, fake.parent_page)


def expected(store):
    plan = load_plan(store, "t")
    issues = load_issues(store, "t")
    tf = Transformer(plan, issues)
    return {i["key"]: tf.page(i) for i in issues}


def tree_count(nodes):
    return sum(1 + tree_count(n.get("children", [])) for n in nodes)


def assert_complete(env, fake):
    """Exactly one page per issue, full bodies, no duplicate comments or files."""
    store, _ = env
    want = expected(store)
    keys = Counter("".join(t["text"]["content"] for t in p["properties"][KEY_PROP]["rich_text"])
                   for p in fake.pages.values())
    assert set(keys) == set(want) and set(keys.values()) == {1}
    by_key = {"".join(t["text"]["content"] for t in p["properties"][KEY_PROP]["rich_text"]): pid
              for pid, p in fake.pages.items()}
    for key, pp in want.items():
        pid = by_key[key]
        assert tree_count(fake.tree(pid)) == count_blocks(pp.body) + len(pp.files), key
        markers = [c["marker"] for c in pp.comments]
        texts = ["".join(i["text"]["content"] for i in c["rich_text"]) for c in fake.comments.get(pid, [])]
        assert len(texts) == len(markers) and all(sum(m in t for t in texts) == 1 for m in markers), key
        for name, targets in pp.relations.items():
            got = [r["id"] for r in fake.pages[pid]["properties"][name]["relation"]]
            assert got == [by_key[t] for t in targets], key


# ---- converter -------------------------------------------------------------

def test_long_text_is_split_under_the_limit():
    blocks, changes = adf_to_blocks(adf.doc(adf.p("x" * 4500)))
    items = blocks[0]["paragraph"]["rich_text"]
    assert [len(i["text"]["content"]) for i in items] == [TEXT_LIMIT, TEXT_LIMIT, 500] and not changes


def test_inexact_conversions_are_reported():
    blocks, changes = adf_to_blocks(adf.doc(adf.panel("warning", "careful"), adf.expand("More", "x"),
                                            adf.p("hi ", adf.mention("u1", "Asha"))))
    assert [b["type"] for b in blocks] == ["callout", "toggle", "paragraph"]
    assert set(changes) == {"Panel became a callout", "Expand became a toggle", "Mention kept as plain text"}


# ---- loader ------------------------------------------------------------------

def test_full_run_moves_everything(env):
    fake = FakeNotion()
    res = loader(env, fake).run()
    assert res.pages_created == 40 and not res.failed
    assert_complete(env, fake)
    big = [u for u in fake.uploads.values() if u["size"] > 20 * 1024 * 1024]
    assert len(big) == 1 and big[0]["parts"] == 3 and big[0]["status"] == "uploaded"  # 21 MB in 3 parts


def test_second_run_writes_nothing(env):
    fake = FakeNotion()
    loader(env, fake).run()
    pages, uploads, comments = len(fake.pages), len(fake.uploads), sum(map(len, fake.comments.values()))
    res = loader(env, fake).run()
    assert res.pages_skipped == 40 and res.pages_created == 0
    assert (len(fake.pages), len(fake.uploads), sum(map(len, fake.comments.values()))) == \
        (pages, uploads, comments)


def clone(env, tmp_path, name):
    """Fresh copy of the planned-but-not-run database, so each crash point starts clean."""
    copy = Store(tmp_path / f"{name}.db")
    env[0].conn.backup(copy.conn)
    return copy, env[1]


def test_crash_at_every_call_then_resume(env, tmp_path):
    clean = FakeNotion()
    loader(clone(env, tmp_path, "clean"), clean).run()
    total = clean.calls
    assert total > 100
    for n in range(1, total + 1):
        run_env = clone(env, tmp_path, f"crash{n}")
        fake = FakeNotion(crash_after=n)
        with pytest.raises(Crash):
            loader(run_env, fake).run()
        assert run_env[0].migration("t")["state"] == "interrupted"
        loader(run_env, fake).run()
        assert_complete(run_env, fake)
        run_env[0].close()


def test_three_crashes_in_a_row(env):
    fake = FakeNotion()
    for n in (30, 70, 110):
        fake.crash_after = fake.calls + n
        with pytest.raises(Crash):
            loader(env, fake).run()
    loader(env, fake).run()
    assert_complete(env, fake)


def test_lost_replies_are_found_not_duplicated(env):
    fake = FakeNotion(lost_reply_on=set(range(3, 400, 17)))
    res = loader(env, fake).run()
    assert res.recovered > 0
    assert_complete(env, fake)


def test_refused_page_fails_alone_and_can_be_retried(env):
    def refuse_long_title(method, payload):
        return method == "create_page" and \
            payload["Name"]["title"][0]["text"]["content"].startswith("QQQQ")

    fake = FakeNotion(reject_on=refuse_long_title)
    res = loader(env, fake).run()
    assert len(res.failed) == 1 and len(fake.pages) == 39
    fake.reject_on = None
    assert reset_failed(env[0], "t") == 1
    loader(env, fake).run()
    assert_complete(env, fake)


def test_test_run_then_full_run_fills_in_relations(env):
    fake = FakeNotion()
    loader(env, fake).run(limit=10)
    assert len(fake.pages) == 10 and env[0].migration("t")["state"] == "tested"
    loader(env, fake).run()
    assert_complete(env, fake)


def test_a_timeout_while_reading_the_reply_is_an_uncertain_write(monkeypatch):
    """Seen live after 1,590 pages: socket.timeout (not TimeoutError on Python 3.9) must not end the run."""
    import socket
    from migrateos.notion import client as c

    def slow(req, timeout):
        raise socket.timeout("The read operation timed out")

    monkeypatch.setattr(c.urllib.request, "urlopen", slow)
    nc = c.NotionClient("t", per_minute=100000)
    with pytest.raises(c.UncertainWrite, match="timed out"):
        nc.create_page("ds", {})


def test_drill_crash_after_create_then_resume_adopts_the_page(env):
    """The demo drill: Notion creates a page, the run dies before recording it; the rerun must adopt it."""
    from migrateos.drill import DrillCrash, wrap
    from migrateos.verify import Verifier
    store, files = env
    fake = FakeNotion()
    with pytest.raises(DrillCrash):
        Loader(store, "t", wrap(fake, "crash_after_create"), files, fake.parent_page).run()
    assert len(fake.pages) == 1                                     # it exists in Notion...
    row = store.one("SELECT state, notion_id FROM writes WHERE item_kind = 'page'")
    assert row["state"] == "sent" and row["notion_id"] is None      # ...but MigrateOS never learned its id
    res = Loader(store, "t", fake, files, fake.parent_page).run()
    assert res.recovered >= 1 and res.failed == []
    keys = ["".join(t["text"]["content"] for t in p["properties"]["Jira key"]["rich_text"]) for p in fake.pages.values()]
    assert len(keys) == len(set(keys))                              # no duplicate page
    v = Verifier(store, "t", fake).run()
    assert v.duplicates == {}
