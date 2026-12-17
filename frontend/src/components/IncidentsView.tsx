import { useMemo, useState } from "react";
import type { FeedbackResponse, Incident, IncidentDetail, IncidentStatus, Topology } from "../types";
import { formatAge, formatDateTime, humanize, riskClass, shortSha } from "../utils";
import { IncidentDetailPanel } from "./IncidentDetailPanel";
import type { IncidentFilters } from "./IncidentFeed";

type SortKey = "risk" | "started" | "updated" | "severity";

interface Props {
  incidents: Incident[];
  total: number;
  filters: IncidentFilters;
  services: string[];
  search: string;
  selectedId: string | null;
  detail: IncidentDetail | null;
  topology: Topology | null;
  loading: boolean;
  detailLoading: boolean;
  error: string | null;
  detailError: string | null;
  actionError: string | null;
  actionBusy: string | null;
  feedbackResult: FeedbackResponse | null;
  feedbackError: string | null;
  onFiltersChange: (filters: IncidentFilters) => void;
  onSelect: (id: string) => void;
  onRefresh: () => void;
  onInvestigate: () => void;
  onConfirmChange: (changeId: string | null) => void;
  onFeedback: (body: { confirmed_change_id?: string | null; status?: IncidentStatus; notes?: string }) => void;
}

const SEV_ORDER: Record<string, number> = { critical: 3, error: 2, warning: 1 };

export function IncidentsView({
  incidents,
  total,
  filters,
  services,
  search,
  selectedId,
  detail,
  topology,
  loading,
  detailLoading,
  error,
  detailError,
  actionError,
  actionBusy,
  feedbackResult,
  feedbackError,
  onFiltersChange,
  onSelect,
  onRefresh,
  onInvestigate,
  onConfirmChange,
  onFeedback,
}: Props) {
  const [severityFilter, setSeverityFilter] = useState("");
  const [sortBy, setSortBy] = useState<SortKey>("risk");
  const [sortDesc, setSortDesc] = useState(true);

  function toggleSort(key: SortKey) {
    if (sortBy === key) {
      setSortDesc((prev) => !prev);
    } else {
      setSortBy(key);
      setSortDesc(true);
    }
  }

  const displayed = useMemo(() => {
    const q = search.trim().toLowerCase();
    const list = incidents.filter((inc) => {
      if (severityFilter && inc.severity !== severityFilter) return false;
      if (q) {
        const corrText = inc.top_correlation
          ? `${inc.top_correlation.change.diff_summary} ${inc.top_correlation.change.commit_sha} ${inc.top_correlation.change.service_name}`
          : "";
        const hay = `${inc.id} ${inc.title} ${inc.primary_service_name} ${inc.primary_service_id} ${inc.fingerprint} ${corrText}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });

    list.sort((a, b) => {
      let cmp = 0;
      if (sortBy === "risk") cmp = a.risk_score - b.risk_score;
      else if (sortBy === "started") cmp = new Date(a.started_at).getTime() - new Date(b.started_at).getTime();
      else if (sortBy === "updated") cmp = new Date(a.last_seen_at).getTime() - new Date(b.last_seen_at).getTime();
      else if (sortBy === "severity") cmp = (SEV_ORDER[a.severity] ?? 0) - (SEV_ORDER[b.severity] ?? 0);
      return sortDesc ? -cmp : cmp;
    });
    return list;
  }, [incidents, severityFilter, search, sortBy, sortDesc]);

  const sortArrow = (key: SortKey) => (sortBy === key ? (sortDesc ? "↓" : "↑") : "");

  return (
    <div className="detail-stack">
      <div className="page-header">
        <div>
          <h1>Incidents</h1>
          <div className="page-subtitle">
            {displayed.length} shown ({total} matching backend filters) · click a row to inspect evidence,
            blast radius, and AI analysis
          </div>
        </div>
        <button type="button" className="btn btn-ghost btn-sm" onClick={onRefresh} disabled={loading}>
          {loading ? "Refreshing…" : "Refresh"}
        </button>
      </div>

      {/* Filters Toolbar */}
      <div className="toolbar">
        <label className="field">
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

        <label className="field">
          <span>Severity</span>
          <select
            value={severityFilter}
            onChange={(event) => setSeverityFilter(event.target.value)}
          >
            <option value="">All severities</option>
            <option value="critical">Critical</option>
            <option value="error">Error</option>
            <option value="warning">Warning</option>
          </select>
        </label>

        <label className="field">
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

        <label className="field">
          <span>Min Risk ({filters.minRisk})</span>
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
          </div>
        </label>
      </div>

      {error ? <div className="alert alert-error">{error}</div> : null}

      {/* Professional Incident Table */}
      <section className="panel panel-flush">
        {!loading && displayed.length === 0 ? (
          <div style={{ padding: 16 }}>
            <div className="empty-inline">
              No incidents match the active filters. Adjust filters or ingest telemetry/change events.
            </div>
          </div>
        ) : (
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>Incident ID</th>
                  <th>Service</th>
                  <th>
                    <button type="button" className="th-sort" onClick={() => toggleSort("severity")}>
                      Severity {sortArrow("severity")}
                    </button>
                  </th>
                  <th>
                    <button type="button" className="th-sort" onClick={() => toggleSort("risk")}>
                      Risk Score {sortArrow("risk")}
                    </button>
                  </th>
                  <th>Status</th>
                  <th>Related Deployment / Change</th>
                  <th>
                    <button type="button" className="th-sort" onClick={() => toggleSort("started")}>
                      First Detected {sortArrow("started")}
                    </button>
                  </th>
                  <th>
                    <button type="button" className="th-sort" onClick={() => toggleSort("updated")}>
                      Last Updated {sortArrow("updated")}
                    </button>
                  </th>
                </tr>
              </thead>
              <tbody>
                {displayed.map((inc) => {
                  const selected = inc.id === selectedId;
                  return (
                    <tr
                      key={inc.id}
                      className={`data-table-row-clickable ${
                        selected ? "data-table-row-selected" : ""
                      }`}
                      onClick={() => onSelect(inc.id)}
                    >
                      <td className="mono">{inc.id}</td>
                      <td>
                        <strong>{inc.primary_service_name}</strong>
                        <div className="small secondary">{inc.title}</div>
                      </td>
                      <td>
                        <span className="sev-inline">
                          <span
                            className={`dot ${
                              inc.severity === "critical"
                                ? "dot-bad"
                                : inc.severity === "error"
                                  ? "dot-warn"
                                  : ""
                            }`}
                          />
                          {inc.severity}
                        </span>
                      </td>
                      <td>
                        <div className={`risk-inline ${riskClass(inc.risk_score)}`}>
                          <span>{inc.risk_score.toFixed(1)}</span>
                          <span className="risk-bar-track" aria-hidden="true">
                            <span
                              className="risk-bar-fill"
                              style={{ width: `${Math.min(100, Math.max(4, inc.risk_score))}%` }}
                            />
                          </span>
                        </div>
                      </td>
                      <td>
                        <span className={`status-badge status-${inc.status}`}>
                          {humanize(inc.status)}
                        </span>
                      </td>
                      <td>
                        {inc.top_correlation ? (
                          <div>
                            <span className="type-chip">
                              {humanize(inc.top_correlation.change.change_type)}
                            </span>{" "}
                            <span className="small">
                              {inc.top_correlation.change.service_name} ·{" "}
                              {inc.top_correlation.change.diff_summary ||
                                inc.top_correlation.change.version_tag ||
                                shortSha(inc.top_correlation.change.commit_sha)}
                            </span>
                            <div className="xsmall muted mono">
                              corr {inc.top_correlation.correlation_score.toFixed(2)}
                            </div>
                          </div>
                        ) : (
                          <span className="muted small">—</span>
                        )}
                      </td>
                      <td className="small muted">{formatDateTime(inc.started_at)}</td>
                      <td className="small muted" title={formatDateTime(inc.last_seen_at)}>
                        {formatAge(inc.last_seen_at)}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {/* Incident Inspector */}
      {actionError ? <div className="alert alert-error">{actionError}</div> : null}
      {detailError ? <div className="alert alert-error">{detailError}</div> : null}
      <IncidentDetailPanel
        detail={detail && detail.incident.id === selectedId ? detail : null}
        topology={topology}
        loading={detailLoading}
        actionBusy={actionBusy}
        feedbackResult={feedbackResult}
        feedbackError={feedbackError}
        onInvestigate={onInvestigate}
        onConfirmChange={onConfirmChange}
        onFeedback={onFeedback}
      />
    </div>
  );
}
