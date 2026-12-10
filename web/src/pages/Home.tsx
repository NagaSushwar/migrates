import { Link, Navigate } from "react-router-dom";
import { ArrowRight } from "lucide-react";
import { useApp } from "../App";
import { SkeletonRows } from "../components/ui";

const FLOW = ["Scan Jira", "Plan fields", "Match people", "Test run", "Full run", "Verify", "Sign off"];

export default function Home() {
  const { migrations } = useApp();
  if (migrations === null) return <div className="page"><SkeletonRows /></div>;
  if (migrations.length > 0) return <Navigate to={`/m/${migrations[0].id}`} replace />;
  return (
    <div className="hero-empty">
      <h1>Move a Jira project into Notion, and prove nothing went missing.</h1>
      <p className="lede">
        MigrateOS scans Jira, writes editable Notion databases with crash-safe writes, then reads Notion back and
        accounts for every issue, field, comment and file in a Loss Ledger you can sign off.
      </p>
      <div className="flow" aria-label="Steps">{FLOW.map((s) => <span key={s}>{s}</span>)}</div>
      <div className="row">
        <Link to="/new?source=synthetic" className="btn btn-primary">Start with the demo project <ArrowRight size={15} aria-hidden /></Link>
        <Link to="/new?source=jira-cloud" className="btn">Connect Jira</Link>
      </div>
      <p className="hint" style={{ marginTop: 14 }}>
        The demo project is synthetic: 60 issues with 11 planted problems, written to a simulated Notion, so it runs without any accounts.
      </p>
    </div>
  );
}
