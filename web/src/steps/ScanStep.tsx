import { Link } from "react-router-dom";
import { ArrowRight, RefreshCw, ScanLine } from "lucide-react";
import type { StepProps } from "../pages/MigrationPage";
import { JobPanel } from "../components/JobPanel";
import { Button, Stat, when } from "../components/ui";

export default function ScanStep({ mig, job, running, start, stop }: StepProps) {
  const c = mig.counts;
  const scanned = c.issues > 0;
  const last = job?.kind === "scan" && job.state === "done" ? job.result : null;

  return (
    <div className="stack-lg">
      <div className="row-between">
        <div style={{ maxWidth: "68ch" }}>
          <h2>Scan Jira</h2>
          <p className="lede" style={{ marginTop: 4 }}>
            Reads every issue, field and attachment into a frozen snapshot, then profiles each field so the plan is based
            on real values. Rescanning later only picks up what changed.
          </p>
        </div>
        <Button variant={scanned ? "secondary" : "primary"} icon={scanned ? <RefreshCw size={15} /> : <ScanLine size={15} />}
          disabled={running} onClick={() => start("scan")}>{scanned ? "Rescan" : "Scan now"}</Button>
      </div>

      <JobPanel job={job} kinds={["scan"]} onStop={stop} />

      {scanned && (
        <section className="stack">
          <div className="stat-row">
            <Stat value={c.issues.toLocaleString()} label="Issues in the snapshot" />
            <Stat value={c.fields.toLocaleString()} label="Fields" />
            <Stat value={c.files.toLocaleString()} label="Attachments" />
            {last && <Stat value={`${last.new} / ${last.changed} / ${last.removed.length}`} label="New / changed / removed in last scan" />}
          </div>
          {last && <p className="hint">Last scan finished {when(job?.updated_at)}. {last.files_stored} attachments downloaded, {last.files_reused} already stored.</p>}
          {mig.scan_findings && Object.keys(mig.scan_findings.hidden_referenced).length > 0 && (
            <div className="notice warn"><div>
              <b>{Object.keys(mig.scan_findings.hidden_referenced).length} issues of this project are referenced but this account cannot see them</b>{" "}
              (hidden by Jira permissions, or deleted). Links to them will be kept as text:{" "}
              {Object.entries(mig.scan_findings.hidden_referenced).slice(0, 8).map(([k, refs]) => `${k} (from ${refs.join(", ")})`).join("; ")}.
              {" "}Scan with an account that can see them to include them.
            </div></div>
          )}
          {mig.scan_findings && mig.scan_findings.missing_keys.length > 0 && (
            <p className="hint">{mig.scan_findings.missing_keys.length} issue numbers are missing from the project (deleted, moved, or hidden):{" "}
              {mig.scan_findings.missing_keys.slice(0, 15).join(", ")}{mig.scan_findings.missing_keys.length > 15 ? "…" : ""}.</p>
          )}
          {last?.removed?.length > 0 && (
            <div className="notice warn"><div><b>{last.removed.length} issues are no longer in Jira:</b> {last.removed.slice(0, 12).join(", ")}{last.removed.length > 12 ? "…" : ""}. Their Notion pages are kept; verify lists them.</div></div>
          )}
          <div><Link to="../plan" className="btn btn-primary">Next: plan the fields <ArrowRight size={15} aria-hidden /></Link></div>
        </section>
      )}

      {!scanned && !running && (
        <div className="panel empty">
          <h2>Nothing scanned yet</h2>
          <p>{mig.source.kind === "local-json"
            ? "The demo project is ready on disk. Scanning it takes a few seconds."
            : "Scanning reads the project through Jira's API at a polite pace. Large projects can take a while; you can stop and rescan at any time."}</p>
        </div>
      )}
    </div>
  );
}
