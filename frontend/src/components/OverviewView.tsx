import type {
  ChangeInfo,
  HealthInfo,
  Incident,
  NavSection,
  PipelineMetrics,
  ServiceItem,
} from "../types";
import { formatAge, formatDateTime, humanize, riskClass, shortSha } from "../utils";

interface Props {
  incidents: Incident[];
  changes: ChangeInfo[];
  services: ServiceItem[];
  health: HealthInfo | null;
  metrics: PipelineMetrics | null;
  onSelectIncident: (id: string) => void;
  onNavigate: (section: NavSection) => void;
}

export function OverviewView({
  incidents,
  changes,
  services,
  health,
  metrics,
  onSelectIncident,
  onNavigate,
}: Props) {
  const activeIncidents = incidents.filter(
    (inc) => inc.status === "open" || inc.status === "investigating",
  );
  const criticalIncidents = activeIncidents.filter(
    (inc) => inc.severity === "critical" || inc.risk_score >= 70,
  );
  const deployments = changes.filter((ch) => ch.change_type === "deploy");
  const failedBuilds = changes.filter(
    (ch) => ch.change_type === "build_failure" || ch.status === "failed",
  );
  const infraChanges = changes.filter(
    (ch) => ch.change_type === "infra" || ch.change_type === "config",
  );

  // Risk distribution across stored incidents (real backend scores)
  const riskHigh = incidents.filter((inc) => inc.risk_score >= 70).length;
  const riskWarn = incidents.filter((inc) => inc.risk_score >= 35 && inc.risk_score < 70).length;
  const riskLow = incidents.filter((inc) => inc.risk_score < 35).length;
  const totalRiskCount = Math.max(1, incidents.length);

  return (
    <div className="detail-stack">
      <div className="page-header">
        <div>
          <h1>Operational Overview</h1>
          <div className="page-subtitle">
            Deterministic change-failure telemetry, active incidents, and selective AI pipeline health
          </div>
        </div>
        <div className="panel-head-actions">
          <button
            type="button"
            className="btn btn-ghost btn-sm"
            onClick={() => onNavigate("risk")}
          >
            Evaluate Deploy Risk
          </button>
          <button
            type="button"
            className="btn btn-primary btn-sm"
            onClick={() => onNavigate("incidents")}
          >
            Open Incidents ({activeIncidents.length})
          </button>
        </div>
      </div>

      {/* 6-metric strip */}
      <section className="kpi-strip" aria-label="Operational KPIs">
        <div className="kpi-cell">
          <span className="kpi-label">Active Incidents</span>
          <span className={`kpi-value ${activeIncidents.length > 0 ? "kpi-value-warn" : "kpi-value-ok"}`}>
            {activeIncidents.length}
          </span>
          <span className="kpi-hint">{incidents.length} total recorded</span>
        </div>
        <div className="kpi-cell">
          <span className="kpi-label">Critical / High Risk</span>
          <span className={`kpi-value ${criticalIncidents.length > 0 ? "kpi-value-bad" : "kpi-value-ok"}`}>
            {criticalIncidents.length}
          </span>
          <span className="kpi-hint">Severity critical or risk ≥ 70</span>
        </div>
        <div className="kpi-cell">
          <span className="kpi-label">Recent Deployments</span>
          <span className="kpi-value">{deployments.length}</span>
          <span className="kpi-hint">Tracked in change history</span>
        </div>
        <div className="kpi-cell">
          <span className="kpi-label">Failed Builds / Changes</span>
          <span className={`kpi-value ${failedBuilds.length > 0 ? "kpi-value-warn" : ""}`}>
            {failedBuilds.length}
          </span>
          <span className="kpi-hint">Build failures &amp; failed rollouts</span>
        </div>
        <div className="kpi-cell">
          <span className="kpi-label">Infra &amp; Config Changes</span>
          <span className="kpi-value">{infraChanges.length}</span>
          <span className="kpi-hint">Tracked drift &amp; config edits</span>
        </div>
        <div className="kpi-cell">
          <span className="kpi-label">System Health</span>
          <span
            className={`kpi-value ${
              health?.status === "ok" && (metrics?.hot_path_ai_calls ?? 0) === 0
                ? "kpi-value-ok"
                : "kpi-value-warn"
            }`}
          >
            {health ? health.status.toUpperCase() : "—"}
          </span>
          <span className="kpi-hint">
            {health ? `WAL · ${health.table_count} tables` : "Checking…"} · 0 hot-path AI
          </span>
        </div>
      </section>

      <div className="overview-grid">
        {/* Risk Distribution + Service Health */}
        <section className="panel">
          <div className="panel-head">
            <div>
              <h3>Risk Distribution &amp; Service Health</h3>
              <div className="muted small">
                Computed from persisted incident risk scores and registered service states
              </div>
            </div>
            <span className="chip">{services.length} services</span>
          </div>

          <div className="risk-dist-bars">
            <div className="risk-dist-stacked" aria-label="Incident risk distribution">
              {incidents.length > 0 ? (
                <>
                  <div
                    className="risk-seg-critical"
                    style={{ width: `${(riskHigh / totalRiskCount) * 100}%` }}
                    title={`High/Critical (≥70): ${riskHigh}`}
                  />
                  <div
                    className="risk-seg-warn"
                    style={{ width: `${(riskWarn / totalRiskCount) * 100}%` }}
                    title={`Warning (35-69): ${riskWarn}`}
                  />
                  <div
                    className="risk-seg-ok"
                    style={{ width: `${(riskLow / totalRiskCount) * 100}%` }}
                    title={`Low (<35): ${riskLow}`}
                  />
                </>
              ) : null}
            </div>
            <div className="risk-dist-legend">
              <div className="risk-dist-item">
                <div className="xsmall muted">BLOCK / CRITICAL (≥70)</div>
                <div className="tabular" style={{ fontWeight: 700, fontSize: 16 }}>
                  {riskHigh}
                </div>
              </div>
              <div className="risk-dist-item">
                <div className="xsmall muted">WARNING (35–69)</div>
                <div className="tabular" style={{ fontWeight: 700, fontSize: 16 }}>
                  {riskWarn}
                </div>
              </div>
              <div className="risk-dist-item">
                <div className="xsmall muted">LOW (&lt;35)</div>
                <div className="tabular" style={{ fontWeight: 700, fontSize: 16 }}>
                  {riskLow}
                </div>
              </div>
            </div>
          </div>

          <h4>Services Status</h4>
          {services.length === 0 ? (
            <div className="empty-inline">No services registered yet.</div>
          ) : (
            <div className="table-wrap">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>Service</th>
                    <th>Tier</th>
                    <th>Active</th>
                    <th>Max Risk</th>
                  </tr>
                </thead>
                <tbody>
                  {services.slice(0, 6).map((svc) => (
                    <tr key={svc.id}>
                      <td>
                        <span className="sev-inline">
                          <span
                            className={`dot ${
                              svc.active_incidents === 0
                                ? "dot-ok"
                                : svc.max_risk_score >= 70
                                  ? "dot-bad"
                                  : "dot-warn"
                            }`}
                          />
                          <strong>{svc.name}</strong>
                        </span>
                      </td>
                      <td>
                        <span className="type-chip">{svc.tier}</span>
                      </td>
                      <td className="tabular">{svc.active_incidents}</td>
                      <td className={`tabular ${riskClass(svc.max_risk_score)}`}>
                        {svc.max_risk_score.toFixed(1)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>

        {/* Pipeline & AI Guardrails */}
        <section className="panel">
          <div className="panel-head">
            <div>
              <h3>Ingestion &amp; Selective AI Guardrails</h3>
              <div className="muted small">
                Live pipeline counters from GET /api/v1/metrics/pipeline
              </div>
            </div>
            <button
              type="button"
              className="btn btn-ghost btn-sm"
              onClick={() => onNavigate("settings")}
            >
              Full Metrics
            </button>
          </div>

          {!metrics ? (
            <div className="empty-inline">Loading pipeline metrics…</div>
          ) : (
            <div className="guardrail-grid">
              <div className="guardrail-item">
                <div className="xsmall muted">HOT-PATH AI CALLS</div>
                <div
                  className={`tabular ${
                    metrics.hot_path_ai_calls > 0 ? "kpi-value-bad" : "kpi-value-ok"
                  }`}
                  style={{ fontWeight: 700, fontSize: 16 }}
                >
                  {metrics.hot_path_ai_calls}
                </div>
                <div className="xsmall muted">Invariant: must stay 0</div>
              </div>
              <div className="guardrail-item">
                <div className="xsmall muted">QUEUE DEPTH</div>
                <div className="tabular" style={{ fontWeight: 700, fontSize: 16 }}>
                  {metrics.queue_depth}/{metrics.queue_capacity}
                </div>
                <div className="xsmall muted">
                  {metrics.events_persisted} persisted · {metrics.ingestion_deduplicated} dedup
                </div>
              </div>
              <div className="guardrail-item">
                <div className="xsmall muted">AI BREAKER</div>
                <div className="tabular" style={{ fontWeight: 700, fontSize: 16 }}>
                  {metrics.ai_breaker}
                </div>
                <div className="xsmall muted">
                  {metrics.ai_calls_total} LLM calls · {Math.round(metrics.cache_hit_rate * 100)}% cache
                </div>
              </div>
              <div className="guardrail-item">
                <div className="xsmall muted">WORKERS</div>
                <div className="tabular" style={{ fontWeight: 700, fontSize: 15 }}>
                  {metrics.deterministic_worker_count} det / {metrics.ai_concurrency_limit} AI
                </div>
                <div className="xsmall muted">DLQ: {metrics.dlq_count}</div>
              </div>
              <div className="guardrail-item">
                <div className="xsmall muted">GATE DECISIONS</div>
                <div className="tabular" style={{ fontWeight: 700, fontSize: 15 }}>
                  {metrics.gate_enqueued} / {metrics.gate_evaluations}
                </div>
                <div className="xsmall muted">Fallback: {metrics.fallback_written}</div>
              </div>
              <div className="guardrail-item">
                <div className="xsmall muted">HINDSIGHT MEMORY</div>
                <div className="tabular" style={{ fontWeight: 700, fontSize: 15 }}>
                  {metrics.hindsight?.configured ? metrics.hindsight.status : "disabled"}
                </div>
                <div className="xsmall muted">
                  {metrics.hindsight?.configured
                    ? `retain ${metrics.hindsight.metrics.retain_submitted} · recall ${metrics.hindsight.metrics.recall_calls}`
                    : "Optional long-term memory"}
                </div>
              </div>
            </div>
          )}
        </section>
      </div>

      {/* Recent Active Incidents Table */}
      <section className="panel panel-flush">
        <div className="panel-head">
          <div>
            <h3>Active &amp; Recent Incidents</h3>
            <div className="muted small">Click any row to inspect correlated changes and evidence</div>
          </div>
          <button
            type="button"
            className="btn btn-ghost btn-sm"
            onClick={() => onNavigate("incidents")}
          >
            View all incidents
          </button>
        </div>
        {incidents.length === 0 ? (
          <div style={{ padding: 16 }}>
            <div className="empty-inline">
              No incidents detected yet. Healthy telemetry does not create incidents.
            </div>
          </div>
        ) : (
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>Incident ID</th>
                  <th>Service</th>
                  <th>Severity</th>
                  <th>Risk</th>
                  <th>Status</th>
                  <th>Related Change</th>
                  <th>Updated</th>
                </tr>
              </thead>
              <tbody>
                {incidents.slice(0, 8).map((inc) => (
                  <tr
                    key={inc.id}
                    className="data-table-row-clickable"
                    onClick={() => onSelectIncident(inc.id)}
                  >
                    <td className="mono">{inc.id}</td>
                    <td>
                      <strong>{inc.primary_service_name}</strong>
                      <div className="small muted">{inc.title}</div>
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
                      <span className={`risk-inline ${riskClass(inc.risk_score)}`}>
                        {inc.risk_score.toFixed(1)}
                      </span>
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
                            {inc.top_correlation.change.diff_summary ||
                              inc.top_correlation.change.version_tag ||
                              shortSha(inc.top_correlation.change.commit_sha)}
                          </span>
                        </div>
                      ) : (
                        <span className="muted small">None in 60m window</span>
                      )}
                    </td>
                    <td className="small muted">{formatAge(inc.last_seen_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {/* Recent Deployments & Changes */}
      <section className="panel panel-flush">
        <div className="panel-head">
          <div>
            <h3>Recent Deployments &amp; Infrastructure Changes</h3>
            <div className="muted small">Latest materialized change events across all services</div>
          </div>
          <button
            type="button"
            className="btn btn-ghost btn-sm"
            onClick={() => onNavigate("deployments")}
          >
            View change history
          </button>
        </div>
        {changes.length === 0 ? (
          <div style={{ padding: 16 }}>
            <div className="empty-inline">No deployments or changes recorded yet.</div>
          </div>
        ) : (
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>Time</th>
                  <th>Type</th>
                  <th>Service</th>
                  <th>Summary / Commit</th>
                  <th>Status</th>
                </tr>
              </thead>
              <tbody>
                {changes.slice(0, 8).map((ch) => (
                  <tr key={ch.id}>
                    <td className="mono small muted">{formatDateTime(ch.occurred_at)}</td>
                    <td>
                      <span className="type-chip">{humanize(ch.change_type)}</span>
                    </td>
                    <td>
                      <strong>{ch.service_name}</strong>
                    </td>
                    <td>
                      <div>{ch.diff_summary || ch.version_tag || "—"}</div>
                      <div className="mono small muted">
                        {shortSha(ch.commit_sha)}
                        {ch.actor ? ` · ${ch.actor}` : ""}
                      </div>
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
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}
