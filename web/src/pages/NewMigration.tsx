import { FormEvent, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { Cloud, FlaskConical, PlugZap, Server } from "lucide-react";
import { api, Migration } from "../api";
import { useApp } from "../App";
import { Button, Notice } from "../components/ui";

type Kind = "synthetic" | "jira-cloud" | "jira-dc";

const SOURCES: { kind: Kind; title: string; text: string; icon: JSX.Element }[] = [
  { kind: "synthetic", title: "Demo project", text: "Synthetic Jira data with planted problems. No accounts needed.", icon: <FlaskConical size={16} aria-hidden /> },
  { kind: "jira-cloud", title: "Jira Cloud", text: "yoursite.atlassian.net, read with an API token.", icon: <Cloud size={16} aria-hidden /> },
  { kind: "jira-dc", title: "Jira Data Center", text: "Self-hosted Jira, read with a personal access token or anonymously.", icon: <Server size={16} aria-hidden /> },
];

function slug(s: string) {
  return s.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 40);
}

export default function NewMigration() {
  const [params] = useSearchParams();
  const nav = useNavigate();
  const { env, refresh } = useApp();
  const [kind, setKind] = useState<Kind>((params.get("source") as Kind) || "synthetic");
  const [name, setName] = useState(kind === "synthetic" ? "Demo project" : "");
  const [url, setUrl] = useState("");
  const [project, setProject] = useState("");
  const [jql, setJql] = useState("");
  const [issues, setIssues] = useState(60);
  const [target, setTarget] = useState<"simulated" | "notion">("simulated");
  const [parent, setParent] = useState("");
  const [busy, setBusy] = useState(false);
  const [checking, setChecking] = useState(false);
  const [checked, setChecked] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const id = slug(name);
  const jira = kind !== "synthetic";
  const creds = kind === "jira-cloud" ? env?.secrets.JIRA_API_TOKEN && env?.secrets.JIRA_EMAIL : env?.secrets.JIRA_PAT;

  async function check() {
    setChecking(true); setError(null); setChecked(null);
    try {
      const r = await api.post<{ key: string; name: string }>("/api/jira/check", { kind, url, project });
      setChecked(`Connected: ${r.name} (${r.key})`);
    } catch (e) { setError((e as Error).message); } finally { setChecking(false); }
  }

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true); setError(null);
    try {
      const source = kind === "synthetic" ? { kind, issues, big_file_mb: 25 } : { kind, url, project, jql: jql.trim() || undefined };
      const m = await api.post<Migration>("/api/migrations", {
        id, name, source, notion: target === "simulated" ? "simulated" : parent.trim(),
      });
      refresh();
      nav(`/m/${m.id}/scan`);
    } catch (err) { setError((err as Error).message); } finally { setBusy(false); }
  }

  return (
    <div className="page" style={{ maxWidth: 820 }}>
      <h1>New migration</h1>
      <p className="lede" style={{ marginTop: 6, marginBottom: 24 }}>Choose where the issues come from and where they go. Nothing is read or written until you run the first step.</p>
      <form className="stack-lg" onSubmit={submit}>
        <section className="stack">
          <h3>Source</h3>
          <div className="choice-grid">
            {SOURCES.map((s) => (
              <button key={s.kind} type="button" className="choice" aria-pressed={kind === s.kind}
                onClick={() => { setKind(s.kind); setChecked(null); if (s.kind === "synthetic" && !name) setName("Demo project"); }}>
                <span className="t">{s.icon}{s.title}</span>
                <span className="d">{s.text}</span>
              </button>
            ))}
          </div>
          {kind === "synthetic" && (
            <div className="field" style={{ maxWidth: 220 }}>
              <label htmlFor="issues">Issues to generate</label>
              <input id="issues" className="input num" type="number" min={20} max={500} value={issues}
                onChange={(e) => setIssues(Number(e.target.value))} />
              <span className="hint">20 to 500. Every size includes the 11 planted problems.</span>
            </div>
          )}
          {jira && (
            <div className="stack">
              <div className="row" style={{ alignItems: "flex-end" }}>
                <div className="field grow">
                  <label htmlFor="url">Jira address</label>
                  <input id="url" className="input" placeholder={kind === "jira-cloud" ? "https://yoursite.atlassian.net" : "https://jira.example.org"}
                    value={url} onChange={(e) => { setUrl(e.target.value); setChecked(null); }} required />
                </div>
                <div className="field" style={{ width: 160 }}>
                  <label htmlFor="project">Project key</label>
                  <input id="project" className="input mono" placeholder="ABC" value={project}
                    onChange={(e) => { setProject(e.target.value.toUpperCase()); setChecked(null); }} required />
                </div>
                <Button type="button" icon={<PlugZap size={15} />} loading={checking} disabled={!url || !project} onClick={check}>Test connection</Button>
              </div>
              <div className="field">
                <label htmlFor="jql">Only some issues (optional)</label>
                <input id="jql" className="input mono" placeholder='key in (TOOLS-187, TOOLS-375)  or  created >= 2024-01-01'
                  value={jql} onChange={(e) => setJql(e.target.value)} />
                <span className="hint">A Jira query that narrows this project, for a pilot or a demo. Leave empty to move the whole project.</span>
              </div>
              {checked && <Notice kind="ok">{checked}</Notice>}
              <Notice kind={creds ? "plain" : "warn"}>
                {kind === "jira-cloud"
                  ? <>Reads with <code>JIRA_EMAIL</code> and <code>JIRA_API_TOKEN</code> from the server's environment{creds ? " (both set)." : ". They are not set, so only public projects can be read."}</>
                  : <>Reads with <code>JIRA_PAT</code> from the server's environment{creds ? " (set)." : ". It is not set, so the project is read anonymously, which works only on public instances."}</>}
                {" "}Keys are never typed into this app.
              </Notice>
            </div>
          )}
        </section>

        <section className="stack">
          <h3>Destination</h3>
          <div className="choice-grid" style={{ gridTemplateColumns: "1fr 1fr" }}>
            <button type="button" className="choice" aria-pressed={target === "simulated"} onClick={() => setTarget("simulated")}>
              <span className="t">Simulated Notion</span>
              <span className="d">A local stand-in with Notion's limits enforced. Good for demos and trying the flow.</span>
            </button>
            <button type="button" className="choice" aria-pressed={target === "notion"} onClick={() => setTarget("notion")}>
              <span className="t">Notion workspace</span>
              <span className="d">A page shared with your integration. Needs <code>NOTION_TOKEN</code>.</span>
            </button>
          </div>
          {target === "notion" && (
            <div className="field">
              <label htmlFor="parent">Parent page id</label>
              <input id="parent" className="input mono" placeholder="32-character id from the page link" value={parent}
                onChange={(e) => setParent(e.target.value)} required />
              <span className="hint">Open the page in Notion, copy its link, and take the 32 characters at the end. Share the page with your integration first.</span>
              {!env?.secrets.NOTION_TOKEN && <Notice kind="warn"><code>NOTION_TOKEN</code> is not set on the server; writing will stop and ask for it.</Notice>}
            </div>
          )}
        </section>

        <section className="stack">
          <div className="field" style={{ maxWidth: 420 }}>
            <label htmlFor="name">Name</label>
            <input id="name" className="input" value={name} onChange={(e) => setName(e.target.value)} required />
            <span className="hint">Id: <code>{id || "…"}</code></span>
          </div>
        </section>

        {error && <Notice kind="error">{error}</Notice>}
        <div className="row">
          <Button variant="primary" type="submit" loading={busy} disabled={!id || id.length < 2}>Create migration</Button>
          <Button type="button" variant="ghost" onClick={() => nav(-1)}>Cancel</Button>
        </div>
      </form>
    </div>
  );
}
