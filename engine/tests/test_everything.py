"""'Everything in Jira arrives in Notion': history, web links, Jira's own values, exact times, comment
authors, and the richer text (box colours, text colour, heading 4, superscript, embedded images).
End to end against the fake, which behaves as live Notion did when probed (2026-12-09)."""
import json

import pytest

from migrateos.extract import run_extract
from migrateos.load import Loader
from migrateos.notion.blocks import adf_to_blocks, notion_color
from migrateos.notion.fake import FakeNotion
from migrateos.plan import approve_plan, build_plan, load_plan
from migrateos.profile import run_profile
from migrateos.sources import LocalJsonSource
from migrateos.store import Store
from migrateos.synth.generator import Generator
from migrateos.transform import EXACT_PROP, HISTORY_TITLE, WEB_LINKS_PROP
from migrateos.verify import Verifier

ALL = {"include_history": True, "include_jira_values": True, "include_web_links": True}
RANK = {"id": "customfield_19999", "key": "customfield_19999", "name": "Rank", "custom": True,
        "schema": {"type": "any", "custom": "com.pyxis.greenhopper.jira:gh-lexo-rank", "customId": 19999}}


def change(when, who, field, frm, to):
    return {"id": when, "created": when, "author": {"displayName": who, "accountId": who.lower()},
            "items": [{"field": field, "fromString": frm, "toString": to}]}


def text(t, marks=None):
    return {"type": "text", "text": t, **({"marks": marks} if marks else {})}


RICH = {"type": "doc", "version": 1, "content": [
    {"type": "panel", "attrs": {"panelType": "warning"}, "content": [{"type": "paragraph", "content": [text("Careful")]}]},
    {"type": "paragraph", "content": [text("red words", [{"type": "textColor", "attrs": {"color": "#ff5630"}}]),
                                      text(" and E=mc"), text("2", [{"type": "subsup", "attrs": {"type": "sup"}}])]},
    {"type": "heading", "attrs": {"level": 4}, "content": [text("Level four")]},
    {"type": "heading", "attrs": {"level": 6}, "content": [text("Level six")]},
    {"type": "mediaSingle", "content": [{"type": "media", "attrs": {"type": "file", "id": "x", "alt": "shot.png"}}]},
    {"type": "paragraph", "content": [text("See "), {"type": "mediaInline", "attrs": {"alt": "shot.png"}},
                                      text(" above")]},
]}


def build(tmp_path, options=ALL, fake=None):
    out = tmp_path / "synth"
    if not out.exists():
        Generator(issues=20, seed=3, big_file_mb=1).write(out)
        fields = json.loads((out / "fields.json").read_text()) + [RANK]
        (out / "fields.json").write_text(json.dumps(fields))
        issues = [json.loads(l) for l in (out / "issues.jsonl").read_text().splitlines() if l.strip()]
        for n, i in enumerate(issues):
            i["fields"]["customfield_19999"] = f"0|i00{n:03d}:"
            i["fields"]["_changelog"] = [change("2024-06-05T10:00:12.000+0000", "Asha Rao", "status", "Open", "In Progress"),
                                         change("2024-06-06T09:30:00.000+0000", "Dana Levi", "assignee", None, "Dana Levi")]
        first = issues[0]["fields"]
        first["description"] = RICH
        first["attachment"] = [{"id": "77001", "filename": "shot.png", "mimeType": "image/png", "size": 8,
                                "created": "2024-06-05T10:00:00.000+0000", "author": {"displayName": "Asha Rao"}}]
        (out / "files" / "77001").write_bytes(b"\x89PNG\r\n\x1a\n")
        first["_remotelinks"] = [{"id": "1", "title": "Design doc", "url": "https://wiki.example.com/design",
                                  "relationship": "mentioned in", "application": "Confluence"}]
        first["created"] = "2024-06-05T10:00:12.000+0000"
        (out / "issues.jsonl").write_text("".join(json.dumps(x) + "\n" for x in issues))
    store = Store(tmp_path / "m.db")
    src = LocalJsonSource(out)
    if not store.one("SELECT id FROM migrations WHERE id = 't'"):
        store.create_migration("t", "t", src.kind, src.ref)
    run_extract(store, "t", src, tmp_path / "files")
    run_profile(store, "t")
    approve_plan(store, "t", build_plan(store, "t", llm=None)["version"], {}, options)
    fake = fake or FakeNotion()
    res = Loader(store, "t", fake, tmp_path / "files", fake.parent_page).run()
    return store, fake, res


def page(fake, key):
    pid = next(p for p, v in fake.pages.items()
               if "".join(t["text"]["content"] for t in v["properties"]["Jira key"]["rich_text"]) == key)
    return pid, fake.pages[pid]["properties"], fake.tree(pid)


def plain(prop):
    return "".join(t["text"]["content"] for t in (prop or {}).get("rich_text", []))


@pytest.fixture
def full(tmp_path):
    store, fake, res = build(tmp_path)
    yield store, fake, res, tmp_path
    store.close()


def test_plan_options_are_chosen_at_approval(tmp_path):
    out = tmp_path / "s"
    Generator(issues=20, seed=3, big_file_mb=1).write(out)
    store = Store(tmp_path / "m.db")
    src = LocalJsonSource(out)
    store.create_migration("t", "t", src.kind, src.ref)
    run_extract(store, "t", src, tmp_path / "files")
    run_profile(store, "t")
    v = build_plan(store, "t", llm=None)["version"]
    assert load_plan(store, "t", v)["options"]["include_history"] is False      # optional: off until ticked
    with pytest.raises(ValueError):
        approve_plan(store, "t", v, {}, {"include_everything_else": True})
    approve_plan(store, "t", v, {}, {"include_history": True})
    assert load_plan(store, "t", v)["options"]["include_history"] is True


def test_nothing_is_refused_and_the_ledger_adds_up(full):
    store, fake, res, tmp = full
    assert res.failed == []
    v = Verifier(store, "t", fake, files_root=tmp / "files").run()
    assert v.totals_ok
    assert [e for e in v.entries if not e.expected and e.status != "preserved"] == []


def test_history_is_on_every_page_and_verified(full):
    store, fake, _, _ = full
    _, _, tree = page(fake, "DEMO-2")
    toggle = next(b for b in tree if b["type"] == "toggle")
    title = "".join(t["text"]["content"] for t in toggle["toggle"]["rich_text"])
    assert title == f"{HISTORY_TITLE} (2 changes)"
    lines = ["".join(t["text"]["content"] for t in b["bulleted_list_item"]["rich_text"]) for b in toggle["children"]]
    assert lines == ["2024-06-05 10:00:12.000+0000 · Asha Rao · status: Open → In Progress",
                     "2024-06-06 09:30:00.000+0000 · Dana Levi · assignee: (empty) → Dana Levi"]
    v = Verifier(store, "t", fake).run()
    hist = [e for e in v.entries if e.item_type == "history"]
    assert len(hist) == 20 and all(e.status == "preserved" for e in hist)


def test_history_that_changes_in_jira_is_rewritten_whole(full, tmp_path):
    store, fake, _, tmp = full
    out = tmp / "synth"
    issues = [json.loads(l) for l in (out / "issues.jsonl").read_text().splitlines() if l.strip()]
    issues[1]["fields"]["_changelog"].append(change("2024-07-01T08:00:00.000+0000", "Asha Rao", "status",
                                                    "In Progress", "Done"))
    (out / "issues.jsonl").write_text("".join(json.dumps(x) + "\n" for x in issues))
    run_extract(store, "t", LocalJsonSource(out), tmp / "files")
    res = Loader(store, "t", fake, tmp / "files", fake.parent_page).run()
    assert res.histories == 1
    _, _, tree = page(fake, issues[1]["key"])
    toggles = [b for b in tree if b["type"] == "toggle"]
    assert len(toggles) == 1 and len(toggles[0]["children"]) == 3


def test_history_left_out_is_one_project_entry(tmp_path):
    store, fake, _ = build(tmp_path, {"include_history": False})
    v = Verifier(store, "t", fake).run()
    hist = [e for e in v.entries if e.item_type == "history"]
    assert len(hist) == 1 and hist[0].expected and "Change history" in hist[0].reason
    assert not any(b["type"] == "toggle" for b in page(fake, "DEMO-1")[2])
    assert v.totals_ok


def test_jira_values_web_links_and_exact_times(full):
    store, fake, _, _ = full
    _, props, _ = page(fake, "DEMO-1")
    assert plain(props["Rank (Jira value)"]) == "0|i00000:"
    web = props[WEB_LINKS_PROP]["rich_text"]
    assert plain(props[WEB_LINKS_PROP]) == "Design doc: https://wiki.example.com/design"
    assert any((t["text"].get("link") or {}).get("url") == "https://wiki.example.com/design" for t in web)
    assert "2024-06-05T10:00:12.000+0000" in plain(props[EXACT_PROP])
    v = Verifier(store, "t", fake).run()
    calc = [e for e in v.entries if e.item_type == "calculated"]
    assert len(calc) == 20 and all(e.status == "preserved" for e in calc)
    created = next(e for e in v.entries if e.issue_key == "DEMO-1" and e.field_id == "created")
    assert created.status == "preserved"


def test_comments_show_their_jira_author(full):
    _, fake, _, _ = full
    cs = [c for cs in fake.comments.values() for c in cs]
    assert cs and all(c["display_name"]["type"] == "custom" for c in cs)


def test_comments_posted_before_are_replaced_once_never_duplicated(tmp_path, monkeypatch):
    """The 8,214 TOOLS comments were posted under the integration's name. The next run replaces each one
    with a copy under its author's name, and a crash in the middle never leaves two copies."""
    fake = FakeNotion()
    real = fake.create_comment
    monkeypatch.setattr(fake, "create_comment", lambda pid, rt, name=None: real(pid, rt))   # old behaviour
    store, fake, _ = build(tmp_path, fake=fake)
    monkeypatch.setattr(fake, "create_comment", real)
    with store.tx() as c:   # what the old code recorded: a hash of the text only
        for r in store.all("SELECT item_key FROM writes WHERE item_kind = 'comment'"):
            c.execute("UPDATE writes SET payload_hash = 'old' WHERE item_kind = 'comment' AND item_key = ?",
                      (r["item_key"],))
    before = sum(len(cs) for cs in fake.comments.values())
    res = Loader(store, "t", fake, tmp_path / "files", fake.parent_page).run()
    after = [c for cs in fake.comments.values() for c in cs]
    assert len(after) == before and res.comments_updated == before
    assert all(c["display_name"]["type"] == "custom" for c in after)
    res = Loader(store, "t", fake, tmp_path / "files", fake.parent_page).run()
    assert res.comments_updated == 0 and sum(len(cs) for cs in fake.comments.values()) == before


def test_richer_text_arrives(full):
    _, fake, _, _ = full
    _, _, tree = page(fake, "DEMO-1")
    body = [b for b in tree if b["type"] not in ("file", "toggle")]
    callout = next(b for b in body if b["type"] == "callout")
    assert callout["callout"]["color"] == "yellow_background"
    para = next(b for b in body if b["type"] == "paragraph")
    rt = para["paragraph"]["rich_text"]
    assert rt[0]["annotations"]["color"] == "red"
    assert rt[-1] == {"type": "equation", "equation": {"expression": "^{\\text{2}}"}}
    assert [b["type"] for b in body if b["type"].startswith("heading")] == ["heading_4", "heading_4"]
    images = [b for b in body if b["type"] == "image"]
    assert len(images) == 2 and all(b["image"]["type"] == "file_upload" for b in images)


def test_notes_say_what_changed_form():
    _, notes = adf_to_blocks(RICH, {"shot.png": {"id": "1", "mimeType": "image/png"}})
    assert "Heading level 5-6 shown as level 4" in notes
    assert "Text colour matched to the nearest Notion colour" in notes
    assert "Embedded image placed in the text" in notes
    assert not any("Superscript" in n for n in notes)
    assert notion_color("#000000") == "default" and notion_color("blue") == "blue" and notion_color("zz") is None


def test_rewriting_page_text_keeps_the_history_and_files(full):
    store, fake, _, tmp = full
    out = tmp / "synth"
    issues = [json.loads(l) for l in (out / "issues.jsonl").read_text().splitlines() if l.strip()]
    issues[0]["fields"]["description"] = {"type": "doc", "version": 1, "content": [
        {"type": "paragraph", "content": [text("Rewritten in Jira")]}]}
    (out / "issues.jsonl").write_text("".join(json.dumps(x) + "\n" for x in issues))
    run_extract(store, "t", LocalJsonSource(out), tmp / "files")
    res = Loader(store, "t", fake, tmp / "files", fake.parent_page).run()
    assert res.bodies_rewritten == 1 and res.histories == 0
    _, _, tree = page(fake, issues[0]["key"])
    assert [b["type"] for b in tree][0] == "paragraph"
    assert sum(b["type"] == "toggle" for b in tree) == 1 and any(b["type"] == "file" for b in tree)
    v = Verifier(store, "t", fake, files_root=tmp / "files").run()
    assert [e for e in v.entries if not e.expected and e.status != "preserved"] == []


def test_text_sharing_a_line_with_a_code_tag_is_kept():
    """Found by Verify on 3,575 real issues: text after a closing {code} was dropped in some of them."""
    from migrateos.compare import adf_text, words
    from migrateos.wiki import wiki_plain, wiki_to_adf
    for raw, want in [
        ("{code}a b{code}We should check this", "a b We should check this"),
        ("{code}\none\n{code}two\nthree", "one two three"),
        ("For example:{code}x y{code}then {noformat}z{noformat}end", "For example x y then z end"),
        ("intro {code:java}\nint a;\n{code} outro", "intro int a outro"),
        ("* item {code}k{code}\n* next", "item k next"),
    ]:
        assert words(adf_text(wiki_to_adf(raw))) == words(want), raw
        assert words(wiki_plain(raw)) == words(want), raw


def test_the_checker_reads_backslashes_and_tildes_like_jira():
    from migrateos.compare import words
    from migrateos.wiki import wiki_plain
    assert words(wiki_plain(r"C:\Users\ana and 50~60 and \*star\* and x^2^")) == \
        ["C", "Users", "ana", "and", "50", "60", "and", "star", "and", "x2"]


def test_a_dropdown_value_over_100_characters_is_reported_with_its_full_text():
    from migrateos.transform import Transformer
    plan = {"entries": [{"field_id": "f", "notion_type": "select", "notion_name": "Theme"}], "options": {}}
    long = "v" * 113
    pp = Transformer(plan, [{"key": "T-1", "fields": {"f": {"value": long}}}]).page({"key": "T-1", "fields": {"f": {"value": long}}})
    assert len(pp.properties["Theme"]["select"]["name"]) == 100 and long in pp.notes["f"][0]


def test_the_simulator_takes_three_levels_and_refuses_a_fourth_like_live_notion():
    from migrateos.notion.client import Rejected
    def li(*kids):
        return {"type": "bulleted_list_item", "bulleted_list_item": {"rich_text": [], **({"children": list(kids)} if kids else {})}}
    n = FakeNotion()
    n.append_children(n.parent_page, [li(li(li()))])
    with pytest.raises(Rejected):
        n.append_children(n.parent_page, [li(li(li(li())))])


def test_a_link_with_an_empty_label_keeps_its_address():
    from migrateos.compare import adf_text, words
    from migrateos.wiki import wiki_to_adf
    assert "support example com" in " ".join(words(adf_text(wiki_to_adf("Duplicate. [|https://support.example.com/welcome]"))))


def test_words_joined_differently_match_but_a_missing_letter_does_not():
    from migrateos.compare import missing_words
    assert missing_words(["a", "g", "it", "z"], ["a", "git", "z"]) == []
    assert missing_words(["a", "g", "it", "z"], ["a", "gt", "z"]) == ["g", "it"]
