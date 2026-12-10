import type { Status } from "../api";
import { TYPE_LABEL } from "./ui";

type Totals = Record<string, Record<Status, number>>;
const ORDER = ["page", "property", "body", "relation", "comment", "file", "calculated", "history"];

/** The proof: for every item type, preserved + changed + lost + unverified = items in Jira. */
export function Equation({ totals, sourceTotals }: { totals: Totals; sourceTotals?: Record<string, number> }) {
  const kinds = Object.keys(totals).sort((a, b) => ORDER.indexOf(a) - ORDER.indexOf(b));
  return (
    <div className="stack">
      <div className="equation" role="table" aria-label="Ledger totals by item type">
        {kinds.map((k) => {
          const t = totals[k];
          const sum = t.preserved + t.changed + t.lost + t.unverified;
          const src = sourceTotals?.[k];
          const adds = src === undefined || src === sum;
          return (
            <div role="row" key={k} style={{ display: "contents" }}>
              <div className="eq-type" role="rowheader">{TYPE_LABEL[k] ?? k}</div>
              <div className="eq-bar" role="cell" aria-label={`${t.preserved} preserved, ${t.changed} changed, ${t.lost} lost, ${t.unverified} could not verify`}>
                {t.preserved > 0 && <span className="p" style={{ flexGrow: t.preserved }} />}
                {t.changed > 0 && <span className="c" style={{ flexGrow: t.changed }} />}
                {t.lost > 0 && <span className="l" style={{ flexGrow: t.lost }} />}
                {t.unverified > 0 && <span className="u" style={{ flexGrow: t.unverified }} />}
              </div>
              <div className="eq-sum" role="cell">
                <span className="c-p">{t.preserved}</span> + <span className="c-c">{t.changed}</span> +{" "}
                <span className="c-l">{t.lost}</span> + <span className="c-u">{t.unverified}</span> ={" "}
                <b style={adds ? undefined : { color: "var(--lost)" }}>{sum.toLocaleString()}</b>
                {!adds && <span className="c-l"> of {src}</span>}
              </div>
            </div>
          );
        })}
      </div>
      <div className="legend">
        <span><i style={{ background: "var(--preserved-bar)" }} />Preserved</span>
        <span><i style={{ background: "var(--changed-bar)" }} />Changed</span>
        <span><i style={{ background: "var(--lost-bar)" }} />Lost</span>
        <span><i style={{ background: "var(--unverified-bar)" }} />Could not verify</span>
      </div>
    </div>
  );
}
