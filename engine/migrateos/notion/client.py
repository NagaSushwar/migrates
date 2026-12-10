"""Notion API client (standard library only).

Two kinds of call, treated differently:
  * Safe to repeat (reads, queries, setting properties): retried here with
    growing waits on 429 / 5xx / timeouts.
  * Creates (pages, blocks, comments, uploads): never blindly retried. A
    5xx or timeout raises UncertainWrite, and the loader first checks whether
    the write landed before sending it again.

A pacer keeps the request rate under the configured per-minute limit and
slows down for a while after any 429.

Request shapes follow developers.notion.com (read 2026-12-06 and 2026-12-07).
A few are still to confirm on the first live run, marked VERIFY.
"""
from __future__ import annotations

import hashlib
import http.client
import json
import random
import shutil
import socket
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
import zipfile
from typing import Any, Dict, List, Optional

API = "https://api.notion.com/v1"
NOTION_VERSION = "2026-03-11"  # still accepted; 2026-12-01 is newest, upgrade deliberately


class NotionError(Exception):
    def __init__(self, msg: str, status: int = 0, body: Optional[Dict[str, Any]] = None):
        super().__init__(msg)
        self.status = status
        self.body = body or {}


class UncertainWrite(NotionError):
    """The create may or may not have happened. Check before resending."""

    @property
    def committed_id(self) -> Optional[str]:
        return _find_key(self.body, "committed_resource_id")


class Rejected(NotionError):
    """Notion refused the content (400). Retrying the same payload will not help."""


class AccessProblem(NotionError):
    """Token, sharing or permission problem (401/403/404). The run pauses for a person."""


class BlockLimitReached(AccessProblem):
    """A Free workspace used all its blocks (403 restricted_resource, additional_data.block_limit). A plan
    limit, not a rate limit: retrying cannot help until the workspace is upgraded."""


class RequestBlocked(AccessProblem):
    """429 public_api_request_blocked: Notion has blocked this connection. Do not retry; contact Notion."""


class Pacer:
    def __init__(self, per_minute: int):
        self.interval = 60.0 / per_minute
        self.slow_until = 0.0
        self.next_at = 0.0
        self.lock = threading.Lock()

    def wait(self) -> None:
        with self.lock:
            now = time.monotonic()
            gap = self.interval * (2 if now < self.slow_until else 1)
            at = max(now, self.next_at)
            self.next_at = at + gap
        delay = at - time.monotonic()
        if delay > 0:
            time.sleep(delay)

    def backoff(self, seconds: float) -> None:
        with self.lock:
            self.next_at = max(self.next_at, time.monotonic() + seconds)
            self.slow_until = time.monotonic() + 60


class Stats:
    """What the run is doing, for live metrics: requests, latency, rate limits, retries. Thread-safe."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.started = time.monotonic()
        self.requests = self.writes = self.limited = self.retries = 0
        self.latency: List[float] = []   # last 200 request times, seconds

    def note_request(self, method: str, seconds: float) -> None:
        with self.lock:
            self.requests += 1
            self.writes += method != "GET"
            self.latency = (self.latency + [seconds])[-200:]

    def note_limited(self) -> None:
        with self.lock:
            self.limited += 1

    def note_retry(self) -> None:
        with self.lock:
            self.retries += 1

    def snapshot(self) -> Dict[str, Any]:
        with self.lock:
            mins = max((time.monotonic() - self.started) / 60, 1e-6)
            lat = sorted(self.latency)
            return {"requests": self.requests, "writes": self.writes, "rate_limited": self.limited,
                    "retries": self.retries, "requests_per_min": round(self.requests / mins, 1),
                    "latency_ms_p50": round(lat[len(lat) // 2] * 1000) if lat else None,
                    "latency_ms_p95": round(lat[int(len(lat) * 0.95) - 1] * 1000) if len(lat) >= 20 else None}


class NotionClient:
    def __init__(self, token: str, per_minute: int = 150, timeout: float = 60.0, max_attempts: int = 5):
        # 150/min sits under the 180/min limit for non-Business plans; raise it on Business/Enterprise.
        self.token = token
        self.pacer = Pacer(per_minute)
        self.stats = Stats()
        self.timeout = timeout
        self.max_attempts = max_attempts

    # ---- transport -----------------------------------------------------------

    def _send(self, method: str, path: str, body: Any = None, raw: Optional[bytes] = None,
              content_type: str = "application/json") -> Dict[str, Any]:
        self.pacer.wait()
        started = time.monotonic()
        try:
            return self._send_once(method, path, body, raw, content_type)
        finally:
            self.stats.note_request(method, time.monotonic() - started)

    def _send_once(self, method: str, path: str, body: Any, raw: Optional[bytes],
                   content_type: str) -> Dict[str, Any]:
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        req = urllib.request.Request(API + path, data=data, method=method, headers={
            "Authorization": f"Bearer {self.token}",
            "Notion-Version": NOTION_VERSION,
            "Content-Type": content_type,
        })
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                text = resp.read().decode()
                return json.loads(text) if text else {}
        except urllib.error.HTTPError as e:
            raw_body = e.read().decode(errors="replace")
            try:
                parsed = json.loads(raw_body)
            except ValueError:
                parsed = {"message": raw_body[:500]}
            msg = f"{method} {path}: {e.code} {parsed.get('code', '')} {parsed.get('message', '')}".strip()
            reason = (parsed.get("additional_data") or {}).get("rate_limit_reason")
            if e.code == 429 and reason == "public_api_request_blocked":
                raise RequestBlocked(msg + " (Notion blocked this connection; retrying will not help)", e.code, parsed)
            if e.code in (429, 529):  # 529 service_overload: temporary, retry like a rate limit
                self.stats.note_limited()
                self.pacer.backoff(float(e.headers.get("Retry-After") or 2))
                raise _RateLimited(msg, e.code, parsed)
            if e.code == 403 and (parsed.get("additional_data") or {}).get("block_limit"):
                raise BlockLimitReached("This Notion workspace has used all of its free blocks, so Notion refuses "
                                        "new content. Upgrade the workspace's plan, then run again to continue. "
                                        f"({msg})", e.code, parsed)
            if e.code in (401, 403, 404):
                raise AccessProblem(msg, e.code, parsed)
            if e.code in (400, 409, 413, 422):
                raise Rejected(msg, e.code, parsed)
            raise UncertainWrite(msg, e.code, parsed)
        except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError, http.client.HTTPException,
                OSError) as e:
            # Seen live after 1,590 pages: a timeout while reading the reply surfaces as socket.timeout on
            # Python 3.9 (not TimeoutError). Any network failure means the write may or may not have landed.
            raise UncertainWrite(f"{method} {path}: network problem: {e}")

    def call(self, method: str, path: str, body: Any = None, repeatable: bool = True, **kw) -> Dict[str, Any]:
        attempt = 0
        while True:
            attempt += 1
            try:
                return self._send(method, path, body, **kw)
            except _RateLimited:
                if attempt >= self.max_attempts * 2:
                    raise UncertainWrite("Rate limited too many times")
            except UncertainWrite:
                if not repeatable or attempt >= self.max_attempts:
                    raise
                self.stats.note_retry()
                time.sleep(min(30.0, 2 ** attempt) * (0.5 + random.random() / 2))

    # ---- endpoints ---------------------------------------------------------------

    def create_database(self, parent_page_id: str, title: str, properties: Dict[str, Any]) -> Dict[str, Any]:
        db = self.call("POST", "/databases", {
            "parent": {"type": "page_id", "page_id": parent_page_id},
            "title": [{"type": "text", "text": {"content": title}}],
            "initial_data_source": {"properties": properties},
        }, repeatable=False)
        if not db.get("data_sources"):  # VERIFY: create may return a partial object
            db = self.call("GET", f"/databases/{db['id']}")
        return {"database_id": db["id"], "data_source_id": db["data_sources"][0]["id"]}

    def data_source_of(self, database_id: str) -> str:
        return self.call("GET", f"/databases/{database_id}")["data_sources"][0]["id"]

    def update_data_source(self, data_source_id: str, properties: Dict[str, Any]) -> Dict[str, Any]:
        return self.call("PATCH", f"/data_sources/{data_source_id}", {"properties": properties})

    def query(self, data_source_id: str, flt: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
        """Pages in the data source; all of them when no filter is given."""
        out, cursor = [], None
        while True:
            body: Dict[str, Any] = {"page_size": 100}
            if flt:
                body["filter"] = flt
            if cursor:
                body["start_cursor"] = cursor
            res = self.call("POST", f"/data_sources/{data_source_id}/query", body)
            out.extend(res.get("results", []))
            if not res.get("has_more"):
                return out
            cursor = res["next_cursor"]

    def create_page(self, data_source_id: str, properties: Dict[str, Any]) -> str:
        res = self.call("POST", "/pages", {
            "parent": {"type": "data_source_id", "data_source_id": data_source_id},
            "properties": properties,
        }, repeatable=False)
        return res["id"]

    def create_child_page(self, parent_page_id: str, title: str,
                          children: Optional[List[Dict[str, Any]]] = None) -> str:
        """A plain page under another page (not a database row)."""
        body: Dict[str, Any] = {"parent": {"type": "page_id", "page_id": parent_page_id},
                                "properties": {"title": {"title": [{"type": "text", "text": {"content": title}}]}}}
        if children:
            body["children"] = children
        return self.call("POST", "/pages", body, repeatable=False)["id"]

    def trash_page(self, page_id: str) -> None:
        self.call("PATCH", f"/pages/{page_id}", {"in_trash": True})

    def update_page(self, page_id: str, properties: Dict[str, Any]) -> None:
        self.call("PATCH", f"/pages/{page_id}", {"properties": properties})

    def append_children(self, block_id: str, children: List[Dict[str, Any]],
                        position: Optional[Dict[str, Any]] = None) -> List[str]:
        """position: {"type": "start"} or {"type": "after_block", "after_block": {"id": ...}}; default end.
        Returns the ids of the new top-level blocks, in order."""
        body: Dict[str, Any] = {"children": children}
        if position:
            body["position"] = position
        res = self.call("PATCH", f"/blocks/{block_id}/children", body, repeatable=False)
        # Documented reply: the newly created top-level blocks, first. VERIFY with a position set.
        return [b["id"] for b in res.get("results", [])[:len(children)]]

    def delete_block(self, block_id: str) -> None:
        """Moves the block (and its children) to trash. Already gone counts as done."""
        try:
            self.call("DELETE", f"/blocks/{block_id}")
        except AccessProblem as e:
            if e.status != 404:
                raise

    def list_children(self, block_id: str) -> List[Dict[str, Any]]:
        out, cursor = [], None
        while True:
            q = f"?page_size=100" + (f"&start_cursor={cursor}" if cursor else "")
            res = self.call("GET", f"/blocks/{block_id}/children{q}")
            out.extend(res.get("results", []))
            if not res.get("has_more"):
                return out
            cursor = res["next_cursor"]

    def create_comment(self, page_id: str, rich_text: List[Dict[str, Any]],
                       display_name: Optional[str] = None) -> str:
        """display_name: shown as the comment's author instead of the integration (checked live).
        It can only be set when posting; Notion ignores it on update."""
        body: Dict[str, Any] = {"parent": {"page_id": page_id}, "rich_text": rich_text}
        if display_name:
            body["display_name"] = {"type": "custom", "custom": {"name": display_name[:100]}}
        res = self.call("POST", "/comments", body, repeatable=False)
        return res["id"]

    def list_comments(self, page_id: str) -> List[Dict[str, Any]]:
        out, cursor = [], None
        while True:
            q = f"?block_id={page_id}&page_size=100" + (f"&start_cursor={cursor}" if cursor else "")
            res = self.call("GET", f"/comments{q}")
            out.extend(res.get("results", []))
            if not res.get("has_more"):
                return out
            cursor = res["next_cursor"]

    def update_comment(self, comment_id: str, rich_text: List[Dict[str, Any]]) -> None:
        """Only comments this integration created can be updated."""
        self.call("PATCH", f"/comments/{comment_id}", {"rich_text": rich_text})

    def delete_comment(self, comment_id: str) -> None:
        try:
            self.call("DELETE", f"/comments/{comment_id}")
        except AccessProblem as e:
            if e.status != 404:  # already deleted
                raise

    # ---- people ---------------------------------------------------------------------

    def list_users(self) -> List[Dict[str, Any]]:
        """Workspace members and bots (guests are not listed). Needs the user information capability."""
        out, cursor = [], None
        while True:
            q = "?page_size=100" + (f"&start_cursor={cursor}" if cursor else "")
            res = self.call("GET", f"/users{q}")
            out.extend(res.get("results", []))
            if not res.get("has_more"):
                return out
            cursor = res["next_cursor"]

    def file_cap(self) -> Optional[int]:
        """Largest file this workspace accepts, from the integration's own bot user."""
        me = self.call("GET", "/users/me")
        return ((me.get("bot") or {}).get("workspace_limits") or {}).get("max_file_upload_size_in_bytes")

    # ---- file uploads ------------------------------------------------------------------

    def create_upload(self, filename: str, mime: str, parts: Optional[int] = None) -> str:
        body: Dict[str, Any] = {"filename": filename, "content_type": mime}
        if parts:
            body.update(mode="multi_part", number_of_parts=parts)
        return self.call("POST", "/file_uploads", body, repeatable=False)["id"]

    def send_upload(self, upload_id: str, filename: str, mime: str, data: bytes,
                    part: Optional[int] = None) -> None:
        boundary = uuid.uuid4().hex
        fields = b""
        if part is not None:
            fields = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"part_number\"\r\n\r\n"
                      f"{part}\r\n").encode()
        body = fields + (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
                         f"filename=\"{filename}\"\r\nContent-Type: {mime}\r\n\r\n").encode() + data + \
            f"\r\n--{boundary}--\r\n".encode()
        self.call("POST", f"/file_uploads/{upload_id}/send", raw=body,
                  content_type=f"multipart/form-data; boundary={boundary}", repeatable=False)

    def complete_upload(self, upload_id: str) -> None:
        self.call("POST", f"/file_uploads/{upload_id}/complete", {}, repeatable=False)

    def get_upload(self, upload_id: str) -> Dict[str, Any]:
        """status: pending, uploaded, expired or failed; number_of_parts: {total, sent}."""
        return self.call("GET", f"/file_uploads/{upload_id}")


    def file_fingerprint(self, block: Dict[str, Any], member: Optional[str] = None) -> Optional[str]:
        """sha256 of a file block's content, downloaded from its signed URL; None if not downloadable.
        member: the file is a zip; hash that file inside it instead (zipped uploads are checked by content).
        VERIFY on first live run: uploaded files read back as type 'file' with file.url."""
        info = block.get("file") or {}
        url = (info.get(info.get("type", "")) or {}).get("url") or info.get("url")
        if not url:
            return None
        digest = hashlib.sha256()
        try:
            with urllib.request.urlopen(url, timeout=self.timeout) as resp:  # signed URL: no auth header
                if member is None:
                    for chunk in iter(lambda: resp.read(1 << 20), b""):
                        digest.update(chunk)
                    return digest.hexdigest()
                with tempfile.TemporaryFile() as tmp:
                    shutil.copyfileobj(resp, tmp, 1 << 20)
                    tmp.seek(0)
                    return zip_member_hash(tmp, member)
        except (urllib.error.URLError, OSError):
            return None


def zip_member_hash(fh, member: str) -> Optional[str]:
    """sha256 of one file inside a zip; None if it is not a zip or the file is not in it."""
    try:
        with zipfile.ZipFile(fh) as z, z.open(member) as f:
            digest = hashlib.sha256()
            for chunk in iter(lambda: f.read(1 << 20), b""):
                digest.update(chunk)
            return digest.hexdigest()
    except (zipfile.BadZipFile, KeyError):
        return None


class _RateLimited(NotionError):
    pass


def _find_key(obj: Any, key: str) -> Optional[str]:
    if isinstance(obj, dict):
        if key in obj and isinstance(obj[key], str):
            return obj[key]
        for v in obj.values():
            found = _find_key(v, key)
            if found:
                return found
    elif isinstance(obj, list):
        for v in obj:
            found = _find_key(v, key)
            if found:
                return found
    return None
