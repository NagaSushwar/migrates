import { createContext, useContext, useEffect } from "react";
import { Link, NavLink, Route, Routes, useLocation } from "react-router-dom";
import { Check, Minus, Plus } from "lucide-react";
import type { Migration } from "./api";
import { useData } from "./hooks";
import { Button } from "./components/ui";
import Home from "./pages/Home";
import NewMigration from "./pages/NewMigration";
import { ErrorBoundary } from "./components/ErrorBoundary";
import MigrationPage from "./pages/MigrationPage";

export interface Env { secrets: Record<string, boolean>; data_dir: string; ai?: { provider: "off" | "openai" | "openrouter"; model: string } }
interface Ctx { migrations: Migration[] | null; env: Env | null; refresh: () => void }
const AppCtx = createContext<Ctx>({ migrations: null, env: null, refresh: () => {} });
export const useApp = () => useContext(AppCtx);

const STATE_LABEL: Record<string, string> = {
  draft: "New", scanned: "Scanned", planning: "Plan in review", planned: "Plan approved", running: "Writing",
  interrupted: "Stopped", paused: "Needs you", tested: "Test run done", loaded: "Written", checking: "Verifying",
  verified: "Verified", signed: "Signed off",
};
export const stateLabel = (s: string) => STATE_LABEL[s] ?? s;

const SECRETS: [string, string][] = [
  ["NOTION_TOKEN", "Notion token"], ["JIRA_API_TOKEN", "Jira Cloud token"], ["JIRA_PAT", "Jira DC token"],
  ["OPENAI_API_KEY", "OpenAI key"], ["OPENROUTER_API_KEY", "OpenRouter key"],
];

function Mark() {
  return (
    <svg width="26" height="26" viewBox="0 0 32 32" aria-hidden>
      <rect width="32" height="32" rx="7" fill="var(--accent)" />
      <path d="M8 11h9M8 16h12M8 21h7" stroke="#fff" strokeWidth="2.4" strokeLinecap="round" />
      <path d="m19 20 2.5 2.5L26 17" stroke="#9fe3b8" strokeWidth="2.4" fill="none" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

export default function App() {
  const env = useData<Env>("/api/env");
  const migs = useData<Migration[]>("/api/migrations");
  const loc = useLocation();
  const { reload } = migs;
  useEffect(() => { reload(); }, [loc.pathname, reload]);

  return (
    <AppCtx.Provider value={{ migrations: migs.data, env: env.data, refresh: migs.reload }}>
      <div className="shell">
        <aside className="sidebar" aria-label="Migrations">
          <Link to="/" className="brand">
            <Mark />
            <span>
              <div className="brand-name">MigrateOS</div>
              <div className="brand-sub">Jira → Notion, with proof</div>
            </span>
          </Link>
          <div className="side-section">
            <Link to="/new" className="btn" style={{ width: "100%" }}><Plus size={15} aria-hidden />New migration</Link>
          </div>
          <div className="side-label">Migrations</div>
          <nav className="side-section" style={{ overflow: "auto", minHeight: 0 }}>
            <ul className="mig-list">
              {migs.data?.map((m) => (
                <li key={m.id}>
                  <NavLink to={`/m/${m.id}`} className={({ isActive }) => `mig-link${isActive ? " active" : ""}`}>
                    <span className="mig-name">{m.name}</span>
                    <span className="faint num" style={{ fontSize: "var(--t-xs)" }}>{m.counts.issues ? `${m.counts.issues} issues` : ""}</span>
                    <span className="mig-meta">{stateLabel(m.state)} · {m.notion === "simulated" ? "Simulated Notion" : "Notion"}</span>
                  </NavLink>
                </li>
              ))}
              {migs.data?.length === 0 && <li className="faint" style={{ padding: "4px 10px", fontSize: "var(--t-sm)" }}>None yet.</li>}
            </ul>
          </nav>
          <div className="side-foot">
            <div className="side-label" style={{ padding: "0 0 6px" }}>Secrets in this server's environment</div>
            {SECRETS.map(([k, label]) => (
              <div className="secret-row" key={k}>
                <span>{label}</span>
                {env.data?.secrets[k]
                  ? <Check size={14} color="var(--preserved)" aria-label="set" />
                  : <Minus size={14} color="var(--text-3)" aria-label="not set" />}
              </div>
            ))}
          </div>
        </aside>
        <main className="main">
          {migs.error && (
            <div className="page"><div className="notice error"><div><b>Cannot reach the server.</b> {migs.error}{" "}
              <Button size="sm" onClick={() => { migs.reload(); env.reload(); }}>Try again</Button></div></div></div>
          )}
          <ErrorBoundary key={loc.pathname}>
            <Routes>
              <Route path="/" element={<Home />} />
              <Route path="/new" element={<NewMigration />} />
              <Route path="/m/:mid/*" element={<MigrationPage />} />
            </Routes>
          </ErrorBoundary>
        </main>
      </div>
    </AppCtx.Provider>
  );
}

