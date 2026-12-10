"""Stage 2: Extract.

Reads the source once into a frozen snapshot. Later stages read only the
snapshot, so the ledger always compares against exactly what was moved.

Safe to rerun: an issue is rewritten only when its hash changed, files are
stored once under their content hash, and issues gone from the source are
removed from the snapshot (and reported).
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .sources import Source
from .jirafields import calculated_reason
from .store import Store, canonical_json, content_hash, now

PAGE_SIZE = 100  # issues saved per transaction, like one page of a Jira search


@dataclass
class ExtractResult:
    fields: int = 0
    new: int = 0
    changed: int = 0
    unchanged: int = 0
    removed: List[str] = field(default_factory=list)
    files_stored: int = 0
    files_reused: int = 0
    # Keys this account could not see: referenced by visible issues (hidden or deleted) ...
    hidden_referenced: Dict[str, List[str]] = field(default_factory=dict)
    # ... and gaps in the numbering (deleted, moved to another project, or hidden).
    missing_keys: List[str] = field(default_factory=list)

    @property
    def issues(self) -> int:
        return self.new + self.changed + self.unchanged


def blob_path(files_root: Path, digest: str) -> Path:
    return files_root / digest[:2] / digest


def store_file(src, files_root: Path) -> tuple:
    """Copy a stream into the content-addressed store. Returns (digest, size)."""
    files_root.mkdir(parents=True, exist_ok=True)
    tmp = files_root / f".incoming-{id(src)}"
    h = hashlib.sha256()
    size = 0
    with tmp.open("wb") as out:
        for chunk in iter(lambda: src.read(1024 * 1024), b""):
            h.update(chunk)
            size += len(chunk)
            out.write(chunk)
    digest = h.hexdigest()
    final = blob_path(files_root, digest)
    if final.exists():
        tmp.unlink()
    else:
        final.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(tmp), str(final))  # same folder: an atomic rename
    return digest, size


def run_extract(store: Store, mid: str, source: Source, files_root: Path,
                progress: Optional[Callable[[int, Optional[int], str], None]] = None) -> ExtractResult:
    """progress(done, total or None, label) is called as work advances; raising inside it stops the scan."""
    res = ExtractResult()
    tick = progress or (lambda done, total, label: None)
    ts = now()

    fields = source.fields()
    # Fields Jira calculates (some change on every read) must not make an issue look changed.
    calculated = {f["id"] for f in fields if calculated_reason(f.get("schema") or {})}
    with store.tx() as c:
        c.execute("DELETE FROM snapshot_fields WHERE migration_id = ?", (mid,))
        c.executemany(
            "INSERT INTO snapshot_fields (migration_id, field_id, name, custom, schema_json) VALUES (?, ?, ?, ?, ?)",
            [(mid, f["id"], f["name"], int(bool(f.get("custom"))), canonical_json(f.get("schema", {})))
             for f in fields],
        )
    res.fields = len(fields)

    known = {r["issue_key"]: r["content_hash"]
             for r in store.all("SELECT issue_key, content_hash FROM snapshot_issues WHERE migration_id = ?", mid)}
    seen = set()
    batch: list = []

    def flush() -> None:
        if not batch:
            return
        with store.tx() as c:
            c.executemany(
                "INSERT INTO snapshot_issues (migration_id, issue_key, issue_id, raw_json, content_hash, scanned_at)"
                " VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(migration_id, issue_key) DO UPDATE SET"
                " issue_id=excluded.issue_id, raw_json=excluded.raw_json,"
                " content_hash=excluded.content_hash, scanned_at=excluded.scanned_at",
                batch,
            )
            for row in batch:
                attachments = json.loads(row[3])["fields"].get("attachment") or []
                ids = [a["id"] for a in attachments]
                c.execute(
                    "DELETE FROM snapshot_files WHERE migration_id = ? AND issue_key = ?"
                    f" AND attachment_id NOT IN ({','.join('?' * len(ids)) or 'NULL'})",
                    (mid, row[1], *ids),
                )
                # Keep the stored content hash when the file itself did not change.
                c.executemany(
                    "INSERT INTO snapshot_files (migration_id, attachment_id, issue_key, filename, size_bytes, mime_type)"
                    " VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(migration_id, attachment_id) DO UPDATE SET"
                    " issue_key=excluded.issue_key, filename=excluded.filename, mime_type=excluded.mime_type,"
                    " content_hash=CASE WHEN size_bytes = excluded.size_bytes THEN content_hash END,"
                    " size_bytes=excluded.size_bytes",
                    [(mid, a["id"], row[1], a["filename"], a["size"], a.get("mimeType")) for a in attachments],
                )
        batch.clear()

    for issue in source.issues():
        key = issue["key"]
        seen.add(key)
        digest = content_hash({**issue, "fields": {k: v for k, v in issue["fields"].items() if k not in calculated}})
        if known.get(key) == digest:
            res.unchanged += 1
            continue
        if key in known:
            res.changed += 1
        else:
            res.new += 1
        batch.append((mid, key, issue["id"], canonical_json(issue), digest, ts))
        tick(len(seen), None, "Reading issues")
        if len(batch) >= PAGE_SIZE:
            flush()
    flush()

    res.removed = sorted(set(known) - seen)
    if res.removed:
        with store.tx() as c:
            for key in res.removed:
                c.execute("DELETE FROM snapshot_issues WHERE migration_id = ? AND issue_key = ?", (mid, key))
                c.execute("DELETE FROM snapshot_files WHERE migration_id = ? AND issue_key = ?", (mid, key))

    # Attachment bytes: fetch only those without a stored copy.
    file_rows = store.all("SELECT attachment_id FROM snapshot_files WHERE migration_id = ?", mid)
    for n, row in enumerate(store.all("SELECT attachment_id, size_bytes, content_hash FROM snapshot_files"
                         " WHERE migration_id = ?", mid), 1):
        tick(n, len(file_rows), "Downloading attachments")
        if row["content_hash"] and blob_path(files_root, row["content_hash"]).exists():
            res.files_reused += 1
            continue
        with source.open_file(row["attachment_id"]) as fh:
            digest, size = store_file(fh, files_root)
        if size != row["size_bytes"]:
            raise ValueError(f"Attachment {row['attachment_id']}: Jira says {row['size_bytes']} bytes, got {size}")
        with store.tx() as c:
            c.execute("UPDATE snapshot_files SET content_hash = ? WHERE migration_id = ? AND attachment_id = ?",
                      (digest, mid, row["attachment_id"]))
        res.files_stored += 1

    declare_missing_fields(store, mid)
    findings = scan_findings([json.loads(r["raw_json"]) for r in store.all(
        "SELECT raw_json FROM snapshot_issues WHERE migration_id = ?", mid)])
    res.hidden_referenced, res.missing_keys = findings["hidden_referenced"], findings["missing_keys"]
    # What the scanning account could see: an anonymous scan never sees restricted comments or issues.
    findings["account"] = getattr(source, "account", "not applicable")
    if getattr(source, "filter", ""):  # a selection of the project: gaps and outside links are expected
        findings["subset"] = source.filter
        findings["missing_keys"], res.missing_keys = [], []
    findings["hidden_lists"] = sorted(getattr(source, "_hidden", set()))
    with store.tx() as c:
        c.execute("INSERT OR REPLACE INTO scan_findings (migration_id, findings_json, updated_at) VALUES (?, ?, ?)",
                  (mid, canonical_json(findings), now()))
    store.set_state(mid, "scanned")
    return res


# Fields Jira puts on issues but leaves out of its field list (seen live: Data Center omits 'parent').
UNDECLARED_SYSTEM = {"parent": ("Parent", {"system": "parent", "type": "issuelinks"})}


def declare_missing_fields(store: Store, mid: str) -> List[str]:
    """Add fields that issues carry but Jira's field list does not declare, so nothing on an issue
    can be left out of the plan unseen. Returns the field ids added."""
    declared = {r["field_id"] for r in store.all("SELECT field_id FROM snapshot_fields WHERE migration_id = ?", mid)}
    seen: set = set()
    for r in store.all("SELECT raw_json FROM snapshot_issues WHERE migration_id = ?", mid):
        for k, v in json.loads(r["raw_json"])["fields"].items():
            if k not in declared and not k.startswith("_") and v not in (None, [], "", {}):
                seen.add(k)
    rows = []
    for k in sorted(seen):
        name, schema = UNDECLARED_SYSTEM.get(k, (k, {"type": "any", "undeclared": True}))
        rows.append((mid, k, name, 0, canonical_json(schema)))
    if rows:
        with store.tx() as c:
            c.executemany("INSERT OR REPLACE INTO snapshot_fields (migration_id, field_id, name, custom, schema_json)"
                          " VALUES (?, ?, ?, ?, ?)", rows)
    return [r[1] for r in rows]


ISSUE_KEY = re.compile(r"^([A-Z][A-Z0-9_]+)-(\d+)$")
NOT_REFERENCES = {"description", "comment", "_wiki", "attachment", "environment", "_changelog", "_remotelinks"}


def scan_findings(issues: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Issues of this project the scanning account could not see.

    Jira numbers issues in order, so a gap means an issue was deleted, moved, or is hidden from
    this account. A key that a visible issue points to (parent, epic, link, sub-task) but that
    the scan did not return is hidden or deleted; the links to it can only be kept as text.
    """
    present = {i["key"] for i in issues}
    numbers: Dict[str, set] = {}
    for k in present:
        m = ISSUE_KEY.match(k)
        if m:
            numbers.setdefault(m.group(1), set()).add(int(m.group(2)))
    missing = [f"{p}-{n}" for p, ns in sorted(numbers.items()) for n in range(1, max(ns) + 1) if n not in ns]
    referenced: Dict[str, set] = {}

    def walk(v: Any, src: str) -> None:
        if isinstance(v, dict):
            k = v.get("key")
            if isinstance(k, str):
                note(k, src)
            for x in v.values():
                walk(x, src)
        elif isinstance(v, list):
            for x in v:
                walk(x, src)
        elif isinstance(v, str):
            note(v.strip(), src)

    def note(k: str, src: str) -> None:
        m = ISSUE_KEY.match(k)
        if m and m.group(1) in numbers and k not in present:
            referenced.setdefault(k, set()).add(src)

    for i in issues:
        for fid, v in i["fields"].items():
            if fid not in NOT_REFERENCES:
                walk(v, i["key"])
    return {"hidden_referenced": {k: sorted(v, key=_issue_order) for k, v in sorted(referenced.items(), key=lambda kv: _issue_order(kv[0]))},
            "missing_keys": missing}


def _issue_order(key: str):
    m = ISSUE_KEY.match(key)
    return (m.group(1), int(m.group(2))) if m else (key, 0)
