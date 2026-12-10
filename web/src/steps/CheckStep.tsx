import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { ArrowRight, ExternalLink, Lock, ShieldCheck, ShieldOff, Stethoscope } from "lucide-react";
import { api, Finding, m, Preflight } from "../api";
import { useData, useRemembered } from "../hooks";
import type { StepProps } from "../pages/MigrationPage";
import { JobPanel } from "../components/JobPanel";
import { Button, Notice, Segmented, SkeletonRows, when } from "../components/ui";

const SEV_LABEL: Record<string, string> = { high: "High", medium: "Medium", low: "Low", info: "For information" };
const CERTAINTY: Record<string, string> = { certain: "Certain (format)", real: "Judged real", unsure: "Unsure", example: "Judged an example" };

/** Pre-flight: what will happen to every item, decided by a person before anything is written. */
export default function CheckStep({ mig, reload, job, running, start }: StepProps) {
  const pf = useData<Preflight>(mig.plan_version ? `${m(mig.id)}/preflight` : null);
  const [by, setBy] = useRemembered("migrateos.reviewer");
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const { reload: reloadPf } = pf;
  useEffect(() => { if (job?.kind === "preflight" && job.state !== "running") reloadPf(); }, [job?.state, job?.kind, reloadPf]);

  const st = pf.data;
  const findings = st?.report?.findings ?? [];
  const areas = useMemo(() => Array.from(new Set(findings.map((f) => f.area))), [findings]);
  const bySev = useMemo(() => findings.reduce<Record<string, number>>((a, f) => ({ ...a, [f.severity]: (a[f.severity] ?? 0) + 1 }), {}), [findings]);

  if (!mig.plan_version) return <div className="panel empty"><h2>Approve the plan first</h2><p>Pre-flight checks what the approved plan will do.</p><Link className="btn" to="../plan">Go to Plan</Link></div>;

  async function act(key: string, fn: () => Promise<unknown>) {
    setBusy(key); setError(null);
    try { await fn(); await pf.reload(); reload(); } catch (e) { setError((e as Error).message); } finally { setBusy(null); }
  }
  const decide = (f: Finding, choice: string) => act(f.id, () => api.post(`${m(mig.id)}/preflight/decide`, { finding_id: f.id, choice, by }));
  const approve = () => act("approve", () => api.post(`${m(mig.id)}/preflight/approve`, { version: st!.version, by }));
  const setPolicy = (policy: string) => act("policy", () => api.post(`${m(mig.id)}/policy`, { policy }));

  const approved = st?.status === "approved";
  const canApprove = !!st?.report && st.current && (st.undecided?.length ?? 0) === 0 && !approved && by.trim().length > 0;

  return (
    <div className="stack-lg">
      <div className="row-between" style={{ alignItems: "flex-start" }}>
        <div style={{ maxWidth: "70ch" }}>
          <h2>Check before writing</h2>
          <p className="lede" style={{ marginTop: 4 }}>
            Runs the same rules the write uses, against the snapshot, without sending anything: files Notion refuses or cannot hold,
            text that changes form, credentials in the text, restricted comments and issues, the workspace's limits and the time it
            will take. Each risk comes with options and a recommendation. Nothing is written until a person approves.
          </p>
        </div>
        <Button variant={st?.report ? "secondary" : "primary"} icon={<Stethoscope size={15} />} disabled={running}
          onClick={() => start("preflight")}>{st?.report ? "Check again" : "Run pre-flight"}</Button>
      </div>

      <section className="panel panel-pad stack">
        <div className="row-between">
          <div className="row">
            {mig.policy === "local_only" ? <ShieldCheck size={16} aria-hidden /> : <ShieldOff size={16} aria-hidden />}
            <span className="label">Data handling</span>
            <Segmented label="Data policy" value={mig.policy} onChange={(v) => setPolicy(v)}
              options={[{ value: "ai_allowed", label: "AI may receive excerpts" }, { value: "local_only", label: "Local only" }]} />
          </div>
          <label className="row">
            <span className="label">Deciding as</span>
            <input className="input input-sm" style={{ width: 220 }} placeholder="Your name and role" value={by} onChange={(e) => setBy(e.target.value)} />
          </label>
        </div>
        <p className="hint">{mig.policy === "local_only"
          ? "Nothing leaves this machine: AI is off for this migration, enforced in the engine. Values that need judgement are marked unsure for you."
          : "AI receives only prepared excerpts: field samples for the plan, masked text around possible credentials (never the value), short excerpts of changed text in Verify. Every call is logged."}</p>
      </section>

      <JobPanel job={job} kinds={["preflight"]} />
      {error && <Notice kind="error">{error}</Notice>}
      {pf.loading && !st && <SkeletonRows />}

      {st?.report && (
        <>
          <div className="row-between">
            <div className="row">
              <h3>Pre-flight version {st.version}</h3>
              <span className={`badge ${approved ? "preserved" : "changed"}`}>{approved ? `Approved by ${st.approved_by}` : "Draft: needs approval"}</span>
              {!st.current && <span className="badge lost">Out of date: the inputs changed, check again</span>}
              <span className="hint">Checked {when(st.report.generated_at)} · {st.report.issues.toLocaleString()} issues</span>
            </div>
            {!approved && <Button variant="primary" loading={busy === "approve"} disabled={!canApprove} onClick={approve}>
              Approve{st.undecided?.length ? ` (${st.undecided.length} to decide)` : ""}</Button>}
          </div>
          <div className="row">
            {(["high", "medium", "low", "info"] as const).filter((s) => bySev[s]).map((s) => (
              <span key={s} className={`sev ${s === "high" ? "critical" : s}`}>{bySev[s]} {SEV_LABEL[s].toLowerCase()}</span>
            ))}
          </div>
          {areas.map((area) => (
            <section key={area} className="stack">
              <h3>{area}</h3>
              {findings.filter((f) => f.area === area).map((f) => (
                <FindingCard key={f.id} f={f} busy={busy === f.id} disabled={!by.trim()} onDecide={decide}
                  restrictedUrl={mig.restricted_url} />
              ))}
            </section>
          ))}
          {approved && st.current && <div><Link to="../run" className="btn btn-primary">Next: write to Notion <ArrowRight size={15} aria-hidden /></Link></div>}
        </>
      )}
      {!st?.report && !pf.loading && !running && (
        <div className="panel empty"><h2>Not checked yet</h2><p>Run pre-flight to see what will happen to every item before anything is written.</p></div>
      )}
    </div>
  );
}

function FindingCard({ f, busy, disabled, onDecide, restrictedUrl }: {
  f: Finding; busy: boolean; disabled: boolean; onDecide: (f: Finding, choice: string) => void; restrictedUrl: string | null;
}) {
  const [open, setOpen] = useState(false);
  const sev = f.severity === "high" ? "critical" : f.severity;
  return (
    <article className="panel panel-pad stack" style={{ gap: 10 }}>
      <div className="row-between" style={{ alignItems: "flex-start" }}>
        <div className="stack" style={{ gap: 4, maxWidth: "80ch" }}>
          <div className="row"><span className={`sev ${sev}`}>{SEV_LABEL[f.severity]}</span>
            {f.needs_decision && !f.decision && <span className="badge changed">Needs a decision</span>}
            {f.manual && <span className="badge outline"><Lock size={11} aria-hidden /> Manual step in Notion</span>}
          </div>
          <b>{f.title}</b>
          <div className="muted">{f.happens}</div>
          {f.examples.length > 0 && <div className="hint">e.g. {f.examples.slice(0, 6).join(", ")}{f.examples.length > 6 ? "…" : ""}</div>}
          {f.manual && restrictedUrl && <a href={restrictedUrl} target="_blank" rel="noreferrer" className="row" style={{ gap: 4 }}>Open the Restricted page in Notion <ExternalLink size={13} aria-hidden /></a>}
        </div>
      </div>
      {f.options.length > 0 && (
        <fieldset className="options" style={{ border: 0, padding: 0, margin: 0 }} disabled={busy || disabled}>
          <legend className="sr-only" style={{ position: "absolute", width: 1, height: 1, overflow: "hidden", clip: "rect(0 0 0 0)" }}>Options for {f.title}</legend>
          {f.options.map((o) => (
            <label key={o.id} className="option">
              <input type="radio" name={f.id} checked={f.decision?.choice === o.id} onChange={() => onDecide(f, o.id)} />
              <div><b>{o.label}{f.recommended === o.id ? " · recommended" : ""}</b><span>{o.effect}</span></div>
            </label>
          ))}
        </fieldset>
      )}
      {f.decision && <div className="hint">Decided by {f.decision.decided_by}, {when(f.decision.decided_at)}.</div>}
      {disabled && f.options.length > 0 && !f.decision && <div className="hint">Enter your name above to decide.</div>}
      {f.items && f.items.length > 0 && (
        <div>
          <Button size="sm" variant="ghost" onClick={() => setOpen((x) => !x)}>{open ? "Hide" : "Show"} the {f.items.length} values (masked){f.dismissed ? ` · ${f.dismissed} placeholders and examples left alone` : ""}</Button>
          {open && (
            <div className="table-wrap" style={{ marginTop: 8 }}>
              <table className="data">
                <thead><tr><th>Issue</th><th>Where</th><th>What</th><th>Verdict</th><th>Around it (value hidden)</th></tr></thead>
                <tbody>{f.items.map((i) => (
                  <tr key={i.id}><td className="key">{i.issue_key}</td><td>{i.where}</td><td>{i.kind}</td>
                    <td title={i.reason}>{CERTAINTY[i.certainty] ?? i.certainty}</td><td className="muted" style={{ maxWidth: 520 }}>{i.excerpt}</td></tr>
                ))}</tbody>
              </table>
            </div>
          )}
        </div>
      )}
    </article>
  );
}
