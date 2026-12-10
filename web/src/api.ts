// Thin client for the Django API. Errors carry the server's own message.

export type Status = "preserved" | "changed" | "lost" | "unverified";

export interface Job {
  id: number; kind: string; state: "running" | "done" | "failed" | "stopped" | "paused" | "interrupted";
  progress_done: number; progress_total: number | null; label: string | null; error: string | null;
  result: any; options: any; metrics?: Metrics | null; created_at: string; updated_at: string;
}

export interface Metrics {
  requests?: number; writes?: number; rate_limited?: number; retries?: number; requests_per_min?: number;
  latency_ms_p50?: number | null; latency_ms_p95?: number | null; items_done?: number; items_total?: number;
  workers?: number; pages?: number; comments?: number; files?: number; failed?: number; held?: number; recovered?: number;
}

export interface Option { id: string; label: string; effect: string }
export interface Finding {
  id: string; area: string; severity: "info" | "low" | "medium" | "high"; title: string; happens: string;
  count: number | null; examples: string[]; options: Option[]; recommended: string | null; needs_decision: boolean;
  manual?: boolean; dismissed?: number;
  items?: { id: string; issue_key: string; where: string; kind: string; certainty: string; excerpt: string; reason: string }[];
  decision: { choice: string; note: string | null; decided_by: string; decided_at: string } | null;
}
export interface Preflight {
  report: { generated_at: string; issues: number; findings: Finding[]; workspace: { file_cap: number | null; members: number | null } } | null;
  version?: number; status?: "draft" | "approved"; approved_at?: string | null; approved_by?: string | null;
  current?: boolean; undecided?: string[];
}

export interface Migration {
  id: string; name: string; state: string; notion: string | null; plan_version: number | null;
  source: { kind: string; url?: string; project?: string; flavor?: string };
  latest_plan: { version: number; status: string } | null;
  counts: { issues: number; fields: number; files: number; pages: number; failed: number; ledger: number; people: number; repairs: number };
  job: Job | null;
  last_run: Job | null;
  scan_findings: { hidden_referenced: Record<string, string[]>; missing_keys: string[] } | null;
  report: { signed: boolean; current?: boolean; version?: number; signer?: string; role?: string; signed_at?: string };
  policy: "ai_allowed" | "local_only";
  preflight: { version: number; status: string; current: boolean; undecided: number; ready: boolean } | null;
  record_url: string | null; restricted_url: string | null;
  updated_at: string;
}

export interface LedgerRow {
  issue_key: string; field_id: string; item_type: string; status: Status; severity: string | null;
  expected: number; needs_review: number; source_summary: string; notion_summary: string; reason: string;
  meaning_verdict: { verdict: string; reason?: string; quote_jira?: string; quote_notion?: string; source?: string } | null;
  decision: { decision: string; note: string; by: string; at: string } | null; verified_at: string;
}

function csrf(): string {
  return document.cookie.split("; ").find((c) => c.startsWith("csrftoken="))?.split("=")[1] ?? "";
}

async function request<T>(method: string, url: string, body?: unknown): Promise<T> {
  const res = await fetch(url, {
    method,
    headers: { "Content-Type": "application/json", "X-CSRFToken": csrf() },
    body: body === undefined ? undefined : JSON.stringify(body),
    credentials: "same-origin",
  });
  const text = await res.text();
  let data: any = null;
  try { data = text ? JSON.parse(text) : null; } catch { /* not JSON */ }
  if (!res.ok) {
    throw new Error(data?.error ?? (res.status === 403 ? "The request was refused (security token). Reload the page." :
      `The server answered ${res.status}. Is the Django server running?`));
  }
  return data as T;
}

export const api = {
  get: <T,>(url: string) => request<T>("GET", url),
  post: <T,>(url: string, body: unknown = {}) => request<T>("POST", url, body),
};

export const m = (id: string) => `/api/migrations/${encodeURIComponent(id)}`;
