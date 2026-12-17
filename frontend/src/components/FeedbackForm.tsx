import { useEffect, useState } from "react";
import type { FeedbackResponse, IncidentDetail, IncidentStatus } from "../types";
import { humanize } from "../utils";

interface Props {
  detail: IncidentDetail;
  busy: boolean;
  lastResult: FeedbackResponse | null;
  error: string | null;
  onSubmit: (body: {
    confirmed_change_id?: string | null;
    status?: IncidentStatus;
    notes?: string;
  }) => void;
}

export function FeedbackForm({ detail, busy, lastResult, error, onSubmit }: Props) {
  const { incident, correlations } = detail;
  const confirmed = correlations.find((corr) => corr.confirmed_by_operator === true);
  const [status, setStatus] = useState<IncidentStatus>(incident.status);
  const [changeId, setChangeId] = useState<string>(confirmed?.change.id ?? "");
  const [notes, setNotes] = useState<string>("");

  useEffect(() => {
    setStatus(incident.status);
  }, [incident.id, incident.status]);

  useEffect(() => {
    setChangeId(confirmed?.change.id ?? "");
  }, [incident.id, confirmed?.change.id]);

  const statusDirty = status !== incident.status;
  const changeDirty = (confirmed?.change.id ?? "") !== changeId;
  const notesDirty = notes.trim().length > 0;
  const canSubmit = !busy && (statusDirty || changeDirty || notesDirty);

  function submit() {
    const body: {
      confirmed_change_id?: string | null;
      status?: IncidentStatus;
      notes?: string;
    } = {};
    if (changeDirty) body.confirmed_change_id = changeId || null;
    if (statusDirty) body.status = status;
    if (notesDirty) body.notes = notes.trim();
    onSubmit(body);
  }

  return (
    <section className="panel">
      <div className="panel-head">
        <div>
          <h3>Operator Feedback &amp; Memory Retention</h3>
          <div className="muted small">
            Confirm causal change and status · updates deterministic historical failure weights and
            retains verified outcomes to Hindsight when enabled
          </div>
        </div>
      </div>

      <div className="feedback-grid">
        <label className="field">
          <span>Root-cause change</span>
          <select value={changeId} onChange={(event) => setChangeId(event.target.value)}>
            <option value="">No confirmed cause</option>
            {correlations.map((corr) => (
              <option key={corr.change.id} value={corr.change.id}>
                {corr.change.change_type} · {corr.change.service_name} ·{" "}
                {corr.change.version_tag || corr.change.diff_summary.slice(0, 32) || corr.change.id} (
                {corr.correlation_score.toFixed(2)})
              </option>
            ))}
          </select>
        </label>
        <label className="field">
          <span>Incident status</span>
          <select
            value={status}
            onChange={(event) => setStatus(event.target.value as IncidentStatus)}
          >
            <option value="open">Open</option>
            <option value="investigating">Investigating</option>
            <option value="mitigated">Mitigated</option>
            <option value="resolved">Resolved</option>
          </select>
        </label>
        <label className="field">
          <span>Resolution notes (optional)</span>
          <input
            value={notes}
            onChange={(event) => setNotes(event.target.value)}
            placeholder="e.g. Rolled back retry timeout"
          />
        </label>
        <div>
          <button type="button" className="btn btn-primary" onClick={submit} disabled={!canSubmit}>
            {busy ? "Saving…" : "Submit Feedback"}
          </button>
        </div>
      </div>

      {error ? <div className="alert alert-error" style={{ marginTop: 10 }}>{error}</div> : null}

      {lastResult && lastResult.incident.id === incident.id ? (
        <div style={{ marginTop: 12 }}>
          <div className="panel-head-actions" style={{ marginBottom: 8 }}>
            <span className="badge badge-ok">Feedback saved</span>
            {lastResult.hindsight_retain?.queued ? (
              <span className="chip mono">Hindsight Retain queued</span>
            ) : lastResult.hindsight_retain?.deduplicated ? (
              <span className="chip mono">Hindsight Retain deduplicated</span>
            ) : null}
          </div>
          {lastResult.updated_weights.length > 0 ? (
            <div className="table-wrap">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>Service</th>
                    <th>Change type</th>
                    <th>Hist. rate before</th>
                    <th>Hist. rate after</th>
                    <th>Confirmed / total changes</th>
                  </tr>
                </thead>
                <tbody>
                  {lastResult.updated_weights.map((weight) => (
                    <tr key={`${weight.service_id}-${weight.change_type}`}>
                      <td>{weight.service_id}</td>
                      <td>{humanize(weight.change_type)}</td>
                      <td className="tabular">{weight.previous_hist_rate.toFixed(2)}</td>
                      <td className="tabular">
                        <strong>{weight.new_hist_rate.toFixed(2)}</strong>
                      </td>
                      <td className="tabular">
                        {weight.confirmed_changes} / {weight.total_changes}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <div className="muted small">Status updated; no correlated change weights changed.</div>
          )}
        </div>
      ) : null}
    </section>
  );
}
