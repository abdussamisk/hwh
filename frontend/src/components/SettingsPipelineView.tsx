import { useState } from "react";
import type { HealthInfo, PipelineMetrics } from "../types";
import { humanize } from "../utils";

interface Props {
  health: HealthInfo | null;
  healthError: string | null;
  metrics: PipelineMetrics | null;
  apiKeyInput: string;
  onApiKeyInputChange: (val: string) => void;
  onApplyApiKey: () => void;
  onRefreshHealth: () => void;
}

export function SettingsPipelineView({
  health,
  healthError,
  metrics,
  apiKeyInput,
  onApiKeyInputChange,
  onApplyApiKey,
  onRefreshHealth,
}: Props) {
  const [savedNotice, setSavedNotice] = useState(false);

  function saveKey(event: React.FormEvent) {
    event.preventDefault();
    onApplyApiKey();
    setSavedNotice(true);
    window.setTimeout(() => setSavedNotice(false), 2000);
  }

  return (
    <div className="detail-stack">
      <div className="page-header">
        <div>
          <h1>Settings &amp; Pipeline Diagnostics</h1>
          <div className="page-subtitle">
            API authentication, SQLite WAL storage health, ingestion batching, and AI guardrail counters
          </div>
        </div>
        <button type="button" className="btn btn-ghost btn-sm" onClick={onRefreshHealth}>
          Refresh Diagnostics
        </button>
      </div>

      {/* API Key Authentication */}
      <section className="panel">
        <div className="panel-head">
          <div>
            <h3>API Authentication</h3>
            <div className="muted small">
              Sent as <span className="mono">Authorization: Bearer</span> when{" "}
              <span className="mono">SLAPP_API_KEY</span> is enabled on the FastAPI backend
            </div>
          </div>
          {savedNotice ? <span className="badge badge-ok">Saved</span> : null}
        </div>
        <form
          onSubmit={saveKey}
          style={{ display: "flex", gap: 10, alignItems: "flex-end", flexWrap: "wrap" }}
        >
          <label className="field" style={{ flex: "1 1 280px", maxWidth: 420 }}>
            <span>Bearer API Key (stored in browser localStorage)</span>
            <input
              type="password"
              value={apiKeyInput}
              placeholder="Optional when SLAPP_API_KEY is empty"
              onChange={(event) => onApiKeyInputChange(event.target.value)}
            />
          </label>
          <button type="submit" className="btn btn-primary">
            Apply API Key
          </button>
        </form>
      </section>

      <div className="overview-grid">
        {/* SQLite & Server Health */}
        <section className="panel">
          <div className="panel-head">
            <div>
              <h3>Backend &amp; SQLite WAL Health</h3>
              <div className="muted small">Live check from GET /api/v1/health</div>
            </div>
            <span className={`status-badge ${health?.status === "ok" ? "status-resolved" : "status-open"}`}>
              {health ? health.status.toUpperCase() : "UNREACHABLE"}
            </span>
          </div>

          {healthError ? <div className="alert alert-error">{healthError}</div> : null}

          {health ? (
            <div className="detail-stack">
              <div className="table-wrap">
                <table className="data-table">
                  <tbody>
                    <tr>
                      <td className="muted">Journal mode</td>
                      <td className="mono">{health.db_mode.toUpperCase()}</td>
                    </tr>
                    <tr>
                      <td className="muted">Database path</td>
                      <td className="mono small">{health.db_path}</td>
                    </tr>
                    <tr>
                      <td className="muted">Tables</td>
                      <td className="tabular">{health.table_count}</td>
                    </tr>
                    <tr>
                      <td className="muted">Backend version</td>
                      <td className="mono">v{health.version}</td>
                    </tr>
                    <tr>
                      <td className="muted">Uptime</td>
                      <td className="tabular">{Math.floor(health.uptime_seconds)}s</td>
                    </tr>
                  </tbody>
                </table>
              </div>
              <div>
                <div className="inv-section-label">Schema Tables</div>
                <div className="chip-row">
                  {health.tables.map((tbl) => (
                    <span key={tbl} className="chip mono">
                      {tbl}
                    </span>
                  ))}
                </div>
              </div>
            </div>
          ) : null}
        </section>

        {/* Pipeline & Guardrail Metrics */}
        <section className="panel">
          <div className="panel-head">
            <div>
              <h3>Pipeline Telemetry &amp; Guardrails</h3>
              <div className="muted small">Live counters from GET /api/v1/metrics/pipeline</div>
            </div>
          </div>

          {!metrics ? (
            <div className="empty-inline">Metrics unavailable (check API key if auth is enabled).</div>
          ) : (
            <div className="table-wrap">
              <table className="data-table">
                <tbody>
                  <tr>
                    <td className="muted">Hot-path AI calls</td>
                    <td className="mono">
                      <strong>{metrics.hot_path_ai_calls}</strong> (invariant: 0)
                    </td>
                  </tr>
                  <tr>
                    <td className="muted">Queue utilization</td>
                    <td className="tabular">
                      {metrics.queue_depth} / {metrics.queue_capacity} (
                      {Math.round(metrics.queue_utilization * 100)}%, 429 at{" "}
                      {Math.round(metrics.backpressure_threshold * 100)}%)
                    </td>
                  </tr>
                  <tr>
                    <td className="muted">Ingestion</td>
                    <td className="tabular">
                      {metrics.ingestion_accepted} accepted · {metrics.ingestion_deduplicated} dedup ·{" "}
                      {metrics.ingestion_rejected} rejected · {metrics.backpressure_rejections} 429s
                    </td>
                  </tr>
                  <tr>
                    <td className="muted">Batches &amp; persistence</td>
                    <td className="tabular">
                      {metrics.events_persisted} persisted across {metrics.batches_persisted} batches ·{" "}
                      {metrics.pending_events} pending
                    </td>
                  </tr>
                  <tr>
                    <td className="muted">Worker pools</td>
                    <td className="tabular">
                      {metrics.deterministic_worker_count} deterministic / {metrics.ai_concurrency_limit} AI ·
                      DLQ: {metrics.dlq_count}
                    </td>
                  </tr>
                  <tr>
                    <td className="muted">AI Triage Gate</td>
                    <td className="tabular">
                      {metrics.gate_enqueued} enqueued / {metrics.gate_evaluations} evaluations · fallback{" "}
                      {metrics.fallback_written}
                    </td>
                  </tr>
                  <tr>
                    <td className="muted">AI Cache &amp; Breaker</td>
                    <td className="tabular">
                      {Math.round(metrics.cache_hit_rate * 100)}% hit ({metrics.ai_cache_hits}/
                      {metrics.ai_cache_hits + metrics.ai_cache_misses}) · breaker{" "}
                      {humanize(metrics.ai_breaker)}
                    </td>
                  </tr>
                  <tr>
                    <td className="muted">SSE subscribers</td>
                    <td className="tabular">{metrics.sse_subscribers}</td>
                  </tr>
                </tbody>
              </table>
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
