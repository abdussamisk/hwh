# SLAPP — Finalized Architecture & Engineering Specification

> **Status**: Finalized Source of Truth  
> **Scope**: Architecture, Data Contracts, Workflows, Scalability Invariants, and Phased Acceptance Criteria  
> **Target Environment**: Single-host Windows/Linux local execution (zero Docker required)

---

## 1. Core Architectural Invariant

**SLAPP** (Service Lifecycle & Anomaly Prevention Platform) tracks deployments, build failures, infrastructure/configuration changes, and service telemetry to detect risky changes, correlate downstream failures, and recommend preventive actions.

**Non-negotiable hot-path rule**:
- Telemetry and change ingestion MUST NOT invoke any AI agent or LLM.
- Ordinary telemetry (10,000+ events) MUST be absorbed via lightweight validation, secret redaction, idempotency deduplication, micro-batched SQLite WAL persistence, and bounded async deterministic processing.
- The single **SLAPP Investigator Agent** runs ONLY asynchronously behind a strict **AI Triage Gate** (risk threshold + novelty cache + token-bucket rate limit + circuit breaker).

---

## 2. Finalized Technology Stack

| Layer | Technology | Rationale |
| :--- | :--- | :--- |
| **Backend API & Async Workers** | Python 3.12+ (via `uv`), **FastAPI**, `uvicorn`, `pydantic-settings` | Fast async I/O, strict schema validation, native `asyncio` queues/semaphores. |
| **Database, Job Queue & Cache** | **SQLite (WAL mode)** via `aiosqlite` | Zero-Docker single-file persistence supporting concurrent reads, batched `BEGIN IMMEDIATE` writes, durable `processing_jobs`, and `ai_cache`. |
| **Frontend Dashboard** | **React + TypeScript + Vite** (`npm`) | Lightweight local UI powered by REST + Server-Sent Events (SSE). |
| **AI Investigation Layer** | **Single `SLAPP Investigator` Agent** using existing configured LLM env vars | Preserves current model/provider configuration; degrades cleanly to deterministic fallback templates when offline or tripped. |
| **IDE / Agent Integration** | Antigravity `.agents/skills/` + `.agents/plugins/slapp/` (`slapp-mcp`) | Native workspace discovery; 4 read/triage MCP tools for IDE debugging. |

---

## 3. System Architecture Diagram

```mermaid
flowchart LR
    subgraph Sources["External Telemetry & Change Sources (Not Per-Request)"]
        CI["CI/CD & Git Webhooks"]
        INF["Infra & Config Drift Hooks"]
        TEL["Service Metrics, Errors & Health"]
    end

    subgraph Ingestion["Hot Path (Zero AI Calls)"]
        GW["FastAPI Ingestion Gateway\nHMAC Auth + Redaction + Validation"]
        DEDUP["Idempotency Filter & Micro-Batcher\n(100ms / 100 events)"]
        Q["Bounded Async Queue + Backpressure\n(HTTP 429 on saturation)"]
    end

    subgraph Store["SQLite WAL Persistence"]
        DB[("events, changes, baselines,\nservices, dependencies,\nincidents, correlations,\nprocessing_jobs, ai_cache")]
    end

    subgraph Deterministic["Async Deterministic Workers (Bounded Pool: 4)"]
        DET["Rule & Statistical Detectors\n(Thresholds, EWMA / Z-Score)"]
        CORR["Topology & Change Correlator\n(60m Lookback + Blast Radius)"]
        RISK["Deterministic Risk Scorer (0-100)\n& Incident Grouper"]
    end

    subgraph SelectiveAI["Selective AI Plane (Bounded Pool: 2)"]
        GATE{"AI Triage Gate\nRisk >= 70 or Critical?\nCache Miss? Budget OK?"}
        AGENT["SLAPP Investigator Agent\n(Read-Only Investigation Tools)"]
        FALLBACK["Deterministic Summary Fallback"]
    end

    subgraph Delivery["Presentation & Developer Interfaces"]
        SSE["REST API + SSE Stream"]
        UI["React + Vite Dashboard"]
        MCP["slapp-mcp + Workspace Skill"]
    end

    CI & INF & TEL --> GW
    GW --> DEDUP --> Q
    DEDUP --> DB
    Q --> DET --> CORR --> RISK --> DB
    RISK --> GATE
    GATE -- "Yes (Novel High-Risk)" --> AGENT
    GATE -- "No / Cached / Tripped" --> FALLBACK
    AGENT --> DB
    FALLBACK --> DB
    DB --> SSE --> UI
    DB --> MCP
```

---

## 4. Component & Agent Responsibility Matrix

| Component | Type | Responsibilities | Hard Boundaries |
| :--- | :--- | :--- | :--- |
| **Ingestion Gateway** | Deterministic API | Verify `X-SLAPP-Signature` / Bearer token, scrub secrets/PII, validate schemas, compute `idempotency_key` & `fingerprint`, enforce backpressure, return `202 Accepted`. | Zero correlation queries, zero topology walks, zero AI calls. |
| **Micro-Batch Writer** | Deterministic Buffer | Collect up to `100` events or `100ms` max latency; commit unique events + `processing_jobs` in one SQLite WAL transaction. | Never block HTTP request threads on worker completion. |
| **Async Job Dispatcher** | Deterministic Pool | Run `4` bounded workers consuming `processing_jobs`; exponential backoff + jitter (`3` retries) -> `dead_letter`. | Never spawn unbounded background tasks. |
| **Rule & Stat Detector** | Deterministic Engine | Evaluate static rules (build fail, crash loop, error spike, config mutation) and rolling EWMA / Z-score anomalies on `service_baselines`. | Never call an LLM. |
| **Change-Failure Correlator** | Deterministic Graph | Traverse `service_dependencies` (BFS up to `3` hops); match `changes` in `[T - 60m, T]`; compute `correlation_score` weighted by historical confirmed causes. | Never infer undocumented service edges. |
| **Risk Scorer & Grouper** | Deterministic Scorer | Compute `risk_score` (`0–100`); group anomalies into one active `incident` per `(primary_service_id, fingerprint)`. | Never create duplicate open incidents for an active fingerprint. |
| **AI Triage Gate** | Deterministic Gate | Enforce invocation conditions, `ai_cache` TTL (`15m`), rate limit (`10 calls/min`), and circuit breaker. | Never allow unthrottled 1:1 telemetry-to-AI calls. |
| **SLAPP Investigator** | **Single AI Agent** | Synthesize root cause hypothesis, causal chain, confidence, rollback guidance, and preventive actions via 4 read-only tools. | Read-only context capped (~4k tokens); JSON output only; never mutates infra. |

---

## 5. End-to-End Workflows & Event Lifecycle

### 5.1 Reactive Detection & Investigation Lifecycle
1. **Ingest & Sanitize**: `POST /api/v1/events` or `/events/batch` validates payload, scrubs secrets (`Bearer`, API keys, passwords, emails), computes `idempotency_key` (`event_id` or `sha256(source|service|event_type|bucket_ts|fingerprint)`).
2. **Deduplicate & Persist**: In-memory LRU skips immediate duplicates; micro-batcher inserts into `events` (`INSERT OR IGNORE`) and enqueues `processing_jobs` in one transaction.
3. **Materialize Changes**: If `event_type` is `deploy`, `build`, `config_change`, or `infra_change`, worker writes normalized row to `changes`.
4. **Detect Anomalies**: For `error_log`, `metric`, `health_check`, or failed `build`, worker updates `service_baselines` (EWMA mean/std) and evaluates static rules + Z-score (`z >= 3.0`). Healthy events stop here (`processing_status = 'processed'`).
5. **Correlate & Score**: Anomaly triggers BFS over `service_dependencies` (upstream + downstream up to 3 hops) and pulls `changes` in `[T - 60m, T]`. Computes `correlation_score` per candidate change and overall incident `risk_score` (`0–100`).
6. **Group & Gate**: Upserts active `incident` by `(primary_service_id, fingerprint)`. Evaluates **AI Invocation Conditions** (Section 6).
7. **Investigate & Broadcast**: If gated in, `investigate_incident` job runs on AI pool (`concurrency = 2`), stores structured output in `ai_investigations` + `ai_cache`, and emits SSE event.

### 5.2 Proactive Pre-Deploy Risk Gate (Zero AI Calls)
CI/CD calls `POST /api/v1/risk/evaluate` before deploying. SLAPP queries historical `incident_correlations` for `(service, change_type, changed_components)`, downstream blast radius count, and active incident state, returning `{risk_score, decision: "pass" | "warn" | "block", historical_matches, factors}` in `<50ms`.

---

## 6. AI Invocation Conditions, Context Budget & Tools

### 6.1 Strict Invocation Gate (All Must Hold)
1. **Threshold**: `risk_score >= 70`, OR `severity == 'critical'`, OR `affected_services >= 2` with `>= 1` correlated change, OR explicit operator trigger (`POST /api/v1/incidents/{id}/investigate`).
2. **Cache Miss**: No valid unexpired row in `ai_cache` for `sha256(primary_service_id|fingerprint|top_change_type)` (`TTL = 900s`).
3. **Escalation Guard**: Incident is not `running` or `completed` in the current cycle (re-runs only on `risk_score` jump `>= 20` or new correlated change).
4. **Budget & Breaker**: Token bucket (`SLAPP_AI_MAX_CALLS_PER_MIN=10`) permits and circuit breaker is `CLOSED`.

### 6.2 `SLAPP Investigator` Read-Only Tools
1. `get_incident_context(incident_id)` — anomaly metrics, Z-scores, and top 10 deduplicated error signatures.
2. `get_recent_changes(service_ids, window_minutes=60)` — pre-ranked deploys, builds, config/infra diffs.
3. `get_service_blast_radius(service_id, max_hops=3)` — upstream/downstream dependency subgraph.
4. `get_historical_precedents(service_id, change_type, limit=5)` — past incidents with operator-confirmed causes.

### 6.3 Strict Output Schema
```json
{
  "root_cause_hypothesis": "string",
  "suspected_change_ids": ["string"],
  "confidence": 0.85,
  "causal_chain": ["string"],
  "immediate_mitigation": "string",
  "preventive_actions": ["string"]
}
```
On LLM failure, timeout (`30s`), or invalid JSON, the worker writes a deterministic correlation summary and sets `ai_status = 'failed'` so incident visibility is never blocked.

---

## 7. SQLite WAL Database Schema

Configure SQLite on every connection:
```sql
PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;
PRAGMA busy_timeout = 5000;
PRAGMA foreign_keys = ON;
```

### Tables & Indexes
```sql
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
```

---

## 8. Deterministic Scoring Formulas

### 8.1 Change-Failure Correlation Score (`0.0 – 1.0`)
$$\text{correlation\_score} = 0.40 \cdot e^{-\Delta t / 1200} + 0.30 \cdot \frac{1}{1 + \text{hops}} + 0.20 \cdot \text{hist\_rate} + 0.10 \cdot \text{fail\_bonus}$$
- $\Delta t$: seconds between change `occurred_at` and incident `started_at` (capped at `3600s`).
- `hops`: shortest graph distance (`0` = same service, `1..3` = upstream/downstream dependency).
- `hist_rate`: operator-confirmed failure ratio for `(service_id, change_type)` (prior `0.2` when cold).
- `fail_bonus`: `1.0` if `changes.status == 'failed'` or `change_type == 'infra'`, else `0.3`.

### 8.2 Incident Risk Score (`0 – 100`)
$$\text{risk\_score} = \min\left(100,\; 35 \cdot \text{top\_correlation} + 25 \cdot \min(1, \frac{z}{6}) + 20 \cdot \min(1, \frac{\text{affected\_count}}{4}) + 20 \cdot \text{tier\_weight}\right)$$
Where `tier_weight` is `1.0` (`critical`), `0.7` (`high`), `0.4` (`standard`).

---

## 9. API Contracts (`/api/v1`)

| Endpoint | Method | Purpose | Success / Backpressure |
| :--- | :--- | :--- | :--- |
| `/api/v1/events` | `POST` | Ingest single event | `202` `{status, idempotency_key, deduplicated}` / `429` |
| `/api/v1/events/batch` | `POST` | Ingest up to `500` events | `202` `{accepted, deduplicated, rejected}` / `429` |
| `/api/v1/services` | `POST` | Upsert service metadata | `200` `{service}` |
| `/api/v1/dependencies` | `POST` | Upsert dependency edge | `200` `{edge}` |
| `/api/v1/topology` | `GET` | Service graph & current status | `200` `{nodes, edges}` |
| `/api/v1/changes` | `GET` | Filterable change feed | `200` `{items, total}` |
| `/api/v1/risk/evaluate` | `POST` | Deterministic pre-deploy risk check | `200` `{risk_score, decision, historical_matches, factors}` |
| `/api/v1/incidents` | `GET` | List incidents by status/risk | `200` `{items, total}` |
| `/api/v1/incidents/{id}` | `GET` | Full incident + correlations + AI | `200` `{incident, correlations, ai_investigation, blast_radius}` |
| `/api/v1/incidents/{id}/investigate` | `POST` | Manual AI investigation override | `202` `{ai_status, job_id}` |
| `/api/v1/incidents/{id}/feedback` | `PATCH` | Confirm causal change / resolve | `200` `{incident, updated_weights}` |
| `/api/v1/stream/incidents` | `GET` | SSE live stream for UI | `200` `text/event-stream` |
| `/api/v1/health` | `GET` | DB WAL check & uptime | `200` `{status, db_mode}` |
| `/api/v1/metrics/pipeline` | `GET` | Queue depth, lag, DLQ, breaker | `200` `{queue_depth, dlq_count, ai_breaker, cache_hit_rate}` |

---

## 10. 10,000-Event Scalability, Security & Resilience Targets

- **Batching**: `100` events or `100ms` per SQLite WAL transaction (`~100` commits for `10,000` events).
- **Queue & Backpressure**: Bounded `asyncio.Queue(maxsize=20000)`. Above `80%` (`16,000`), reject `info` telemetry with `429 Retry-After: 5` while admitting `deploy`, `config_change`, `infra_change`, and `critical` events.
- **Worker Isolation**: `4` deterministic workers + `2` AI workers (`30s` timeout each).
- **Circuit Breaker**: Trips `OPEN` for `60s` after `5` consecutive LLM failures/rate limits; deterministic correlation continues uninterrupted.
- **Security**: HMAC-SHA256 webhook verification (`X-SLAPP-Signature`), Bearer API key auth (`SLAPP_API_KEY`), pre-persistence secret redaction, and untrusted-data framing around log lines sent to the AI Investigator.

---

## 11. Development Phases & Acceptance Criteria

| Phase | Scope | Acceptance Criteria |
| :--- | :--- | :--- |
| **Phase 0: Core Scaffolding** | Init `backend/` (`uv` + FastAPI + SQLite WAL schema) and `frontend/` (React + Vite + TS), `.env.example`. | `uvicorn` starts cleanly; `PRAGMA journal_mode` returns `wal`; all 10 tables exist; `GET /api/v1/health` returns `200`; frontend renders health state. |
| **Phase 1: Ingestion & Dedup** | Auth, secret redactor, `/events` & `/events/batch`, idempotency filter, micro-batch writer, bounded queue backpressure. | Load test of **10,000 events** (1,000 duplicates + embedded secrets) completes with `0` AI calls, `1,000` deduplicated, secrets masked in DB, `9,000` persisted in `<5s`, and `429` verified at >80% queue saturation. |
| **Phase 2: Detection & Correlation** | `4`-worker pool, backoff + `dead_letter`, EWMA/Z-score & rules, BFS topology, change correlation, risk scoring, `/risk/evaluate`. | `deploy` followed by downstream 5xx burst creates **1 grouped incident** linking upstream `deploy` within `<500ms`; poison job moves to `dead_letter` after 3 retries without blocking other jobs; `/risk/evaluate` returns `<50ms` with 0 AI calls. |
| **Phase 3: Selective AI & Feedback** | AI Triage Gate, `ai_cache`, rate limiter, circuit breaker, `SLAPP Investigator` (4 tools + JSON validation), template fallback, `/feedback`. | Replay of 10,000 mixed events with 2 injected outages triggers **<= 2 AI calls**; repeat outage hits `ai_cache`; forced LLM failure trips circuit breaker without breaking incident API; operator feedback updates correlation history. |
| **Phase 4: UI, SSE & MCP Server** | React Dashboard (Incident Feed, Blast Radius Graph, Timeline, Pre-Deploy Checker), SSE stream, and `mcp/server.py` (`slapp-mcp` exposing the 4 MCP tools). | Live incident updates stream to browser via SSE; operator submits root-cause feedback in UI; enabling `.agents/plugins/slapp` connects `slapp-mcp` and returns live incident & deploy-risk data. |
