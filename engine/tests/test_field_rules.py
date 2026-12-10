"""Plan rules follow Jira's type system, so they work on any Jira site.
The field shapes below are the ones seen on a real Data Center site (jira.mongodb.org)."""
import pytest

from migrateos.agents.field_designer import code_decision
from migrateos.extract import run_extract
from migrateos.store import Store
from migrateos.transform import Transformer, relation_keys

GH = "com.pyxis.greenhopper.jira:"
CT = "com.atlassian.jira.plugin.system.customfieldtypes:"


def card(name, system=None, custom=None, jira_type="string", items=None, filled=10):
    return {"field_id": "f", "name": name, "system": system, "jira_custom_key": custom,
            "jira_custom_type": (custom or "").rsplit(":", 1)[-1] or None, "jira_type": jira_type,
            "jira_items": items, "filled": filled, "total": 42}


@pytest.mark.parametrize("c, kind, name", [
    (card("Resolution", "resolution", jira_type="resolution"), "select", "Resolution"),
    (card("Resolved", "resolutiondate", jira_type="datetime"), "date", "Resolved"),
    (card("Fix Version/s", "fixVersions", jira_type="array", items="version"), "multi_select", "Fix versions"),
    (card("Affects Version/s", "versions", jira_type="array", items="version"), "multi_select", "Affects versions"),
    (card("Creator", "creator", jira_type="user"), "people", "Creator"),
    (card("Original Estimate", "timeoriginalestimate", jira_type="number"), "number", "Original estimate (seconds)"),
    (card("Epic Link", custom=GH + "gh-epic-link", jira_type="any"), "relation", "Epic Link"),
    (card("Sprint", custom=GH + "gh-sprint", jira_type="array", items="string"), "multi_select", "Sprint"),
    (card("Steps To Reproduce", custom=CT + "textarea"), "rich_text", "Steps To Reproduce"),
    (card("Fixed in", custom=CT + "multiversion", jira_type="array", items="version"), "multi_select", "Fixed in"),
    # an app nobody has a rule for: Jira's declared value type still decides
    (card("Owner (vendor app)", custom="com.vendor.app:owner", jira_type="user"), "people", "Owner (vendor app)"),
    (card("Due (vendor app)", custom="com.vendor.app:due", jira_type="date"), "date", "Due (vendor app)"),
])
def test_rules_by_jira_type(c, kind, name):
    d = code_decision(c)
    assert (d["notion_type"], d["notion_name"]) == (kind, name)


@pytest.mark.parametrize("c, why", [
    (card("Rank", custom=GH + "gh-lexo-rank"), "board ordering"),
    (card("Rank (Obsolete)", custom=GH + "gh-global-rank", jira_type="number"), "board ordering"),
    (card("Development", custom="com.atlassian.jira.plugins.jira-development-integration-plugin:devsummary"), "linked code"),
    (card("Context", custom="com.onresolve.jira.groovy.groovyrunner:scripted-field"), "scriptrunner"),
    (card("Last commenter", custom="com.atlassian.jira.toolkit:lastusercommented"), "calculated by jira"),
    (card("Time to resolution", custom="com.atlassian.servicedesk:sd-sla-field"), "sla timer"),
    (card("Votes", "votes", jira_type="votes"), "vote counter"),
    (card("Σ Progress", "aggregateprogress", jira_type="progress"), "sub-tasks"),
    (card("Project", "project", jira_type="project"), "this project"),
])
def test_calculated_fields_are_skipped_with_a_reason(c, why):
    d = code_decision(c)
    assert d["notion_type"] == "skip" and d["internal"] and why in d["reason"].lower()


def test_only_genuinely_unclear_fields_reach_the_agent():
    assert code_decision(card("Cust Impact", custom=CT + "textfield")) is None          # free text
    assert code_decision(card("Case", custom="com.go2group.jira.plugin.crm:crm_generic_field", jira_type="any")) is None
    assert code_decision(card("Components", "components", filled=0))["reason"] == "Never filled in this project"


def test_epic_link_becomes_a_relation():
    assert relation_keys("customfield_10014", "ODATA-12") == ["ODATA-12"]
    assert relation_keys("customfield_10014", "not a key") == []
    plan = {"entries": [
        {"field_id": "summary", "notion_type": "title", "notion_name": "Name"},
        {"field_id": "customfield_10014", "notion_type": "relation", "notion_name": "Epic Link"},
        {"field_id": "issuelinks", "notion_type": "relation", "notion_name": "Linked issues"},
    ], "options": {}}
    issues = [{"key": "ODATA-12", "fields": {"summary": "Epic"}},
              {"key": "ODATA-13", "fields": {"summary": "Story", "customfield_10014": "ODATA-12",
                                             "issuelinks": []}}]
    pp = Transformer(plan, issues).page(issues[1])
    assert pp.relations == {"Epic Link": ["ODATA-12"]}
    assert "epic link ODATA-12" in pp.properties["Link details"]["rich_text"][0]["text"]["content"]


class FlakySource:
    """Like the real site: the Development field embeds a Java object address that changes per read."""
    kind, ref = "test", "test"

    def __init__(self):
        self.reads = 0

    def fields(self):
        return [{"id": "summary", "name": "Summary", "custom": False, "schema": {"system": "summary"}},
                {"id": "customfield_15850", "name": "Development", "custom": True,
                 "schema": {"custom": "com.atlassian.jira.plugins.jira-development-integration-plugin:devsummary"}}]

    def issues(self):
        self.reads += 1
        yield {"id": "1", "key": "X-1", "fields": {"summary": "same", "attachment": [],
                                                   "customfield_15850": f"SummaryBean@{self.reads:04x}"}}

    def open_file(self, attachment_id):
        raise AssertionError("no files")


def test_values_jira_recalculates_do_not_count_as_changes(tmp_path):
    store = Store(tmp_path / "m.db")
    src = FlakySource()
    store.create_migration("t", "t", src.kind, src.ref)
    assert run_extract(store, "t", src, tmp_path / "files").new == 1
    again = run_extract(store, "t", src, tmp_path / "files")
    assert (again.changed, again.unchanged) == (0, 1)
    store.close()


# ---- fixes found by checking the real ODATA plan ---------------------------------------------

from migrateos.extract import scan_findings  # noqa: E402
from migrateos.profile import value_texts  # noqa: E402
from migrateos.verify import calculated_entries, count_source_items  # noqa: E402


def test_jira_empty_objects_are_not_data():
    assert value_texts({}) == []
    assert value_texts({"maxResults": 20, "startAt": 0, "total": 0, "worklogs": []}) == []
    assert value_texts({"progress": 0, "total": 0}) == []
    assert value_texts({"hasVoted": False, "votes": 0, "self": "x"}) == []
    assert value_texts({"isWatching": False, "watchCount": 0}) == []
    assert value_texts({"isWatching": False, "watchCount": 2}) == ["2 watchers"]   # real values still count


def test_scan_reports_hidden_and_missing_issues():
    issues = [
        {"key": "ODATA-5", "fields": {"summary": "a"}},
        {"key": "ODATA-7", "fields": {"customfield_10857": "ODATA-6", "description": "see ODATA-99"}},
        {"key": "ODATA-9", "fields": {"customfield_10857": "ODATA-6",
                                      "issuelinks": [{"outwardIssue": {"key": "CSHARP-1"}}]}},
    ]
    f = scan_findings(issues)
    assert f["hidden_referenced"] == {"ODATA-6": ["ODATA-7", "ODATA-9"]}    # other projects and prose ignored
    assert f["missing_keys"] == ["ODATA-1", "ODATA-2", "ODATA-3", "ODATA-4", "ODATA-6", "ODATA-8"]


def test_hidden_issue_in_the_same_project_is_described_as_hidden():
    plan = {"entries": [{"field_id": "summary", "notion_type": "title", "notion_name": "Name"},
                        {"field_id": "epic", "notion_type": "relation", "notion_name": "Epic Link"}], "options": {}}
    issues = [{"key": "ODATA-7", "fields": {"summary": "s", "epic": "ODATA-6"}},
              {"key": "ODATA-8", "fields": {"summary": "s", "epic": "LEGACY-42"}}]
    tf = Transformer(plan, issues)
    assert "could not see" in tf.page(issues[0]).notes["epic"][0]
    assert tf.page(issues[1]).notes["epic"][0].startswith("Linked outside this project")


def test_calculated_fields_are_one_ledger_entry_per_field():
    plan = {"entries": [{"field_id": "summary", "notion_type": "title", "notion_name": "Name"},
                        {"field_id": "rank", "jira_name": "Rank", "notion_type": "skip", "notion_name": None,
                         "internal": True, "reason": "Not moved: board ordering used by Jira only"},
                        {"field_id": "votes", "jira_name": "Votes", "notion_type": "skip", "notion_name": None,
                         "internal": True, "reason": "Not moved: vote counter kept by Jira"}], "options": {}}
    issues = [{"key": f"X-{n}", "fields": {"summary": "s", "rank": f"2|i{n}:", "votes": {"hasVoted": False, "votes": 0}}}
              for n in range(1, 43)]
    entries = calculated_entries(issues, plan)
    assert [(e.field_id, e.item_type, e.status, e.severity, e.expected) for e in entries] == \
        [("rank", "calculated", "lost", "low", True)]                       # votes were all empty: no entry
    assert entries[0].source == "Rank: values on 42 of 42 issues"
    assert count_source_items(issues, plan) == {"page": 42, "property": 42, "calculated": 1, "history": 1}


# ---- found by verifying the real ODATA project end to end ----------------------------------------

from migrateos.compare import missing_words, words  # noqa: E402
from migrateos.notion.blocks import adf_to_blocks  # noqa: E402
from migrateos.transform import comment_lines  # noqa: E402
from migrateos.wiki import wiki_plain, wiki_to_adf  # noqa: E402


def comment_text(wiki):
    return "\n".join(comment_lines(adf_to_blocks(wiki_to_adf(wiki))[0]))


def test_comments_keep_nested_list_items():          # ODATA-44: sub-bullets were dropped
    wiki = "Tried:\n* expand\n** /odata/restaurants?$expand=address\n** /odata/restaurants?$expand=address($expand=comments)"
    assert missing_words(words(wiki_plain(wiki)), words(comment_text(wiki))) == []
    assert "  • /odata/restaurants?$expand=address" in comment_text(wiki)


def test_brackets_that_are_not_links_are_kept():     # ODATA-40: stack trace generics lost their brackets
    out = comment_text("at Translator.Translate[TDocument,TOutput](MongoQueryProvider provider)")
    assert "Translate[TDocument,TOutput](MongoQueryProvider" in out
    assert comment_text("see [ODATA-31] and [docs|https://example.com]") == "see ODATA-31 and docs"


def test_word_check_ignores_symbols_not_words():     # ODATA-48 / ODATA-41 / ODATA-18 false alarms
    assert words("Ubuntu 20+.") == ["Ubuntu", "20"]
    assert words("(mongo-csharp-driver|odata)") == ["mongo", "csharp", "driver", "odata"]
    assert missing_words(words("bump to 3.7.0 now"), words("bump to now")) == ["3", "7", "0"]   # numbers still count
    assert "🚀" in words("Fix export 🚀")                                                     # emoji still count


# ---- one relation per link type; attachment captions ----------------------------------------------

from migrateos.transform import attachment_caption  # noqa: E402

BLOCKS = {"name": "Blocks", "outward": "blocks", "inward": "is blocked by"}
RELATES = {"name": "Relates", "outward": "relates to", "inward": "relates to"}


def test_links_get_one_relation_per_type_and_direction():
    plan = {"entries": [{"field_id": "summary", "notion_type": "title", "notion_name": "Name"},
                        {"field_id": "issuelinks", "notion_type": "relation", "notion_name": "Linked issues"}],
            "options": {}}
    issues = [
        {"key": "P-1", "fields": {"summary": "a", "issuelinks": [
            {"type": BLOCKS, "outwardIssue": {"key": "P-2"}}, {"type": RELATES, "outwardIssue": {"key": "P-3"}},
            {"type": BLOCKS, "outwardIssue": {"key": "OTHER-9"}}]}},
        {"key": "P-2", "fields": {"summary": "b", "issuelinks": [{"type": BLOCKS, "inwardIssue": {"key": "P-1"}}]}},
        {"key": "P-3", "fields": {"summary": "c", "issuelinks": [{"type": RELATES, "inwardIssue": {"key": "P-1"}}]}},
    ]
    tf = Transformer(plan, issues)
    assert tf.relation_names() == ["Blocks", "Is blocked by", "Relates to"]
    one = tf.page(issues[0])
    assert one.relations == {"Blocks": ["P-2"], "Relates to": ["P-3"]}
    assert one.notes["issuelinks"] == ["Linked outside this project, kept as text: OTHER-9"]
    assert tf.page(issues[1]).relations == {"Is blocked by": ["P-1"]}


def test_attachment_caption_names_uploader_and_date():
    a = {"id": "9001", "filename": "log.txt", "created": "2024-06-05T10:00:00.000+0000",
         "author": {"displayName": "Asha Rao"}}
    assert attachment_caption(a) == "Jira attachment 9001: log.txt, uploaded by Asha Rao on 2024-06-05"
    assert attachment_caption({"id": "1", "filename": "x.png"}) == "Jira attachment 1: x.png"


def test_files_notion_refuses_are_sent_as_txt_or_zip():   # live refusals: .md_ODATA, .bson, .js, .patch, ...
    from migrateos.transform import UploadForm, upload_forms
    txt, binary = (lambda: True), (lambda: False)
    a = {"id": "547882", "filename": "template_ssdlc_compliance_report.md_ODATA", "mimeType": "application/octet-stream"}
    assert upload_forms(a, txt)[0] == UploadForm("template_ssdlc_compliance_report.md_ODATA.txt", "text/plain")
    assert upload_forms({"filename": "jstests.js", "mimeType": "application/x-javascript"}, txt)[0] == \
        UploadForm("jstests.js.txt", "text/plain")
    assert upload_forms({"filename": "dump.bson", "mimeType": "application/octet-stream"}, binary) == \
        [UploadForm("dump.bson.zip", "application/zip", "zip")]
    assert upload_forms({"filename": "Makefile", "mimeType": "text/plain"}, txt)[0].name == "Makefile.txt"
    # accepted types keep their name, with the standard content type (Jira's declared one can be refused)
    assert upload_forms({"filename": "Untitled.PNG", "mimeType": "image/png"}, binary)[0] == UploadForm("Untitled.PNG", "image/png")
    assert upload_forms({"filename": "data.csv", "mimeType": "application/vnd.ms-excel"}, txt)[0].mime == "text/csv"
    # and if Notion still refuses an accepted-looking type, there is always a next way
    assert [f.wrap for f in upload_forms({"filename": "x.tar", "mimeType": "x"}, binary)] == ["", "zip"]
    assert "uploaded as dump.bson.zip: a zip holding the original file unchanged" in \
        attachment_caption({"id": "1", "filename": "dump.bson"}, UploadForm("dump.bson.zip", "application/zip", "zip"))


def test_fields_jira_does_not_declare_are_still_planned(tmp_path):     # live: Data Center omits 'parent'
    from migrateos.extract import declare_missing_fields
    from migrateos.store import canonical_json
    store = Store(tmp_path / "m.db")
    store.create_migration("t", "t", "test", "test")
    with store.tx() as c:
        c.execute("INSERT INTO snapshot_fields VALUES ('t', 'summary', 'Summary', 0, ?)", (canonical_json({"system": "summary"}),))
        c.execute("INSERT INTO snapshot_issues VALUES ('t', 'T-2', '2', ?, 'h', 'now')",
                  (canonical_json({"key": "T-2", "fields": {"summary": "s", "parent": {"key": "T-1"}}}),))
    assert declare_missing_fields(store, "t") == ["parent"]
    row = store.one("SELECT name, schema_json FROM snapshot_fields WHERE field_id = 'parent'")
    assert row["name"] == "Parent" and code_decision(card("Parent", "parent", jira_type="issuelinks"))["notion_type"] == "relation"
    store.close()


def test_charting_addon_fields_and_jira_errors_are_not_data():
    assert code_decision(card("Time In Status", custom="com.atlassian.jira.ext.charting:timeinstatus", jira_type="any"))["internal"]
    assert code_decision(card("Date of 1st Reply", custom="com.atlassian.jira.ext.charting:firstresponsedate", jira_type="datetime"))["internal"]
    assert value_texts({"errorMessage": "The service desk could not be found"}) == []
