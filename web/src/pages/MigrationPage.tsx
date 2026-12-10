import { Navigate, NavLink, Route, Routes, useParams } from "react-router-dom";
import { Check, Database, FileInput } from "lucide-react";
import { Job, m as mUrl, Migration } from "../api";
import { useData, useJob } from "../hooks";
import { stateLabel, useApp } from "../App";
import { SkeletonRows, sourceLabel } from "../components/ui";
import ScanStep from "../steps/ScanStep";
import PlanStep from "../steps/PlanStep";
import PeopleStep from "../steps/PeopleStep";
import CheckStep from "../steps/CheckStep";
import RunStep from "../steps/RunStep";
import VerifyStep from "../steps/VerifyStep";
import SignoffStep from "../steps/SignoffStep";

export interface StepProps {
  mig: Migration;
  reload: () => void;
  job: Job | null;
  running: boolean;
  start: (kind: string, options?: Record<string, unknown>) => Promise<void>;
  stop: () => void;
}

type StepState = "todo" | "partial" | "done" | "running";

function stepStates(mg: Migration, job: Job | null): Record<string, StepState> {
  const c = mg.counts;
  const runningKind = job?.state === "running" ? job.kind : null;
  const s: Record<string, StepState> = {
    scan: c.issues > 0 ? "done" : "todo",
    plan: mg.plan_version ? "done" : mg.latest_plan ? "partial" : "todo",
    people: c.people > 0 ? "done" : "todo",
    check: mg.preflight?.ready ? "done" : mg.preflight ? "partial" : "todo",
    run: c.pages > 0 && c.pages >= c.issues ? "done" : c.pages > 0 ? "partial" : "todo",
    verify: c.ledger > 0 ? "done" : "todo",
    signoff: mg.report.signed && mg.report.current ? "done" : mg.report.signed ? "partial" : "todo",
  };
  const map: Record<string, string> = { scan: "scan", plan: "plan", people: "people", preflight: "check", run: "run", verify: "verify" };
  if (runningKind && map[runningKind]) s[map[runningKind]] = "running";
  return s;
}

const STEPS: [string, string][] = [
  ["scan", "Scan"], ["plan", "Plan"], ["people", "People"], ["check", "Check"], ["run", "Write"], ["verify", "Verify"], ["signoff", "Sign off"],
];

export default function MigrationPage() {
  const { mid = "" } = useParams();
  const { refresh } = useApp();
  const mig = useData<Migration>(mUrl(mid));
  const reload = () => { mig.reload(); refresh(); };
  const jobs = useJob(mid, () => reload());

  if (mig.error && !mig.data) return <div className="page"><div className="notice error"><div>{mig.error}</div></div></div>;
  if (!mig.data) return <div className="page"><SkeletonRows rows={6} /></div>;
  const mg = mig.data;
  const states = stepStates(mg, jobs.job);
  const props: StepProps = { mig: mg, reload, job: jobs.job, running: jobs.running, start: jobs.start, stop: jobs.stop };

  return (
    <div className="page">
      <header className="mig-head">
        <div>
          <h1>{mg.name}</h1>
          <div className="sub">
            <span><FileInput size={14} aria-hidden />{sourceLabel(mg.source)}</span>
            <span><Database size={14} aria-hidden />{mg.notion === "simulated" ? "Simulated Notion" : `Notion page ${mg.notion?.slice(0, 8)}…`}</span>
          </div>
        </div>
        <span className={`badge ${mg.state === "signed" ? "preserved" : "outline"}`}>{stateLabel(mg.state)}</span>
      </header>
      <nav className="steps" aria-label="Migration steps">
        {STEPS.map(([key, label], i) => (
          <NavLink key={key} to={key} className={({ isActive }) => `step${isActive ? " active" : ""}`}>
            <span className={`step-dot ${states[key]}`} aria-hidden>
              {states[key] === "done" ? <Check size={11} strokeWidth={3} /> : i + 1}
            </span>
            {label}
            <span className="sr-only" style={{ position: "absolute", width: 1, height: 1, overflow: "hidden", clip: "rect(0 0 0 0)" }}>
              {states[key] === "done" ? "(done)" : states[key] === "running" ? "(running)" : ""}
            </span>
          </NavLink>
        ))}
      </nav>
      <Routes>
        <Route index element={<Navigate to={defaultStep(mg)} replace />} />
        <Route path="scan" element={<ScanStep {...props} />} />
        <Route path="plan" element={<PlanStep {...props} />} />
        <Route path="people" element={<PeopleStep {...props} />} />
        <Route path="check" element={<CheckStep {...props} />} />
        <Route path="run" element={<RunStep {...props} />} />
        <Route path="verify" element={<VerifyStep {...props} />} />
        <Route path="signoff" element={<SignoffStep {...props} />} />
      </Routes>
    </div>
  );
}

function defaultStep(mg: Migration) {
  const c = mg.counts;
  if (!c.issues) return "scan";
  if (!mg.plan_version) return "plan";
  if (!mg.preflight?.ready && c.pages < c.issues) return "check";
  if (c.pages < c.issues) return "run";
  if (!c.ledger) return "verify";
  return mg.report.signed ? "signoff" : "verify";
}
