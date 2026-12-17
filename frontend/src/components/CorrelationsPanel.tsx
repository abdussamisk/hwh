import type { Correlation } from "../types";
import { formatDateTime, formatSeconds, humanize, shortSha } from "../utils";

interface Props {
  correlations: Correlation[];
  busy: boolean;
  onConfirm: (changeId: string) => void;
  onClear: () => void;
}

export function CorrelationsPanel({ correlations, busy, onConfirm, onClear }: Props) {
  const confirmed = correlations.find((corr) => corr.confirmed_by_operator === true);
  return (
    <section className="panel">
      <div className="panel-head">
        <div>
          <h3>Correlated Changes</h3>
          <div className="muted small">
            BFS topology ≤3 hops · 60-minute lookback · ranked by deterministic correlation score
          </div>
        </div>
        {confirmed ? (
          <span className="badge badge-ok">Root cause confirmed</span>
        ) : (
          <span className="badge">Unconfirmed</span>
        )}
      </div>

      {correlations.length === 0 ? (
        <div className="empty-inline">
          No change within the correlation window. Detection still stands; risk is driven by anomaly
          severity and service tier.
        </div>
      ) : (
        <div className="corr-list">
          {correlations.map((corr) => {
            const change = corr.change;
            const isConfirmed = corr.confirmed_by_operator === true;
            const isRejected = corr.confirmed_by_operator === false;
            return (
              <div
                key={corr.id}
                className={`corr-row ${isConfirmed ? "corr-row-confirmed" : ""} ${
                  isRejected ? "corr-row-rejected" : ""
                }`}
              >
                <div className="corr-row-head">
                  <div>
                    <div className="panel-head-actions">
                      <span className="type-chip">{humanize(change.change_type)}</span>
                      <strong>{change.service_name}</strong>
                      <span className="muted small">
                        {change.actor ? `by ${change.actor}` : ""}{" "}
                        {change.version_tag ? `· ${change.version_tag}` : ""}
                      </span>
                    </div>
                    <div className="small" style={{ marginTop: 4 }}>
                      {change.diff_summary || "No diff summary provided."}
                    </div>
                  </div>
                  <div style={{ textAlign: "right" }}>
                    <div
                      className={`tabular ${corr.correlation_score >= 0.7 ? "risk-critical" : ""}`}
                      style={{ fontSize: 18, fontWeight: 700 }}
                    >
                      {corr.correlation_score.toFixed(3)}
                    </div>
                    <div className="xsmall muted">corr score</div>
                  </div>
                </div>

                <div className="corr-facts">
                  <span>
                    <strong className="muted">ΔT</strong> {formatSeconds(corr.temporal_distance_sec)}
                  </span>
                  <span>
                    <strong className="muted">Hops</strong> {corr.topology_hops}
                  </span>
                  <span>
                    <strong className="muted">Commit</strong>{" "}
                    <span className="mono">{shortSha(change.commit_sha)}</span>
                  </span>
                  <span>
                    <strong className="muted">Status</strong> {change.status}
                  </span>
                  <span>
                    <strong className="muted">Occurred</strong> {formatDateTime(change.occurred_at)}
                  </span>
                </div>

                {change.changed_components.length > 0 ? (
                  <div className="chip-row">
                    {change.changed_components.map((component) => (
                      <span key={component} className="chip">
                        {component}
                      </span>
                    ))}
                  </div>
                ) : null}

                <div className="chip-row">
                  {corr.reason_codes.map((reason) => (
                    <span key={reason} className="reason-chip">
                      {reason}
                    </span>
                  ))}
                </div>

                <div className="panel-head-actions">
                  <button
                    type="button"
                    className={`btn btn-sm ${isConfirmed ? "btn-ghost" : "btn-confirm"}`}
                    onClick={() => onConfirm(change.id)}
                    disabled={busy || isConfirmed}
                  >
                    {isConfirmed ? "Confirmed root cause" : "Confirm as root cause"}
                  </button>
                  {isConfirmed ? (
                    <button
                      type="button"
                      className="btn btn-ghost btn-sm"
                      onClick={onClear}
                      disabled={busy}
                    >
                      Unconfirm
                    </button>
                  ) : null}
                </div>
              </div>
            );
          })}
        </div>
      )}
    </section>
  );
}
