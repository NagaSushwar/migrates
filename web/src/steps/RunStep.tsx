import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { ArrowRight, FlaskConical, Play, RotateCcw } from "lucide-react";
import { api, m, Metrics } from "../api";
import { useData } from "../hooks";
import type { StepProps } from "../pages/MigrationPage";
import { JobPanel } from "../components/JobPanel";
import { Button, Notice, Stat, when } from "../components/ui";

interface Failure { item_kind: string; item_key: string; last_error: string; attempts: number }

function Live({ x }: { x: Metrics }) {
  const pct = x.items_total ? Math.round(((x.items_done ?? 0) / x.items_total) * 100) : null;
  return (
    <div className="stat-row">
      <Stat value={`${(x.items_done ?? 0).toLocaleString()} / ${(x.items_total ?? 0).toLocaleString()}`} label={`Items written${pct !== null ? ` (${pct}%)` : ""}`} />
      <Stat value={x.requests_per_min ?? "–"} label={`Notion requests per minute (${x.workers ?? 1} at a time)`} />
      <Stat value={x.latency_ms_p50 != null ? `${x.latency_ms_p50} ms` : "–"} label="Median Notion reply" />
      <Stat value={`${x.rate_limited ?? 0} / ${x.retries ?? 0}`} label="Rate-limited / retried" />
      <Stat value={`${x.failed ?? 0} / ${x.held ?? 0}`} label="Refused / held back" />
    </div>
  );
}

export default function RunStep({ mig, reload, job, running, start, stop }: StepProps) {
  const [limit, setLimit] = useState(10);
  const [workers, setWorkers] = useState(3);
  const [drill, setDrill] = useState(false);
  const failures = useData<Failure[]>(mig.plan_version ? `${m(mig.id)}/failures` : null);
  const [error, setError] = useState<string | null>(null);
  const { reload: reloadFailures } = failures;
  useEffect(() => { if (job?.kind === "run" && job.state !== "running") reloadFailures(); }, [job?.state, job?.kind, reloadFailures]);

  if (!mig.plan_version) return <div className="panel empty"><h2>Approve the plan first</h2><p>Writing follows the approved plan exactly.</p><Link className="btn" to="../plan">Go to Plan</Link></div>;

  const c = mig.counts;
  const lastRun = job?.kind === "run" && job.state === "done" ? job : mig.last_run;
  const res = lastRun?.result ?? null;
  const complete = c.pages >= c.issues && c.issues > 0;
  const gate = !mig.preflight ? "Run pre-flight and approve it first: it shows what will happen to every item before anything is written."
    : !mig.preflight.ready ? (mig.preflight.current ? "Approve the pre-flight first." : "Something changed since the pre-flight; check again and approve it.") : null;
  const live = job?.kind === "run" ? job.metrics : null;
  const held = res?.held?.length ?? 0;

  async function repair() {
    setError(null);
    try { await api.post(`${m(mig.id)}/repair`); reload(); } catch (e) { setError((e as Error).message); }
  }

  async function retry() {
    setError(null);
    try { await api.post(`${m(mig.id)}/retry-failed`); await start("run"); reload(); } catch (e) { setError((e as Error).message); }
  }

  return (
    <div className="stack-lg">
      <div style={{ maxWidth: "70ch" }}>
        <h2>Write to Notion</h2>
        <p className="lede" style={{ marginTop: 4 }}>
          Creates one database row per issue with its text, links, comments and attachments. Every write is recorded before
          it is sent, and after a crash or a lost reply MigrateOS checks Notion before sending again, so you can stop and
          rerun at any time without duplicates. Rerunning after a rescan brings Notion up to date.
        </p>
      </div>

      <label className="option" style={{ maxWidth: 760 }}>
        <input type="checkbox" checked={drill} onChange={(e) => setDrill(e.target.checked)} />
        <div><b>Failure drill: cut the next run off right after Notion creates a page</b>
          <span>Notion keeps the page, but MigrateOS never hears back, as with a dropped connection or a crash at the worst moment.
            Run again afterwards: it finds that page in Notion and adopts it instead of creating a duplicate. Verify then checks one page per Jira key.</span></div>
      </label>
      {c.repairs > 0 && !running && (
        <Notice kind="warn"><div className="row-between" style={{ width: "100%" }}>
          <span><b>{c.repairs} items are marked "Repair planned"</b> in the ledger (missing or wrong in Notion). Repair sends just
            those again; then verify.</span>
          <Button size="sm" icon={<RotateCcw size={14} />} onClick={repair}>Repair {c.repairs} items</Button>
        </div></Notice>
      )}
      {gate && <Notice kind="warn">{gate} <Link to="../check">Go to Check</Link></Notice>}
      <section className="panel panel-pad row-between">
        <div className="row">
          <label className="label" htmlFor="limit">Test run with the first</label>
          <input id="limit" type="number" min={1} max={Math.max(1, c.issues)} className="input input-sm num" style={{ width: 80 }}
            value={limit} onChange={(e) => setLimit(Number(e.target.value))} />
          <span className="muted">issues</span>
          <Button icon={<FlaskConical size={15} />} disabled={running || !!gate} onClick={() => { start("run", { limit, workers, ...(drill ? { drill: "crash_after_create" } : {}) }); setDrill(false); }}>Test run</Button>
        </div>
        <label className="row">
          <span className="label">Write</span>
          <select className="select select-sm" value={workers} onChange={(e) => setWorkers(Number(e.target.value))} aria-label="Issues written at the same time">
            {[1, 2, 3, 4].map((n) => <option key={n} value={n}>{n} at a time</option>)}
          </select>
        </label>
        <Button variant="primary" icon={<Play size={15} />} disabled={running || !!gate} onClick={() => { start("run", { workers, ...(drill ? { drill: "crash_after_create" } : {}) }); setDrill(false); }}>
          {c.pages > 0 ? (complete ? "Run again (sync changes)" : "Continue full run") : "Full run"}
        </Button>
      </section>

      <JobPanel job={job} kinds={["run"]} onStop={stop} />
      {live && <Live x={live} />}
      {held > 0 && (
        <Notice kind="warn"><b>{held} restricted items are held back.</b> Lock the Restricted page in Notion
          {mig.restricted_url && <> (<a href={mig.restricted_url} target="_blank" rel="noreferrer">open it</a>)</>}, confirm it on the
          {" "}<Link to="../check">Check</Link> page, then run again.</Notice>
      )}
      {error && <Notice kind="error">{error}</Notice>}

      <div className="stat-row">
        <Stat value={<>{c.pages.toLocaleString()}<span className="faint" style={{ fontSize: "var(--t-md)" }}> / {c.issues.toLocaleString()}</span></>} label="Pages in Notion" />
        {res && <Stat value={res.pages_created + res.pages_updated} label="Pages created or updated in the last run" />}
        {res && <Stat value={res.comments + res.comments_updated} label="Comments added or updated" />}
        {res && <Stat value={res.files} label="Attachments or parts uploaded" />}
        {res && (res.histories ?? 0) > 0 && <Stat value={res.histories} label="History sections written" />}
        {res && <Stat value={res.recovered} label="Found already in Notion, not sent twice" />}
      </div>
      {lastRun && <p className="hint" style={{ marginTop: -16 }}>Last {lastRun.options?.limit ? `test run (${lastRun.options.limit} issues)` : "run"} finished {when(lastRun.updated_at)}.</p>}
      {res && (res.bodies_rewritten > 0 || res.comments_removed > 0 || res.files_removed > 0) && (
        <p className="hint">Synced from Jira: {res.bodies_rewritten} page texts replaced, {res.comments_removed} comments and {res.files_removed} attachments removed.</p>
      )}

      {(failures.data?.length ?? 0) > 0 && (
        <section className="stack">
          <div className="row-between">
            <h3>{failures.data!.length} items Notion refused</h3>
            <Button icon={<RotateCcw size={15} />} disabled={running} onClick={retry}>Retry refused items</Button>
          </div>
          <div className="panel table-wrap">
            <table className="data">
              <thead><tr><th>Item</th><th>Kind</th><th>Notion said</th></tr></thead>
              <tbody>{failures.data!.map((f) => (
                <tr key={f.item_kind + f.item_key}><td className="key">{f.item_key}</td><td>{f.item_kind}</td><td className="muted">{f.last_error}</td></tr>
              ))}</tbody>
            </table>
          </div>
          <p className="hint">Everything else went through. Fix the cause (often content Notion does not accept), then retry.</p>
        </section>
      )}

      {complete && !running && <div><Link to="../verify" className="btn btn-primary">Next: verify <ArrowRight size={15} aria-hidden /></Link></div>}
    </div>
  );
}
