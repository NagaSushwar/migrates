"""Jira as a source: Cloud (REST v3) and Data Center / Server (REST v2). Read-only.

Both are turned into one issue shape (the Cloud one), so later stages never know
which they read:
  * description and comment bodies are ADF; Data Center wiki markup is converted
    (wiki.py) and the original text kept under fields["_wiki"] for verify;
  * users carry accountId, displayName, emailAddress (Data Center: key -> accountId);
  * all comments are fetched, paging past what search returns;
  * Data Center sprint strings ("...Sprint@1a[id=1,name=Sprint 4,...]") become names.

Endpoints (Cloud spec read 2026-12-07): POST /rest/api/3/search/jql with
nextPageToken paging (the old /rest/api/3/search is being removed); comments
GET /rest/api/3/issue/{key}/comment (startAt, maxResults <= 100); attachment
bytes GET /rest/api/3/attachment/content/{id} (redirects). Data Center:
GET /rest/api/2/search with startAt paging.

Credentials come from the environment, never arguments:
  Cloud:        JIRA_EMAIL + JIRA_API_TOKEN (basic auth)
  Data Center:  JIRA_PAT (bearer), or nothing for a public, anonymous instance
"""
from __future__ import annotations

import base64
import json
import os
import re
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, Iterator, List, Optional

from .sources import issue_sort_key
from .wiki import wiki_to_adf

SPRINT_STRING = re.compile(r"Sprint@[0-9a-f]+\[.*?\bname=([^,\]]*)")
RETRY_STATUS = {429, 500, 502, 503, 504}


class JiraError(RuntimeError):
    def __init__(self, msg: str, status: int = 0):
        super().__init__(msg)
        self.status = status


class JiraHTTP:
    """GET/POST JSON with pacing, Retry-After on 429, and clear errors."""

    def __init__(self, base_url: str, auth_header: Optional[str], per_second: float = 5.0,
                 timeout: float = 60.0, max_attempts: int = 8,
                 opener: Optional[Callable[[urllib.request.Request, float], Any]] = None,
                 sleep: Callable[[float], None] = time.sleep):
        self.base = base_url.rstrip("/")
        self.auth = auth_header
        self.gap = 1.0 / per_second
        self.timeout, self.max_attempts = timeout, max_attempts
        self.open = opener or (lambda req, t: urllib.request.urlopen(req, timeout=t))
        self.sleep = sleep
        self.next_at = 0.0
        self.pace_lock = threading.Lock()   # one shared pace for all threads reading this site
        self.reached = False   # once the site has answered, a lookup failure is a network blip, not a typo

    def _request(self, method: str, path: str, body: Any = None, raw: bool = False):
        url = path if path.startswith("http") else self.base + path
        headers = {"Accept": "application/json" if not raw else "*/*"}
        if self.auth:
            headers["Authorization"] = self.auth
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        for attempt in range(1, self.max_attempts + 1):
            with self.pace_lock:
                at = max(time.monotonic(), self.next_at)
                self.next_at = at + self.gap
            wait = at - time.monotonic()
            if wait > 0:
                self.sleep(wait)
            req = urllib.request.Request(url, data=data, method=method, headers=headers)
            try:
                resp = self.open(req, self.timeout)
                self.reached = True
                if raw:
                    return resp
                with resp:
                    text = resp.read().decode("utf-8")
                return json.loads(text) if text else {}
            except urllib.error.HTTPError as e:
                detail = e.read().decode("utf-8", "replace")[:300]
                if e.code in RETRY_STATUS and attempt < self.max_attempts:
                    ra = e.headers.get("Retry-After") if e.headers else None
                    self.sleep(float(ra) if ra and ra.replace(".", "", 1).isdigit() else min(30.0, 2.0 ** attempt))
                    continue
                if e.code in (401, 403):
                    raise JiraError(f"Jira refused access ({e.code}). Check the site URL and credentials; "
                                    f"the account needs Browse projects. {detail}", e.code) from None
                if e.code == 404:
                    raise JiraError(f"Not found in Jira: {path} ({detail})", 404) from None
                raise JiraError(f"Jira {method} {path}: {e.code} {detail}", e.code) from None
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                if isinstance(getattr(e, "reason", None), socket.gaierror) and not self.reached:
                    raise JiraError(f"Could not find {self.base}: check the address") from None
                if attempt < self.max_attempts:
                    self.sleep(min(60.0, 2.0 ** (attempt + 1)))   # 4s .. 60s: rides out a dropped connection
                    continue
                raise JiraError(f"Could not reach Jira at {self.base}: {e}") from None
        raise JiraError(f"Jira {method} {path}: gave up")

    def get(self, path: str, **params: Any) -> Any:
        q = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None}, doseq=True)
        return self._request("GET", path + ("?" + q if q else ""))

    def post(self, path: str, body: Any) -> Any:
        return self._request("POST", path, body)

    def stream(self, path: str):
        return self._request("GET", path, raw=True)


def auth_from_env(flavor: str) -> Optional[str]:
    if flavor == "cloud":
        email, token = os.environ.get("JIRA_EMAIL"), os.environ.get("JIRA_API_TOKEN")
        if not (email and token):
            return None  # anonymous: only works on sites that allow it
        return "Basic " + base64.b64encode(f"{email}:{token}".encode()).decode()
    pat = os.environ.get("JIRA_PAT")
    return f"Bearer {pat}" if pat else None


class JiraSource:
    """A Jira project. flavor: 'cloud' (v3, ADF) or 'dc' (v2, wiki markup)."""

    def __init__(self, base_url: str, project: str, flavor: str = "cloud", jql: Optional[str] = None,
                 http: Optional[JiraHTTP] = None, page_size: int = 100, workers: int = 6):
        if flavor not in ("cloud", "dc"):
            raise ValueError("flavor must be 'cloud' or 'dc'")
        if not re.match(r"^https?://", base_url or ""):
            raise ValueError("Jira URL must start with https://")
        self.flavor, self.project = flavor, project.strip().upper()
        self.kind = "jira-cloud" if flavor == "cloud" else "jira-dc"
        self.ref = json.dumps({"url": base_url.rstrip("/"), "project": self.project, "flavor": flavor,
                               **({"jql": jql} if jql else {})}, sort_keys=True)
        # An extra filter narrows the project (a pilot or a demo subset); it can never reach other projects.
        self.filter = (jql or "").strip()
        self.jql = (f'project = "{self.project}" AND ({self.filter}) ORDER BY key ASC' if self.filter
                    else f'project = "{self.project}" ORDER BY key ASC')
        self.http = http or JiraHTTP(base_url, auth_from_env(flavor))
        self.api = "/rest/api/3" if flavor == "cloud" else "/rest/api/2"
        self.page_size = page_size
        # Per-issue reads (comments past the first page, web links, watcher names) wait about 1.4 s each on
        # a real site; several in flight keep the shared 5-per-second pace busy instead of idle.
        self.workers = max(1, workers)
        self._files: Dict[str, str] = {}
        self._rich: Optional[set] = None  # Data Center fields holding wiki markup besides the description
        self._hidden: set = set()         # per-issue lists this account may not read (asked once, then skipped)
        self.account = "signed in" if self.http.auth else "anonymous"

    @classmethod
    def from_ref(cls, kind: str, ref: str) -> "JiraSource":
        r = json.loads(ref)
        return cls(r["url"], r["project"], r["flavor"], r.get("jql"))

    # ---- checks ---------------------------------------------------------------------

    def check(self) -> Dict[str, Any]:
        """Cheap connection test: the project exists and is readable."""
        p = self.http.get(f"{self.api}/project/{urllib.parse.quote(self.project)}")
        return {"key": p.get("key"), "name": p.get("name")}

    # ---- Source protocol ------------------------------------------------------------

    def fields(self) -> List[Dict[str, Any]]:
        return [{"id": f["id"], "key": f.get("key", f["id"]), "name": f.get("name", f["id"]),
                 "custom": bool(f.get("custom")), "schema": f.get("schema") or {}}
                for f in self.http.get(f"{self.api}/field")]

    def issues(self) -> Iterator[Dict[str, Any]]:
        if self._rich is None and self.flavor == "dc":
            self._rich = {f["id"] for f in self.fields()
                          if (f["schema"].get("custom") or "").endswith(":textarea")
                          or f["schema"].get("system") == "environment"}
        raw = sorted(self._search(), key=lambda i: issue_sort_key(i["key"]))
        if self.workers == 1:
            for issue in raw:
                yield self._normalize(issue)
            return
        with ThreadPoolExecutor(max_workers=self.workers, thread_name_prefix="jira") as pool:
            yield from pool.map(self._normalize, raw)     # results stay in key order

    def open_file(self, attachment_id: str):
        url = self._files.get(attachment_id) or f"{self.api}/attachment/content/{attachment_id}"
        return self.http.stream(url)

    # ---- reading --------------------------------------------------------------------

    def _search(self) -> Iterator[Dict[str, Any]]:
        if self.flavor == "cloud":
            token = None
            while True:
                body = {"jql": self.jql, "fields": ["*all"], "maxResults": self.page_size, "expand": "changelog"}
                if token:
                    body["nextPageToken"] = token
                res = self.http.post(f"{self.api}/search/jql", body)
                yield from res.get("issues", [])
                token = res.get("nextPageToken")
                if res.get("isLast", not token) or not token:
                    return
        start = 0
        while True:
            res = self.http.get(f"{self.api}/search", jql=self.jql, startAt=start, maxResults=self.page_size,
                                fields="*all", expand="changelog")
            issues = res.get("issues", [])
            yield from issues
            start += len(issues)
            if not issues or start >= res.get("total", 0):
                return

    def _comments(self, key: str, field: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
        have = list((field or {}).get("comments", []))
        total = (field or {}).get("total", len(have))
        if field is not None and len(have) >= total:
            return have
        out, start = [], 0
        while True:
            page = self.http.get(f"{self.api}/issue/{urllib.parse.quote(key)}/comment", startAt=start,
                                 maxResults=100)
            got = page.get("comments", [])
            out.extend(got)
            start += len(got)
            if not got or start >= page.get("total", 0):
                return out

    def _history(self, issue: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Every change ever made to the issue. Data Center returns it all with the search; Cloud stops
        at 100 entries, so the rest is paged from /issue/{key}/changelog."""
        cl = issue.get("changelog") or {}
        have = list(cl.get("histories") or [])
        if self.flavor == "cloud" and cl.get("total", len(have)) > len(have):
            have, start = [], 0
            while True:
                page = self.http.get(f"{self.api}/issue/{urllib.parse.quote(issue['key'])}/changelog",
                                     startAt=start, maxResults=100)
                got = page.get("values", [])
                have.extend(got)
                start += len(got)
                if not got or page.get("isLast", start >= page.get("total", 0)):
                    break
        out = []
        for h in sorted(have, key=lambda h: (h.get("created") or "", str(h.get("id")))):
            out.append({"id": str(h.get("id", "")), "created": h.get("created"),
                        "author": _clean(h.get("author") or {"displayName": "Jira"}, self.flavor == "dc"),
                        "items": [{k: it.get(k) for k in ("field", "fieldId", "fieldtype", "from", "fromString",
                                                           "to", "toString")} for it in h.get("items") or []]})
        return out

    def _extra(self, key: str, what: str) -> Optional[Any]:
        """A per-issue list Jira keeps outside the fields (web links, watcher and voter names).
        None when this account may not read it, so the scan carries on and says so."""
        if what in self._hidden:
            return None
        try:
            return self.http.get(f"{self.api}/issue/{urllib.parse.quote(key)}/{what}")
        except JiraError as e:
            if e.status in (401, 403, 404):
                self._hidden.add(what)
                return None
            raise

    def _people_list(self, f: Dict[str, Any], key: str, fid: str, what: str, count_key: str,
                     list_key: str) -> None:
        """Watcher and voter names, when this account can see them (anonymous accounts get counts only)."""
        v = f.get(fid)
        if not isinstance(v, dict) or not v.get(count_key) or what in self._hidden:
            return
        got = self._extra(key, what)
        names = (got or {}).get(list_key) or []
        if not names:  # Jira hides the names from this account but still counts them: stop asking
            self._hidden.add(what)
            return
        f[fid] = dict(v, **{list_key: _clean(names, self.flavor == "dc")})

    def _normalize(self, issue: Dict[str, Any]) -> Dict[str, Any]:
        f = dict(issue.get("fields") or {})
        dc = self.flavor == "dc"
        wiki: Dict[str, Any] = {}
        for fid, v in list(f.items()):
            f[fid] = _clean(v, dc)
        for fid in ["description", *sorted(self._rich or ())] if dc else []:
            if isinstance(f.get(fid), str):  # wiki markup -> ADF, original kept for verify
                wiki[fid] = f[fid]
                f[fid] = wiki_to_adf(f[fid])
        comments = []
        for c in self._comments(issue["key"], f.get("comment")):
            c = _clean(dict(c), dc)
            if dc and isinstance(c.get("body"), str):
                c["body_wiki"] = c["body"]
                c["body"] = wiki_to_adf(c["body"])
            comments.append(c)
        f["comment"] = {"comments": comments, "total": len(comments)}
        atts = []
        for a in f.get("attachment") or []:
            aid = str(a.get("id") or _id_from_url(a.get("content", "")))
            if a.get("content"):
                self._files[aid] = a["content"]
            atts.append(dict(a, id=aid))
        f["attachment"] = atts
        f.setdefault("issuelinks", [])
        if wiki:
            f["_wiki"] = wiki
        f["_changelog"] = self._history(issue)
        links = self._extra(issue["key"], "remotelink")
        if links:
            f["_remotelinks"] = [{"id": str(r.get("id", "")), "title": (r.get("object") or {}).get("title"),
                                  "url": (r.get("object") or {}).get("url"), "relationship": r.get("relationship"),
                                  "application": (r.get("application") or {}).get("name")} for r in links]
        self._people_list(f, issue["key"], "watches", "watchers", "watchCount", "watchers")
        self._people_list(f, issue["key"], "votes", "votes", "votes", "voters")
        return {"id": str(issue.get("id", "")), "key": issue["key"], "fields": f}


def _clean(v: Any, dc: bool) -> Any:
    """Users get accountId (Data Center: key or name); sprint strings become names."""
    if isinstance(v, list):
        return [_clean(x, dc) for x in v]
    if isinstance(v, str) and dc:
        m = SPRINT_STRING.search(v)
        return m.group(1) if m else v
    if isinstance(v, dict):
        out = {k: _clean(x, dc) for k, x in v.items()} if dc else dict(v)
        if dc and "displayName" in out and "accountId" not in out and ("key" in out or "name" in out):
            out["accountId"] = out.get("key") or out.get("name")
        return out
    return v


def _id_from_url(url: str) -> str:
    m = re.search(r"/attachment/(\d+)", url or "")
    return m.group(1) if m else url
