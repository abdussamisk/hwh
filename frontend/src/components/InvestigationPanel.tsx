import type { Correlation, Incident, Investigation } from "../types";
import { formatDateTime, humanize } from "../utils";

interface Props {
  incident: Incident;
  investigation: Investigation | null;
  correlations?: Correlation[];
  busy: boolean;
  onInvestigate: () => void;
}

export function InvestigationPanel({
  incident,
  investigation,
  correlations = [],
  busy,
  onInvestigate,
}: Props) {
  const pending = incident.ai_status === "queued" || incident.ai_status === "running";
  const isFallback = investigation?.model_name === "deterministic-fallback";
  const recalled = investigation?.recalled_memories ?? [];
  const recallMeta = investigation?.hindsight_recall ?? null;

  return (
    <section className="panel">
      <div className="panel-head">
        <div>
          <h3>AI Investigation</h3>
          <div className="muted small">
            Single SLAPP Investigator · gate status{" "}
            <span className="mono">{humanize(incident.ai_status)}</span>
            {investigation ? ` · ${investigation.model_name}` : ""}
          </div>
        </div>
        <button
          type="button"
          className="btn btn-primary btn-sm"
          onClick={onInvestigate}
          disabled={busy || pending}
          title="Manual override: bypasses the AI triage gate and cache"
        >
          {busy || pending ? "Investigating…" : "Run AI Investigation"}
        </button>
      </div>

      {!investigation ? (
        <div className="empty-inline">
          {pending
            ? "Investigation job is queued/running on the bounded AI worker pool…"
            : incident.ai_status === "not_needed"
              ? "AI gate not triggered for this incident (below risk/escalation threshold). Deterministic correlation stands on its own."
              : "No investigation stored yet."}
        </div>
      ) : (
        <div className="detail-stack">
          {/* Metadata strip */}
          <div className="panel-head-actions">
            <span className={`status-badge ${isFallback ? "status-mitigated" : "status-investigating"}`}>
              {isFallback ? "Deterministic Fallback" : "AI Hypothesis (LLM)"}
            </span>
            <span className="chip tabular">
              Confidence {Math.round(investigation.confidence * 100)}%
            </span>
            <span className="muted small tabular">
              {investigation.latency_ms}ms · {formatDateTime(investigation.created_at)}
            </span>
          </div>

          {/* 1. Incident Summary & Probable Root Cause (clearly marked AI hypothesis) */}
          <div>
            <div className="inv-section-label">
              Probable Root Cause ({isFallback ? "Deterministic Summary" : "AI-Generated Hypothesis"})
            </div>
            <div className="hypothesis-box">{investigation.root_cause_hypothesis}</div>
          </div>

          {/* 2. Supporting Verified Evidence vs Affected Services */}
          <div className="inv-two-col">
            <div className="verified-box">
              <div className="inv-section-label">Supporting Evidence (Verified Backend Data)</div>
              {correlations.length > 0 ? (
                <ul className="plain-list">
                  {correlations.slice(0, 3).map((corr) => (
                    <li key={corr.id}>
                      <strong>{humanize(corr.change.change_type)}</strong> on{" "}
                      <span className="mono">{corr.change.service_name}</span> (corr{" "}
                      <span className="mono">{corr.correlation_score.toFixed(2)}</span>, hop{" "}
                      {corr.topology_hops}): {corr.change.diff_summary || corr.change.id}
                    </li>
                  ))}
                </ul>
              ) : (
                <div className="small muted">
                  No recent change correlated inside the 60m window; triggered by service anomaly
                  signals.
                </div>
              )}
              {investigation.suspected_change_ids.length > 0 ? (
                <div style={{ marginTop: 8 }}>
                  <div className="xsmall muted">Suspected Change IDs cited:</div>
                  <div className="chip-row">
                    {investigation.suspected_change_ids.map((changeId) => (
                      <span key={changeId} className="chip mono">
                        {changeId}
                      </span>
                    ))}
                  </div>
                </div>
              ) : null}
            </div>

            <div className="verified-box">
              <div className="inv-section-label">Affected Services &amp; Causal Chain</div>
              <div className="chip-row" style={{ marginBottom: 8 }}>
                {incident.affected_services.length > 0 ? (
                  incident.affected_services.map((svc) => (
                    <span key={svc} className="chip">
                      {svc}
                    </span>
                  ))
                ) : (
                  <span className="chip">{incident.primary_service_id}</span>
                )}
              </div>
              {investigation.causal_chain.length > 0 ? (
                <ol className="causal-chain">
                  {investigation.causal_chain.map((step, index) => (
                    <li key={index}>{step}</li>
                  ))}
                </ol>
              ) : null}
            </div>
          </div>

          {/* 3. Recommendations */}
          <div className="inv-two-col">
            <div className="inv-subpanel">
              <div className="inv-section-label">Immediate Mitigation</div>
              <div className="small">{investigation.immediate_mitigation || "—"}</div>
            </div>
            <div className="inv-subpanel">
              <div className="inv-section-label">Preventive Recommendations</div>
              {investigation.preventive_actions.length > 0 ? (
                <ul className="plain-list">
                  {investigation.preventive_actions.map((action, index) => (
                    <li key={index}>{action}</li>
                  ))}
                </ul>
              ) : (
                <div className="muted small">—</div>
              )}
            </div>
          </div>

          {isFallback ? (
            <div className="muted small">
              The LLM provider was unavailable, gated, or unconfigured — SLAPP produced a deterministic
              correlation summary so incident triage is never blocked.
            </div>
          ) : null}

          {/* 4. Historical Context (Hindsight Recall — clearly separated from verified evidence) */}
          <div className="hindsight-section">
            <div className="panel-head" style={{ marginBottom: 8 }}>
              <div className="inv-section-label" style={{ marginBottom: 0 }}>
                Historical Context (Hindsight Recall · Recalled Memories Only)
              </div>
              {recallMeta ? (
                <span className="chip mono">
                  {recallMeta.status}
                  {recallMeta.latency_ms ? ` · ${recallMeta.latency_ms}ms` : ""}
                </span>
              ) : null}
            </div>
            {recalled.length > 0 ? (
              <ul className="memory-list">
                {recalled.map((mem, idx) => (
                  <li key={mem.id || idx} className="memory-item">
                    <div className="memory-meta">
                      <span className="type-chip">{mem.type || "memory"}</span>
                      {mem.document_id ? (
                        <span className="mono small muted">{mem.document_id}</span>
                      ) : null}
                      {mem.metadata?.slapp_incident_id ? (
                        <span className="chip mono">incident {mem.metadata.slapp_incident_id}</span>
                      ) : null}
                    </div>
                    <div className="memory-text">{mem.text}</div>
                  </li>
                ))}
              </ul>
            ) : (
              <div className="muted small">
                {!recallMeta || recallMeta.status === "disabled"
                  ? "Hindsight memory is disabled; investigation used current SLAPP evidence only."
                  : recallMeta.status === "empty"
                    ? "No relevant historical incidents matched this service and environment scope."
                    : recallMeta.status === "breaker_open" || recallMeta.status === "unavailable"
                      ? `Hindsight memory unavailable (${recallMeta.error || recallMeta.status}); investigation proceeded using current SLAPP evidence.`
                      : "No historical memories attached."}
              </div>
            )}
          </div>
        </div>
      )}
    </section>
  );
}
