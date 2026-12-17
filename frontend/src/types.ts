export type Severity = "warning" | "error" | "critical";
export type IncidentStatus = "open" | "investigating" | "mitigated" | "resolved";
export type AIStatus = "not_needed" | "queued" | "running" | "completed" | "failed" | "cached";

export interface HealthInfo {
  status: string;
  db_mode: string;
  db_path: string;
  tables: string[];
  table_count: number;
  uptime_seconds: number;
  version: string;
}

export interface HindsightHealth {
  enabled: boolean;
  configured: boolean;
  status: string;
  bank_id: string;
  project_scope: string;
  base_url_configured: boolean;
  api_key_configured: boolean;
  recall_max_tokens: number;
  breaker: {
    state?: string;
    consecutive_failures?: number;
    retry_after_seconds?: number;
  };
  outbox: Record<string, number>;
  metrics: {
    retain_enqueued: number;
    retain_deduplicated: number;
    retain_submitted: number;
    retain_completed: number;
    retain_failed: number;
    retain_dead_lettered: number;
    recall_calls: number;
    recall_hits: number;
    recall_empty: number;
    recall_failures: number;
    reflect_calls: number;
    reflect_successes: number;
    reflect_failures: number;
  };
  live_error?: string;
}

export interface HindsightRecallItem {
  id: string;
  text: string;
  type: string;
  document_id?: string | null;
  context?: string | null;
  tags?: string[];
  metadata?: Record<string, string>;
  mentioned_at?: string | null;
}

export interface HindsightRecallMeta {
  status: "ok" | "empty" | "disabled" | "unavailable" | "breaker_open";
  count: number;
  latency_ms: number;
  filter_tags?: string[];
  error?: string | null;
}

export interface ReflectResponse {
  status: "ok" | "empty" | "disabled" | "unavailable";
  query: string;
  answer: string | null;
  based_on: Array<{
    id: string;
    text: string;
    type: string;
    document_id?: string | null;
    tags?: string[];
  }>;
  bank_id: string;
  tags: string[];
  budget?: string;
  latency_ms: number;
  error?: string | null;
}

export interface PipelineMetrics {
  queue_depth: number;
  queue_capacity: number;
  queue_utilization: number;
  backpressure_threshold: number;
  dlq_count: number;
  ai_breaker: string;
  ai_breaker_detail: {
    state?: string;
    failures?: number;
    opened_at?: number | null;
    retry_after_seconds?: number;
  };
  cache_hit_rate: number;
  ai_cache_hits: number;
  ai_cache_misses: number;
  ai_calls_total: number;
  ai_successes: number;
  ai_failures: number;
  hot_path_ai_calls: number;
  gate_evaluations: number;
  gate_enqueued: number;
  ingress_accepted?: number;
  fallback_written: number;
  ingestion_accepted: number;
  ingestion_deduplicated: number;
  ingestion_rejected: number;
  backpressure_rejections: number;
  events_persisted: number;
  batches_persisted: number;
  pending_events: number;
  jobs: Record<string, number>;
  sse_subscribers: number;
  ai_concurrency_limit: number;
  deterministic_worker_count: number;
  hindsight?: HindsightHealth;
}

export interface ChangeInfo {
  id: string;
  event_id?: string;
  service_id: string;
  service_name: string;
  change_type: string;
  actor: string;
  commit_sha: string;
  version_tag: string;
  changed_components: string[];
  diff_summary: string;
  status: string;
  pre_risk_score: number;
  occurred_at: string;
  environment?: string;
}

export interface Correlation {
  id: string;
  incident_id: string;
  change_id: string;
  correlation_score: number;
  temporal_distance_sec: number;
  topology_hops: number;
  reason_codes: string[];
  confirmed_by_operator: boolean | null;
  change: ChangeInfo;
}

export interface Incident {
  id: string;
  primary_service_id: string;
  primary_service_name: string;
  fingerprint: string;
  title: string;
  status: IncidentStatus;
  severity: Severity;
  risk_score: number;
  affected_services: string[];
  ai_status: AIStatus;
  started_at: string;
  last_seen_at: string;
  resolved_at: string | null;
  top_correlation?: Correlation | null;
}

export interface Investigation {
  id: string;
  incident_id: string;
  cache_key: string;
  model_name: string;
  root_cause_hypothesis: string;
  suspected_change_ids: string[];
  confidence: number;
  causal_chain: string[];
  immediate_mitigation: string;
  evidence: Record<string, unknown>;
  recalled_memories?: HindsightRecallItem[];
  hindsight_recall?: HindsightRecallMeta | null;
  preventive_actions: string[];
  latency_ms: number;
  created_at: string;
}

export interface BlastNode {
  id: string;
  name: string;
  tier: string;
  distance?: number;
  direction?: string;
  status?: string;
  active_incidents?: number;
  max_risk_score?: number;
}

export interface BlastEdge {
  upstream_service_id: string;
  downstream_service_id: string;
  dependency_type?: string;
  criticality?: number;
}

export interface BlastRadius {
  service_id: string;
  service_name: string;
  max_hops: number;
  services: BlastNode[];
  service_ids: string[];
  upstream: string[];
  downstream: string[];
  edges: BlastEdge[];
  downstream_count: number;
  upstream_count: number;
}

export interface IncidentDetail {
  incident: Incident;
  correlations: Correlation[];
  ai_investigation: Investigation | null;
  blast_radius: BlastRadius;
}

export interface RiskFactor {
  factor: string;
  points: number;
  detail: string;
}

export interface HistoricalMatch {
  incident_id: string;
  change_id: string;
  correlation_score: number;
  confirmed_by_operator: boolean | null;
  component_overlap: string[];
  change_type: string;
  change_status: string;
  diff_summary: string;
  incident_risk_score: number;
  incident_severity: string;
  incident_status: string;
  incident_title: string;
  incident_started_at: string;
  reason_codes: string[];
}

export interface RiskResult {
  risk_score: number;
  decision: "pass" | "warn" | "block";
  historical_matches: HistoricalMatch[];
  factors: RiskFactor[];
  service_id: string;
  service_name: string;
  service_tier: string;
  change_type: string;
  changed_components: string[];
  environment: string;
  active_incidents: {
    primary: Array<{ id: string; title: string; severity: string; risk_score: number; status: string }>;
    blast_radius: Array<{
      id: string;
      primary_service_id: string;
      title: string;
      severity: string;
      risk_score: number;
      status: string;
    }>;
  };
  blast_radius: { downstream_count: number; upstream_count: number; total_services: number };
}

export interface TopologyNode {
  id: string;
  name: string;
  tier: string;
  owner?: string;
  status: string;
  active_incidents: number;
  max_risk_score: number;
}

export interface Topology {
  nodes: TopologyNode[];
  edges: BlastEdge[];
}

export interface ServiceItem {
  id: string;
  name: string;
  tier: string;
  active_incidents: number;
  max_risk_score: number;
}

export interface FeedbackResponse {
  incident: Incident;
  updated_weights: Array<{
    service_id: string;
    change_type: string;
    previous_hist_rate: number;
    new_hist_rate: number;
    confirmed_changes: number;
    total_changes: number;
  }>;
  hindsight_retain?: {
    queued?: boolean;
    deduplicated?: boolean;
    reason?: string;
    outbox_id?: string;
    status?: string;
  };
}

export type NavSection =
  | "overview"
  | "incidents"
  | "deployments"
  | "builds"
  | "infra"
  | "risk"
  | "investigations"
  | "hindsight"
  | "settings";

export interface LiveNotification {
  id: string;
  event: string;
  incidentId?: string;
  summary: string;
  timestamp: string;
  read: boolean;
}
