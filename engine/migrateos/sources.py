"""Where Jira data comes from.

Every source gives the same three things, so stages after Extract never know
which one they read: the field list, the issues in key order, and attachment bytes.
`LocalJsonSource` reads a generated folder; `jira.JiraSource` reads Jira Cloud or Data Center.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Iterator, List

try:  # Python 3.8+ has Protocol in typing
    from typing import Protocol
except ImportError:  # pragma: no cover
    Protocol = object  # type: ignore


class Source(Protocol):
    kind: str
    ref: str

    def fields(self) -> List[Dict[str, Any]]: ...

    def issues(self) -> Iterator[Dict[str, Any]]: ...

    def open_file(self, attachment_id: str): ...


def issue_sort_key(key: str):
    project, _, number = key.rpartition("-")
    return (project, int(number) if number.isdigit() else 0, key)


class LocalJsonSource:
    kind = "local-json"

    def __init__(self, folder: str | Path):
        self.folder = Path(folder)
        self.ref = str(self.folder.resolve())
        if not (self.folder / "issues.jsonl").exists():
            raise FileNotFoundError(f"{self.folder} has no issues.jsonl; run `migrateos synth` first")

    def fields(self) -> List[Dict[str, Any]]:
        return json.loads((self.folder / "fields.json").read_text())

    def issues(self) -> Iterator[Dict[str, Any]]:
        with (self.folder / "issues.jsonl").open() as fh:
            rows = [json.loads(line) for line in fh if line.strip()]
        yield from sorted(rows, key=lambda i: issue_sort_key(i["key"]))

    def open_file(self, attachment_id: str):
        return (self.folder / "files" / attachment_id).open("rb")


def open_source(kind: str, ref: str) -> Source:
    """Rebuild a migration's source from what is stored on the migration row."""
    if kind == "local-json":
        return LocalJsonSource(ref)
    if kind in ("jira-cloud", "jira-dc"):
        from .jira import JiraSource
        return JiraSource.from_ref(kind, ref)
    raise ValueError(f"Unknown source kind {kind}")
