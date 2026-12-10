import { Fragment, useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { ArrowRight, ChevronDown, ChevronRight, Flag, Sparkles, Wand2 } from "lucide-react";
import { api, m } from "../api";
import { useApp } from "../App";
import { useData } from "../hooks";
import type { StepProps } from "../pages/MigrationPage";
import { JobPanel } from "../components/JobPanel";
import { Button, Notice, Segmented, SkeletonRows } from "../components/ui";

interface Entry {
  field_id: string; jira_name: string; notion_type: string; notion_name: string | null; reason: string;
  decided_by: string; confidence: string; needs_review: boolean; errors: string[]; editable: boolean;
  card: { filled: number; total: number; distinct: number; notes: string[]; top_values: { value: string; count: number }[] };
}
type Options = Record<string, boolean>;
interface PlanResp { plan: { version: number; status: string; entries: Entry[]; options: Options } | null; types: string[] }

/** What to bring over besides the fields. History and Jira's own values are the person's choice. */
const OPTIONS: { key: string; label: string; help: string }[] = [
  { key: "include_comments", label: "Comments", help: "Every comment, shown under its Jira author's name, with the original date written at the start." },
  { key: "include_attachments", label: "Attachments", help: "Every file. Types Notion refuses go as .txt or inside a .zip; files above the workspace limit go in parts. Each is checked byte for byte." },
  { key: "include_web_links", label: "Web links", help: "Links Jira keeps outside the fields (Confluence pages, GitHub, other sites), as a 'Web links' property." },
  { key: "include_history", label: "Change history", help: "Every change ever made (who, when, old and new value) in a 'Jira history' section on each page. Takes about one extra Notion call per page." },
  { key: "include_jira_values", label: "Jira's own values", help: "Rank, votes, watchers, last commenter, time in status and script fields, copied as text frozen at the scan. They will not keep updating in Notion." },
];

const TYPE_LABEL: Record<string, string> = {
  title: "Title", rich_text: "Text", number: "Number", select: "Select", multi_select: "Multi-select", date: "Date",
  url: "URL", email: "Email", checkbox: "Checkbox", people: "Person", skip: "Don't move", relation: "Relation",
  page_body: "Page text", page_comments: "Page comments", page_files: "Page files",
};
const BY_LABEL: Record<string, [string, string]> = {
  code: ["Rule", "outline"], person: ["You", "accent"], ai: ["AI", "accent"], "ai-escalated": ["AI, second try", "accent"], fallback: ["Safe default", "changed"],
};

export default function PlanStep({ mig, reload, job, running, start }: StepProps) {
  const { env } = useApp();
  const plan = useData<PlanResp>(mig.counts.issues ? `${m(mig.id)}/plan` : null);
  const [ai, setAi] = useState<"off" | "openai" | "openrouter">("off");
  const [model, setModel] = useState("");
  const defaults = env?.ai;
  useEffect(() => {  // start from the defaults in .env; the person can still change them here
    if (defaults && defaults.provider !== "off") { setAi(defaults.provider); setModel(defaults.model); }
  }, [defaults?.provider, defaults?.model]);  // eslint-disable-line react-hooks/exhaustive-deps
  const [edits, setEdits] = useState<Record<string, { notion_type: string; notion_name: string }>>({});
  const [options, setOptions] = useState<Options>({});
  const [open, setOpen] = useState<string | null>(null);
  const [showUnused, setShowUnused] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const p = plan.data?.plan;
  useEffect(() => { setEdits({}); setOptions({}); }, [p?.version]);
  const chosen = (key: string) => options[key] ?? p?.options?.[key] ?? false;
  const { reload: reloadPlan } = plan;
  useEffect(() => { if (job?.kind === "plan" && job.state === "done") reloadPlan(); }, [job?.state, job?.kind, reloadPlan]);

  const draft = p?.status === "draft";
  const reviewCount = useMemo(() => p?.entries.filter((e) => e.needs_review).length ?? 0, [p]);
  const unused = useMemo(() => p?.entries.filter((e) => e.reason === "Never filled in this project").length ?? 0, [p]);
  const shown = useMemo(() => p?.entries.filter((e) => showUnused || e.reason !== "Never filled in this project") ?? [], [p, showUnused]);
  const keyName = ai === "openai" ? "OPENAI_API_KEY" : "OPENROUTER_API_KEY";

  if (!mig.counts.issues) return <div className="panel empty"><h2>Scan first</h2><p>The plan is built from the scanned values.</p><Link className="btn" to="../scan">Go to Scan</Link></div>;

  const value = (e: Entry) => edits[e.field_id] ?? { notion_type: e.notion_type, notion_name: e.notion_name ?? "" };
  const setValue = (e: Entry, patch: Partial<{ notion_type: string; notion_name: string }>) =>
    setEdits((x) => ({ ...x, [e.field_id]: { ...value(e), ...patch } }));

  async function approve() {
    if (!p) return;
    setBusy(true); setError(null);
    try {
      const changed: Record<string, unknown> = {};
      for (const e of p.entries) {
        const v = edits[e.field_id];
        if (v && (v.notion_type !== e.notion_type || (v.notion_name || "") !== (e.notion_name || ""))) changed[e.field_id] = v;
      }
      const opts = Object.fromEntries(OPTIONS.map((o) => [o.key, chosen(o.key)]));
      await api.post(`${m(mig.id)}/plan/approve`, { version: p.version, edits: changed, options: opts });
      await plan.reload(); reload();
    } catch (err) { setError((err as Error).message); } finally { setBusy(false); }
  }

  return (
    <div className="stack-lg">
      <div className="row-between" style={{ alignItems: "flex-start" }}>
        <div style={{ maxWidth: "68ch" }}>
          <h2>Plan the fields</h2>
          <p className="lede" style={{ marginTop: 4 }}>
            Rules decide every field whose Jira type says what it means. Only unclear free-text fields go to AI, as prepared
            summaries, and every answer is checked against the real values. Anything unsure falls back to Text, which keeps every value, and is flagged for you.
          </p>
        </div>
      </div>

      <section className="panel panel-pad stack">
        <div className="row-between">
          <div className="row">
            <span className="label">AI for unclear fields</span>
            <Segmented label="AI provider" value={ai} onChange={setAi}
              options={[{ value: "off", label: "Off" }, { value: "openai", label: "OpenAI" }, { value: "openrouter", label: "OpenRouter" }]} />
            {ai !== "off" && (
              <input className="input input-sm mono" style={{ width: 240 }} placeholder="model id from your provider" aria-label="Model"
                value={model} onChange={(e) => setModel(e.target.value)} />
            )}
          </div>
          <Button variant={p ? "secondary" : "primary"} icon={<Wand2 size={15} />} disabled={running || (ai !== "off" && !model)}
            onClick={() => start("plan", { ai, model })}>{p ? "Draft a new plan" : "Draft the plan"}</Button>
        </div>
        {ai !== "off" && !env?.secrets[keyName] && <Notice kind="warn"><code>{keyName}</code> is not set on the server, so drafting will use safe defaults.</Notice>}
        {ai === "off" && <p className="hint">With AI off, unclear fields become Text and are flagged for you to choose.</p>}
      </section>

      <JobPanel job={job} kinds={["plan"]} />
      {plan.loading && !p && <SkeletonRows />}

      {p && (
        <section className="stack">
          <div className="row-between">
            <div className="row">
              <h3>Plan version {p.version}</h3>
              <span className={`badge ${draft ? "changed" : "preserved"}`}>{draft ? "Draft: needs approval" : "Approved"}</span>
              {reviewCount > 0 && <span className="badge"><Flag size={12} aria-hidden />{reviewCount} to review</span>}
            </div>
            {draft && <Button variant="primary" loading={busy} onClick={approve}>Approve plan{Object.keys(edits).length ? ` with ${Object.keys(edits).length} changes` : ""}</Button>}
          </div>
          {error && <Notice kind="error">{error}</Notice>}
          <div className="panel panel-pad stack">
            <div className="row-between">
              <h3 style={{ margin: 0 }}>What to bring over</h3>
              <span className="hint">{draft ? "Tick what this migration should include. Fields are planned below." : "Chosen when this plan was approved. Draft a new plan to change it."}</span>
            </div>
            <div className="options">
              {OPTIONS.map((o) => (
                <label key={o.key} className="option">
                  <input type="checkbox" checked={chosen(o.key)} disabled={!draft}
                    onChange={(ev) => setOptions((x) => ({ ...x, [o.key]: ev.target.checked }))} />
                  <div><b>{o.label}</b><span>{o.help}</span></div>
                </label>
              ))}
            </div>
          </div>
          <div className="panel table-wrap">
            <table className="data">
              <thead><tr><th style={{ width: 28 }} /><th>Jira field</th><th>What the scan found</th><th>Notion property</th><th>Name in Notion</th><th>Decided by</th></tr></thead>
              <tbody>
                {shown.map((e) => {
                  const v = value(e);
                  const isOpen = open === e.field_id;
                  const [byLabel, byCls] = BY_LABEL[e.decided_by] ?? [e.decided_by, "outline"];
                  return (
                    <Fragment key={e.field_id}>
                      <tr className={isOpen ? "expanded" : ""}>
                        <td>
                          <button className="btn btn-ghost btn-sm" style={{ padding: 0, width: 24 }} aria-expanded={isOpen}
                            aria-label={`Details for ${e.jira_name}`} onClick={() => setOpen(isOpen ? null : e.field_id)}>
                            {isOpen ? <ChevronDown size={15} /> : <ChevronRight size={15} />}
                          </button>
                        </td>
                        <td>
                          <div style={{ fontWeight: 600 }} className="row">{e.needs_review && <Flag size={13} color="var(--changed)" aria-label="needs review" />}{e.jira_name}</div>
                          <div className="key faint">{e.field_id}</div>
                        </td>
                        <td className="muted"><span className="num">{e.card.filled ?? "–"}/{e.card.total ?? "–"}</span> filled{e.card.notes?.[1] ? <div className="clip faint">{e.card.notes[1]}</div> : null}</td>
                        <td>
                          {draft && e.editable ? (
                            <select className="select select-sm" aria-label={`Notion type for ${e.jira_name}`} value={v.notion_type}
                              onChange={(ev) => setValue(e, { notion_type: ev.target.value })}>
                              {plan.data!.types.map((t) => <option key={t} value={t}>{TYPE_LABEL[t] ?? t}</option>)}
                            </select>
                          ) : <span>{TYPE_LABEL[v.notion_type] ?? v.notion_type}</span>}
                        </td>
                        <td>
                          {draft && e.editable && v.notion_type !== "skip" ? (
                            <input className="input input-sm" aria-label={`Notion name for ${e.jira_name}`} value={v.notion_name}
                              onChange={(ev) => setValue(e, { notion_name: ev.target.value })} />
                          ) : <span className="muted">{v.notion_name || "—"}</span>}
                        </td>
                        <td><span className={`badge ${byCls}`}>{e.decided_by.startsWith("ai") && <Sparkles size={11} aria-hidden />}{byLabel}</span></td>
                      </tr>
                      {isOpen && (
                        <tr className="detail-row"><td colSpan={6}>
                          <div className="detail-grid">
                            <div>
                              <div className="label">Why</div>
                              <div>{e.reason}</div>
                              {e.errors?.length > 0 && <ul className="muted" style={{ margin: "6px 0 0", paddingLeft: 18 }}>{e.errors.map((x, i) => <li key={i}>{x}</li>)}</ul>}
                              <div className="label" style={{ marginTop: 10 }}>Profile</div>
                              <ul style={{ margin: 0, paddingLeft: 18 }}>{e.card.notes?.map((n, i) => <li key={i}>{n}</li>)}</ul>
                            </div>
                            <div>
                              <div className="label">Most common values</div>
                              {e.card.top_values?.length ? (
                                <table className="data"><tbody>{e.card.top_values.slice(0, 8).map((t, i) => (
                                  <tr key={i}><td className="mono" style={{ wordBreak: "break-all" }}>{t.value || <span className="faint">(empty)</span>}</td><td className="r num">{t.count}</td></tr>
                                ))}</tbody></table>
                              ) : <span className="faint">No values</span>}
                            </div>
                          </div>
                        </td></tr>
                      )}
                    </Fragment>
                  );
                })}
              </tbody>
            </table>
          </div>
          {unused > 0 && (
            <div className="row">
              <Button size="sm" variant="ghost" onClick={() => setShowUnused((x) => !x)}>
                {showUnused ? "Hide" : "Show"} {unused} fields never used in this project
              </Button>
              <span className="hint">They exist on the Jira site but hold no values here, so nothing is moved for them.</span>
            </div>
          )}
          {!draft && <div><Link to="../people" className="btn btn-primary">Next: match people <ArrowRight size={15} aria-hidden /></Link></div>}
        </section>
      )}
      {!p && !plan.loading && !running && (
        <div className="panel empty"><h2>No plan yet</h2><p>Draft the plan to see how each of the {mig.counts.fields} Jira fields will appear in Notion. Nothing is written until you approve it and run.</p></div>
      )}
    </div>
  );
}
