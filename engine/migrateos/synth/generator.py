"""Synthetic Jira project generator.

Produces a folder shaped like Jira Cloud REST responses, plus a defects.json
listing every problem planted on purpose and the ledger status we expect for it.
Same seed -> byte-identical output, so tests and demos are repeatable.

Layout:
    project.json   key, name, users
    fields.json    like GET /rest/api/3/field
    issues.jsonl   one issue per line, like GET /rest/api/3/issue/{key}
    files/<id>     attachment bytes
    defects.json   planted defects and expected ledger status

All people and addresses are fictional (example.com is a reserved domain).
"""
from __future__ import annotations

import json
import random
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import adf

CT = "com.atlassian.jira.plugin.system.customfieldtypes:"

USERS = [
    ("u-asha", "Asha Rao"),
    ("u-ben", "Ben Okafor"),
    ("u-chen", "Chen Wei"),
    ("u-dana", "Dana Levi"),
    ("u-emre", "Emre Kaya"),
    ("u-farah", "Farah Siddiqui"),
]

SYSTEM_FIELDS = [
    ("summary", "Summary", {"type": "string", "system": "summary"}),
    ("issuetype", "Issue Type", {"type": "issuetype", "system": "issuetype"}),
    ("status", "Status", {"type": "status", "system": "status"}),
    ("priority", "Priority", {"type": "priority", "system": "priority"}),
    ("assignee", "Assignee", {"type": "user", "system": "assignee"}),
    ("reporter", "Reporter", {"type": "user", "system": "reporter"}),
    ("labels", "Labels", {"type": "array", "items": "string", "system": "labels"}),
    ("created", "Created", {"type": "datetime", "system": "created"}),
    ("updated", "Updated", {"type": "datetime", "system": "updated"}),
    ("duedate", "Due date", {"type": "date", "system": "duedate"}),
    ("description", "Description", {"type": "string", "system": "description"}),
    ("parent", "Parent", {"type": "issuelink", "system": "parent"}),
    ("issuelinks", "Linked Issues", {"type": "array", "items": "issuelinks", "system": "issuelinks"}),
    ("attachment", "Attachment", {"type": "array", "items": "attachment", "system": "attachment"}),
    ("comment", "Comment", {"type": "comments-page", "system": "comment"}),
]

# id, name, schema, fill rate
CUSTOM_FIELDS = [
    ("customfield_10016", "Story Points", {"type": "number", "custom": CT + "float"}, 0.7),
    ("customfield_10020", "Sprint", {"type": "array", "items": "json",
                                     "custom": "com.pyxis.greenhopper.jira:gh-sprint"}, 0.8),
    ("customfield_10030", "Team", {"type": "option", "custom": CT + "select"}, 0.9),
    ("customfield_10031", "Cust Impact", {"type": "string", "custom": CT + "textfield"}, 0.6),
    ("customfield_10032", "Env", {"type": "string", "custom": CT + "textfield"}, 0.5),
    ("customfield_10033", "Release Date", {"type": "date", "custom": CT + "datepicker"}, 0.4),
    ("customfield_10034", "Legacy Notes", {"type": "string", "custom": CT + "textarea"}, 0.05),
    ("customfield_10035", "Customer Ticket", {"type": "string", "custom": CT + "textfield"}, 0.3),
    ("customfield_10036", "Effort (days)", {"type": "string", "custom": CT + "textfield"}, 0.5),
    ("customfield_10037", "Reviewer Email", {"type": "string", "custom": CT + "textfield"}, 0.4),
]

TEAMS = ["Payments", "Platform", "Mobile", "Growth"]
STATUSES = [("To Do", "new"), ("In Progress", "indeterminate"), ("In Review", "indeterminate"), ("Done", "done")]
PRIORITIES = ["Highest", "High", "Medium", "Low"]
LABELS = ["backend", "frontend", "infra", "security", "customer", "tech-debt"]
VERBS = ["Fix", "Add", "Refactor", "Investigate", "Document", "Migrate", "Speed up", "Remove"]
NOUNS = ["refund timeout", "login retry", "invoice export", "webhook queue", "search index",
         "audit log", "rate limiter", "billing page", "SSO setup", "report filters"]
LINK_TYPES = [("Blocks", "is blocked by", "blocks"), ("Relates", "relates to", "relates to"),
              ("Duplicate", "is duplicated by", "duplicates")]


@dataclass
class Defect:
    kind: str
    issue_key: str
    field_id: str
    expect: str  # preserved | changed | lost
    note: str


@dataclass
class Generator:
    key: str = "DEMO"
    issues: int = 60
    seed: int = 7
    big_file_mb: float = 25.0
    rng: random.Random = field(init=False)
    defects: List[Defect] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.issues < 20:
            raise ValueError("Use at least 20 issues so every planted defect has a home")
        self.rng = random.Random(self.seed)
        self.base = datetime(2026, 6, 1, 9, 0, tzinfo=timezone.utc)
        self._attachment_seq = 20000
        self._comment_seq = 30000

    # ---- helpers ----------------------------------------------------------

    def k(self, n: int) -> str:
        return f"{self.key}-{n}"

    def user(self, uid: Optional[str] = None) -> Dict[str, Any]:
        account, name = next(u for u in USERS if u[0] == uid) if uid else self.rng.choice(USERS)
        first = name.split()[0].lower()
        return {"accountId": account, "displayName": name, "emailAddress": f"{first}@example.com"}

    def ts(self, days: float) -> str:
        return (self.base + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S.000+0000")

    def plant(self, kind: str, n: int, field_id: str, expect: str, note: str) -> None:
        self.defects.append(Defect(kind, self.k(n) if n else "*", field_id, expect, note))

    # ---- generation -------------------------------------------------------

    def write(self, out: Path) -> Dict[str, int]:
        out.mkdir(parents=True, exist_ok=True)
        files_dir = out / "files"
        files_dir.mkdir(exist_ok=True)

        fields = [{"id": f, "key": f, "name": n, "custom": False, "schema": s} for f, n, s in SYSTEM_FIELDS]
        fields += [{"id": f, "key": f, "name": n, "custom": True, "schema": s} for f, n, s, _ in CUSTOM_FIELDS]

        types = self._issue_types()
        issues = [self._issue(n, types) for n in range(1, self.issues + 1)]
        self._plant_issue_defects(issues)
        n_files = self._attachments(issues, files_dir)

        (out / "project.json").write_text(json.dumps({
            "key": self.key, "name": "Demo Payments Project", "seed": self.seed,
            "users": [self.user(u) for u, _ in USERS],
        }, indent=2))
        (out / "fields.json").write_text(json.dumps(fields, indent=2))
        with (out / "issues.jsonl").open("w") as fh:
            for issue in issues:
                fh.write(json.dumps(issue, ensure_ascii=False, sort_keys=True) + "\n")
        self.plant("no_history", 0, "changelog", "lost",
                   "Issue history is not migrated in MVP 1; every issue loses it")
        (out / "defects.json").write_text(json.dumps([d.__dict__ for d in self.defects], indent=2))
        return {"issues": len(issues), "fields": len(fields), "files": n_files, "defects": len(self.defects)}

    def _issue_types(self) -> Dict[int, str]:
        types: Dict[int, str] = {}
        for n in range(1, self.issues + 1):
            if n <= max(2, self.issues // 20):
                types[n] = "Epic"
            else:
                types[n] = self.rng.choice(["Story", "Story", "Task", "Bug", "Sub-task"])
        return types

    def _issue(self, n: int, types: Dict[int, str]) -> Dict[str, Any]:
        r = self.rng
        itype = types[n]
        status, cat = r.choice(STATUSES)
        created = r.uniform(0, 120)
        f: Dict[str, Any] = {
            "summary": f"{r.choice(VERBS)} {r.choice(NOUNS)}" if itype != "Epic" else f"Epic: {r.choice(NOUNS).title()}",
            "issuetype": {"name": itype, "subtask": itype == "Sub-task"},
            "status": {"name": status, "statusCategory": {"key": cat}},
            "priority": {"name": r.choice(PRIORITIES)},
            "assignee": self.user() if r.random() < 0.85 else None,
            "reporter": self.user(),
            "labels": sorted(r.sample(LABELS, r.randint(0, 3))),
            "created": self.ts(created),
            "updated": self.ts(created + r.uniform(0, 30)),
            "duedate": (self.base + timedelta(days=created + r.randint(7, 60))).strftime("%Y-%m-%d")
            if r.random() < 0.5 else None,
            "description": self._description(),
            "issuelinks": [],
            "attachment": [],
            "comment": {"comments": [self._comment(created) for _ in range(r.randint(0, 4))]},
        }
        epics = [m for m, t in types.items() if t == "Epic"]
        if itype in ("Story", "Task", "Bug") and r.random() < 0.7:
            f["parent"] = {"key": self.k(r.choice(epics))}
        elif itype == "Sub-task":
            hosts = [m for m, t in types.items() if t in ("Story", "Task") and m != n]
            f["parent"] = {"key": self.k(r.choice(hosts) if hosts else epics[0])}
        if r.random() < 0.3:
            other = r.randint(1, self.issues)
            if other != n:
                name, inward, outward = r.choice(LINK_TYPES)
                f["issuelinks"].append({"type": {"name": name, "inward": inward, "outward": outward},
                                        "outwardIssue": {"key": self.k(other)}})
        f.update(self._custom_values())
        f["comment"]["total"] = len(f["comment"]["comments"])
        return {"id": str(10000 + n), "key": self.k(n), "fields": f}

    def _description(self) -> Optional[Dict[str, Any]]:
        r = self.rng
        if r.random() < 0.1:
            return None
        blocks = [adf.p(f"When a user opens the {r.choice(NOUNS)}, the page should respond quickly.")]
        if r.random() < 0.5:
            blocks.append(adf.heading(3, "Steps"))
            blocks.append(adf.bullets("Open the page", "Click save", "Wait for the result"))
        if r.random() < 0.2:
            blocks.append(adf.code("retry(max=3, backoff=2.0)", "python"))
        return adf.doc(*blocks)

    def _comment(self, created: float) -> Dict[str, Any]:
        self._comment_seq += 1
        r = self.rng
        return {
            "id": str(self._comment_seq),
            "author": self.user(),
            "body": adf.doc(adf.p(r.choice(["Looks good to me.", "Can we add a test?",
                                            "Blocked on the API change.", "Moved to next sprint."]))),
            "created": self.ts(created + r.uniform(0, 20)),
        }

    def _custom_values(self) -> Dict[str, Any]:
        r = self.rng
        v: Dict[str, Any] = {}
        fill = {f: rate for f, _, _, rate in CUSTOM_FIELDS}

        def on(fid: str) -> bool:
            return r.random() < fill[fid]

        v["customfield_10016"] = r.choice([1.0, 2.0, 3.0, 5.0, 8.0, 13.0]) if on("customfield_10016") else None
        v["customfield_10020"] = [{"id": s, "name": f"Sprint {s}", "state": "closed" if s < 6 else "active"}
                                  for s in [r.randint(1, 6)]] if on("customfield_10020") else None
        v["customfield_10030"] = {"value": r.choice(TEAMS)} if on("customfield_10030") else None
        v["customfield_10031"] = r.choice(["High", "Med", "Low", "Med", "Low"]) if on("customfield_10031") else None
        v["customfield_10032"] = r.choice(["prod", "staging", "dev"]) if on("customfield_10032") else None
        v["customfield_10033"] = (self.base + timedelta(days=r.randint(30, 200))).strftime("%Y-%m-%d") \
            if on("customfield_10033") else None
        v["customfield_10034"] = "Imported from the 2019 tracker; see old wiki." if on("customfield_10034") else None
        v["customfield_10035"] = f"https://support.example.com/tickets/{r.randint(1000, 9999)}" \
            if on("customfield_10035") else None
        v["customfield_10036"] = r.choice(["0.5", "1", "2", "3", "5"]) if on("customfield_10036") else None
        v["customfield_10037"] = f"{r.choice(USERS)[1].split()[0].lower()}@example.com" \
            if on("customfield_10037") else None
        return v

    def _plant_issue_defects(self, issues: List[Dict[str, Any]]) -> None:
        """Overwrite chosen non-epic issues with known problems."""
        hosts = [i for i, issue in enumerate(issues) if issue["fields"]["issuetype"]["name"] != "Epic"]
        slot = iter(hosts[::max(1, len(hosts) // 12)])

        def take() -> Dict[str, Any]:
            return issues[next(slot)]

        it = take()
        long_para = " ".join(["The refund job retries until the provider confirms."] * 90)
        it["fields"]["description"] = adf.doc(*[adf.p(long_para)] + [adf.p(f"Step {i}.") for i in range(150)])
        self.plant("long_text", _n(it), "description", "preserved",
                   "One paragraph over 2000 characters and 151 blocks; must be split, nothing lost")

        it = take()
        it["fields"]["summary"] = "Fix डेटा export \U0001F680 for عربي users‍"
        self.plant("odd_characters", _n(it), "summary", "preserved",
                   "Hindi, Arabic (right to left), emoji and a zero-width joiner")

        it = take()
        it["fields"]["description"] = adf.doc(
            adf.p("Rollout notes for ", adf.mention("u-dana", "Dana Levi"), " status ", adf.status("AT RISK", "red")),
            adf.panel("warning", "Do not deploy on Fridays."),
            adf.expand("Details", "Hidden details about the rollback plan."),
        )
        self.plant("unsupported_nodes", _n(it), "description", "changed",
                   "Mention, status lozenge, panel and expand have no exact Notion match")

        it = take()
        it["fields"]["description"] = adf.doc(adf.bullets(("Level 1", [("Level 2", [("Level 3", ["Level 4"])])])))
        self.plant("deep_nesting", _n(it), "description", "preserved",
                   "List nested 4 levels; Notion accepts 2 per request, rest written in follow-up calls")

        it = take()
        it["fields"]["description"] = adf.doc(adf.table([["Region", "Owner"], ["EU", "Ben"], ["IN", "Asha"]]))
        self.plant("table", _n(it), "description", "preserved", "A 3x2 table with a header row")

        it = take()
        it["fields"]["issuelinks"].append({"type": {"name": "Relates", "inward": "relates to", "outward": "relates to"},
                                           "outwardIssue": {"key": "LEGACY-42"}})
        self.plant("external_link", _n(it), "issuelinks", "changed",
                   "Link to LEGACY-42, outside the project; kept as text, not a relation")

        it = take()
        it["fields"]["customfield_10036"] = "two"
        self.plant("non_numeric_value", _n(it), "customfield_10036", "preserved",
                   "Effort (days) is numbers stored as text except one 'two'; a Number mapping would lose it")

        it = take()
        it["fields"]["customfield_10031"] = "high "
        self.plant("inconsistent_option", _n(it), "customfield_10031", "changed",
                   "'high ' vs 'High': trimmed and case-folded into one Select option")

        it = take()
        it["fields"]["summary"] = "Q" * 300
        self.plant("long_title", _n(it), "summary", "preserved", "Summary of 300 characters")

        self._big_file_host = _n(take())

    def _attachments(self, issues: List[Dict[str, Any]], files_dir: Path) -> int:
        r = self.rng
        count = 0
        for issue in issues:
            n = _n(issue)
            want = 1 if n == self._big_file_host else (r.randint(1, 2) if r.random() < 0.25 else 0)
            for j in range(want):
                self._attachment_seq += 1
                aid = str(self._attachment_seq)
                if n == self._big_file_host:
                    size, name, mime = int(self.big_file_mb * 1024 * 1024), "full-db-dump.zip", "application/zip"
                else:
                    size = r.randint(1024, 20 * 1024)
                    name, mime = r.choice([("screenshot.png", "image/png"), ("trace.log", "text/plain"),
                                           ("spec.pdf", "application/pdf")])
                _write_bytes(files_dir / aid, size, seed=self.seed * 100003 + int(aid))
                issue["fields"]["attachment"].append({
                    "id": aid, "filename": name, "size": size, "mimeType": mime,
                    "created": issue["fields"]["created"], "author": issue["fields"]["reporter"],
                })
                count += 1
        self.plant("big_file", self._big_file_host, "attachment", "preserved",
                   f"Attachment of {self.big_file_mb} MB, above Notion's 20 MB single-request limit; "
                   "must be sent in parts")
        return count


def _n(issue: Dict[str, Any]) -> int:
    return int(issue["key"].rsplit("-", 1)[1])


def _write_bytes(path: Path, size: int, seed: int) -> None:
    """Deterministic bytes, written in chunks so big files stay cheap."""
    block = random.Random(seed).randbytes(min(size, 64 * 1024)) if size else b""
    with path.open("wb") as fh:
        left = size
        while left > 0:
            part = block[:left]
            fh.write(part)
            left -= len(part)
