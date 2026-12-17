import type { IncidentDetail } from "../types";
import { formatDateTime, formatSeconds, humanize, shortSha } from "../utils";

interface Props {
  detail: IncidentDetail;
}

interface TimelineItem {
  time: string;
  kind: string;
  title: string;
  body: string;
  tone: "neutral" | "change" | "incident" | "ai";
}

export function IncidentTimeline({ detail }: Props) {
  const { incident, correlations, ai_investigation: investigation } = detail;
  const items: TimelineItem[] = [];

  for (const corr of correlations) {
    const change = corr.change;
    items.push({
      time: change.occurred_at,
      kind: "change",
      title: `${humanize(change.change_type)} on ${change.service_name}`,
      body: `${change.diff_summary || change.version_tag || change.commit_sha || "change"} · ${
        change.actor || "unknown actor"
      } · commit ${shortSha(change.commit_sha)} · corr ${corr.correlation_score.toFixed(
        2,
      )} (${formatSeconds(corr.temporal_distance_sec)} before, hop ${corr.topology_hops}${
        corr.reason_codes.length ? `, ${corr.reason_codes.join(", ")}` : ""
      })`,
      tone: "change",
    });
  }

  items.push({
    time: incident.started_at,
    kind: "incident",
    title: `Incident opened on ${incident.primary_service_name}`,
    body: `${incident.title} · severity ${incident.severity} · risk ${incident.risk_score.toFixed(
      0,
    )} · affected: ${incident.affected_services.join(", ") || incident.primary_service_id}`,
    tone: "incident",
  });

  if (incident.last_seen_at && incident.last_seen_at !== incident.started_at) {
    items.push({
      time: incident.last_seen_at,
      kind: "incident",
      title: "Latest anomaly observed",
      body: `Grouped into the same fingerprint · status ${humanize(incident.status)} · risk ${incident.risk_score.toFixed(0)}`,
      tone: "neutral",
    });
  }

  if (investigation) {
    items.push({
      time: investigation.created_at,
      kind: "ai",
      title: `AI investigation stored (${investigation.model_name})`,
      body: `confidence ${Math.round(investigation.confidence * 100)}% · ${investigation.latency_ms}ms · ${investigation.root_cause_hypothesis}`,
      tone: "ai",
    });
  }

  if (incident.resolved_at) {
    items.push({
      time: incident.resolved_at,
      kind: "incident",
      title: `Incident ${humanize(incident.status)}`,
      body: `Marked ${humanize(incident.status)} by operator.`,
      tone: "neutral",
    });
  }

  items.sort((a, b) => new Date(a.time).getTime() - new Date(b.time).getTime());

  return (
    <section className="panel">
      <div className="panel-head">
        <div>
          <h3>Incident Timeline</h3>
          <div className="muted small">Chronological change → detection → investigation sequence</div>
        </div>
      </div>
      <ol className="timeline">
        {items.map((item, index) => (
          <li key={`${item.time}-${index}`} className={`timeline-item timeline-${item.tone}`}>
            <span className="timeline-dot" />
            <div className="timeline-time">{formatDateTime(item.time)}</div>
            <div className="timeline-content">
              <div className="timeline-title">{item.title}</div>
              <div className="timeline-body">{item.body}</div>
            </div>
          </li>
        ))}
      </ol>
    </section>
  );
}
