"""Decisions on ledger entries, go/no-go criteria, and the signed sign-off report.

Status describes facts (set by verify). A decision describes what people chose
(set here). They never overwrite each other, and decisions survive re-verifying.

A report can be signed only when every criterion passes. The signed report
stores a fingerprint of the exact ledger; if the ledger changes later, the
report shows as out of date and must be signed again.
"""
from __future__ import annotations

import html
import json
from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .plan import load_plan
from .store import Store, canonical_json, content_hash, now
from .transform import load_issues

DECISIONS = {
    "accepted": "Accepted as is",
    "repair_planned": "Repair planned",
    "repaired": "Repaired",
    "manual_task": "Manual task assigned",
}
STATUSES = ("preserved", "changed", "lost", "unverified")
ITEM_LABELS = {"page": "Pages", "property": "Properties", "body": "Page text", "relation": "Links",
               "comment": "Comments", "file": "Attachments", "calculated": "Calculated fields (not moved)",
               "history": "Issue history"}
ITEM_ORDER = list(ITEM_LABELS)
SEVERITIES = ("critical", "high", "medium", "low")


# ---- decisions ------------------------------------------------------------------------

def decide(store: Store, mid: str, items: Sequence[Tuple[str, str]], decision: str, by: str,
           note: str = "") -> int:
    if decision not in DECISIONS:
        raise ValueError(f"Decision must be one of: {', '.join(DECISIONS)}")
    if not by.strip():
        raise ValueError("Say who made the decision")
    value = json.dumps({"decision": decision, "note": note.strip(), "by": by.strip(), "at": now()})
    with store.tx() as c:
        n = 0
        for issue_key, field_id in items:
            n += c.execute("UPDATE ledger SET user_review = ? WHERE migration_id = ? AND issue_key = ?"
                           " AND field_id = ? AND status != 'preserved'", (value, mid, issue_key, field_id)).rowcount
    return n


def accept_expected(store: Store, mid: str, by: str, max_severity: str = "low") -> int:
    """Bulk-accept findings an approved rule predicted, up to a severity, that nobody has decided yet."""
    allowed = SEVERITIES[SEVERITIES.index(max_severity):]
    rows = store.all("SELECT issue_key, field_id, meaning_verdict FROM ledger WHERE migration_id = ?"
                     " AND status IN ('changed', 'lost') AND expected = 1 AND user_review IS NULL"
                     f" AND severity IN ({','.join('?' * len(allowed))})", mid, *allowed)
    # Changed text where the meaning check did not say "same" still needs a person to read it.
    keep = [(r["issue_key"], r["field_id"]) for r in rows
            if not r["meaning_verdict"] or json.loads(r["meaning_verdict"]).get("verdict") == "same"]
    return decide(store, mid, keep, "accepted", by, f"Bulk: expected and {max_severity} severity or lower")


def decision_of(row: Any) -> Optional[Dict[str, Any]]:
    v = row["user_review"]
    if not v:
        return None
    try:
        return json.loads(v)
    except ValueError:
        return {"decision": v, "note": "", "by": "", "at": ""}  # older plain-text value


# ---- criteria -----------------------------------------------------------------------------

@dataclass
class Criterion:
    name: str
    passed: bool
    detail: str


def ledger_rows(store: Store, mid: str) -> List[Any]:
    return store.all("SELECT * FROM ledger WHERE migration_id = ? ORDER BY issue_key, field_id", mid)


def ledger_hash(rows: List[Any]) -> str:
    cols = ("issue_key", "field_id", "item_type", "status", "severity", "expected", "reason", "user_review")
    return content_hash([[r[c] for c in cols] for r in rows])


def needs_decision(r: Any) -> bool:
    return bool(r["needs_review"]) and decision_of(r) is None


def criteria(store: Store, mid: str, rows: Optional[List[Any]] = None) -> List[Criterion]:
    from .verify import count_source_items
    rows = ledger_rows(store, mid) if rows is None else rows
    out: List[Criterion] = []
    if not rows:
        return [Criterion("Verification has run", False, "Run verify first")]
    verified_at = max(r["verified_at"] or "" for r in rows)
    scanned = store.one("SELECT MAX(scanned_at) AS t FROM snapshot_issues WHERE migration_id = ?", mid)["t"] or ""
    loaded = store.one("SELECT MAX(updated_at) AS t FROM writes WHERE migration_id = ? AND item_kind != 'workspace'",
                       mid)["t"] or ""
    current = verified_at >= scanned and verified_at >= loaded
    out.append(Criterion("Verification is current", current,
                         f"Verified {_time(verified_at)}" if current else
                         "Jira was rescanned or Notion written after the last verify; run verify again"))

    m = store.migration(mid)
    from .transform import effective_plan
    plan = effective_plan(load_plan(store, mid, m["plan_version"]))
    want = count_source_items(load_issues(store, mid), plan)
    have = Counter(r["item_type"] for r in rows)
    ok = dict(have) == want
    out.append(Criterion("Totals add up", ok, f"{sum(have.values())} ledger entries for {sum(want.values())} "
                         "source items" + ("" if ok else ": " + ", ".join(
                             f"{k} {have.get(k, 0)}/{n}" for k, n in sorted(want.items()) if have.get(k, 0) != n))))

    open_rows = [r for r in rows if needs_decision(r)]
    out.append(Criterion("Every flagged item has a decision", not open_rows,
                         "All decided" if not open_rows else
                         _n(len(open_rows), "flagged item has", "flagged items have") + " no decision"))

    pending = [r for r in rows if r["severity"] == "critical" and r["status"] != "preserved" and
               (decision_of(r) or {}).get("decision") == "repair_planned"]
    out.append(Criterion("No critical item is waiting for repair", not pending,
                         "None" if not pending else
                         _n(len(pending), "critical item is", "critical items are") + " marked 'repair planned'"))
    return out


def _n(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def _time(iso: str) -> str:
    """'2026-12-07T11:22:01+00:00' -> '2026-12-07 11:22 UTC' (all engine times are UTC)."""
    return iso[:16].replace("T", " ") + " UTC" if iso else ""


# ---- summary and report -----------------------------------------------------------------------

def summary(store: Store, mid: str) -> Dict[str, Any]:
    rows = ledger_rows(store, mid)
    totals: Dict[str, Dict[str, int]] = defaultdict(lambda: {s: 0 for s in STATUSES})
    sev: Counter = Counter()
    reasons: Counter = Counter()
    for r in rows:
        totals[r["item_type"]][r["status"]] += 1
        if r["status"] != "preserved":
            sev[r["severity"] or "none"] += 1
            if r["expected"]:
                reasons[(r["reason"] or "").split(";")[0].strip()] += 1
    crit = criteria(store, mid, rows)
    calls = store.all("SELECT model, COUNT(*) AS n, SUM(error IS NOT NULL) AS failed FROM ai_calls"
                      " WHERE migration_id = ? GROUP BY model", mid)
    return {
        "totals": dict(totals),
        "by_status": dict(Counter(r["status"] for r in rows)),
        "severity": dict(sev),
        "expected_reasons": reasons.most_common(12),
        "unexpected": sum(1 for r in rows if r["status"] != "preserved" and not r["expected"]),
        "open": sum(1 for r in rows if needs_decision(r)),
        "decided": sum(1 for r in rows if decision_of(r)),
        "criteria": [c.__dict__ for c in crit],
        "ready": all(c.passed for c in crit),
        "ledger_hash": ledger_hash(rows),
        "entries": len(rows),
        "ai": [{"model": c["model"] or "off", "calls": c["n"], "failed": c["failed"] or 0} for c in calls],
    }


def latest_report(store: Store, mid: str) -> Optional[Any]:
    return store.one("SELECT * FROM reports WHERE migration_id = ? ORDER BY version DESC LIMIT 1", mid)


def report_state(store: Store, mid: str) -> Dict[str, Any]:
    rep = latest_report(store, mid)
    if not rep:
        return {"signed": False}
    current = rep["ledger_hash"] == ledger_hash(ledger_rows(store, mid))
    return {"signed": True, "current": current, "version": rep["version"], "signer": rep["signer"],
            "role": rep["role"], "signed_at": rep["signed_at"]}


def sign(store: Store, mid: str, signer: str, role: str) -> Dict[str, Any]:
    if not signer.strip() or not role.strip():
        raise ValueError("Give the signer's name and role")
    s = summary(store, mid)
    if not s["ready"]:
        failed = [c["name"] + ": " + c["detail"] for c in s["criteria"] if not c["passed"]]
        raise ValueError("Cannot sign yet. " + " | ".join(failed))
    row = store.one("SELECT COALESCE(MAX(version), 0) AS v FROM reports WHERE migration_id = ?", mid)
    version = row["v"] + 1
    at = now()
    signature = {"signer": signer.strip(), "role": role.strip(), "signed_at": at, "version": version}
    doc = render(store, mid, s, signature)
    with store.tx() as c:
        c.execute("INSERT INTO reports (migration_id, version, ledger_hash, summary_json, signer, role, signed_at,"
                  " html) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                  (mid, version, s["ledger_hash"], canonical_json(s), signer.strip(), role.strip(), at, doc))
    store.set_state(mid, "signed")
    return signature


def render(store: Store, mid: str, s: Optional[Dict[str, Any]] = None,
           signature: Optional[Dict[str, Any]] = None) -> str:
    """Self-contained HTML (inline styles, no scripts), fit to print or attach."""
    s = s or summary(store, mid)
    m = store.migration(mid)
    rows = ledger_rows(store, mid)
    e = html.escape
    src = m["source_ref"]
    try:
        r = json.loads(src)
        src = f"{r['url']} · project {r['project']} ({'Jira Cloud' if r['flavor'] == 'cloud' else 'Jira Data Center'})"
    except (ValueError, KeyError, TypeError):
        src = "Synthetic Jira project (demo data)" if m["source_kind"] == "local-json" else m["source_kind"]

    def table(head: List[str], body: List[List[str]], cls: str = "") -> str:
        return (f'<table class="{cls}"><thead><tr>' + "".join(f"<th>{h}</th>" for h in head) + "</tr></thead><tbody>"
                + "".join("<tr>" + "".join(f"<td>{c}</td>" for c in row) + "</tr>" for row in body)
                + "</tbody></table>")

    totals_body = []
    for kind in sorted(s["totals"], key=lambda k: ITEM_ORDER.index(k) if k in ITEM_ORDER else 99):
        t = s["totals"][kind]
        totals_body.append([e(ITEM_LABELS.get(kind, kind)), *[str(t[x]) for x in STATUSES], str(sum(t.values()))])
    simulated = m["notion_parent"] == "simulated"
    dest = ("Simulated Notion: a local stand-in that applies Notion's limits. Nothing was written to a real "
            "Notion workspace." if simulated else f"Notion page {e(m['notion_parent'] or '(not set)')}")
    crit_body = [[("✓" if c["passed"] else "✗"), e(c["name"]), e(c["detail"])] for c in s["criteria"]]
    attention = [r for r in rows if r["status"] != "preserved" and (not r["expected"] or r["severity"] == "critical")]
    att_body = []
    for r in attention[:300]:
        d = decision_of(r)
        att_body.append([e(r["issue_key"]), e(r["field_id"]), e(r["status"]), e(r["severity"] or ""),
                         e(r["reason"] or ""),
                         e(f"{DECISIONS.get(d['decision'], d['decision'])} — {d['by']}" + (f": {d['note']}" if d['note'] else ""))
                         if d else "<em>none</em>"])
    reasons_body = [[e(reason or "(no reason)"), str(n)] for reason, n in s["expected_reasons"]]
    decided = [(r, decision_of(r)) for r in rows if decision_of(r) and r["status"] != "preserved"]
    dec_groups: Dict[Tuple[str, str, str], List[str]] = defaultdict(list)
    for r, d in decided:  # bulk decisions are shown once, with the items they covered
        dec_groups[(d["decision"], d["by"], d["note"])].append(f"{r['issue_key']} {r['field_id']}")
    dec_body = [[e(DECISIONS.get(k[0], k[0])), e(k[1]), e(k[2]), str(len(v)),
                 e(", ".join(v[:6]) + (f" and {len(v) - 6} more" if len(v) > 6 else ""))]
                for k, v in sorted(dec_groups.items(), key=lambda kv: -len(kv[1]))]
    ai_body = [[e(a["model"]), str(a["calls"]), str(a["failed"])] for a in s["ai"]] or [["off", "0", "0"]]

    hidden_note = ""
    f_row = store.one("SELECT findings_json FROM scan_findings WHERE migration_id = ?", mid)
    if f_row:
        fd = json.loads(f_row["findings_json"])
        if fd.get("missing_keys") or fd.get("hidden_referenced"):
            hidden_note = (f"<li>Issues the scanning account could not see: {len(fd.get('missing_keys', []))} issue numbers "
                           f"are missing (deleted, moved, or hidden)"
                           + (f", and {len(fd['hidden_referenced'])} of them are referenced by visible issues "
                              f"({e(', '.join(list(fd['hidden_referenced'])[:10]))}); links to those are kept as text"
                              if fd.get("hidden_referenced") else "")
                           + ". Scan with an account that can see them to include them.</li>")

    if signature:
        sig = (f'<div class="sig ok"><b>Signed</b> by {e(signature["signer"])} ({e(signature["role"])}) on '
               f'{e(_time(signature["signed_at"]))} · report version {signature["version"]}<br>'
               f'Ledger fingerprint <code>{s["ledger_hash"]}</code></div>')
    else:
        sig = ('<div class="sig">Not signed. ' + ("Ready to sign." if s["ready"] else "Not ready: see criteria.")
               + f'<br>Ledger fingerprint <code>{s["ledger_hash"]}</code></div>')

    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Sign-off report · {e(m['name'])}</title>
<style>
body{{font:14px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;color:#1f2328;max-width:980px;margin:32px auto;padding:0 20px;background:#fff}}
h1{{font-size:24px;margin:0 0 4px}} h2{{font-size:16px;margin:28px 0 8px;border-bottom:1px solid #d8dee4;padding-bottom:4px}}
.meta{{color:#59636e}} table{{border-collapse:collapse;width:100%;margin:8px 0}}
th,td{{text-align:left;padding:6px 8px;border-bottom:1px solid #eaeef2;vertical-align:top}} th{{background:#f6f8fa;font-weight:600}}
.num td:not(:first-child),.num th:not(:first-child){{text-align:right;font-variant-numeric:tabular-nums}}
.verdict{{padding:12px 16px;border-radius:8px;margin:16px 0;font-weight:600}}
.go{{background:#dafbe1;color:#116329}} .sim{{background:#fff8c5;color:#7d4e00}} .nogo{{background:#ffebe9;color:#a40e26}}
.sig{{border:1px dashed #8c959f;border-radius:8px;padding:12px 16px;margin-top:24px}} .sig.ok{{border-style:solid;border-color:#1a7f37}}
code{{font-size:12px;word-break:break-all}} .small{{font-size:12px;color:#59636e}}
@media print{{body{{margin:0}} .verdict,th{{-webkit-print-color-adjust:exact;print-color-adjust:exact}}}}
</style></head><body>
<h1>Migration sign-off report</h1>
<div class="meta">{e(m['name'])}<br><b>From:</b> {e(src)}<br><b>To:</b> {dest}<br>Plan version {m['plan_version']} · {s['entries']} ledger entries · generated {e(_time(now()))}</div>
{'<div class="verdict sim">This run used the simulated Notion. It proves the process on this data; run again with a Notion workspace as the destination to migrate for real.</div>' if simulated else ''}
<div class="verdict {'go' if s['ready'] else 'nogo'}">{'Ready to sign: every criterion passes.' if s['ready'] else 'Not ready to sign.'}</div>
<h2>Criteria</h2>{table(['', 'Criterion', 'Detail'], crit_body)}
<h2>Totals</h2>
<p class="small">Every source item has exactly one status. Preserved: equal after normalizing. Changed: present but different.
Lost: absent after a complete read. Unverified: the read failed or the API does not expose enough to compare.</p>
{table(['Item', 'Preserved', 'Changed', 'Lost', 'Unverified', 'Total'], totals_body, 'num')}
<p>{s['unexpected']} findings were not predicted by an approved rule. {s['decided']} findings have a decision; {s['open']} flagged findings are still open.</p>
<h2>Expected changes (predicted by approved rules)</h2>{table(['Reason', 'Count'], reasons_body, 'num')}
<h2>Findings needing attention</h2>
<p class="small">Unexpected findings and all critical ones{', first 300 shown' if len(attention) > 300 else ''}. The full ledger is exported separately as CSV.</p>
{table(['Issue', 'Field', 'Status', 'Severity', 'Reason', 'Decision'], att_body) if att_body else '<p>None.</p>'}
<h2>Decisions</h2>
{table(['Decision', 'By', 'Note', 'Items', 'Which'], dec_body) if dec_body else '<p>None yet.</p>'}
<h2>Use of AI</h2>
<p class="small">AI only suggests field types and whether changed text kept its meaning. Every status and count above comes from code.</p>
{table(['Model', 'Calls', 'Failed'], ai_body, 'num')}
<h2>Not covered by this report</h2>
<ul>{hidden_note}<li>Issue history (changelog) is not moved; it is listed as lost and expected.</li>
<li>Who can see each page in Notion is not checked: Notion's API does not expose page access.</li>
<li>Jira users without a confirmed Notion match are kept as text.</li></ul>
{sig}
</body></html>"""
