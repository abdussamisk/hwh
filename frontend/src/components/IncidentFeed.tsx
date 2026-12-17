import type { Incident } from "../types";
import { formatAge, humanize, riskClass, severityClass, statusClass } from "../utils";

export interface IncidentFilters {
  status: string;
  minRisk: number;
  service: string;
}

interface Props {
  incidents: Incident[];
  total: number;
  filters: IncidentFilters;
  services: string[];
  selectedId: string | null;
  loading: boolean;
  error: string | null;
  onFiltersChange: (filters: IncidentFilters) => void;
  onSelect: (id: string) => void;
  onRefresh: () => void;
}

export function IncidentFeed({
  incidents,
  total,
  filters,
  services,
  selectedId,
  loading,
  error,
  onFiltersChange,
  onSelect,
  onRefresh,
}: Props) {
  return (
    <section className="panel feed-panel">
      <div className="panel-head">
        <div>
          <h2>Incident Feed</h2>
          <div className="muted small">
            {total} incident{total === 1 ? "" : "s"} match filters
          </div>
        </div>
        <button type="button" className="btn btn-ghost btn-sm" onClick={onRefresh} disabled={loading}>
          {loading ? "Loading…" : "Refresh"}
        </button>
      </div>

      <div className="filters">
        <label>
          <span>Status</span>
          <select
            value={filters.status}
            onChange={(event) => onFiltersChange({ ...filters, status: event.target.value })}
          >
            <option value="">All statuses</option>
            <option value="open,investigating">Active (open + investigating)</option>
            <option value="open">Open</option>
            <option value="investigating">Investigating</option>
            <option value="mitigated">Mitigated</option>
            <option value="resolved">Resolved</option>
          </select>
        </label>
        <label>
          <span>Min risk</span>
          <div className="range-row">
            <input
              type="range"
              min={0}
              max={100}
              step={5}
              value={filters.minRisk}
              onChange={(event) =>
                onFiltersChange({ ...filters, minRisk: Number(event.target.value) })
              }
            />
            <span className="range-value">{filters.minRisk}</span>
          </div>
        </label>
        <label>
          <span>Service</span>
          <select
            value={filters.service}
            onChange={(event) => onFiltersChange({ ...filters, service: event.target.value })}
          >
            <option value="">All services</option>
            {services.map((service) => (
              <option key={service} value={service}>
                {service}
              </option>
            ))}
          </select>
        </label>
      </div>

      {error ? <div className="alert alert-error">{error}</div> : null}

      <div className="incident-list">
        {!loading && incidents.length === 0 ? (
          <div className="empty-state">
            <div className="empty-title">No incidents match</div>
            <div className="muted small">
              Ingest a failing deploy + error burst to see deterministic correlation in action.
            </div>
          </div>
        ) : null}
        {incidents.map((incident) => (
          <button
            key={incident.id}
            type="button"
            className={`incident-card ${incident.id === selectedId ? "incident-card-selected" : ""}`}
            onClick={() => onSelect(incident.id)}
          >
            <div className="incident-card-top">
              <span className={severityClass(incident.severity)}>{incident.severity}</span>
              <span className={`risk-pill ${riskClass(incident.risk_score)}`}>
                risk {incident.risk_score.toFixed(0)}
              </span>
              <span className={statusClass(incident.status)}>{humanize(incident.status)}</span>
            </div>
            <div className="incident-title">{incident.title}</div>
            <div className="incident-meta">
              <span>
                <strong>{incident.primary_service_name}</strong>
              </span>
              <span>· {formatAge(incident.last_seen_at)}</span>
              <span className="ai-chip" title={`AI investigation status: ${incident.ai_status}`}>
                AI: {humanize(incident.ai_status)}
              </span>
            </div>
            {incident.affected_services.length > 1 ? (
              <div className="incident-affected small muted">
                Affected: {incident.affected_services.join(", ")}
              </div>
            ) : null}
            {incident.top_correlation ? (
              <div className="incident-corr small">
                <span className="corr-arrow">↳</span>{" "}
                <span>
                  {incident.top_correlation.change.change_type} on{" "}
                  <strong>{incident.top_correlation.change.service_name}</strong>:{" "}
                  {incident.top_correlation.change.diff_summary ||
                    incident.top_correlation.change.version_tag ||
                    "—"}
                </span>
                <span className="corr-score">
                  {incident.top_correlation.correlation_score.toFixed(2)}
                </span>
              </div>
            ) : null}
          </button>
        ))}
      </div>
    </section>
  );
}
