import { useEffect, useState } from "react";
import { api } from "../api";
import type { HindsightHealth, ReflectResponse, ServiceItem } from "../types";

interface Props {
  services: ServiceItem[];
}

const EXAMPLE_QUERIES = [
  "Which deployment patterns have repeatedly caused failures?",
  "Which infrastructure changes have historically been risky?",
  "Which services repeatedly experience related incidents?",
  "What common root causes appear across multiple incidents?",
  "Which preventive actions have worked repeatedly?",
];

export function HistoricalReflectPanel({ services }: Props) {
  const [health, setHealth] = useState<HindsightHealth | null>(null);
  const [healthBusy, setHealthBusy] = useState(false);
  const [query, setQuery] = useState(EXAMPLE_QUERIES[0]);
  const [service, setService] = useState("");
  const [environment, setEnvironment] = useState("production");
  const [budget, setBudget] = useState<"low" | "mid" | "high">("low");
  const [result, setResult] = useState<ReflectResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  async function refreshHealth(live = false) {
    setHealthBusy(true);
    try {
      const data = await api.memoryHealth(live);
      setHealth(data);
    } catch {
      // Non-critical status panel; Reflect submission surfaces detailed errors.
    } finally {
      setHealthBusy(false);
    }
  }

  useEffect(() => {
    void refreshHealth(false);
  }, []);

  async function runReflect(event: React.FormEvent) {
    event.preventDefault();
    if (query.trim().length < 3) {
      setError("Enter a historical pattern question (at least 3 characters).");
      return;
    }
    setLoading(true);
    setError(null);
    try {
      const response = await api.reflectHistory({
        query: query.trim(),
        service: service.trim() || undefined,
        environment: environment.trim() || undefined,
        budget,
      });
      setResult(response);
      await refreshHealth(false);
    } catch (err) {
      setError((err as Error).message);
      setResult(null);
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="detail-stack">
      <div className="page-header">
        <div>
          <h1>Hindsight Memory &amp; Historical Pattern Analysis</h1>
          <div className="page-subtitle">
            Persistent operational memory across confirmed incident outcomes · explicit manual
            Reflect queries via <span className="mono">POST /api/v1/memory/reflect</span>
          </div>
        </div>
        <button
          type="button"
          className="btn btn-ghost btn-sm"
          onClick={() => void refreshHealth(true)}
          disabled={healthBusy}
        >
          {healthBusy ? "Checking…" : "Verify Live Connection"}
        </button>
      </div>

      {/* Hindsight Status & Outbox Telemetry */}
      <section className="panel">
        <div className="panel-head">
          <div>
            <h3>Memory Bank Status &amp; Retain Outbox</h3>
            <div className="muted small">
              Retain runs asynchronously only on confirmed root causes or resolved/mitigated
              incidents; Recall runs only inside gated investigations.
            </div>
          </div>
          {health ? (
            <span
              className={`status-badge ${
                !health.configured
                  ? ""
                  : health.status === "healthy" || health.status === "configured"
                    ? "status-resolved"
                    : "status-mitigated"
              }`}
            >
              {health.status}
            </span>
          ) : null}
        </div>

        {!health ? (
          <div className="empty-inline">Loading Hindsight memory health…</div>
        ) : (
          <div className="guardrail-grid">
            <div className="guardrail-item">
              <div className="xsmall muted">MEMORY BANK</div>
              <div className="mono" style={{ fontWeight: 600 }}>
                {health.bank_id}
              </div>
              <div className="xsmall muted">scope: project:{health.project_scope}</div>
            </div>
            <div className="guardrail-item">
              <div className="xsmall muted">CIRCUIT BREAKER</div>
              <div className="mono" style={{ fontWeight: 600 }}>
                {health.breaker?.state || "CLOSED"}
              </div>
              <div className="xsmall muted">
                Isolated from primary AI breaker · {health.breaker?.consecutive_failures ?? 0} failures
              </div>
            </div>
            <div className="guardrail-item">
              <div className="xsmall muted">RETAIN OUTBOX</div>
              <div className="tabular" style={{ fontWeight: 600 }}>
                {health.outbox?.completed ?? 0} completed · {health.outbox?.queued ?? 0} queued
              </div>
              <div className="xsmall muted">
                {health.outbox?.submitted ?? 0} submitted · {health.outbox?.dead_letter ?? 0} DLQ
              </div>
            </div>
          </div>
        )}
        {health?.live_error ? (
          <div className="alert alert-error" style={{ marginTop: 10 }}>
            Live Hindsight check failed: {health.live_error}
          </div>
        ) : null}
      </section>

      {/* Explicit Reflect Form */}
      <section className="panel">
        <div className="panel-head">
          <div>
            <h3>Historical Pattern Reasoning (Reflect)</h3>
            <div className="muted small">
              Never invoked automatically during telemetry ingestion or routine scoring
            </div>
          </div>
        </div>

        <div className="chip-row" style={{ marginBottom: 12 }}>
          {EXAMPLE_QUERIES.map((sample) => (
            <button
              key={sample}
              type="button"
              className="btn btn-ghost btn-sm"
              onClick={() => setQuery(sample)}
            >
              {sample}
            </button>
          ))}
        </div>

        <form className="reflect-form" onSubmit={runReflect}>
          <label className="field">
            <span>Pattern question</span>
            <input
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              placeholder="Ask about recurring deploy failures, risky infra changes, or preventive actions"
            />
          </label>
          <label className="field">
            <span>Service (optional)</span>
            <input
              list="slapp-reflect-services"
              value={service}
              onChange={(event) => setService(event.target.value)}
              placeholder="all services"
            />
            <datalist id="slapp-reflect-services">
              {services.map((svc) => (
                <option key={svc.id} value={svc.id}>
                  {svc.name}
                </option>
              ))}
            </datalist>
          </label>
          <label className="field">
            <span>Environment</span>
            <input
              value={environment}
              onChange={(event) => setEnvironment(event.target.value)}
              placeholder="production"
            />
          </label>
          <label className="field">
            <span>Budget</span>
            <select
              value={budget}
              onChange={(event) => setBudget(event.target.value as "low" | "mid" | "high")}
            >
              <option value="low">Low (fast)</option>
              <option value="mid">Mid</option>
              <option value="high">High (deep)</option>
            </select>
          </label>
          <div>
            <button type="submit" className="btn btn-primary" disabled={loading}>
              {loading ? "Reflecting…" : "Run Reflect"}
            </button>
          </div>
        </form>

        {error ? <div className="alert alert-error" style={{ marginTop: 10 }}>{error}</div> : null}
      </section>

      {result ? (
        <section className="panel">
          <div className="panel-head">
            <div>
              <h3>Reflect Output</h3>
              <div className="muted small">
                status <span className="mono">{result.status}</span> · bank{" "}
                <span className="mono">{result.bank_id}</span> · {result.latency_ms}ms
                {result.tags.length > 0 ? ` · strict tags ${result.tags.join(", ")}` : ""}
              </div>
            </div>
          </div>

          {result.status === "ok" && result.answer ? (
            <div className="detail-stack">
              <div className="hypothesis-box">{result.answer}</div>
              {result.based_on.length > 0 ? (
                <div>
                  <div className="inv-section-label">
                    Supporting Recalled Memories ({result.based_on.length})
                  </div>
                  <ul className="memory-list">
                    {result.based_on.map((fact, idx) => (
                      <li key={fact.id || idx} className="memory-item">
                        <div className="memory-meta">
                          <span className="type-chip">{fact.type || "fact"}</span>
                          {fact.document_id ? (
                            <span className="mono small muted">{fact.document_id}</span>
                          ) : null}
                        </div>
                        <div className="memory-text">{fact.text}</div>
                      </li>
                    ))}
                  </ul>
                </div>
              ) : null}
            </div>
          ) : (
            <div className="empty-inline">
              {result.error ||
                (result.status === "disabled"
                  ? "Hindsight memory is disabled. Configure HINDSIGHT_ENABLED=true and HINDSIGHT_BASE_URL to enable Reflect."
                  : "No synthesized historical reflection available.")}
            </div>
          )}
        </section>
      ) : null}
    </div>
  );
}
