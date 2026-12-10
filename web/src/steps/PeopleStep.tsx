import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { ArrowRight, Users } from "lucide-react";
import { api, m } from "../api";
import { useData } from "../hooks";
import type { StepProps } from "../pages/MigrationPage";
import { JobPanel } from "../components/JobPanel";
import { Button, Notice } from "../components/ui";

interface Person {
  jira_account_id: string; jira_name: string; jira_email: string | null; issues: number;
  notion_user_id: string | null; notion_name: string | null; method: string; confirmed: number; used: boolean;
}
interface Resp { people: Person[]; members: { id: string; name: string; email: string }[] }

const METHOD: Record<string, [string, string]> = {
  email: ["Email match", "preserved"], name: ["Same name: confirm", "changed"], person: ["Set by a person", "accent"], none: ["Kept as text", ""],
};

export default function PeopleStep({ mig, job, running, start }: StepProps) {
  const data = useData<Resp>(mig.plan_version ? `${m(mig.id)}/people` : null);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState<string | null>(null);
  const { reload } = data;
  useEffect(() => { if (job?.kind === "people" && job.state === "done") reload(); }, [job?.state, job?.kind, reload]);

  if (!mig.plan_version) return <div className="panel empty"><h2>Approve the plan first</h2><p>The plan says which Jira fields hold people.</p><Link className="btn" to="../plan">Go to Plan</Link></div>;

  async function decide(p: Person, notionId: string) {
    setSaving(p.jira_account_id); setError(null);
    try {
      const r = await api.post<Resp>(`${m(mig.id)}/people`, { account_id: p.jira_account_id, notion_user_id: notionId || null });
      data.setData(r);
    } catch (e) { setError((e as Error).message); } finally { setSaving(null); }
  }

  const people = data.data?.people ?? [];
  const members = data.data?.members ?? [];
  const toConfirm = people.filter((p) => p.method === "name" && !p.confirmed).length;

  return (
    <div className="stack-lg">
      <div className="row-between" style={{ alignItems: "flex-start" }}>
        <div style={{ maxWidth: "68ch" }}>
          <h2>Match people <span className="badge outline" style={{ verticalAlign: 3 }}>Optional</span></h2>
          <p className="lede" style={{ marginTop: 4 }}>
            Matched Jira users become real Notion members on Assignee and Reporter. Only exact email matches are used
            automatically; a matching name is a suggestion until you confirm it. Every name is also kept as text, so nobody is dropped.
          </p>
        </div>
        <Button variant={people.length ? "secondary" : "primary"} icon={<Users size={15} />} disabled={running} onClick={() => start("people")}>
          {people.length ? "Match again" : "Match people"}
        </Button>
      </div>
      <JobPanel job={job} kinds={["people"]} />
      {error && <Notice kind="error">{error}</Notice>}
      {people.length > 0 && (
        <section className="stack">
          {toConfirm > 0 && <Notice kind="warn"><b>{toConfirm} suggested by name only.</b> Confirm each one, or leave it to keep that person as text.</Notice>}
          <div className="panel table-wrap">
            <table className="data">
              <thead><tr><th>Jira user</th><th className="r">Issues</th><th>Match</th><th>Notion member</th></tr></thead>
              <tbody>
                {people.map((p) => {
                  const [label, cls] = METHOD[p.method] ?? [p.method, ""];
                  return (
                    <tr key={p.jira_account_id}>
                      <td><div style={{ fontWeight: 600 }}>{p.jira_name}</div><div className="faint">{p.jira_email ?? "email hidden by Jira"}</div></td>
                      <td className="r num">{p.issues}</td>
                      <td><span className={`badge ${cls}`}>{p.used ? label : p.method === "name" ? label : "Kept as text"}</span></td>
                      <td>
                        {members.length > 0 ? (
                          <select className="select select-sm" aria-label={`Notion member for ${p.jira_name}`} disabled={saving === p.jira_account_id}
                            value={p.used ? p.notion_user_id ?? "" : ""} onChange={(e) => decide(p, e.target.value)}>
                            <option value="">Keep as text</option>
                            {members.map((mb) => <option key={mb.id} value={mb.id}>{mb.name} · {mb.email}</option>)}
                          </select>
                        ) : (
                          <div className="row">
                            <span className="muted">{p.notion_name ?? "—"}</span>
                            {p.method === "name" && !p.confirmed && p.notion_user_id &&
                              <Button size="sm" onClick={() => decide(p, p.notion_user_id!)}>Confirm</Button>}
                            {p.used && <Button size="sm" variant="ghost" onClick={() => decide(p, "")}>Keep as text</Button>}
                          </div>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          <p className="hint">Changes apply on the next write. Notion's API does not list guests, so guests stay as text.</p>
        </section>
      )}
      {!people.length && !running && (
        <div className="panel empty">
          <h2>People are written as names</h2>
          <p>Skip this and Assignee and Reporter appear as text in Notion. Match to turn them into members you can filter and mention.
            {mig.notion === "simulated" ? " The simulated workspace has four members, so the demo shows email matches, a name-only suggestion, and people kept as text." : " This needs the integration's “Read user information including email addresses” capability."}</p>
        </div>
      )}
      <div><Link to="../run" className="btn btn-primary">Next: write to Notion <ArrowRight size={15} aria-hidden /></Link></div>
    </div>
  );
}
