"""Reruns bring Notion up to date with Jira (changed text, comments, attachments),
large files go in parts and resume, and people are matched to Notion members."""
import copy
import json

import pytest

from migrateos.extract import run_extract
from migrateos.load import Loader
from migrateos.notion.fake import Crash, FakeNotion
from migrateos.people import match_people, set_match
from migrateos.sources import LocalJsonSource
from migrateos.synth import adf
from migrateos.verify import Verifier

from test_load import assert_complete, clone


def run(env, fake, **kw):
    store, files = env
    return Loader(store, "t", fake, files, fake.parent_page).run(**kw)


def edit_jira(env, key, change):
    """Edit one issue in the source, then rescan, the way a final catch-up pass would."""
    store, files = env
    path = store.synth / "issues.jsonl"
    issues = [json.loads(line) for line in path.read_text().splitlines()]
    for issue in issues:
        if issue["key"] == key:
            change(issue["fields"])
    path.write_text("".join(json.dumps(i) + "\n" for i in issues))
    run_extract(store, "t", LocalJsonSource(store.synth), files)


def page_of(fake, key):
    return next(pid for pid, p in fake.pages.items()
                if p["properties"]["Jira key"]["rich_text"][0]["text"]["content"] == key)


def with_files(fake):
    """Keys of issues whose page has an attachment block."""
    return [p["properties"]["Jira key"]["rich_text"][0]["text"]["content"] for pid, p in fake.pages.items()
            if any(fake.blocks[b]["type"] == "file" for b in fake.children[pid])]


def top_types(fake, pid):
    return [fake.blocks[b]["type"] for b in fake.children[pid]]


def clean_ledger(env, fake):
    res = Verifier(env[0], "t", fake).run()
    assert res.totals_ok
    return [e for e in res.entries if e.status != "preserved" and not e.expected]


NEW_TEXT = adf.doc(adf.heading(2, "Rewritten"), adf.p("The fix now ships behind a flag."),
                   adf.bullets(("Step one", ["detail"]), "Step two"))


# ---- changed description -------------------------------------------------------------

def test_changed_description_replaces_text_and_keeps_attachments(env):
    fake = FakeNotion()
    run(env, fake)
    key = with_files(fake)[0]
    pid = page_of(fake, key)
    files_before = [b for b in fake.children[pid] if fake.blocks[b]["type"] == "file"]
    edit_jira(env, key, lambda f: f.update(description=NEW_TEXT))
    res = run(env, fake)
    assert res.bodies_rewritten == 1 and res.files == 0          # nothing re-uploaded
    types = top_types(fake, pid)
    assert types[:4] == ["heading_2", "paragraph", "bulleted_list_item", "bulleted_list_item"]
    assert types[4:] == ["file"] * len(files_before)              # attachments kept, below the new text
    assert [b for b in fake.children[pid] if fake.blocks[b]["type"] == "file"] == files_before
    assert_complete(env, fake)
    assert clean_ledger(env, fake) == []
    assert run(env, fake).bodies_rewritten == 0                   # and a further rerun does nothing


def test_crash_anywhere_during_a_rewrite_then_resume(env, tmp_path):
    fake = FakeNotion()
    run(env, fake)
    keys = with_files(fake)[:2] + ["DEMO-3"]   # DEMO-3: a long body, so clearing takes many calls
    for k in keys:
        edit_jira(env, k, lambda f: f.update(description=NEW_TEXT))
    probe = copy.deepcopy(fake)
    start = probe.calls
    run(clone(env, tmp_path, "probe"), probe)
    total = probe.calls - start
    assert total > 20
    for n in range(1, total + 1):
        run_env, f = clone(env, tmp_path, f"rw{n}"), copy.deepcopy(fake)
        f.crash_after = f.calls + n
        with pytest.raises(Crash):
            run(run_env, f)
        run(run_env, f)
        assert_complete(run_env, f)
        for k in keys:
            assert top_types(f, page_of(f, k))[0] == "heading_2", (n, k)
        run_env[0].close()


# ---- comments and attachments removed or edited in Jira ---------------------------------

def test_edited_comment_is_updated_and_removed_items_are_removed(env):
    fake = FakeNotion()
    run(env, fake)
    key = with_files(fake)[0]
    pid = page_of(fake, key)
    files_on = [b for b in fake.children[pid] if fake.blocks[b]["type"] == "file"]
    issue_with_comments = next(k for k in (f"DEMO-{n}" for n in range(1, 41))
                               if len(fake.comments.get(page_of(fake, k), [])) >= 2)
    cpid = page_of(fake, issue_with_comments)
    ids_before = [c["id"] for c in fake.comments[cpid]]

    def edit_comments(f):
        f["comment"]["comments"][0]["body"] = adf.doc(adf.p("Edited: root cause was the retry limit."))
        f["comment"]["comments"].pop()
    edit_jira(env, issue_with_comments, edit_comments)
    edit_jira(env, key, lambda f: f.update(attachment=[]))
    res = run(env, fake)
    assert (res.comments_updated, res.comments_removed) == (1, 1)
    assert res.files_removed == len(files_on) and res.files == 0
    texts = ["".join(i["text"]["content"] for i in c["rich_text"]) for c in fake.comments[cpid]]
    assert [c["id"] for c in fake.comments[cpid]] == ids_before[:-1]        # same comment, edited in place
    assert "Edited: root cause" in texts[0]
    assert "file" not in top_types(fake, pid)
    assert_complete(env, fake)
    assert clean_ledger(env, fake) == []


# ---- large files ----------------------------------------------------------------------------

def big_parts(fake):
    return [u for u in fake.uploads.values() if u["parts"]]


def test_large_file_resumes_from_the_last_part(env):
    fake = FakeNotion()
    sends = []
    real = fake.send_upload

    def send(uid, name, mime, data, part=None):
        sends.append(part)
        if part == 2 and sends.count(2) == 1:
            raise Crash("died after part 1")
        return real(uid, name, mime, data, part)

    fake.send_upload = send
    with pytest.raises(Crash):
        run(env, fake)
    run(env, fake)
    assert [p for p in sends if p] == [1, 2, 2, 3]                 # part 1 not sent again
    assert len(big_parts(fake)) == 1 and big_parts(fake)[0]["status"] == "uploaded"
    assert_complete(env, fake)


def test_expired_upload_starts_again(env):
    fake = FakeNotion()
    real = fake.send_upload

    def send(uid, name, mime, data, part=None):
        if part == 2 and not getattr(send, "done", False):
            send.done = True
            fake.uploads[uid]["status"] = "expired"
            raise Crash("died; the upload expired while we were down")
        return real(uid, name, mime, data, part)

    fake.send_upload = send
    with pytest.raises(Crash):
        run(env, fake)
    run(env, fake)
    statuses = sorted(u["status"] for u in big_parts(fake))
    assert statuses == ["expired", "uploaded"]
    assert_complete(env, fake)
    assert clean_ledger(env, fake) == []                            # content fingerprint matches


def test_lost_replies_during_a_large_upload(env):
    probe = FakeNotion()
    run(clone(env, env[0].synth.parent, "probe"), probe)
    big = [i + 1 for i, m in enumerate(probe.log) if m in ("send_upload", "complete_upload")]
    fake = FakeNotion(lost_reply_on=set(big))
    run(env, fake)
    assert_complete(env, fake)
    assert clean_ledger(env, fake) == []


def test_file_above_the_workspace_limit_is_sent_in_parts_and_checked_byte_for_byte(env):
    import io
    import zipfile
    store, files = env
    fake = FakeNotion(file_cap=10 * 1024 * 1024)
    run(env, fake)
    res = Verifier(store, "t", fake, files_root=files).run()
    big = [e for e in res.entries if e.item_type == "file" and "MB limit, so sent in" in (e.reason or "")]
    assert len(big) == 1 and big[0].status == "changed" and big[0].expected and "byte for byte" in big[0].reason
    assert not [e for e in res.entries if e.item_type == "file" and e.status == "lost"]
    parts = sorted((u for u in fake.uploads.values() if ".part" in u["filename"]), key=lambda u: u["filename"])
    assert len(parts) == 3 and all(u["size"] <= 10 * 1024 * 1024 for u in parts)
    joined = b"".join(zipfile.ZipFile(io.BytesIO(u["content"])).read(u["filename"][:-4]) for u in parts)
    digest = store.one("SELECT content_hash FROM snapshot_files WHERE size_bytes > ?", 10 * 1024 * 1024)["content_hash"]
    import hashlib
    assert hashlib.sha256(joined).hexdigest() == digest
    # a damaged part is caught
    parts[1]["content"] = parts[0]["content"]
    bad = [e for e in Verifier(store, "t", fake, files_root=files).run().entries
           if e.item_type == "file" and e.status != "preserved" and not e.expected]
    assert len(bad) == 1 and "Part 2" in bad[0].reason


# ---- people ----------------------------------------------------------------------------------

MEMBERS = [
    {"object": "user", "id": "n-asha", "type": "person", "name": "Asha Rao", "person": {"email": "ASHA@example.com"}},
    {"object": "user", "id": "n-ben", "type": "person", "name": "Ben Okafor", "person": {"email": "ben@corp.example.com"}},
    {"object": "user", "id": "n-bot", "type": "bot", "name": "Chen Wei", "bot": {}},
]


def test_people_match_by_email_and_suggest_by_name_only(env):
    store, _ = env
    res = match_people(store, "t", FakeNotion(users=MEMBERS))
    rows = {r["jira_account_id"]: r for r in store.all("SELECT * FROM people_map")}
    assert rows["u-asha"]["method"] == "email" and rows["u-asha"]["notion_user_id"] == "n-asha"
    assert rows["u-ben"]["method"] == "name"                      # different email: suggestion only
    assert rows["u-chen"]["method"] == "none"                     # bots are never matched
    assert (res.by_email, res.suggested) == (1, 1)


def test_people_become_members_and_names_stay_as_text(env):
    store, _ = env
    fake = FakeNotion(users=MEMBERS)
    run(env, fake)                                                # first run: people as text
    match_people(store, "t", fake)
    set_match(store, "t", "u-ben", "n-ben")                       # a person confirms the suggestion
    res = run(env, fake)
    assert res.pages_updated > 0
    ds = next(iter(fake.sources.values()))
    assert ds["properties"]["Assignee"] == {"people": {}} and "Assignee (Jira)" in ds["properties"]
    by_name = {"Asha Rao": ["n-asha"], "Ben Okafor": ["n-ben"]}
    for p in fake.pages.values():
        text = p["properties"].get("Assignee (Jira)")
        if text:
            name = text["rich_text"][0]["text"]["content"]
            assert [x["id"] for x in p["properties"]["Assignee"]["people"]] == by_name.get(name, [])
    assert clean_ledger(env, fake) == []
    match_people(store, "t", fake)                                # re-matching keeps the person's decision
    assert store.one("SELECT confirmed FROM people_map WHERE jira_account_id = 'u-ben'")["confirmed"] == 1


def test_link_removed_in_jira_is_cleared_in_notion(env):
    fake = FakeNotion()
    run(env, fake)
    store = env[0]
    from migrateos.transform import load_issues
    linked = next(i for i in load_issues(store, "t") if any(
        (l.get("outwardIssue") or l.get("inwardIssue") or {}).get("key", "").startswith("DEMO-")
        for l in i["fields"].get("issuelinks") or []))
    pid = page_of(fake, linked["key"])
    names = [n for n, p in fake.pages[pid]["properties"].items() if p.get("relation")]
    assert names, "the page should have a link relation"
    edit_jira(env, linked["key"], lambda f: f.update(issuelinks=[]))
    run(env, fake)
    assert all(fake.pages[pid]["properties"][n]["relation"] == [] for n in names if n != "Parent")
    assert clean_ledger(env, fake) == []
