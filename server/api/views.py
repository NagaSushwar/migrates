"""JSON API for the React app. Every number comes from the engine's store.

Errors return {"error": "<what went wrong and what to do>"} with a 4xx status.
"""
from __future__ import annotations

import csv
import io
import json
import mimetypes
import re
from functools import wraps
from pathlib import Path
from typing import Any, Callable, Dict

from django.conf import settings
from django.http import FileResponse, Http404, HttpRequest, HttpResponse, JsonResponse
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_http_methods

from migrateos import preflight as pre
from migrateos.control import page_url
from migrateos.jira import JiraError, JiraSource
from migrateos.load import reset_failed, reset_for_repair
from migrateos.people import set_match
from migrateos.plan import approve_plan, load_plan, OPTION_KEYS
from migrateos.profile import load_cards
from migrateos.report import (DECISIONS, accept_expected, decide, decision_of, render, report_state, sign,
                              summary)
from migrateos.sources import LocalJsonSource
from migrateos.synth.generator import Generator

from . import jobs, services

ID = re.compile(r"^[a-z0-9][a-z0-9-]{1,39}$")
EDITABLE_TYPES = ["rich_text", "number", "select", "multi_select", "date", "url", "email", "checkbox",
                  "people", "skip"]
FIXED_TYPES = {"title", "relation", "page_body", "page_comments", "page_files"}


class ApiError(Exception):
    def __init__(self, msg: str, status: int = 400):
        super().__init__(msg)
        self.status = status


def api(methods: list) -> Callable:
    def deco(fn: Callable) -> Callable:
        @require_http_methods(methods)
        @wraps(fn)
        def inner(request: HttpRequest, *a: Any, **kw: Any) -> HttpResponse:
            try:
                out = fn(request, *a, **kw)
                return out if isinstance(out, HttpResponse) else JsonResponse(out, safe=False)
            except ApiError as e:
                return JsonResponse({"error": str(e)}, status=e.status)
            except KeyError as e:
                return JsonResponse({"error": f"Not found: {e.args[0] if e.args else ''}"}, status=404)
            except (ValueError, JiraError, RuntimeError, FileNotFoundError) as e:
                return JsonResponse({"error": str(e)}, status=400)
        return inner
    return deco


def body(request: HttpRequest) -> Dict[str, Any]:
    try:
        return json.loads(request.body or b"{}")
    except ValueError:
        raise ApiError("Request body is not valid JSON")


# ---- environment and migrations -------------------------------------------------------------

@ensure_csrf_cookie
@api(["GET"])
def env(request):
    return {"secrets": services.secrets_status(), "data_dir": str(services.DATA), "ai": services.ai_defaults()}


def migration_summary(s, m) -> Dict[str, Any]:
    mid = m["id"]
    one = lambda sql: s.one(sql, mid)["n"]  # noqa: E731
    counts = {
        "issues": one("SELECT COUNT(*) AS n FROM snapshot_issues WHERE migration_id = ?"),
        "fields": one("SELECT COUNT(*) AS n FROM snapshot_fields WHERE migration_id = ?"),
        "files": one("SELECT COUNT(*) AS n FROM snapshot_files WHERE migration_id = ?"),
        "pages": one("SELECT COUNT(*) AS n FROM writes WHERE migration_id = ? AND item_kind = 'page'"
                     " AND state = 'done'"),
        "failed": one("SELECT COUNT(*) AS n FROM writes WHERE migration_id = ? AND state = 'failed'"),
        "ledger": one("SELECT COUNT(*) AS n FROM ledger WHERE migration_id = ?"),
        "people": one("SELECT COUNT(*) AS n FROM people_map WHERE migration_id = ?"),
        "repairs": one("SELECT COUNT(*) AS n FROM ledger WHERE migration_id = ? AND status != 'preserved'"
                       " AND user_review LIKE '%\"repair_planned\"%'"),
    }
    plans = s.all("SELECT version, status, created_at, approved_at FROM plans WHERE migration_id = ?"
                  " ORDER BY version DESC LIMIT 1", mid)
    source = {"kind": m["source_kind"]}
    if m["source_kind"] != "local-json":
        source.update(json.loads(m["source_ref"]))
    return {
        "id": mid, "name": m["name"], "state": m["state"], "source": source,
        "notion": m["notion_parent"], "plan_version": m["plan_version"],
        "latest_plan": dict(plans[0]) if plans else None, "counts": counts,
        "job": jobs.latest(s, mid), "report": report_state(s, mid),
        "last_run": _last_run(s, mid),
        "scan_findings": _findings(s, mid),
        "policy": s.policy(mid),
        "preflight": _preflight_brief(s, mid),
        "record_url": _page(s, mid, "control", "page"),
        "restricted_url": _page(s, mid, "restricted", "root"),
        "updated_at": m["updated_at"], "created_at": m["created_at"],
    }


def _page(s, mid, kind, key):
    row = s.one("SELECT notion_id FROM writes WHERE migration_id = ? AND item_kind = ? AND item_key = ? AND state = 'done'",
                mid, kind, key)
    if not row or not row["notion_id"]:
        return None
    m = s.migration(mid)
    return None if m["notion_parent"] == services.SIMULATED else page_url(row["notion_id"])


def _preflight_brief(s, mid):
    st = pre.status(s, mid)
    if not st.get("report"):
        return None
    return {"version": st["version"], "status": st["status"], "current": st["current"],
            "undecided": len(st["undecided"]), "ready": pre.ready_for_run(s, mid) is None}


def _findings(s, mid):
    row = s.one("SELECT findings_json FROM scan_findings WHERE migration_id = ?", mid)
    return json.loads(row["findings_json"]) if row else None


def _last_run(s, mid):
    row = s.one("SELECT * FROM jobs WHERE migration_id = ? AND kind = 'run' AND state = 'done' ORDER BY id DESC LIMIT 1", mid)
    return jobs.job_dict(row) if row else None


@api(["GET", "POST"])
def migrations(request):
    with services.store() as s:
        if request.method == "GET":
            rows = s.all("SELECT * FROM migrations ORDER BY updated_at DESC")
            return [migration_summary(s, m) for m in rows]
        b = body(request)
        mid = (b.get("id") or "").strip().lower()
        if not ID.match(mid):
            raise ApiError("Use 2-40 lowercase letters, digits or dashes for the migration id")
        if s.one("SELECT id FROM migrations WHERE id = ?", mid):
            raise ApiError(f"A migration called '{mid}' already exists")
        name = (b.get("name") or mid).strip()[:80]
        src = b.get("source") or {}
        kind = src.get("kind")
        if kind == "synthetic":
            out = services.synth_dir(mid)
            issues = max(20, min(int(src.get("issues") or 60), 500))
            Generator(key=(src.get("key") or "DEMO").upper()[:10], issues=issues,
                      big_file_mb=float(src.get("big_file_mb") or 25)).write(out)
            source = LocalJsonSource(out)
        elif kind in ("jira-cloud", "jira-dc"):
            source = JiraSource(src.get("url", ""), src.get("project", ""), "cloud" if kind == "jira-cloud" else "dc",
                                src.get("jql") or None)
            source.check()  # fail now, with a clear message, rather than in the first scan
        else:
            raise ApiError("Choose a source: synthetic, jira-cloud or jira-dc")
        notion = (b.get("notion") or services.SIMULATED).strip()
        if notion != services.SIMULATED and not re.match(r"^[0-9a-fA-F-]{32,36}$", notion):
            raise ApiError("The Notion parent must be a page id (32 hex characters) or 'simulated'")
        s.create_migration(mid, name, source.kind, source.ref)
        with s.tx() as c:
            c.execute("UPDATE migrations SET notion_parent = ? WHERE id = ?", (notion.replace("-", "") if
                                                                              notion != services.SIMULATED
                                                                              else notion, mid))
        return migration_summary(s, s.migration(mid))


@api(["GET"])
def migration(request, mid):
    with services.store() as s:
        return migration_summary(s, s.migration(mid))


@api(["POST"])
def check_jira(request):
    b = body(request)
    kind = b.get("kind")
    src = JiraSource(b.get("url", ""), b.get("project", ""), "cloud" if kind == "jira-cloud" else "dc")
    return src.check()


# ---- jobs ------------------------------------------------------------------------------------

@api(["POST"])
def start_job(request, mid):
    b = body(request)
    return jobs.start(mid, b.get("kind", ""), b.get("options") or {})


@api(["GET"])
def job_latest(request, mid):
    with services.store() as s:
        return jobs.latest(s, mid) or {}


@api(["POST"])
def job_stop(request, mid):
    return {"stopping": jobs.stop(mid)}


@api(["POST"])
def retry_failed(request, mid):
    with services.store() as s:
        return {"reset": reset_failed(s, mid)}


@api(["POST"])
def repair(request, mid):
    """Clear the delivery record of every item marked 'Repair planned', then start a run to resend them."""
    with services.store() as s:
        items = reset_for_repair(s, mid)
    if not items:
        raise ApiError("No items are marked 'Repair planned' in the ledger")
    job = jobs.start(mid, "run", {"workers": 1, "repair": len(items)})
    return {"items": items, "job": job}


@api(["GET"])
def failures(request, mid):
    with services.store() as s:
        return [dict(r) for r in s.all("SELECT item_kind, item_key, last_error, attempts, updated_at FROM writes"
                                       " WHERE migration_id = ? AND state = 'failed' ORDER BY item_key", mid)]


# ---- plan ------------------------------------------------------------------------------------

@api(["GET"])
def plan(request, mid):
    with services.store() as s:
        s.migration(mid)
        try:
            p = load_plan(s, mid)
        except (KeyError, RuntimeError, TypeError):
            return {"plan": None}
        cards = {c["field_id"]: c for c in load_cards(s, mid)}
        entries = []
        for e in p["entries"]:
            c = cards.get(e["field_id"], {})
            entries.append({**e, "editable": e["notion_type"] not in FIXED_TYPES,
                            "card": {k: c.get(k) for k in ("filled", "total", "distinct", "notes", "top_values",
                                                           "jira_custom_type", "jira_type")}})
        return {"plan": {"version": p["version"], "status": p["status"], "entries": entries,
                         "options": p["options"]}, "types": EDITABLE_TYPES}


@api(["POST"])
def plan_approve(request, mid):
    b = body(request)
    edits = {}
    for fid, e in (b.get("edits") or {}).items():
        if e.get("notion_type") not in EDITABLE_TYPES:
            raise ApiError(f"'{e.get('notion_type')}' is not a type you can choose")
        name = (e.get("notion_name") or "").strip()
        if e["notion_type"] != "skip" and not name:
            raise ApiError(f"Give {fid} a property name")
        edits[fid] = {"notion_type": e["notion_type"], "notion_name": name or None}
    options = b.get("options") or {}
    unknown = set(options) - OPTION_KEYS
    if unknown or not all(isinstance(v, bool) for v in options.values()):
        raise ApiError(f"Unknown or invalid plan options: {', '.join(sorted(unknown)) or 'values must be true/false'}")
    with services.store() as s:
        p = approve_plan(s, mid, int(b["version"]), edits, options)
        return {"version": p["version"], "edits": len(edits), "options": p["options"]}


# ---- people ----------------------------------------------------------------------------------

@api(["GET", "POST"])
def people(request, mid):
    with services.store() as s:
        if request.method == "POST":
            b = body(request)
            set_match(s, mid, b["account_id"], b.get("notion_user_id") or None)
        rows = s.all("SELECT * FROM people_map WHERE migration_id = ? ORDER BY issues DESC, jira_name", mid)
        out = []
        for r in rows:
            d = dict(r)
            d["used"] = bool(r["notion_user_id"] and (r["method"] == "email" or r["confirmed"]))
            out.append(d)
        members = []
        m = s.migration(mid)
        if m["notion_parent"] == services.SIMULATED:
            members = [{"id": u["id"], "name": u["name"], "email": u["person"]["email"]}
                       for u in services.SIM_MEMBERS if u["type"] == "person"]
        return {"people": out, "members": members}


# ---- ledger, decisions, reports ------------------------------------------------------------------

LEDGER_FILTERS = {"status": "status", "severity": "severity", "type": "item_type"}


@api(["GET"])
def ledger(request, mid):
    q = request.GET
    where, args = ["migration_id = ?"], [mid]
    for param, col in LEDGER_FILTERS.items():
        if q.get(param):
            vals = q.get(param).split(",")
            where.append(f"{col} IN ({','.join('?' * len(vals))})")
            args += vals
    view = q.get("view", "attention")
    if view == "attention":
        where.append("status != 'preserved' AND (needs_review = 1 OR expected = 0)")
    elif view == "open":
        where.append("needs_review = 1 AND user_review IS NULL")
    elif view == "expected":
        where.append("status != 'preserved' AND expected = 1")
    elif view == "changes":
        where.append("status != 'preserved'")
    if q.get("q"):
        where.append("(issue_key LIKE ? OR field_id LIKE ? OR reason LIKE ?)")
        args += [f"%{q['q']}%"] * 3
    limit = min(int(q.get("limit", 100)), 500)
    offset = int(q.get("offset", 0))
    sql = " AND ".join(where)
    order = ("ORDER BY needs_review DESC, CASE severity WHEN 'critical' THEN 0 WHEN 'high' THEN 1"
             " WHEN 'medium' THEN 2 WHEN 'low' THEN 3 ELSE 4 END, issue_key, field_id")
    with services.store() as s:
        s.migration(mid)
        total = s.one(f"SELECT COUNT(*) AS n FROM ledger WHERE {sql}", *args)["n"]
        rows = s.all(f"SELECT * FROM ledger WHERE {sql} {order} LIMIT ? OFFSET ?", *args, limit, offset)
        out = []
        for r in rows:
            d = dict(r)
            d["decision"] = decision_of(r)
            d["meaning_verdict"] = json.loads(r["meaning_verdict"]) if r["meaning_verdict"] else None
            d.pop("user_review")
            out.append(d)
        views = {}
        for name, cond in (("attention", "status != 'preserved' AND (needs_review = 1 OR expected = 0)"),
                           ("open", "needs_review = 1 AND user_review IS NULL"),
                           ("expected", "status != 'preserved' AND expected = 1"),
                           ("changes", "status != 'preserved'"), ("all", "1 = 1")):
            views[name] = s.one(f"SELECT COUNT(*) AS n FROM ledger WHERE migration_id = ? AND {cond}", mid)["n"]
        return {"rows": out, "total": total, "views": views, "decisions": DECISIONS}


@api(["POST"])
def ledger_decide(request, mid):
    b = body(request)
    items = [(i[0], i[1]) for i in b.get("items") or []]
    if not items:
        raise ApiError("Select at least one finding")
    with services.store() as s:
        return {"decided": decide(s, mid, items, b.get("decision", ""), b.get("by", ""), b.get("note", ""))}


@api(["POST"])
def ledger_accept_expected(request, mid):
    b = body(request)
    with services.store() as s:
        return {"decided": accept_expected(s, mid, b.get("by", ""), b.get("max_severity", "low"))}


@api(["GET"])
def report(request, mid):
    with services.store() as s:
        s.migration(mid)
        if not s.one("SELECT 1 AS x FROM ledger WHERE migration_id = ?", mid):
            return {"summary": None, "state": report_state(s, mid), "reports": []}
        reports = [dict(r) for r in s.all("SELECT version, signer, role, signed_at, ledger_hash FROM reports"
                                          " WHERE migration_id = ? ORDER BY version DESC", mid)]
        return {"summary": summary(s, mid), "state": report_state(s, mid), "reports": reports}


@api(["POST"])
def signoff(request, mid):
    b = body(request)
    with services.store() as s:
        return sign(s, mid, b.get("signer", ""), b.get("role", ""))


@api(["GET"])
def report_html(request, mid, version=None):
    with services.store() as s:
        if version is None:
            doc = render(s, mid)
        else:
            row = s.one("SELECT html FROM reports WHERE migration_id = ? AND version = ?", mid, int(version))
            if not row:
                raise KeyError(f"report version {version}")
            doc = row["html"]
    resp = HttpResponse(doc, content_type="text/html; charset=utf-8")
    resp["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'"  # report has no scripts
    if request.GET.get("download"):
        resp["Content-Disposition"] = f'attachment; filename="{mid}-signoff' + (f'-v{version}' if version else '') \
            + '.html"'
    return resp


@api(["GET"])
def ledger_csv(request, mid):
    cols = ["issue_key", "field_id", "item_type", "status", "severity", "expected", "needs_review",
            "source_summary", "notion_summary", "reason", "meaning_verdict", "user_review", "verified_at"]
    with services.store() as s:
        rows = s.all("SELECT * FROM ledger WHERE migration_id = ? ORDER BY issue_key, field_id", mid)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(cols)
    w.writerows([[r[c] for c in cols] for r in rows])
    resp = HttpResponse(buf.getvalue(), content_type="text/csv; charset=utf-8")
    resp["Content-Disposition"] = f'attachment; filename="{mid}-ledger.csv"'
    return resp


# ---- the built React app -------------------------------------------------------------------------

def spa(request, path=""):
    dist: Path = settings.WEB_DIST
    if path.startswith("api/"):
        raise Http404()
    target = (dist / path).resolve()
    if path and dist.resolve() in target.parents and target.is_file():
        return FileResponse(target.open("rb"), content_type=mimetypes.guess_type(str(target))[0])
    index = dist / "index.html"
    if not index.exists():
        return HttpResponse("The web app is not built yet. Run `npm run build` in web/, or use the Vite dev "
                            "server (./dev.sh, http://localhost:5180).", content_type="text/plain", status=503)
    return HttpResponse(index.read_bytes(), content_type="text/html; charset=utf-8")


# ---- pre-flight, decisions, data policy ---------------------------------------------------------

def _public(st: Dict[str, Any]) -> Dict[str, Any]:
    """The report for the screen: possible credentials appear only masked, never their values."""
    for f in (st.get("report") or {}).get("findings", []):
        for item in f.get("items", []):
            item.pop("value", None)
    return st


@api(["GET"])
def preflight(request, mid):
    with services.store() as s:
        s.migration(mid)
        return _public(pre.status(s, mid))


@api(["POST"])
def preflight_decide(request, mid):
    b = body(request)
    with services.store() as s:
        pre.decide(s, mid, b.get("finding_id", ""), b.get("choice", ""), b.get("by", ""), b.get("note", ""))
        return _public(pre.status(s, mid))


@api(["POST"])
def preflight_approve(request, mid):
    b = body(request)
    with services.store() as s:
        return _public(pre.approve(s, mid, int(b.get("version") or 0), b.get("by", "")))


@api(["POST"])
def policy(request, mid):
    b = body(request)
    with services.store() as s:
        s.migration(mid)
        s.set_policy(mid, b.get("policy", ""))
        return {"policy": s.policy(mid)}
