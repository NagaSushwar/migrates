"""Jira source: Cloud and Data Center, against a fake Jira that answers in the documented shapes."""
import io
import json
import urllib.error
import urllib.parse

import pytest

from migrateos.extract import run_extract
from migrateos.jira import JiraError, JiraHTTP, JiraSource
from migrateos.load import Loader
from migrateos.notion.fake import FakeNotion
from migrateos.plan import approve_plan, build_plan
from migrateos.profile import run_profile
from migrateos.store import Store
from migrateos.verify import Verifier

CT = "com.atlassian.jira.plugin.system.customfieldtypes:"
FIELDS = [
    {"id": "summary", "name": "Summary", "custom": False, "schema": {"type": "string", "system": "summary"}},
    {"id": "description", "name": "Description", "custom": False, "schema": {"type": "string", "system": "description"}},
    {"id": "status", "name": "Status", "custom": False, "schema": {"type": "status", "system": "status"}},
    {"id": "assignee", "name": "Assignee", "custom": False, "schema": {"type": "user", "system": "assignee"}},
    {"id": "comment", "name": "Comment", "custom": False, "schema": {"type": "comments-page", "system": "comment"}},
    {"id": "attachment", "name": "Attachment", "custom": False, "schema": {"type": "array", "system": "attachment"}},
    {"id": "issuelinks", "name": "Linked Issues", "custom": False, "schema": {"type": "array", "system": "issuelinks"}},
    {"id": "customfield_10020", "name": "Sprint", "custom": True,
     "schema": {"type": "array", "custom": "com.pyxis.greenhopper.jira:gh-sprint"}},
    {"id": "customfield_10016", "name": "Story Points", "custom": True, "schema": {"type": "number", "custom": CT + "float"}},
    {"id": "customfield_10050", "name": "Steps To Reproduce", "custom": True, "schema": {"type": "string", "custom": CT + "textarea"}},
]
DC_USER = {"key": "JIRAUSER101", "name": "asha", "displayName": "Asha Rao", "emailAddress": "asha@example.com"}
WIKI = "h2. Plan\nShip *behind a flag*.\n* step one\n** detail\n||Env||Owner||\n|EU|[~asha]|\n{code:java}\nint x = 1;\n{code}"


class Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


class FakeJira:
    """Routes requests; records them. flavor decides which API answers."""

    def __init__(self, flavor, n=5, comments_on_search=1, fail_first=None):
        self.flavor, self.n, self.cos = flavor, n, comments_on_search
        self.requests = []
        self.fail_first = list(fail_first or [])
        self.files = {"9001": b"x" * 3000}

    def issue(self, i):
        key = f"OSS-{i}"
        comments = [self.comment(key, j) for j in range(3)]
        dc = self.flavor == "dc"
        f = {
            "summary": f"Issue {i}",
            "description": WIKI if dc else {"type": "doc", "version": 1, "content": [
                {"type": "paragraph", "content": [{"type": "text", "text": f"Cloud body {i}"}]}]},
            "status": {"name": "Open"},
            "assignee": DC_USER if dc else {"accountId": "acc-1", "displayName": "Asha Rao"},
            "comment": {"comments": comments[:self.cos], "total": 3, "maxResults": self.cos},
            "attachment": [{"id": "9001", "filename": "log.txt", "size": 3000, "mimeType": "text/plain",
                            "content": "https://jira.example.com/secure/attachment/9001/log.txt"}] if i == 1 else [],
            "issuelinks": [],
            "customfield_10020": ["com.atlassian.greenhopper.service.sprint.Sprint@1f[id=3,rapidViewId=1,"
                                  "state=ACTIVE,name=Sprint 4,startDate=2026-06-01]"] if dc else [{"name": "Sprint 4"}],
            "customfield_10016": 3.0,
            "customfield_10050": "# open the app\n# click *Save*" if dc else None,
        }
        return {"id": str(1000 + i), "key": key, "fields": f}

    def comment(self, key, j):
        body = f"Comment {j} on {key} with _emphasis_" if self.flavor == "dc" else {
            "type": "doc", "version": 1, "content": [{"type": "paragraph", "content": [
                {"type": "text", "text": f"Comment {j} on {key}"}]}]}
        author = DC_USER if self.flavor == "dc" else {"accountId": "acc-1", "displayName": "Asha Rao"}
        return {"id": f"{key}-c{j}", "author": author, "created": "2026-06-02T10:00:00.000+0000", "body": body}

    def __call__(self, req, timeout):
        url = urllib.parse.urlparse(req.full_url)
        q = dict(urllib.parse.parse_qsl(url.query))
        self.requests.append((req.get_method(), url.path, q, json.loads(req.data) if req.data else None,
                              req.get_header("Authorization")))
        if self.fail_first:
            code = self.fail_first.pop(0)
            raise urllib.error.HTTPError(req.full_url, code, "x", {"Retry-After": "1"}, io.BytesIO(b"busy"))
        p = url.path
        if p.endswith("/field"):
            return Resp(json.dumps(FIELDS).encode())
        if p.endswith("/project/OSS"):
            return Resp(json.dumps({"key": "OSS", "name": "Open Source"}).encode())
        if p == "/rest/api/3/search/jql":
            body = json.loads(req.data)
            start = int(body.get("nextPageToken") or 0)
            page = [self.issue(i) for i in range(start + 1, min(self.n, start + body["maxResults"]) + 1)]
            nxt = start + len(page)
            return Resp(json.dumps({"issues": page, "isLast": nxt >= self.n,
                                    **({"nextPageToken": str(nxt)} if nxt < self.n else {})}).encode())
        if p == "/rest/api/2/search":
            start, size = int(q["startAt"]), int(q["maxResults"])
            page = [self.issue(i) for i in range(start + 1, min(self.n, start + size) + 1)]
            return Resp(json.dumps({"issues": page, "total": self.n, "startAt": start}).encode())
        if p.endswith("/comment"):
            key = p.split("/")[-2]
            start = int(q["startAt"])
            allc = [self.comment(key, j) for j in range(3)]
            return Resp(json.dumps({"comments": allc[start:start + 2], "total": 3, "startAt": start}).encode())
        if "/attachment/" in p:
            return Resp(self.files["9001"])
        raise urllib.error.HTTPError(req.full_url, 404, "nf", {}, io.BytesIO(b"no route"))


def source(flavor, fake, **kw):
    http = JiraHTTP("https://jira.example.com", "Bearer t", per_second=1000, opener=fake, sleep=lambda s: None)
    return JiraSource("https://jira.example.com", "oss", flavor, http=http, page_size=2, **kw)


def test_cloud_pages_through_search_and_comments():
    fake = FakeJira("cloud")
    issues = list(source("cloud", fake).issues())
    assert [i["key"] for i in issues] == [f"OSS-{n}" for n in range(1, 6)]
    searches = [r for r in fake.requests if r[1] == "/rest/api/3/search/jql"]
    assert len(searches) == 3 and searches[1][3]["nextPageToken"] == "2"
    assert searches[0][3]["fields"] == ["*all"]
    assert all(len(i["fields"]["comment"]["comments"]) == 3 for i in issues)  # paged past search's 1
    assert issues[0]["fields"]["description"]["type"] == "doc" and "_wiki" not in issues[0]["fields"]


def test_data_center_wiki_users_and_sprints_are_normalized():
    fake = FakeJira("dc")
    issue = next(source("dc", fake).issues())
    f = issue["fields"]
    assert f["description"]["type"] == "doc" and f["_wiki"]["description"] == WIKI
    assert [n["type"] for n in f["description"]["content"]][:3] == ["heading", "paragraph", "bulletList"]
    assert f["assignee"]["accountId"] == "JIRAUSER101"
    assert f["customfield_10020"] == ["Sprint 4"]
    steps = f["customfield_10050"]  # multi-line text fields are wiki markup too
    assert steps["content"][0]["type"] == "orderedList" and f["_wiki"]["customfield_10050"].startswith("# open")
    c = f["comment"]["comments"][0]
    assert c["body"]["type"] == "doc" and c["body_wiki"].startswith("Comment 0")
    assert all(r[1] != "/rest/api/3/search/jql" for r in fake.requests)


def test_rate_limit_is_retried_and_bad_credentials_are_explained():
    fake = FakeJira("cloud", fail_first=[429, 503])
    assert source("cloud", fake).check() == {"key": "OSS", "name": "Open Source"}
    with pytest.raises(JiraError, match="refused access"):
        source("cloud", FakeJira("cloud", fail_first=[401])).check()


def test_data_center_project_end_to_end(tmp_path):
    """Scan a Data Center project, plan, load into Notion, verify: nothing unexpected."""
    fake = FakeJira("dc", n=6)
    src = source("dc", fake)
    store = Store(tmp_path / "m.db")
    store.create_migration("oss", "oss", src.kind, src.ref)
    res = run_extract(store, "oss", src, tmp_path / "files")
    assert res.issues == 6 and res.files_stored == 1
    run_profile(store, "oss")
    approve_plan(store, "oss", build_plan(store, "oss", llm=None)["version"], {})
    notion = FakeNotion()
    Loader(store, "oss", notion, tmp_path / "files", notion.parent_page).run()
    out = Verifier(store, "oss", notion).run()
    assert out.totals_ok
    assert [e for e in out.entries if e.status != "preserved" and not e.expected] == []
    body = next(e for e in out.entries if e.issue_key == "OSS-1" and e.field_id == "description")
    assert body.status == "changed" and "Mention kept as plain text" in body.reason
    store.close()
