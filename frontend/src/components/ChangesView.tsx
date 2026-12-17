import { useMemo, useState } from "react";
import type { ChangeInfo, Incident, ServiceItem } from "../types";
import { formatDateTime, humanize, riskClass, shortSha } from "../utils";

export type ChangeViewMode = "deployments" | "builds" | "infra";

interface Props {
  mode: ChangeViewMode;
  changes: ChangeInfo[];
  incidents: Incident[];
  services: ServiceItem[];
  search: string;
  environment: string;
  onSelectIncident: (incidentId: string) => void;
  onRefresh: () => void;
}

const MODE_META: Record<
  ChangeViewMode,
  { title: string; subtitle: string; empty: string }
> = {
  deployments: {
    title: "Deployments",
    subtitle: "Chronological service rollouts, commit SHAs, and correlated downstream failures",
    empty: "No deployments recorded yet.",
  },
  builds: {
    title: "Build Failures",
    subtitle: "CI/CD build failures tracked against subsequent service incidents",
    empty: "No build failures recorded.",
  },
  infra: {
    title: "Infrastructure & Configuration Changes",
    subtitle: "Infrastructure mutations and configuration updates tracked for outage correlation",
    empty: "No infrastructure or configuration changes recorded.",
  },
};

export function ChangesView({
  mode,
  changes,
  incidents,
  services,
  search,
  environment,
  onSelectIncident,
  onRefresh,
}: Props) {
  const [serviceFilter, setServiceFilter] = useState("");
  const [statusFilter, setStatusFilter] = useState("");

  // Map change_id -> linked incidents from loaded incident correlations
  const linkedIncidentsByChange = useMemo(() => {
    const map = new Map<string, Incident[]>();
    for (const inc of incidents) {
      const chId = inc.top_correlation?.change_id;
      if (chId) {
        const list = map.get(chId) ?? [];
        list.push(inc);
        map.set(chId, list);
      }
    }
    return map;
  }, [incidents]);

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase();
    return changes.filter((ch) => {
      if (mode === "deployments" && ch.change_type !== "deploy") return false;
      if (mode === "builds" && ch.change_type !== "build_failure" && ch.status !== "failed") {
        return false;
      }
      if (mode === "infra" && ch.change_type !== "infra" && ch.change_type !== "config") {
        return false;
      }
      if (serviceFilter && ch.service_id !== serviceFilter && ch.service_name !== serviceFilter) {
        return false;
      }
      if (statusFilter && ch.status !== statusFilter) return false;
      if (environment && ch.environment && ch.environment !== environment) return false;
      if (q) {
        const hay = `${ch.id} ${ch.service_name} ${ch.commit_sha} ${ch.version_tag} ${ch.diff_summary} ${ch.actor} ${ch.changed_components.join(" ")}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }, [changes, mode, serviceFilter, statusFilter, environment, search]);

  const meta = MODE_META[mode];

  return (
    <div className="detail-stack">
      <div className="page-header">
        <div>
          <h1>{meta.title}</h1>
          <div className="page-subtitle">{meta.subtitle}</div>
        </div>
        <button type="button" className="btn btn-ghost btn-sm" onClick={onRefresh}>
          Refresh
        </button>
      </div>

      <div className="toolbar">
        <label className="field">
          <span>Service</span>
          <select
            value={serviceFilter}
            onChange={(event) => setServiceFilter(event.target.value)}
          >
            <option value="">All services</option>
            {services.map((svc) => (
              <option key={svc.id} value={svc.id}>
                {svc.name}
              </option>
            ))}
          </select>
        </label>
        <label className="field">
          <span>Change status</span>
          <select
            value={statusFilter}
            onChange={(event) => setStatusFilter(event.target.value)}
          >
            <option value="">All statuses</option>
            <option value="success">Success</option>
            <option value="failed">Failed</option>
            <option value="rolled_back">Rolled back</option>
          </select>
        </label>
        <div className="muted small" style={{ marginLeft: "auto" }}>
          Showing {filtered.length} record{filtered.length === 1 ? "" : "s"}
        </div>
      </div>

      <section className="panel panel-flush">
        {filtered.length === 0 ? (
          <div style={{ padding: 16 }}>
            <div className="empty-inline">{meta.empty}</div>
          </div>
        ) : (
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>Occurred</th>
                  <th>Service</th>
                  <th>Type</th>
                  <th>What Changed</th>
                  <th>Actor / Ref</th>
                  <th>Pre-Risk</th>
                  <th>Status</th>
                  <th>Followed by Incident</th>
                </tr>
              </thead>
              <tbody>
                {filtered.map((ch) => {
                  const linked = linkedIncidentsByChange.get(ch.id) ?? [];
                  return (
                    <tr key={ch.id}>
                      <td className="mono small muted">{formatDateTime(ch.occurred_at)}</td>
                      <td>
                        <strong>{ch.service_name}</strong>
                        {ch.environment ? (
                          <div className="xsmall muted">{ch.environment}</div>
                        ) : null}
                      </td>
                      <td>
                        <span className="type-chip">{humanize(ch.change_type)}</span>
                      </td>
                      <td>
                        <div>{ch.diff_summary || "No diff summary provided"}</div>
                        {ch.changed_components.length > 0 ? (
                          <div className="chip-row">
                            {ch.changed_components.map((comp) => (
                              <span key={comp} className="chip">
                                {comp}
                              </span>
                            ))}
                          </div>
                        ) : null}
                      </td>
                      <td>
                        <div className="mono small">{shortSha(ch.commit_sha)}</div>
                        <div className="xsmall muted">
                          {ch.version_tag || ch.id}
                          {ch.actor ? ` · ${ch.actor}` : ""}
                        </div>
                      </td>
                      <td className={`tabular ${riskClass(ch.pre_risk_score)}`}>
                        {ch.pre_risk_score.toFixed(1)}
                      </td>
                      <td>
                        <span
                          className={`status-badge ${
                            ch.status === "failed"
                              ? "status-open"
                              : ch.status === "rolled_back"
                                ? "status-mitigated"
                                : "status-resolved"
                          }`}
                        >
                          {humanize(ch.status)}
                        </span>
                      </td>
                      <td>
                        {linked.length > 0 ? (
                          <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                            {linked.map((inc) => (
                              <button
                                key={inc.id}
                                type="button"
                                className="link-btn small mono"
                                onClick={() => onSelectIncident(inc.id)}
                                title={inc.title}
                              >
                                {inc.id} (risk {inc.risk_score.toFixed(0)})
                              </button>
                            ))}
                          </div>
                        ) : (
                          <span className="muted small">None correlated</span>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}
