import type { FeedbackResponse, IncidentDetail, IncidentStatus, Topology } from "../types";
import { formatAge, formatDateTime, humanize, riskClass } from "../utils";
import { BlastRadiusGraph } from "./BlastRadiusGraph";
import { CorrelationsPanel } from "./CorrelationsPanel";
import { FeedbackForm } from "./FeedbackForm";
import { IncidentTimeline } from "./IncidentTimeline";
import { InvestigationPanel } from "./InvestigationPanel";

interface Props {
  detail: IncidentDetail | null;
  topology: Topology | null;
  loading: boolean;
  actionBusy: string | null;
  feedbackResult: FeedbackResponse | null;
  feedbackError: string | null;
  onInvestigate: () => void;
  onConfirmChange: (changeId: string | null) => void;
  onFeedback: (body: {
    confirmed_change_id?: string | null;
    status?: IncidentStatus;
    notes?: string;
  }) => void;
}

export function IncidentDetailPanel({
  detail,
  topology,
  loading,
  actionBusy,
  feedbackResult,
  feedbackError,
  onInvestigate,
  onConfirmChange,
  onFeedback,
}: Props) {
  if (!detail) {
    return (
      <section className="panel">
        <div className="empty-state">
          <div style={{ fontWeight: 600, marginBottom: 4 }}>
            {loading ? "Loading incident…" : "Select an incident"}
          </div>
          <div className="muted small">
            Choose an incident row from the table above to inspect correlated changes, blast radius,
            chronological timeline, AI investigation, and operator feedback.
          </div>
        </div>
      </section>
    );
  }

  const { incident } = detail;
  return (
    <div className="detail-stack">
      <section className="detail-banner">
        <div className="detail-banner-top">
          <div>
            <div className="panel-head-actions" style={{ marginBottom: 6 }}>
              <span className={`sev-badge sev-${incident.severity}`}>{incident.severity}</span>
              <span className={`status-badge status-${incident.status}`}>
                {humanize(incident.status)}
              </span>
              <span className={`risk-inline ${riskClass(incident.risk_score)}`}>
                Risk {incident.risk_score.toFixed(1)}
              </span>
            </div>
            <h2>{incident.title}</h2>
            <div className="muted small" style={{ marginTop: 4 }}>
              <span className="mono">{incident.id}</span> · primary{" "}
              <strong>{incident.primary_service_name}</strong> · detected{" "}
              {formatDateTime(incident.started_at)} ({formatAge(incident.started_at)}) · updated{" "}
              {formatAge(incident.last_seen_at)}
            </div>
          </div>
        </div>

        <div className="facts-grid">
          <div>
            <span className="fact-k">Primary service</span>
            <div className="small">
              <strong>{incident.primary_service_name}</strong>
            </div>
          </div>
          <div>
            <span className="fact-k">Affected services</span>
            <div className="chip-row">
              {incident.affected_services.length ? (
                incident.affected_services.map((service) => (
                  <span key={service} className="chip">
                    {service}
                  </span>
                ))
              ) : (
                <span className="muted small">—</span>
              )}
            </div>
          </div>
          <div>
            <span className="fact-k">Fingerprint</span>
            <div className="mono small">{incident.fingerprint}</div>
          </div>
          <div>
            <span className="fact-k">AI gate status</span>
            <div className="mono small">{humanize(incident.ai_status)}</div>
          </div>
        </div>
      </section>

      <InvestigationPanel
        incident={incident}
        investigation={detail.ai_investigation}
        correlations={detail.correlations}
        busy={actionBusy === "investigate"}
        onInvestigate={onInvestigate}
      />

      <CorrelationsPanel
        correlations={detail.correlations}
        busy={actionBusy === "feedback"}
        onConfirm={(changeId) => onConfirmChange(changeId)}
        onClear={() => onConfirmChange(null)}
      />

      <BlastRadiusGraph radius={detail.blast_radius} topology={topology} />

      <IncidentTimeline detail={detail} />

      <FeedbackForm
        detail={detail}
        busy={actionBusy === "feedback"}
        lastResult={feedbackResult}
        error={feedbackError}
        onSubmit={onFeedback}
      />
    </div>
  );
}
