import { useState } from "react";
import { api } from "../api";
import type { RiskResult, ServiceItem } from "../types";
import { formatDateTime, humanize, riskClass } from "../utils";

interface Props {
  services: ServiceItem[];
  onSelectIncident?: (id: string) => void;
}

const CHANGE_TYPES = [
  { value: "deploy", label: "Deploy" },
  { value: "config_change", label: "Config change" },
  { value: "infra_change", label: "Infra change" },
  { value: "build", label: "Build" },
];

function decisionLabel(decision: RiskResult["decision"]): string {
  if (decision === "block") return "BLOCK — High outage risk";
  if (decision === "warn") return "WARN — Review historical precedents";
  return "PASS — Safe to proceed";
}

export function PreDeployChecker({ services, onSelectIncident }: Props) {
  const [service, setService] = useState("");
  const [changeType, setChangeType] = useState("deploy");
  const [components, setComponents] = useState("");
  const [environment, setEnvironment] = useState("production");
  const [result, setResult] = useState<RiskResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [elapsedMs, setElapsedMs] = useState<number | null>(null);

  async function evaluate(event: React.FormEvent) {
    event.preventDefault();
    if (!service.trim()) {
      setError("Choose or enter a service name.");
      return;
    }
    setLoading(true);
    setError(null);
    const componentsList = components
      .split(",")
      .map((item) => item.trim())
      .filter(Boolean);
    const started = performance.now();
    try {
      const response = await api.evaluateRisk({
        service: service.trim(),
        change_type: changeType,
        changed_components: componentsList,
        environment: environment.trim() || "production",
      });
      setResult(response);
      setElapsedMs(performance.now() - started);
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
          <h1>Pre-Deploy Risk Assessment</h1>
          <div className="page-subtitle">
            100% deterministic Python scoring · zero AI calls · target &lt;50ms ·{" "}
            <span className="mono">POST /api/v1/risk/evaluate</span>
          </div>
        </div>
      </div>

      <section className="panel">
        <form className="risk-form" onSubmit={evaluate}>
          <label className="field">
            <span>Service</span>
            <input
              list="slapp-services"
              value={service}
              onChange={(event) => setService(event.target.value)}
              placeholder="e.g. checkout-api"
              required
            />
            <datalist id="slapp-services">
              {services.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.name} ({item.tier})
                </option>
              ))}
            </datalist>
          </label>
          <label className="field">
            <span>Change type</span>
            <select value={changeType} onChange={(event) => setChangeType(event.target.value)}>
              {CHANGE_TYPES.map((option) => (
                <option key={option.value} value={option.value}>
                  {option.label}
                </option>
              ))}
            </select>
          </label>
          <label className="field">
            <span>Changed components (comma-separated)</span>
            <input
              value={components}
              onChange={(event) => setComponents(event.target.value)}
              placeholder="payment_client, checkout_flow"
            />
          </label>
          <label className="field">
            <span>Environment</span>
            <input
              value={environment}
              onChange={(event) => setEnvironment(event.target.value)}
              placeholder="production"
            />
          </label>
          <div>
            <button type="submit" className="btn btn-primary" disabled={loading}>
              {loading ? "Evaluating…" : "Evaluate Risk"}
            </button>
          </div>
        </form>
        {error ? <div className="alert alert-error" style={{ marginTop: 10 }}>{error}</div> : null}
        <div className="muted small" style={{ marginTop: 10 }}>
          Thresholds: <span className="mono">pass &lt; 35</span> ·{" "}
          <span className="mono">warn 35–69</span> · <span className="mono">block ≥ 70</span>. Factors
          combine change type, service tier, confirmed precedents, component overlap, downstream blast
          radius, and active incidents.
        </div>
      </section>

      {result ? (
        <section className="panel">
          <div className={`decision-banner decision-${result.decision}`}>
            <div>
              <div className="decision-label">{decisionLabel(result.decision)}</div>
              <div className="small secondary" style={{ marginTop: 2 }}>
                {result.service_name} ({result.service_tier}) · {humanize(result.change_type)} ·{" "}
                {result.environment}
                {elapsedMs !== null ? ` · evaluated in ${elapsedMs.toFixed(0)}ms` : ""}
              </div>
            </div>
            <div className={`risk-score-big ${riskClass(result.risk_score)}`}>
              {result.risk_score.toFixed(1)}
              <div className="xsmall muted">/ 100 risk score</div>
            </div>
          </div>

          <div className="risk-summary-grid">
            <div>
              <div className="inv-section-label">Blast Radius</div>
              <div className="small">
                {result.blast_radius.downstream_count} downstream · {result.blast_radius.upstream_count}{" "}
                upstream · {result.blast_radius.total_services} reachable (≤3 hops)
              </div>
            </div>
            <div>
              <div className="inv-section-label">Active Incidents</div>
              <div className="small">
                {result.active_incidents.primary.length} on primary ·{" "}
                {result.active_incidents.blast_radius.length} in blast radius
              </div>
            </div>
            <div>
              <div className="inv-section-label">Historical Precedents</div>
              <div className="small">{result.historical_matches.length} correlated precedent(s)</div>
            </div>
          </div>

          <h4>Contributing Risk Factors</h4>
          {result.factors.length === 0 ? (
            <div className="empty-inline">No risk factors contributed.</div>
          ) : (
            <div className="table-wrap">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>Factor</th>
                    <th>Points</th>
                    <th>Detail</th>
                  </tr>
                </thead>
                <tbody>
                  {result.factors.map((factor) => (
                    <tr key={factor.factor}>
                      <td>
                        <span className="type-chip">{humanize(factor.factor)}</span>
                      </td>
                      <td className="mono">+{factor.points.toFixed(2)}</td>
                      <td>{factor.detail}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          <h4>Historical Correlated Matches</h4>
          {result.historical_matches.length === 0 ? (
            <div className="empty-inline">No correlated incidents for this service and change type.</div>
          ) : (
            <div className="table-wrap">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>Incident</th>
                    <th>Change</th>
                    <th>Overlap</th>
                    <th>Operator</th>
                    <th>Corr.</th>
                    <th>Occurred</th>
                  </tr>
                </thead>
                <tbody>
                  {result.historical_matches.map((match) => (
                    <tr key={match.change_id}>
                      <td>
                        {onSelectIncident ? (
                          <button
                            type="button"
                            className="link-btn"
                            onClick={() => onSelectIncident(match.incident_id)}
                          >
                            {match.incident_title}
                          </button>
                        ) : (
                          <div>{match.incident_title}</div>
                        )}
                        <div className="xsmall muted mono">
                          {match.incident_id} · risk {match.incident_risk_score.toFixed(0)} ·{" "}
                          {match.incident_status}
                        </div>
                      </td>
                      <td>
                        <div>{match.diff_summary || match.change_id}</div>
                        <div className="xsmall muted">
                          {humanize(match.change_type)} · {match.change_status}
                        </div>
                      </td>
                      <td className="small">
                        {match.component_overlap.length ? (
                          match.component_overlap.join(", ")
                        ) : (
                          <span className="muted">none</span>
                        )}
                      </td>
                      <td>
                        {match.confirmed_by_operator === true ? (
                          <span className="badge badge-ok">confirmed</span>
                        ) : match.confirmed_by_operator === false ? (
                          <span className="badge">rejected</span>
                        ) : (
                          <span className="badge">unconfirmed</span>
                        )}
                      </td>
                      <td className="mono">{match.correlation_score.toFixed(2)}</td>
                      <td className="small muted">{formatDateTime(match.incident_started_at)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      ) : null}
    </div>
  );
}
