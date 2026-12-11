"""In-memory Notion with fault injection, for tests and offline demos.

Same methods as NotionClient. Faults let tests prove crash safety:
  crash_after=N        raise Crash on call N (the process "dies"; nothing returns)
  lost_reply_on={N}    call N succeeds inside Notion but the caller sees UncertainWrite
                       (the classic "write landed, reply lost")
  reject_on            predicate(method, payload) -> raise Rejected
State survives across loader runs when the same FakeNotion object is reused,
just like the real workspace survives our process restarting.
"""
from __future__ import annotations

import copy
import io
import hashlib
import re
import itertools
from typing import Any, Callable, Dict, List, Optional, Set

from .blocks import children_of, without_children
from .client import AccessProblem, Rejected, UncertainWrite, zip_member_hash


class Crash(Exception):
    """Simulated process death."""


class FakeNotion:
    MB = 1024 * 1024

    def __init__(self, crash_after: Optional[int] = None, lost_reply_on: Set[int] = frozenset(),
                 reject_on: Optional[Callable[[str, Any], bool]] = None,
                 users: Optional[List[Dict[str, Any]]] = None, file_cap: Optional[int] = 5 * 1024 ** 3):
        self.ids = itertools.count(1)
        self.calls = 0
        self.log: List[str] = []          # method name of every call, for tests
        self.crash_after = crash_after
        self.lost_reply_on = set(lost_reply_on)
        self.reject_on = reject_on
        self.databases: Dict[str, Dict[str, Any]] = {}
        self.sources: Dict[str, Dict[str, Any]] = {}
        self.pages: Dict[str, Dict[str, Any]] = {}
        self.blocks: Dict[str, Dict[str, Any]] = {}
        self.children: Dict[str, List[str]] = {}
        self.comments: Dict[str, List[Dict[str, Any]]] = {}
        self.uploads: Dict[str, Dict[str, Any]] = {}
        self.parent_page = "parent-page"
        self.children[self.parent_page] = []
        self.users = users or []
        self.cap = file_cap
        self.trash: Set[str] = set()

    # ---- fault machinery ----------------------------------------------------

    def _tick(self, method: str, payload: Any) -> bool:
        """Count the call; return True if its reply must be lost after applying it."""
        self.calls += 1
        self.log.append(method)
        if self.crash_after is not None and self.calls >= self.crash_after:
            self.crash_after = None  # the next process run starts clean
            raise Crash(f"simulated crash on call {self.calls}")
        if self.reject_on and self.reject_on(method, payload):
            raise Rejected(f"{method}: rejected by test", 400)
        return self.calls in self.lost_reply_on

    def _new(self, prefix: str) -> str:
        return f"{prefix}-{next(self.ids)}"

    def _reply(self, lose: bool, value: Any) -> Any:
        if lose:
            raise UncertainWrite("reply lost after the write landed", 504)
        return value

    # ---- API surface --------------------------------------------------------------

    def create_database(self, parent_page_id: str, title: str, properties: Dict[str, Any]):
        lose = self._tick("create_database", properties)
        db, ds = self._new("db"), self._new("ds")
        self.databases[db] = {"title": title, "data_source_id": ds, "parent": parent_page_id}
        self.sources[ds] = {"properties": copy.deepcopy(properties)}
        block = {"id": db, "type": "child_database", "child_database": {"title": title}}
        self.blocks[db] = block
        self.children.setdefault(parent_page_id, []).append(db)
        return self._reply(lose, {"database_id": db, "data_source_id": ds})

    def data_source_of(self, database_id: str) -> str:
        self._tick("data_source_of", database_id)
        return self.databases[database_id]["data_source_id"]

    def update_data_source(self, data_source_id: str, properties: Dict[str, Any]):
        self._tick("update_data_source", properties)
        self.sources[data_source_id]["properties"].update(copy.deepcopy(properties))
        return {}

    def query(self, data_source_id: str, flt: Optional[Dict[str, Any]] = None):
        self._tick("query", flt)
        rows = [{"id": pid, "properties": copy.deepcopy(p["properties"])} for pid, p in self.pages.items()
                if p["data_source_id"] == data_source_id]
        if flt:
            prop, want = flt["property"], flt["rich_text"]["equals"]
            rows = [r for r in rows if _plain(r["properties"].get(prop)) == want]
        return rows

    def create_page(self, data_source_id: str, properties: Dict[str, Any]) -> str:
        lose = self._tick("create_page", properties)
        pid = self._new("page")
        self.pages[pid] = {"data_source_id": data_source_id, "properties": _as_stored(properties)}
        self.children[pid] = []
        return self._reply(lose, pid)

    def create_child_page(self, parent_page_id: str, title: str,
                          children: Optional[List[Dict[str, Any]]] = None) -> str:
        lose = self._tick("create_child_page", title)
        pid = self._new("page")
        self.pages[pid] = {"data_source_id": None, "parent": parent_page_id,
                           "properties": {"title": {"title": [{"type": "text", "text": {"content": title}}]}}}
        self.blocks[pid] = {"id": pid, "type": "child_page", "child_page": {"title": title}}
        self.children.setdefault(parent_page_id, []).append(pid)
        self.children[pid] = []
        for c in children or []:
            self._store_block(pid, c)
        return self._reply(lose, pid)

    def trash_page(self, page_id: str) -> None:
        self._tick("trash_page", page_id)
        self.trash.add(page_id)
        for kids in self.children.values():
            if page_id in kids:
                kids.remove(page_id)

    def update_page(self, page_id: str, properties: Dict[str, Any]) -> None:
        self._tick("update_page", properties)
        self.pages[page_id]["properties"].update(_as_stored(properties))

    def append_children(self, block_id: str, children: List[Dict[str, Any]],
                        position: Optional[Dict[str, Any]] = None) -> List[str]:
        lose = self._tick("append_children", children)
        if len(children) > 100:
            raise Rejected("more than 100 children", 400)
        for b in children:
            if len(children_of(b)) > 100:
                raise Rejected("more than 100 nested children", 400)
            if any(children_of(g) for c in children_of(b) for g in children_of(c)):
                raise Rejected("a fourth level of nesting in one request", 400)  # probed live: 3 accepted, 4 refused
        kids = [k for b in children for k in children_of(b)]
        for b in children + kids + [g for k in kids for g in children_of(k)]:  # live Notion's body checks
            body = b.get(b["type"]) or {}
            if len(body.get("rich_text") or []) > 100 or any(len(c) > 100 for c in body.get("cells") or []):
                raise Rejected("400 validation_error body failed validation: more than 100 rich text items", 400)
            if b["type"] == "table" and not children_of(b):
                raise Rejected("400 validation_error body failed validation: a table needs its rows", 400)
        for b in children:
            if b["type"] == "file":
                up = self.uploads.get(b["file"].get("file_upload", {}).get("id"))
                if not up or up["status"] != "uploaded":
                    raise Rejected("file upload is not complete", 400)
        siblings = self.children.setdefault(block_id, [])
        at = len(siblings)
        if position and position["type"] == "start":
            at = 0
        elif position and position["type"] == "after_block":
            after = position["after_block"]["id"]
            if after not in siblings:
                raise Rejected("after_block is not a child of this block", 400)
            at = siblings.index(after) + 1
        ids = []
        for n, b in enumerate(children):
            ids.append(self._store_block(block_id, b, at + n))
        return self._reply(lose, ids)

    def _store_block(self, parent: str, block: Dict[str, Any], at: Optional[int] = None) -> str:
        bid = self._new("blk")
        self.blocks[bid] = dict(without_children(block), id=bid)
        siblings = self.children.setdefault(parent, [])
        siblings.insert(len(siblings) if at is None else at, bid)
        self.children[bid] = []
        for c in children_of(block):
            self._store_block(bid, c)
        return bid

    def list_children(self, block_id: str) -> List[Dict[str, Any]]:
        self._tick("list_children", block_id)
        return [dict(self.blocks[b], has_children=bool(self.children.get(b))) for b in self.children.get(block_id, [])]

    def delete_block(self, block_id: str) -> None:
        lose = self._tick("delete_block", block_id)
        for kids in self.children.values():
            if block_id in kids:
                kids.remove(block_id)
                self.trash.add(block_id)
        self._reply(lose, None)

    def create_comment(self, page_id: str, rich_text: List[Dict[str, Any]],
                       display_name: Optional[str] = None) -> str:
        lose = self._tick("create_comment", rich_text)
        cid = self._new("cmt")
        shown = {"type": "custom", "resolved_name": display_name} if display_name else \
            {"type": "integration", "resolved_name": "Migrate OS"}
        self.comments.setdefault(page_id, []).append({"id": cid, "rich_text": copy.deepcopy(rich_text),
                                                      "display_name": shown})
        return self._reply(lose, cid)

    def list_comments(self, page_id: str) -> List[Dict[str, Any]]:
        self._tick("list_comments", page_id)
        return list(self.comments.get(page_id, []))

    def update_comment(self, comment_id: str, rich_text: List[Dict[str, Any]]) -> None:
        self._tick("update_comment", rich_text)
        for cs in self.comments.values():
            for c in cs:
                if c["id"] == comment_id:  # as live: the text changes, the author name does not
                    c["rich_text"] = copy.deepcopy(rich_text)
                    return
        raise AccessProblem("comment not found", 404)

    def delete_comment(self, comment_id: str) -> None:
        lose = self._tick("delete_comment", comment_id)
        for cs in self.comments.values():
            cs[:] = [c for c in cs if c["id"] != comment_id]
        self._reply(lose, None)

    def list_users(self) -> List[Dict[str, Any]]:
        self._tick("list_users", None)
        return copy.deepcopy(self.users)

    def file_cap(self) -> Optional[int]:
        self._tick("file_cap", None)
        return self.cap

    # Uploads follow Notion's rules: parts of 5-20 MB except the last, all sent before complete.
    # Seen refused by live Notion (2026-12): these extensions and content types, and names without one.
    REFUSED_EXT = {"bin", "js", "py", "log", "out", "diff", "patch", "bson", "tgz", "vcf", "sh", "exe"}
    REFUSED_TYPES = {"application/x-javascript", "text/x-python-script", "application/x-sh"}

    def create_upload(self, filename: str, mime: str, parts: Optional[int] = None) -> str:
        lose = self._tick("create_upload", filename)
        ext = filename.rsplit(".", 1)[1].lower() if "." in filename else ""
        if not re.fullmatch(r"[a-z0-9]{1,5}", ext) or ext in self.REFUSED_EXT:
            raise Rejected("POST /file_uploads: 400 validation_error Provided `filename` has an extension that is"
                           " not supported for the File Upload API.", 400)
        if mime in self.REFUSED_TYPES:
            raise Rejected(f"POST /file_uploads: 400 validation_error The content type {mime} is not supported"
                           " for the File Upload API.", 400)
        uid = self._new("upl")
        self.uploads[uid] = {"filename": filename, "mime": mime, "parts": parts, "data": {},
                             "status": "pending", "size": 0, "sha256": None}
        return self._reply(lose, uid)

    def send_upload(self, upload_id: str, filename: str, mime: str, data: bytes,
                    part: Optional[int] = None) -> None:
        lose = self._tick("send_upload", (upload_id, part))
        up = self.uploads.get(upload_id)
        if not up or up["status"] != "pending":
            raise Rejected("upload is not pending", 400)
        if up["parts"]:
            if part is None or not 1 <= part <= up["parts"]:
                raise Rejected("bad part_number", 400)
            if len(data) > 20 * self.MB or (part < up["parts"] and len(data) < 5 * self.MB):
                raise Rejected("each part must be 5-20 MB except the last", 400)
            up["data"][part] = bytes(data)  # re-sending a part replaces it
        else:
            if len(data) > 20 * self.MB:
                raise Rejected("single-part uploads are limited to 20 MB", 400)
            self._finish(up, data)
        self._reply(lose, None)

    def complete_upload(self, upload_id: str) -> None:
        lose = self._tick("complete_upload", upload_id)
        up = self.uploads.get(upload_id)
        if not up or not up["parts"] or up["status"] != "pending":
            raise Rejected("upload cannot be completed", 400)
        if sorted(up["data"]) != list(range(1, up["parts"] + 1)):
            raise Rejected("not every part was sent", 400)
        self._finish(up, b"".join(up["data"][n] for n in sorted(up["data"])))
        self._reply(lose, None)

    def _finish(self, up: Dict[str, Any], data: bytes) -> None:
        if self.cap is not None and len(data) > self.cap:
            up["status"] = "failed"
            raise Rejected("file is larger than this workspace allows", 400)
        up.update(status="uploaded", size=len(data), sha256=hashlib.sha256(data).hexdigest(), data={},
                  content=bytes(data))

    def get_upload(self, upload_id: str) -> Dict[str, Any]:
        self._tick("get_upload", upload_id)
        up = self.uploads.get(upload_id)
        if not up:
            raise AccessProblem("file upload not found", 404)
        return {"id": upload_id, "status": up["status"],
                "number_of_parts": {"total": up["parts"] or 1, "sent": len(up["data"])}}

    def file_fingerprint(self, block: Dict[str, Any], member: Optional[str] = None) -> Optional[str]:
        self._tick("file_fingerprint", block.get("id"))
        up = self.uploads.get(((block.get("file") or {}).get("file_upload") or {}).get("id"), {})
        if member is None:
            return up.get("sha256")
        return zip_member_hash(io.BytesIO(up.get("content") or b""), member)

    # ---- helpers for tests ----------------------------------------------------------

    def tree(self, block_id: str) -> List[Dict[str, Any]]:
        out = []
        for b in self.children.get(block_id, []):
            node = dict(self.blocks[b])
            kids = self.tree(b)
            if kids:
                node["children"] = kids
            out.append(node)
        return out


def _as_stored(properties: Dict[str, Any]) -> Dict[str, Any]:
    """What real Notion keeps: date properties to the minute (seen on the first live run)."""
    out = copy.deepcopy(properties)
    for p in out.values():
        start = (p.get("date") or {}).get("start") if isinstance(p, dict) else None
        if start and "T" in start:
            m = re.match(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}):\d{2}(?:\.\d+)?(.*)$", start)
            if m:
                p["date"]["start"] = f"{m.group(1)}:00.000{m.group(2)}"
    return out


def _plain(prop: Any) -> str:
    if not prop:
        return ""
    items = prop.get("rich_text") or prop.get("title") or []
    return "".join(i["text"]["content"] for i in items)
