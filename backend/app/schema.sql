-- SLAPP SQLite WAL schema (source of truth: docs/ARCHITECTURE.md Section 7)
CREATE TABLE IF NOT EXISTS services (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    tier TEXT NOT NULL CHECK (tier IN ('critical', 'high', 'standard')),
    owner TEXT NOT NULL DEFAULT '',
    repo_url TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS service_dependencies (
    upstream_service_id TEXT NOT NULL REFERENCES services(id) ON DELETE CASCADE,
    downstream_service_id TEXT NOT NULL REFERENCES services(id) ON DELETE CASCADE,
    dependency_type TEXT NOT NULL CHECK (dependency_type IN ('sync_api', 'async_queue', 'db', 'config')),
    criticality INTEGER NOT NULL CHECK (criticality BETWEEN 1 AND 5),
    PRIMARY KEY (upstream_service_id, downstream_service_id)
);

CREATE TABLE IF NOT EXISTS events (
    id TEXT PRIMARY KEY,
    idempotency_key TEXT NOT NULL UNIQUE,
    service_id TEXT NOT NULL REFERENCES services(id),
    event_type TEXT NOT NULL CHECK (event_type IN ('deploy', 'build', 'config_change', 'infra_change', 'error_log', 'metric', 'health_check')),
    environment TEXT NOT NULL,
    severity TEXT NOT NULL CHECK (severity IN ('info', 'warning', 'error', 'critical')),
    fingerprint TEXT NOT NULL,
    occurred_at TEXT NOT NULL,
    ingested_at TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    processing_status TEXT NOT NULL CHECK (processing_status IN ('pending', 'processed', 'failed'))
);
CREATE INDEX IF NOT EXISTS idx_events_service_time ON events(service_id, occurred_at DESC);
CREATE INDEX IF NOT EXISTS idx_events_status ON events(processing_status, ingested_at);
CREATE INDEX IF NOT EXISTS idx_events_fingerprint ON events(fingerprint, occurred_at DESC);

CREATE TABLE IF NOT EXISTS changes (
    id TEXT PRIMARY KEY,
    event_id TEXT NOT NULL UNIQUE REFERENCES events(id) ON DELETE CASCADE,
    service_id TEXT NOT NULL REFERENCES services(id),
    change_type TEXT NOT NULL CHECK (change_type IN ('deploy', 'build_failure', 'config', 'infra')),
    actor TEXT NOT NULL DEFAULT '',
    commit_sha TEXT NOT NULL DEFAULT '',
    version_tag TEXT NOT NULL DEFAULT '',
    changed_components_json TEXT NOT NULL DEFAULT '[]',
    diff_summary TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL CHECK (status IN ('success', 'failed', 'rolled_back')),
    pre_risk_score REAL NOT NULL DEFAULT 0.0,
    occurred_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_changes_service_time ON changes(service_id, occurred_at DESC);

CREATE TABLE IF NOT EXISTS service_baselines (
    service_id TEXT NOT NULL REFERENCES services(id) ON DELETE CASCADE,
    metric_name TEXT NOT NULL,
    ewma_mean REAL NOT NULL DEFAULT 0.0,
    ewma_std REAL NOT NULL DEFAULT 1.0,
    sample_count INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (service_id, metric_name)
);

CREATE TABLE IF NOT EXISTS incidents (
    id TEXT PRIMARY KEY,
    primary_service_id TEXT NOT NULL REFERENCES services(id),
    fingerprint TEXT NOT NULL,
    title TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('open', 'investigating', 'mitigated', 'resolved')),
    severity TEXT NOT NULL CHECK (severity IN ('warning', 'error', 'critical')),
    risk_score REAL NOT NULL,
    affected_services_json TEXT NOT NULL DEFAULT '[]',
    ai_status TEXT NOT NULL CHECK (ai_status IN ('not_needed', 'queued', 'running', 'completed', 'failed', 'cached')),
    started_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    resolved_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_incidents_active ON incidents(primary_service_id, fingerprint, status);

CREATE TABLE IF NOT EXISTS incident_correlations (
    id TEXT PRIMARY KEY,
    incident_id TEXT NOT NULL REFERENCES incidents(id) ON DELETE CASCADE,
    change_id TEXT NOT NULL REFERENCES changes(id) ON DELETE CASCADE,
    correlation_score REAL NOT NULL,
    temporal_distance_sec INTEGER NOT NULL,
    topology_hops INTEGER NOT NULL,
    reason_codes_json TEXT NOT NULL DEFAULT '[]',
    confirmed_by_operator INTEGER
);
CREATE INDEX IF NOT EXISTS idx_corr_incident ON incident_correlations(incident_id, correlation_score DESC);

CREATE TABLE IF NOT EXISTS ai_investigations (
    id TEXT PRIMARY KEY,
    incident_id TEXT NOT NULL REFERENCES incidents(id) ON DELETE CASCADE,
    cache_key TEXT NOT NULL,
    model_name TEXT NOT NULL,
    root_cause_hypothesis TEXT NOT NULL,
    confidence REAL NOT NULL,
    evidence_json TEXT NOT NULL,
    preventive_actions_json TEXT NOT NULL,
    latency_ms INTEGER NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS processing_jobs (
    id TEXT PRIMARY KEY,
    job_type TEXT NOT NULL CHECK (job_type IN ('process_event_batch', 'investigate_incident')),
    ref_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('queued', 'running', 'done', 'dead_letter')),
    attempts INTEGER NOT NULL DEFAULT 0,
    next_run_at TEXT NOT NULL,
    last_error TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_jobs_poll ON processing_jobs(status, next_run_at);

CREATE TABLE IF NOT EXISTS ai_cache (
    cache_key TEXT PRIMARY KEY,
    response_json TEXT NOT NULL,
    expires_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS hindsight_outbox (
    id TEXT PRIMARY KEY,
    incident_id TEXT NOT NULL REFERENCES incidents(id) ON DELETE CASCADE,
    document_id TEXT NOT NULL,
    operation_id TEXT NOT NULL,
    trigger_reason TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('queued', 'running', 'submitted', 'completed', 'failed', 'dead_letter', 'skipped')),
    hindsight_op_id TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    next_run_at TEXT NOT NULL,
    last_error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- Auxiliary indexes (do not alter source-of-truth tables)
CREATE INDEX IF NOT EXISTS idx_changes_type_time ON changes(change_type, occurred_at DESC);
CREATE INDEX IF NOT EXISTS idx_corr_change ON incident_correlations(change_id);
CREATE INDEX IF NOT EXISTS idx_ai_inv_incident ON ai_investigations(incident_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_jobs_type_poll ON processing_jobs(job_type, status, next_run_at);
CREATE INDEX IF NOT EXISTS idx_hindsight_outbox_poll ON hindsight_outbox(status, next_run_at);
CREATE INDEX IF NOT EXISTS idx_hindsight_outbox_incident ON hindsight_outbox(incident_id, updated_at DESC);
