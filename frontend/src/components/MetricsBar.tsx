import type { PipelineMetrics } from "../types";
import { humanize } from "../utils";

interface Props {
  metrics: PipelineMetrics | null;
}

interface StatProps {
  label: string;
  value: string;
  hint?: string;
  tone?: "ok" | "warn" | "bad" | "neutral";
}

function Stat({ label, value, hint, tone = "neutral" }: StatProps) {
  return (
    <div className={`stat stat-${tone}`} title={hint}>
      <div className="stat-label">{label}</div>
      <div className="stat-value">{value}</div>
      {hint ? <div className="stat-hint">{hint}</div> : null}
    </div>
  );
}

export function MetricsBar({ metrics }: Props) {
  if (!metrics) {
    return (
      <section className="panel metrics-panel">
        <div className="muted">Loading pipeline metrics…</div>
      </section>
    );
  }
  const util = Math.round(metrics.queue_utilization * 100);
  const breaker = metrics.ai_breaker;
  const breakerTone = breaker === "OPEN" ? "bad" : breaker === "HALF_OPEN" ? "warn" : "ok";
  const queueTone = util >= metrics.backpressure_threshold * 100 ? "warn" : "ok";
  const hotTone = metrics.hot_path_ai_calls > 0 ? "bad" : "ok";
  return (
    <section className="panel metrics-panel" aria-label="Pipeline metrics">
      <Stat
        label="Queue"
        value={`${metrics.queue_depth}/${metrics.queue_capacity}`}
        hint={`${util}% used · 429 threshold ${Math.round(metrics.backpressure_threshold * 100)}%`}
        tone={queueTone}
      />
      <Stat label="Pending events" value={String(metrics.pending_events)} hint={`${metrics.batches_persisted} batches written`} />
      <Stat label="DLQ" value={String(metrics.dlq_count)} hint={`${metrics.ai_failures} AI failures`} tone={metrics.dlq_count > 0 ? "warn" : "ok"} />
      <Stat
        label="Breaker"
        value={breaker}
        hint={`${metrics.ai_breaker_detail?.failures ?? 0} consecutive failures`}
        tone={breakerTone}
      />
      <Stat
        label="AI cache hit rate"
        value={`${Math.round(metrics.cache_hit_rate * 100)}%`}
        hint={`${metrics.ai_cache_hits} hits · ${metrics.ai_cache_misses} misses`}
      />
      <Stat
        label="AI calls"
        value={String(metrics.ai_calls_total)}
        hint={`gate queued ${metrics.gate_enqueued} of ${metrics.gate_evaluations} evals`}
      />
      <Stat
        label="Hot-path AI calls"
        value={String(metrics.hot_path_ai_calls)}
        hint="Invariant: ingestion must never call AI"
        tone={hotTone}
      />
      <Stat
        label="Ingested"
        value={String(metrics.ingestion_accepted)}
        hint={`${metrics.ingestion_deduplicated} dedup · ${metrics.ingestion_rejected} rejected · ${metrics.backpressure_rejections} 429s`}
      />
      <Stat
        label="Workers"
        value={`${metrics.deterministic_worker_count} det / ${metrics.ai_concurrency_limit} AI`}
        hint={`SSE subscribers: ${metrics.sse_subscribers} · ${humanize(metrics.ai_breaker)}`}
      />
      {metrics.hindsight ? (
        <Stat
          label="Hindsight"
          value={
            metrics.hindsight.configured
              ? `${metrics.hindsight.metrics.retain_submitted}/${metrics.hindsight.metrics.recall_calls}`
              : "disabled"
          }
          hint={
            metrics.hindsight.configured
              ? `retain/recall · breaker ${metrics.hindsight.breaker?.state || "CLOSED"} · outbox ${metrics.hindsight.outbox?.queued ?? 0} queued`
              : "Optional long-term memory (HINDSIGHT_ENABLED=false)"
          }
          tone={
            !metrics.hindsight.configured
              ? "neutral"
              : metrics.hindsight.breaker?.state === "OPEN"
                ? "warn"
                : "ok"
          }
        />
      ) : null}
    </section>
  );
}
