import { useMemo, useState } from "react";
import type { Incident, IncidentDetail } from "../types";
import { formatAge, humanize, riskClass } from "../utils";
import { InvestigationPanel } from "./InvestigationPanel";

interface Props {
  incidents: Incident[];
  selectedId: string | null;
  detail: IncidentDetail | null;
  search: string;
  actionBusy: string | null;
  onSelectIncident: (id: string) => void;
  onOpenFullIncident: (id: string) => void;
  onInvestigate: () => void;
}

export function InvestigationsView({
  incidents,
  selectedId,
  detail,
  search,
  actionBusy,
  onSelectIncident,
  onOpenFullIncident,
  onInvestigate,
}: Props) {
  const [aiFilter, setAiFilter] = useState("");

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase();
    return incidents.filter((inc) => {
      if (aiFilter && inc.ai_status !== aiFilter) return false;
      if (q) {
        const hay = `${inc.id} ${inc.title} ${inc.primary_service_name} ${inc.ai_status}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }, [incidents, aiFilter, search]);

  return (
    <div className="detail-stack">
      <div className="page-header">
        <div>
          <h1>AI Investigations</h1>
          <div className="page-subtitle">
            Single selective SLAPP Investigator agent · gated by risk ≥ 70, critical severity, or
            multi-service blast radius
          </div>
        </div>
      </div>

      <div className="toolbar">
        <label className="field">
          <span>AI Gate Status</span>
          <select value={aiFilter} onChange={(event) => setAiFilter(event.target.value)}>
            <option value="">All statuses</option>
            <option value="completed">Completed (LLM)</option>
            <option value="cached">Cached (15m novelty cache)</option>
            <option value="failed">Fallback / Failed</option>
            <option value="queued">Queued</option>
            <option value="running">Running</option>
            <option value="not_needed">Not needed (below gate)</option>
          </select>
        </label>
        <div className="muted small" style={{ marginLeft: "auto" }}>
          {filtered.length} incident{filtered.length === 1 ? "" : "s"}
        </div>
      </div>

      <section className="panel panel-flush">
        {filtered.length === 0 ? (
          <div style={{ padding: 16 }}>
            <div className="empty-inline">No incidents match the selected AI status filter.</div>
          </div>
        ) : (
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>Incident</th>
                  <th>Service</th>
                  <th>Risk</th>
                  <th>AI Status</th>
                  <th>Last Seen</th>
                  <th>Action</th>
                </tr>
              </thead>
              <tbody>
                {filtered.map((inc) => (
                  <tr
                    key={inc.id}
                    className={`data-table-row-clickable ${
                      inc.id === selectedId ? "data-table-row-selected" : ""
                    }`}
                    onClick={() => onSelectIncident(inc.id)}
                  >
                    <td>
                      <div className="mono">{inc.id}</div>
                      <div className="small secondary">{inc.title}</div>
                    </td>
                    <td>
                      <strong>{inc.primary_service_name}</strong>
                    </td>
                    <td className={`tabular ${riskClass(inc.risk_score)}`}>
                      {inc.risk_score.toFixed(1)}
                    </td>
                    <td>
                      <span className="chip mono">{humanize(inc.ai_status)}</span>
                    </td>
                    <td className="small muted">{formatAge(inc.last_seen_at)}</td>
                    <td>
                      <button
                        type="button"
                        className="link-btn small"
                        onClick={(event) => {
                          event.stopPropagation();
                          onOpenFullIncident(inc.id);
                        }}
                      >
                        Full detail →
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {detail && detail.incident.id === selectedId ? (
        <InvestigationPanel
          incident={detail.incident}
          investigation={detail.ai_investigation}
          correlations={detail.correlations}
          busy={actionBusy === "investigate"}
          onInvestigate={onInvestigate}
        />
      ) : (
        <section className="panel">
          <div className="empty-inline">
            Select an incident row above to review its structured investigation, verified evidence,
            and Hindsight historical context.
          </div>
        </section>
      )}
    </div>
  );
}
