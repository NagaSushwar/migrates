import { ButtonHTMLAttributes, ReactNode } from "react";
import { AlertTriangle, CheckCircle2, Info, Loader2, XCircle } from "lucide-react";
import type { Status } from "../api";

export const STATUS_LABEL: Record<Status, string> = {
  preserved: "Preserved", changed: "Changed", lost: "Lost", unverified: "Could not verify",
};
export const TYPE_LABEL: Record<string, string> = {
  page: "Pages", property: "Properties", body: "Page text", relation: "Links", comment: "Comments",
  file: "Attachments", calculated: "Calculated fields", history: "History",
};

type BtnProps = ButtonHTMLAttributes<HTMLButtonElement> & {
  variant?: "primary" | "secondary" | "ghost" | "danger"; size?: "sm" | "md"; loading?: boolean; icon?: ReactNode;
};

export function Button({ variant = "secondary", size = "md", loading, icon, children, className = "", disabled, ...rest }: BtnProps) {
  const cls = ["btn", variant !== "secondary" && `btn-${variant}`, size === "sm" && "btn-sm", className].filter(Boolean).join(" ");
  return (
    <button className={cls} disabled={disabled || loading} aria-busy={loading || undefined} {...rest}>
      {loading ? <Loader2 size={15} className="spin" aria-hidden /> : icon}
      {children}
    </button>
  );
}

export function StatusBadge({ status }: { status: Status }) {
  return <span className={`badge ${status}`}>{STATUS_LABEL[status]}</span>;
}

export function Severity({ value }: { value: string | null }) {
  if (!value) return <span className="faint">—</span>;
  return <span className={`sev ${value}`}>{value[0].toUpperCase() + value.slice(1)}</span>;
}

export function Notice({ kind = "info", children }: { kind?: "info" | "warn" | "error" | "ok" | "plain"; children: ReactNode }) {
  const Icon = kind === "error" ? XCircle : kind === "warn" ? AlertTriangle : kind === "ok" ? CheckCircle2 : Info;
  return (
    <div className={`notice ${kind}`} role={kind === "error" ? "alert" : undefined}>
      <Icon size={16} aria-hidden />
      <div>{children}</div>
    </div>
  );
}

export function Segmented<T extends string>({ value, onChange, options, label }: {
  value: T; onChange: (v: T) => void; label: string;
  options: { value: T; label: ReactNode; count?: number }[];
}) {
  return (
    <div className="segmented" role="group" aria-label={label}>
      {options.map((o) => (
        <button key={o.value} type="button" aria-pressed={value === o.value} onClick={() => onChange(o.value)}>
          {o.label}
          {o.count !== undefined && <span className="count">{o.count.toLocaleString()}</span>}
        </button>
      ))}
    </div>
  );
}

export function Stat({ value, label }: { value: ReactNode; label: string }) {
  return (
    <div className="stat">
      <div className="v">{value}</div>
      <div className="k">{label}</div>
    </div>
  );
}

export function SkeletonRows({ rows = 4 }: { rows?: number }) {
  return (
    <div className="panel panel-pad stack" aria-busy="true" aria-label="Loading">
      {Array.from({ length: rows }, (_, i) => (
        <div key={i} className="skeleton" style={{ height: 14, width: `${90 - i * 12}%` }} />
      ))}
    </div>
  );
}

export function sourceLabel(s: { kind: string; url?: string; project?: string }) {
  if (s.kind === "local-json") return "Synthetic Jira project";
  const host = s.url ? s.url.replace(/^https?:\/\//, "") : "";
  return `${s.kind === "jira-cloud" ? "Jira Cloud" : "Jira Data Center"} · ${host} · ${s.project ?? ""}`;
}

export function when(iso?: string | null) {
  if (!iso) return "";
  const d = new Date(iso);
  return d.toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
}
