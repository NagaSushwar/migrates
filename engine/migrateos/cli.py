"""Command line for the engine (the web app will call the same functions).

    python -m migrateos synth   --out data/synth
    python -m migrateos extract --migration demo --source data/synth
    python -m migrateos profile --migration demo
    python -m migrateos plan    --migration demo --ai off
    python -m migrateos plan    --migration demo --ai openrouter --model <model id>
    python -m migrateos verify  --migration demo --expect data/synth/defects.json
    python -m migrateos ledger  --migration demo --csv ledger.csv
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

import os

from .ai.llm import make_llm
from .extract import run_extract
from .load import Loader, RunPaused, reset_failed
from .notion.client import NotionClient
from .plan import approve_plan, build_plan, load_plan
from .people import match_people, set_match
from .profile import run_profile
from .jira import JiraError, JiraSource
from .sources import LocalJsonSource, open_source
from .verify import Verifier, VerifyError, check_expectations
from .store import Store
from .synth.generator import Generator


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="migrateos")
    ap.add_argument("--data", default="data", help="folder for the database and file store")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("synth", help="generate a synthetic Jira project with planted defects")
    s.add_argument("--out", default="data/synth")
    s.add_argument("--issues", type=int, default=60)
    s.add_argument("--seed", type=int, default=7)
    s.add_argument("--big-file-mb", type=float, default=25.0)

    e = sub.add_parser("extract", help="scan a source into the snapshot")
    e.add_argument("--migration", required=True)
    e.add_argument("--source", help="folder made by `synth`")
    e.add_argument("--jira", metavar="URL", help="Jira site, e.g. https://yours.atlassian.net")
    e.add_argument("--project", help="Jira project key")
    e.add_argument("--flavor", choices=["cloud", "dc"], default="cloud",
                   help="cloud (JIRA_EMAIL + JIRA_API_TOKEN) or dc = Data Center/Server (JIRA_PAT or anonymous)")

    p = sub.add_parser("profile", help="build field cards from the snapshot")
    p.add_argument("--migration", required=True)

    pl = sub.add_parser("plan", help="draft the field plan")
    pl.add_argument("--migration", required=True)
    add_ai(pl)

    ap_ = sub.add_parser("approve", help="approve the latest draft plan as it stands")
    ap_.add_argument("--migration", required=True)
    ap_.add_argument("--set", action="append", default=[], metavar="FIELD_ID=TYPE:NAME",
                     help="override one field, e.g. customfield_10032=select:Environment")

    r = sub.add_parser("run", help="write to Notion (token read from NOTION_TOKEN)")
    r.add_argument("--migration", required=True)
    r.add_argument("--parent", required=True, help="id of the Notion page shared with the integration")
    r.add_argument("--test", type=int, metavar="N", help="only the first N issues")
    r.add_argument("--per-minute", type=int, default=150, help="request pace; keep under your plan's limit")

    pe = sub.add_parser("people", help="match Jira users to Notion members (token read from NOTION_TOKEN)")
    pe.add_argument("--migration", required=True)
    pe.add_argument("--set", action="append", default=[], metavar="ACCOUNT_ID=NOTION_USER_ID",
                    help="confirm or change one match; use =none to keep that person as text")

    rf = sub.add_parser("retry-failed", help="let refused items be tried again on the next run")
    rf.add_argument("--migration", required=True)

    v = sub.add_parser("verify", help="read Notion back and fill the Loss Ledger (read-only)")
    v.add_argument("--migration", required=True)
    add_ai(v)
    v.add_argument("--expect", metavar="DEFECTS_JSON", help="answer key from `synth`; checks the ledger against it")

    lg = sub.add_parser("ledger", help="show or export the Loss Ledger")
    lg.add_argument("--migration", required=True)
    lg.add_argument("--all", action="store_true", help="include preserved items")
    lg.add_argument("--csv", metavar="PATH", help="write every entry to a CSV file")

    a = ap.parse_args(argv)
    data = Path(a.data)

    if a.cmd == "synth":
        counts = Generator(issues=a.issues, seed=a.seed, big_file_mb=a.big_file_mb).write(Path(a.out))
        print(f"Wrote {counts['issues']} issues, {counts['fields']} fields, {counts['files']} files, "
              f"{counts['defects']} planted defects to {a.out}")
        return 0

    data.mkdir(parents=True, exist_ok=True)
    store = Store(data / "migrateos.db")
    try:
        if a.cmd == "extract":
            if a.jira:
                if not a.project:
                    raise ValueError("--jira needs --project")
                src = JiraSource(a.jira, a.project, a.flavor)
                info = src.check()
                print(f"Connected to {info['name']} ({info['key']})")
            elif a.source:
                src = LocalJsonSource(a.source)
            else:
                existing = store.migration(a.migration)  # rescan the same source
                src = open_source(existing["source_kind"], existing["source_ref"])
            store.create_migration(a.migration, a.migration, src.kind, src.ref)
            r = run_extract(store, a.migration, src, data / "files")
            print(f"Scanned {r.issues} issues ({r.new} new, {r.changed} changed, {r.unchanged} unchanged, "
                  f"{len(r.removed)} removed), {r.fields} fields, files {r.files_stored} stored / "
                  f"{r.files_reused} already stored")
            if r.hidden_referenced:
                print(f"Warning: {len(r.hidden_referenced)} issues of this project are referenced but not visible to "
                      "this account (hidden or deleted); links to them are kept as text:")
                for k, refs in r.hidden_referenced.items():
                    print(f"  {k} <- {', '.join(refs)}")
            if r.missing_keys:
                print(f"Note: {len(r.missing_keys)} issue numbers are missing (deleted, moved, or hidden): "
                      + ", ".join(r.missing_keys[:20]) + ("…" if len(r.missing_keys) > 20 else ""))
        elif a.cmd == "profile":
            store.migration(a.migration)
            cards = run_profile(store, a.migration)
            for c in cards:
                print(f"{c['name']:<18} {c['filled']:>3}/{c['total']:<3} " + " ".join(c["notes"][1:3]))
        elif a.cmd == "plan":
            store.migration(a.migration)
            plan = build_plan(store, a.migration, llm=make_llm(a.ai, a.model))
            warn_ai([err for e in plan["entries"] for err in e.get("errors", [])])
            print(f"Draft plan version {plan['version']}:")
            for e in plan["entries"]:
                flag = "REVIEW" if e["needs_review"] else "      "
                print(f"  {flag} {e['jira_name']:<18} -> {str(e['notion_type']):<14} "
                      f"{str(e['notion_name'] or ''):<16} [{e['decided_by']}] {e['reason']}")
        elif a.cmd == "approve":
            edits = {}
            for item in a.set:
                fid, _, rest = item.partition("=")
                kind, _, name = rest.partition(":")
                edits[fid] = {"notion_type": kind, "notion_name": name}
            plan = approve_plan(store, a.migration, load_plan(store, a.migration)["version"], edits)
            print(f"Approved plan version {plan['version']} ({len(edits)} edits saved as examples)")
        elif a.cmd == "run":
            token = os.environ.get("NOTION_TOKEN")
            if not token:
                raise RuntimeError("Set NOTION_TOKEN to your integration token first")
            loader = Loader(store, a.migration, NotionClient(token, per_minute=a.per_minute),
                            data / "files", a.parent)
            try:
                res = loader.run(limit=a.test)
            except RunPaused as e:
                print(f"Paused, needs you: {e}", file=sys.stderr)
                return 2
            print(f"Pages: {res.pages_created} created, {res.pages_updated} updated, {res.pages_skipped} unchanged;"
                  f" {res.chunks} body chunks, {res.bodies_rewritten} page texts replaced, {res.relations} relation"
                  f" sets, {res.comments} comments added / {res.comments_updated} updated / {res.comments_removed}"
                  f" removed, {res.files} files added / {res.files_removed} removed;"
                  f" {res.recovered} recovered after lost replies")
            for f in res.failed:
                print(f"  FAILED {f}")
        elif a.cmd == "verify":
            token = os.environ.get("NOTION_TOKEN")
            if not token:
                raise RuntimeError("Set NOTION_TOKEN to your integration token first")
            res = Verifier(store, a.migration, NotionClient(token), make_llm(a.ai, a.model),
                           files_root=data / "files").run()
            warn_ai([err for e in res.entries if e.verdict for err in e.verdict.get("errors", [])])
            print_verify(res)
            code = 0 if res.totals_ok else 1
            if a.expect:
                problems = check_expectations(store, a.migration, json.loads(Path(a.expect).read_text()))
                print("Answer key: " + ("every planted defect has the expected status" if not problems else
                                        f"{len(problems)} mismatches"))
                for line in problems:
                    print(f"  {line}")
                code = code or int(bool(problems))
            return code
        elif a.cmd == "ledger":
            store.migration(a.migration)
            rows = store.all("SELECT * FROM ledger WHERE migration_id = ? ORDER BY needs_review DESC,"
                             " CASE severity WHEN 'critical' THEN 0 WHEN 'high' THEN 1 WHEN 'medium' THEN 2"
                             " ELSE 3 END, issue_key, field_id", a.migration)
            if a.csv:
                cols = ["issue_key", "field_id", "item_type", "status", "severity", "expected", "needs_review",
                        "source_summary", "notion_summary", "reason", "meaning_verdict", "user_review", "verified_at"]
                with open(a.csv, "w", newline="", encoding="utf-8") as fh:
                    w = csv.writer(fh)
                    w.writerow(cols)
                    w.writerows([[r[c] for c in cols] for r in rows])
                print(f"Wrote {len(rows)} entries to {a.csv}")
            for r in rows:
                if a.all or r["status"] != "preserved":
                    flag = "REVIEW" if r["needs_review"] else "      "
                    print(f"{flag} {r['issue_key']:<9} {r['field_id']:<20} {r['status']:<10} "
                          f"{r['severity'] or '':<8} {'expected' if r['expected'] else 'UNEXPECTED':<10} {r['reason']}")
        elif a.cmd == "people":
            if a.set:
                for item in a.set:
                    aid, _, nid = item.partition("=")
                    set_match(store, a.migration, aid, None if nid in ("", "none") else nid)
                print(f"Saved {len(a.set)} decisions; they are used on the next run")
            else:
                token = os.environ.get("NOTION_TOKEN")
                if not token:
                    raise RuntimeError("Set NOTION_TOKEN to your integration token first")
                r = match_people(store, a.migration, NotionClient(token))
                print(f"{r.by_email} matched by email, {r.suggested} suggested by name (confirm with --set),"
                      f" {r.unmatched} kept as text, {r.kept} decided earlier")
            for row in store.all("SELECT * FROM people_map WHERE migration_id = ? ORDER BY method, jira_name",
                                 a.migration):
                used = row["notion_user_id"] and (row["method"] == "email" or row["confirmed"])
                state = "USED " if used else ("CONFIRM" if row["method"] == "name" else "text ")
                print(f"  {state} {row['jira_name']:<22} {row['jira_account_id']:<14} -> "
                      f"{row['notion_name'] or '-':<22} {row['notion_user_id'] or ''} [{row['method']}]"
                      f" {row['issues']} issues")
        elif a.cmd == "retry-failed":
            print(f"{reset_failed(store, a.migration)} items will be retried on the next run")
        return 0
    except KeyboardInterrupt:
        print("Stopped. Run the same command again to resume.", file=sys.stderr)
        return 130
    except (VerifyError, JiraError) as err:
        print(f"Error: {err}", file=sys.stderr)
        return 1
    except (KeyError, FileNotFoundError, RuntimeError, ValueError) as err:
        print(f"Error: {err}", file=sys.stderr)
        return 1
    finally:
        store.close()


def warn_ai(errors) -> None:
    failed = [e for e in errors if e.startswith("AI call failed")]
    if failed:
        print(f"Warning: {len(failed)} AI calls failed, so safe defaults were used and the items are flagged "
              f"for review. First error: {failed[0]}", file=sys.stderr)


def add_ai(p: argparse.ArgumentParser) -> None:
    p.add_argument("--ai", choices=["off", "openai", "openrouter"], default="off",
                   help="'off' uses safe defaults and flags items for a person; keys come from "
                        "OPENAI_API_KEY / OPENROUTER_API_KEY")
    p.add_argument("--model", help="model name from your provider (or set MIGRATEOS_MODEL)")


def print_verify(res) -> None:
    print(f"{'item':<10} {'source':>7} {'preserved':>10} {'changed':>8} {'lost':>6} {'unverified':>11}")
    for kind, n in sorted(res.source_totals.items()):
        t = res.totals.get(kind, {})
        print(f"{kind:<10} {n:>7} {t.get('preserved', 0):>10} {t.get('changed', 0):>8} {t.get('lost', 0):>6}"
              f" {t.get('unverified', 0):>11}")
    print("Totals add up." if res.totals_ok else "TOTALS DO NOT ADD UP: the report cannot be signed.")
    review = sum(1 for e in res.entries if e.needs_review)
    print(f"{len(res.unexpected)} not predicted by any approved rule; {review} need a person to review.")
    for key, ids in res.duplicates.items():
        print(f"  Duplicate pages for {key}: {', '.join(ids)}")
    if res.added:
        print(f"  Pages in Notion with no Jira issue: {', '.join(res.added)}")


if __name__ == "__main__":
    sys.exit(main())
