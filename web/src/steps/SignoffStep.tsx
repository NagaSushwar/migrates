import { FormEvent, useState } from "react";
import { Link } from "react-router-dom";
import { CheckCircle2, Download, ExternalLink, PenLine, XCircle } from "lucide-react";
import { api, m } from "../api";
import { useData, useRemembered } from "../hooks";
import type { StepProps } from "../pages/MigrationPage";
import { Button, Notice, SkeletonRows, when } from "../components/ui";

interface Resp {
  summary: { ready: boolean; criteria: { name: string; passed: boolean; detail: string }[]; ledger_hash: string; open: number } | null;
  state: { signed: boolean; current?: boolean; version?: number };
  reports: { version: number; signer: string; role: string; signed_at: string; ledger_hash: string }[];
}

export default function SignoffStep({ mig, reload, job, running, start }: StepProps) {
  const data = useData<Resp>(`${m(mig.id)}/report`);
  const [signer, setSigner] = useRemembered("migrateos.reviewer");
  const [role, setRole] = useRemembered("migrateos.role", "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [frameKey, setFrameKey] = useState(0);

  if (data.loading && !data.data) return <SkeletonRows rows={5} />;
  const s = data.data?.summary;
  if (!s) return <div className="panel empty"><h2>Verify first</h2><p>The report is built from the Loss Ledger.</p><Link className="btn" to="../verify">Go to Verify</Link></div>;
  const reports = data.data!.reports;
  const state = data.data!.state;

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true); setError(null);
    try {
      await api.post(`${m(mig.id)}/signoff`, { signer, role });
      await data.reload(); reload(); setFrameKey((k) => k + 1);
    } catch (err) { setError((err as Error).message); } finally { setBusy(false); }
  }

  return (
    <div className="stack-lg">
      <div style={{ maxWidth: "70ch" }}>
        <h2>Sign off</h2>
        <p className="lede" style={{ marginTop: 4 }}>
          The report can be signed only when every check passes. It records a fingerprint of the exact ledger it covers;
          if anything changes afterwards, it shows as out of date and must be signed again.
        </p>
      </div>
      <section className="panel panel-pad row-between">
        <div style={{ maxWidth: "70ch" }}>
          <b>Migration record in Notion</b>
          <div className="muted" style={{ fontSize: "var(--t-sm)" }}>Scope, pre-flight decisions, permissions, runs, the reconciliation
            equation and the sign-off, published as a page next to the migrated database, for everyone who works in Notion.</div>
          {mig.record_url && <a href={mig.record_url} target="_blank" rel="noreferrer" className="row" style={{ gap: 4, marginTop: 6 }}>Open the record <ExternalLink size={13} aria-hidden /></a>}
          {job?.kind === "publish" && job.state === "failed" && <div className="hint" style={{ color: "var(--lost)" }}>{job.error}</div>}
        </div>
        <Button loading={running && job?.kind === "publish"} disabled={running} onClick={() => start("publish")}>
          {mig.record_url ? "Publish again" : "Publish record"}</Button>
      </section>
      {state.signed && (state.current
        ? <Notice kind="ok"><b>Signed, version {state.version}.</b> The ledger has not changed since.</Notice>
        : <Notice kind="warn"><b>Version {state.version} is out of date.</b> The ledger changed after it was signed. Review the new findings and sign again.</Notice>)}

      <div className="split">
        <div className="stack">
          <section className="panel">
            <div className="panel-head"><h3>Checks</h3>{s.ready ? <span className="badge preserved">Ready to sign</span> : <span className="badge lost">Not ready</span>}</div>
            <ul className="criteria">
              {s.criteria.map((c) => (
                <li key={c.name}>
                  {c.passed ? <CheckCircle2 size={18} className="ok" aria-label="passed" /> : <XCircle size={18} className="no" aria-label="not passed" />}
                  <div><div style={{ fontWeight: 600 }}>{c.name}</div><div className="muted" style={{ fontSize: "var(--t-sm)" }}>{c.detail}</div>
                    {!c.passed && c.name.startsWith("Every flagged") && <Link to="../verify" style={{ fontSize: "var(--t-sm)" }}>Review open decisions</Link>}
                    {!c.passed && c.name.startsWith("Verification is current") && <Link to="../verify" style={{ fontSize: "var(--t-sm)" }}>Verify again</Link>}
                  </div>
                </li>
              ))}
            </ul>
          </section>

          <form className="panel panel-pad stack" onSubmit={submit}>
            <h3>Sign</h3>
            <div className="field"><label htmlFor="signer">Name</label>
              <input id="signer" className="input" value={signer} onChange={(e) => setSigner(e.target.value)} required /></div>
            <div className="field"><label htmlFor="role">Role</label>
              <input id="role" className="input" placeholder="e.g. Migration lead, IT director" value={role} onChange={(e) => setRole(e.target.value)} required /></div>
            <p className="hint">Signing records your name, role, the time and the ledger fingerprint <code>{s.ledger_hash.slice(0, 12)}…</code></p>
            {error && <Notice kind="error">{error}</Notice>}
            <Button variant="primary" type="submit" icon={<PenLine size={15} />} loading={busy} disabled={!s.ready}>Sign the report</Button>
          </form>

          {reports.length > 0 && (
            <section className="panel">
              <div className="panel-head"><h3>Signed versions</h3></div>
              <table className="data"><tbody>
                {reports.map((r) => (
                  <tr key={r.version}>
                    <td><div style={{ fontWeight: 600 }}>Version {r.version}</div><div className="faint">{r.signer}, {r.role} · {when(r.signed_at)}</div></td>
                    <td className="r">
                      <a className="btn btn-sm btn-ghost" href={`${m(mig.id)}/reports/${r.version}.html`} target="_blank" rel="noreferrer" aria-label={`Open version ${r.version}`}><ExternalLink size={14} /></a>
                      <a className="btn btn-sm btn-ghost" href={`${m(mig.id)}/reports/${r.version}.html?download=1`} aria-label={`Download version ${r.version}`}><Download size={14} /></a>
                    </td>
                  </tr>
                ))}
              </tbody></table>
            </section>
          )}
          <a className="btn" href={`${m(mig.id)}/ledger.csv`}><Download size={15} aria-hidden />Full ledger (CSV)</a>
        </div>

        <section className="panel">
          <div className="panel-head">
            <h3>Report preview</h3>
            <a className="btn btn-sm" href={`${m(mig.id)}/report.html`} target="_blank" rel="noreferrer"><ExternalLink size={14} aria-hidden />Open</a>
          </div>
          <iframe key={frameKey} className="report-frame" title="Sign-off report preview" src={`${m(mig.id)}/report.html`} sandbox="" />
        </section>
      </div>
    </div>
  );
}
