import { Fragment, useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { ArrowRight, CheckCheck, ChevronDown, ChevronRight, Download, Search, ShieldCheck, Sparkles } from "lucide-react";
import { api, LedgerRow, m } from "../api";
import { useApp } from "../App";
import { useData, useRemembered } from "../hooks";
import type { StepProps } from "../pages/MigrationPage";
import { Equation } from "../components/Equation";
import { JobPanel } from "../components/JobPanel";
import { Button, Notice, Segmented, Severity, SkeletonRows, StatusBadge, TYPE_LABEL, when } from "../components/ui";

interface LedgerResp { rows: LedgerRow[]; total: number; views: Record<string, number>; decisions: Record<string, string> }
interface ReportResp { summary: any | null }
type View = "attention" | "open" | "expected" | "changes" | "all";

const VERDICT: Record<string, [string, string]> = {
  same: ["Meaning kept", "preserved"], different: ["Meaning changed", "lost"], unsure: ["AI unsure", "changed"], unchecked: ["Not checked by AI", ""],
};

export default function VerifyStep({ mig, reload, job, running, start }: StepProps) {
  const { env } = useApp();
  const [ai, setAi] = useState<"off" | "openai" | "openrouter">("off");
  const [model, setModel] = useState("");
  const defaults = env?.ai;
  useEffect(() => {  // start from the defaults in .env; the person can still change them here
    if (defaults && defaults.provider !== "off") { setAi(defaults.provider); setModel(defaults.model); }
  }, [defaults?.provider, defaults?.model]);  // eslint-disable-line react-hooks/exhaustive-deps
  const [view, setView] = useState<View>("attention");
  const [status, setStatus] = useState("");
  const [type, setType] = useState("");
  const [severity, setSeverity] = useState("");
  const [q, setQ] = useState("");
  const [qDebounced, setQDebounced] = useState("");
  const [limit, setLimit] = useState(100);
  const [open, setOpen] = useState<string | null>(null);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [decision, setDecision] = useState("accepted");
  const [note, setNote] = useState("");
  const [by, setBy] = useRemembered("migrateos.reviewer");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ kind: "ok" | "error"; text: string } | null>(null);

  useEffect(() => { const t = window.setTimeout(() => setQDebounced(q), 250); return () => window.clearTimeout(t); }, [q]);
  useEffect(() => { setLimit(100); setSelected(new Set()); }, [view, status, type, severity, qDebounced]);

  const params = new URLSearchParams({ view, limit: String(limit) });
  if (status) params.set("status", status);
  if (type) params.set("type", type);
  if (severity) params.set("severity", severity);
  if (qDebounced) params.set("q", qDebounced);
  const hasLedger = mig.counts.ledger > 0;
  const ledger = useData<LedgerResp>(hasLedger ? `${m(mig.id)}/ledger?${params}` : null);
  const report = useData<ReportResp>(hasLedger ? `${m(mig.id)}/report` : null);
  const { reload: reloadLedger } = ledger;
  const { reload: reloadReport } = report;
  useEffect(() => {
    if (job?.kind === "verify" && job.state === "done") { reloadLedger(); reloadReport(); }
  }, [job?.state, job?.kind, reloadLedger, reloadReport]);

  const rows = ledger.data?.rows ?? [];
  const rowKey = (r: LedgerRow) => `${r.issue_key}\u0000${r.field_id}`;
  const allSelected = rows.length > 0 && rows.every((r) => selected.has(rowKey(r)));
  const s = report.data?.summary;
  const canRun = mig.counts.pages > 0;

  const views = useMemo(() => {
    const v = ledger.data?.views ?? {};
    return [
      { value: "attention" as View, label: "Needs attention", count: v.attention },
      { value: "open" as View, label: "Open decisions", count: v.open },
      { value: "expected" as View, label: "Predicted by rules", count: v.expected },
      { value: "changes" as View, label: "All findings", count: v.changes },
      { value: "all" as View, label: "Everything", count: v.all },
    ];
  }, [ledger.data]);

  function toggle(r: LedgerRow) {
    const k = rowKey(r);
    setSelected((x) => { const n = new Set(x); n.has(k) ? n.delete(k) : n.add(k); return n; });
  }

  async function apply() {
    if (!by.trim()) { setMsg({ kind: "error", text: "Add your name so the decision is attributed." }); return; }
    setBusy(true); setMsg(null);
    try {
      const items = [...selected].map((k) => k.split("\u0000"));
      const r = await api.post<{ decided: number }>(`${m(mig.id)}/ledger/decide`, { items, decision, note, by });
      setMsg({ kind: "ok", text: `Recorded a decision on ${r.decided} findings.` });
      setSelected(new Set()); setNote("");
      ledger.reload(); report.reload(); reload();
    } catch (e) { setMsg({ kind: "error", text: (e as Error).message }); } finally { setBusy(false); }
  }

  async function acceptExpected() {
    if (!by.trim()) { setMsg({ kind: "error", text: "Add your name first (in the box on the right) so the decision is attributed." }); return; }
    setBusy(true); setMsg(null);
    try {
      const r = await api.post<{ decided: number }>(`${m(mig.id)}/ledger/accept-expected`, { by, max_severity: "low" });
      setMsg({ kind: "ok", text: `Accepted ${r.decided} low-severity findings that approved rules predicted. Changed text the AI did not confirm stays open.` });
      ledger.reload(); report.reload(); reload();
    } catch (e) { setMsg({ kind: "error", text: (e as Error).message }); } finally { setBusy(false); }
  }

  if (!canRun && !hasLedger) return <div className="panel empty"><h2>Write to Notion first</h2><p>Verification reads Notion back and compares it with the Jira snapshot.</p><Link className="btn" to="../run">Go to Write</Link></div>;

  return (
    <div className="stack-lg">
      <div className="row-between" style={{ alignItems: "flex-start" }}>
        <div style={{ maxWidth: "68ch" }}>
          <h2>Verify</h2>
          <p className="lede" style={{ marginTop: 4 }}>
            Reads everything back from Notion and checks it against Jira, never against what was sent. Every item gets one
            status, and a failed read is never counted as lost. Only changed page text goes to AI, which suggests whether
            the meaning survived; it never sets a status.
          </p>
        </div>
      </div>

      <section className="panel panel-pad row-between">
        <div className="row">
          <span className="label">AI meaning check</span>
          <Segmented label="AI provider" value={ai} onChange={setAi}
            options={[{ value: "off", label: "Off" }, { value: "openai", label: "OpenAI" }, { value: "openrouter", label: "OpenRouter" }]} />
          {ai !== "off" && <input className="input input-sm mono" style={{ width: 220 }} placeholder="model id" aria-label="Model" value={model} onChange={(e) => setModel(e.target.value)} />}
        </div>
        <Button variant={hasLedger ? "secondary" : "primary"} icon={<ShieldCheck size={15} />} disabled={running || !canRun || (ai !== "off" && !model)}
          onClick={() => start("verify", { ai, model })}>{hasLedger ? "Verify again" : "Verify now"}</Button>
      </section>

      <JobPanel job={job} kinds={["verify"]} />

      {hasLedger && !s && <SkeletonRows />}
      {s && (
        <section className="panel">
          <div className="panel-head">
            <h3>Every item in Jira, accounted for</h3>
            {s.criteria.find((c: any) => c.name === "Totals add up")?.passed
              ? <span className="badge preserved">Totals add up</span>
              : <span className="badge lost">Totals do not add up</span>}
          </div>
          <div className="panel-pad"><Equation totals={s.totals} /></div>
          <div className="facts">
            <span><b style={s.unexpected ? { color: "var(--lost)" } : undefined}>{s.unexpected}</b> not predicted by any approved rule</span>
            <span><b>{s.open}</b> flagged and waiting for a decision</span>
            <span><b>{s.decided}</b> decisions recorded</span>
            <span><b>{s.entries.toLocaleString()}</b> ledger entries</span>
          </div>
        </section>
      )}

      {hasLedger && (
        <section className="stack">
          <div className="row-between">
            <Segmented label="Ledger view" value={view} onChange={setView} options={views} />
            <a className="btn btn-sm" href={`${m(mig.id)}/ledger.csv`}><Download size={14} aria-hidden />Export CSV</a>
          </div>
          <div className="row">
            <div className="row" style={{ position: "relative" }}>
              <Search size={14} style={{ position: "absolute", left: 9, color: "var(--text-3)" }} aria-hidden />
              <input className="input input-sm" style={{ paddingLeft: 28, width: 240 }} placeholder="Issue, field or reason" aria-label="Search the ledger"
                value={q} onChange={(e) => setQ(e.target.value)} />
            </div>
            <select className="select select-sm" aria-label="Status" value={status} onChange={(e) => setStatus(e.target.value)}>
              <option value="">Any status</option><option value="changed">Changed</option><option value="lost">Lost</option>
              <option value="unverified">Could not verify</option><option value="preserved">Preserved</option>
            </select>
            <select className="select select-sm" aria-label="Item type" value={type} onChange={(e) => setType(e.target.value)}>
              <option value="">Any item</option>
              {Object.entries(TYPE_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
            </select>
            <select className="select select-sm" aria-label="Severity" value={severity} onChange={(e) => setSeverity(e.target.value)}>
              <option value="">Any severity</option><option value="critical">Critical</option><option value="high">High</option>
              <option value="medium">Medium</option><option value="low">Low</option>
            </select>
            <span className="grow" />
            <input className="input input-sm" style={{ width: 170 }} placeholder="Your name" aria-label="Your name, for decisions" value={by} onChange={(e) => setBy(e.target.value)} />
            <Button size="sm" icon={<CheckCheck size={14} />} loading={busy && selected.size === 0} onClick={acceptExpected}>Accept predicted, low severity</Button>
          </div>
          {msg && <Notice kind={msg.kind}>{msg.text}</Notice>}

          <div className="panel table-wrap" style={{ maxHeight: "70vh" }}>
            {ledger.error && <div className="panel-pad"><Notice kind="error">{ledger.error}</Notice></div>}
            {rows.length === 0 && !ledger.loading && (
              <div className="empty">
                <h3>{view === "open" ? "No open decisions" : view === "attention" ? "Nothing needs attention" : "No entries match"}</h3>
                <p>{view === "attention" || view === "open" ? "Every finding was predicted by an approved rule or already has a decision. Check Sign off to see whether the report can be signed." : "Try another view or clear the filters."}</p>
              </div>
            )}
            {rows.length > 0 && (
              <table className="data">
                <thead><tr>
                  <th style={{ width: 34 }}><input type="checkbox" aria-label="Select all shown" checked={allSelected}
                    onChange={() => setSelected(allSelected ? new Set() : new Set(rows.filter((r) => r.status !== "preserved").map(rowKey)))} /></th>
                  <th style={{ width: 24 }} /><th>Issue</th><th>Item</th><th>Status</th><th>Severity</th><th>Why</th><th>Decision</th>
                </tr></thead>
                <tbody>
                  {rows.map((r) => {
                    const k = rowKey(r);
                    const isOpen = open === k;
                    const v = r.meaning_verdict ? VERDICT[r.meaning_verdict.verdict] : null;
                    return (
                      <Fragment key={k}>
                        <tr className={`clickable${selected.has(k) ? " selected" : ""}${isOpen ? " expanded" : ""}`} onClick={() => setOpen(isOpen ? null : k)}>
                          <td onClick={(e) => e.stopPropagation()}>
                            <input type="checkbox" aria-label={`Select ${r.issue_key} ${r.field_id}`} disabled={r.status === "preserved"}
                              checked={selected.has(k)} onChange={() => toggle(r)} />
                          </td>
                          <td>{isOpen ? <ChevronDown size={14} aria-hidden /> : <ChevronRight size={14} aria-hidden />}</td>
                          <td className="key">{r.issue_key}</td>
                          <td><div>{TYPE_LABEL[r.item_type] ?? r.item_type}</div><div className="key faint">{r.field_id}</div></td>
                          <td><StatusBadge status={r.status} /></td>
                          <td><Severity value={r.status === "preserved" ? null : r.severity} /></td>
                          <td>
                            <div className="clip">{r.reason || <span className="faint">—</span>}</div>
                            <div className="row" style={{ gap: 6, marginTop: 4 }}>
                              {r.status !== "preserved" && (r.expected ? <span className="badge outline">Predicted</span> : <span className="badge lost">Unexpected</span>)}
                              {v && <span className={`badge ${v[1]}`}><Sparkles size={11} aria-hidden />{v[0]}</span>}
                            </div>
                          </td>
                          <td>{r.decision ? <span className="badge accent">{ledger.data?.decisions[r.decision.decision] ?? r.decision.decision}</span>
                            : r.needs_review ? <span className="badge changed">Open</span> : <span className="faint">—</span>}</td>
                        </tr>
                        {isOpen && (
                          <tr className="detail-row"><td colSpan={8}>
                            <div className="detail-grid">
                              <div><div className="label">In Jira</div><div>{r.source_summary || <span className="faint">(empty)</span>}</div></div>
                              <div><div className="label">In Notion</div><div>{r.notion_summary || <span className="faint">(empty)</span>}</div></div>
                              <div style={{ gridColumn: "1 / -1" }}><div className="label">Reason</div><div>{r.reason || "—"}</div></div>
                              {r.meaning_verdict && (
                                <div style={{ gridColumn: "1 / -1" }}>
                                  <div className="label">AI meaning check ({r.meaning_verdict.source})</div>
                                  <div>{r.meaning_verdict.reason}</div>
                                  {r.meaning_verdict.quote_jira && <div className="muted" style={{ marginTop: 4 }}>Jira: “{r.meaning_verdict.quote_jira}” · Notion: “{r.meaning_verdict.quote_notion}”</div>}
                                </div>
                              )}
                              {r.decision && (
                                <div style={{ gridColumn: "1 / -1" }}><div className="label">Decision</div>
                                  <div>{ledger.data?.decisions[r.decision.decision]} by {r.decision.by} on {when(r.decision.at)}{r.decision.note ? `: ${r.decision.note}` : ""}</div></div>
                              )}
                            </div>
                          </td></tr>
                        )}
                      </Fragment>
                    );
                  })}
                </tbody>
              </table>
            )}
          </div>
          {ledger.data && rows.length < ledger.data.total && (
            <div className="row"><Button size="sm" onClick={() => setLimit((l) => l + 200)}>Show more</Button>
              <span className="hint">Showing {rows.length} of {ledger.data.total.toLocaleString()}</span></div>
          )}
          {selected.size > 0 && (
            <div className="decision-bar" role="region" aria-label="Record a decision">
              <b className="num">{selected.size} selected</b>
              <select className="select select-sm" aria-label="Decision" value={decision} onChange={(e) => setDecision(e.target.value)}>
                {Object.entries(ledger.data?.decisions ?? {}).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
              </select>
              <input className="input input-sm grow" placeholder="Note (optional): why, or who will do it" aria-label="Note" value={note} onChange={(e) => setNote(e.target.value)} />
              <Button size="sm" variant="primary" loading={busy} onClick={apply}>Record decision</Button>
              <Button size="sm" variant="ghost" onClick={() => setSelected(new Set())}>Clear</Button>
            </div>
          )}
          {s && <div><Link to="../signoff" className="btn btn-primary">Next: sign off <ArrowRight size={15} aria-hidden /></Link></div>}
        </section>
      )}
    </div>
  );
}
