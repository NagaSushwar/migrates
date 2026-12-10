import { CheckCircle2, CircleStop, PauseCircle, XCircle } from "lucide-react";
import type { Job } from "../api";
import { Button } from "./ui";

const KIND_LABEL: Record<string, string> = {
  scan: "Scanning Jira", plan: "Drafting the field plan", people: "Matching people",
  run: "Writing to Notion", verify: "Verifying against Jira", preflight: "Checking what will happen",
  publish: "Publishing the migration record",
};

/** Live status of the latest job of the given kinds. Shows nothing for other kinds. */
export function JobPanel({ job, kinds, onStop, children }: {
  job: Job | null; kinds: string[]; onStop?: () => void; children?: React.ReactNode;
}) {
  if (!job || !kinds.includes(job.kind)) return null;
  const pct = job.progress_total ? Math.min(100, Math.round((job.progress_done / job.progress_total) * 100)) : null;
  const title = KIND_LABEL[job.kind] ?? job.kind;

  if (job.state === "running") {
    return (
      <div className="panel job" aria-live="polite">
        <div className="row-between">
          <div>
            <h3>{title}</h3>
            <div className="muted">{job.label}</div>
          </div>
          <div className="row">
            {pct !== null && <span className="num muted">{job.progress_done.toLocaleString()} / {job.progress_total!.toLocaleString()}</span>}
            {onStop && <Button size="sm" icon={<CircleStop size={14} />} onClick={onStop}>Stop</Button>}
          </div>
        </div>
        <div className={`progress ${pct === null ? "indeterminate" : ""}`} role="progressbar"
          aria-valuemin={0} aria-valuemax={100} aria-valuenow={pct ?? undefined} aria-label={title}>
          <span style={pct !== null ? { width: `${pct}%` } : undefined} />
        </div>
        {job.kind === "run" && <div className="hint">Safe to stop at any time: every write is recorded, so running again continues where it stopped.</div>}
      </div>
    );
  }
  if (job.state === "done") return children ? <>{children}</> : null;
  const Icon = job.state === "failed" ? XCircle : job.state === "paused" ? PauseCircle : job.state === "stopped" || job.state === "interrupted" ? CircleStop : CheckCircle2;
  const kind = job.state === "failed" ? "error" : "warn";
  const head = job.state === "failed" ? `${title} failed` : job.state === "paused" ? `${title} needs you` : `${title} stopped`;
  return (
    <div className={`notice ${kind}`} role="status">
      <Icon size={16} aria-hidden />
      <div><b>{head}.</b> {job.error}</div>
    </div>
  );
}
