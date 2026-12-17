# SLAPP — Full Project Report

> Purpose: baseline documentation for requirement changes. Everything below reflects the current
> implemented and verified state of the project in `D:\slapp` (as of build verification on
> 2026-12-17). Requirements in [`docs/ARCHITECTURE.md`](ARCHITECTURE.md) remain the source of truth.

---

## 1. What SLAPP Is

SLAPP (Service Lifecycle & Anomaly Prevention Platform) ingests deploys, build failures,
config/infra changes, and service telemetry. It **deterministically** detects anomalies, correlates
them with recent changes across the service topology, groups them into incidents, scores
pre-deploy risk 0–100, and only then — asynchronously and behind a strict gate — lets a single AI
agent ("SLAPP Investigator") produce a root-cause hypothesis. The AI layer always has a
deterministic fallback so incident visibility never depends on a provider being available.

Core invariants (non-negotiable):

1. **Zero AI on the hot path** — `POST /api/v1/events` and `/events/batch` never invoke an LLM.
   Verified metric: `hot_path_ai_calls == 0` under 10k-event load.
2. **Deterministic first** — validation, redaction, dedup, EWMA/Z-score detection, BFS topology,
   change correlation, risk scoring, and `POST /risk/evaluate` are 100% pure Python, no AI.
3. **Single selective AI agent** — one `SLAPP Investigator`, concurrency ≤ 2, behind a gate
   (risk ≥ 70 OR critical OR affected ≥ 2 with ≥ 1 correlated change OR manual trigger),
   15-minute `ai_cache`, token bucket (10/min), circuit breaker (5 failures → OPEN 60s).
4. **10k-event discipline** — micro-batches (100 events / 100ms), bounded queue, HTTP 429 +
   `Retry-After: 5` above 80% saturation for info telemetry, `processing_jobs` retries (3) →
   `dead_letter`.
5. **Security hygiene** — secret/PII redaction before `payload_json` persists; telemetry strings
   framed as untrusted data inside LLM prompts.

---

## 2. Stack (fixed, no Docker/Redis/Kafka)

| Layer | Technology | Notes |
| :--- | :--- | :--- |
| Backend | Python 3.12+, `uv`, FastAPI, uvicorn, pydantic-settings | Single-process async app |
| Database / queue / cache | SQLite WAL via `aiosqlite` reads + one inline `sqlite3` writer | `backend/data/slapp.db` |
| Frontend | React 18 + TypeScript + Vite | Built to `frontend/dist`, served by FastAPI |
| AI | One OpenAI-compatible chat-completions client | Default free model `deepseek-v4.1-flash-free` at `https://opencode.ai/zen/v1`, configurable via `SLAPP_LLM_*` |
| IDE integration | `.agents/plugins/slapp` (stdio MCP server) | 4 read-only/evaluation tools |

The single-writer design (one synchronous `sqlite3` connection executed inline on the event loop,
guarded by an `asyncio.Lock` + `BEGIN IMMEDIATE`) was an explicit performance decision: it was what
made 10,000-event ingestion meet the <5s target on Windows.

---

## 3. Data Model (SQLite WAL, 10 tables)

| Table | Purpose | Key fields |
| :--- | :--- | :--- |
| `services` | Service registry | `id, name, tier (critical/high/standard)` |
| `service_dependencies` | Directed graph edge | `upstream, downstream, dependency_type, criticality (1–5)` |
| `events` | Raw telemetry | `idempotency_key (UNIQUE), fingerprint, processing_status (pending/processed/failed)` |
| `changes` | Materialized changes | `event_id (UNIQUE), change_type (deploy/build_failure/config/infra), changed_components_json, pre_risk_score` |
| `service_baselines` | EWMA per (service, metric) | `ewma_mean, ewma_std, sample_count` |
| `incidents` | Grouped anomalies | `fingerprint, risk_score, ai_status (not_needed/queued/running/completed/failed/cached), affected_services_json` |
| `incident_correlations` | Change ↔ incident links | `correlation_score, temporal_distance_sec, topology_hops, reason_codes_json, confirmed_by_operator` |
| `ai_investigations` | Stored outputs | `model_name, root_cause_hypothesis, confidence, evidence_json, latency_ms` |
| `processing_jobs` | Job queue | `job_type (process_event_batch/investigate_incident), status (queued/running/done/dead_letter), attempts` |
| `ai_cache` | AI novelty cache | `cache_key, response_json, expires_at (TTL 900s)` |

Incident grouping key: `(primary_service_id, fingerprint)` where fingerprint normalizes numeric
tokens to `<n>` so messages differing only by digits merge into one incident.

---

## 4. Pipeline / Data Flow

```
POST /events(/batch)
  → validate (pydantic, in a worker thread)
  → redact secrets/PII
  → idempotency dedup (in-memory LRU + INSERT OR IGNORE)
  → backpressure gate (queue ≥ 80%: 429 for info; deploy/config/infra/critical still admitted)
  → micro-batcher (100 events or 100ms, one WAL transaction)
  → events row + processing_jobs row

4 deterministic workers (process_event_batch)
  → materialize changes (deploy/build/config/infra)
  → EWMA/Z-score + static rules detection
  → BFS topology walk (≤3 hops) + 60m change lookback → correlation_score per candidate
  → risk_score + incident upsert (grouping by fingerprint)
  → AI Triage Gate evaluation → investigate_incident job if gated in
  → SSE publish (incident_created / incident_updated / ai_completed / ai_failed)

2 AI workers (investigate_incident)
  → gate re-check (cache miss, escalation guard, token bucket, circuit breaker)
  → 4 read-only context tools → LLM JSON output → validation → ai_investigations + ai_cache
  → on any failure: deterministic correlation summary fallback (ai_status = failed)
```

### Formulas (deterministic, from ARCHITECTURE §8)

**Correlation score (0–1):**
`0.40·e^(−Δt/1200) + 0.30/(1+hops) + 0.20·hist_rate + 0.10·fail_bonus`
- `Δt` seconds (capped 3600), `hops` 0–3, `hist_rate` = confirmed ratio (prior 0.2 when cold),
  `fail_bonus` = 1.0 if change failed or infra, else 0.3.

**Incident risk score (0–100):**
`min(100, 35·top_correlation + 25·min(1, z/6) + 20·min(1, affected/4) + 20·tier_weight)`
- tier weight: critical 1.0, high 0.7, standard 0.4.

**Pre-deploy risk:** additive deterministic factors (base change type 0–20, tier 0–10,
confirmed precedent 25–45, historical matches up to 20, component overlap 5–10, downstream blast
radius up to 20, active incidents up to 30) capped at 100 → decision
`block ≥ 70 / warn ≥ 35 / pass < 35`. Measured live: `51.4 warn` before confirmation, `84.6 block`
after operator-confirmed precedent. Response times verified < 50ms in tests.

**Gate:** `risk ≥ 70 OR severity == critical OR (affected ≥ 2 AND correlated change ≥ 1) OR manual
POST /investigate`. Then: cache miss (15m) → escalation guard (not already running/completed unless
risk jumps ≥ 20) → token bucket (10/min) → breaker CLOSED.

---

## 5. API Surface (`/api/v1`)

| Method | Path | Notes |
| :--- | :--- | :--- |
| GET | `/health` | Public; WAL check, table count, uptime |
| POST | `/events` | 202 / 429+`Retry-After: 5`; HMAC optional (`SLAPP_WEBHOOK_SECRET`) |
| POST | `/events/batch` | ≤500 events |
| POST | `/services` / GET `/services` | Upsert; list with active incident counts |
| POST | `/dependencies` / GET `/topology` | Graph; nodes carry live status (healthy/degraded/critical) |
| GET | `/changes` | Filter by service / change_type / status |
| POST | `/risk/evaluate` | Deterministic, zero AI, <50ms |
| GET | `/incidents` | Filters: status, min_risk, service, limit/offset; each item includes `top_correlation` |
| GET | `/incidents/{id}` | Incident + correlations + AI investigation + blast radius |
| POST | `/incidents/{id}/investigate` | 202 manual override, bypasses gate/cache |
| PATCH | `/incidents/{id}/feedback` | `confirmed_change_id` + `status`; recomputes historical weights (returns `updated_weights`) |
| GET | `/stream/incidents` | SSE: `incident_created`, `incident_updated`, `ai_completed`, `ai_failed` |
| GET | `/metrics/pipeline` | Queue, DLQ, breaker, cache hit rate, gate counters, hot-path AI calls |

Auth: Bearer (`SLAPP_API_KEY`) when configured; empty by default (local dev). Health and SSE (via
`?api_key=`) exempt appropriately.

---

## 6. Frontend (React/Vite/TS, `frontend/`)

- **Header:** brand, SSE status pill (connected/reconnecting, last event), health badge
  (API status, WAL mode, table count, version, uptime).
- **Metrics bar (3s poll):** queue depth/capacity + 429 threshold, pending events, DLQ, breaker
  state + consecutive failures, AI cache hit rate, AI calls + gate counters, **hot-path AI calls
  (must be 0)**, ingested/dedup/rejected/429s, worker counts, SSE subscribers.
- **Incident Feed:** status filter (all / active / open / investigating / mitigated / resolved),
  min-risk slider (0–100), service filter. Cards show severity, risk, status, age, affected
  services, AI status, top correlated change preview.
- **Incident detail:** header (status, risk, fingerprint, affected services, AI status),
  AI investigation panel (model, confidence, hypothesis, causal chain, suspected change IDs,
  immediate mitigation, preventive actions, deterministic-fallback badge, "Run AI Investigation"
  button), correlated changes (score, ΔT, hops, commit, diff, reason chips, confirm/unconfirm),
  blast-radius SVG graph (3-hop subgraph, live status colors, upstream/downstream side panel),
  chronological timeline (change → incident → investigation), operator feedback form
  (root-cause select, status select, submit → recomputed weights table).
- **Pre-Deploy Checker:** service datalist, change type, comma-separated components, environment →
  decision banner (`PASS/WARN/BLOCK`), score, factor table, historical matches table, blast-radius
  and active-incident summary. Labeled "zero AI calls".
- **Live updates:** `EventSource('/api/v1/stream/incidents')` (with `?api_key=` when set) →
  debounced silent refresh of feed, selected detail, metrics, topology, services.
- Responsive layout; production build passes `tsc -b && vite build` (~180 kB JS).

---

## 7. MCP Integration (`.agents/plugins/slapp`)

Launch command (from repo root, `uv run --project backend python mcp/server.py`):
- `SLAPP_API_URL` (default `http://127.0.0.1:8000/api/v1`) — HTTP-first with 3s timeout,
  Bearer `SLAPP_API_KEY` when set.
- `SLAPP_DB_PATH` (default `backend/data/slapp.db`) — transparent read-only SQLite fallback
  invoking the exact same deterministic backend functions (`query_only=ON`, WAL).

Tools: `slapp_list_high_risk_incidents`, `slapp_get_incident`, `slapp_check_deploy_risk`,
`slapp_get_service_blast_radius`. Read-only, no LLM calls, error-shaped dicts for 404/upstream
failures. Plugin is enabled (`"disabled": false`).

---

## 8. Verification Record

| Layer | Result |
| :--- | :--- |
| `uv run pytest -q` | **37 passed** (25 Phase 0–3 acceptance + MCP tests + 12 Hindsight tests) |
| Phase 0 | WAL, 10 tables, health endpoint |
| Phase 1 | Bearer+HMAC auth, redaction, 10k-event load (persisted <5s, 1,000 dedup, 0 AI calls), 429 backpressure rules |
| Phase 2 | Single correlated incident <0.6s, EWMA/Z-score, poison job → dead_letter after 3 tries, `/risk/evaluate` <50ms zero AI, topology/changes/feedback |
| Phase 3 | Token bucket, breaker trip + fallback without breaking reads, cache hit, 10k mixed replay → 2 AI calls / 0 DLQ, AI concurrency ≤ 2 |
| MCP | SQLite fallback + real stdio client handshake |
| Live smoke test | HTTP: ingest → incident → SSE (12 events, all types) → feedback (`hist 0.2→1.0`) → risk `51.4 warn → 84.6 block` → 4 MCP tools live |
| Browser check | Production bundle in Chromium: feed/filter, detail, graph, timeline, Pre-Deploy BLOCK at 75; 0 console errors |

---

## 9. Honest Limitations / Not Covered

- No committed E2E browser suite (Playwright/Cypress); browser verification was a scripted
  manual session.
- LLM calls only occur with `SLAPP_LLM_API_KEY` set (none set here); deterministic fallback in
  tests and by default. No paid API traffic generated.
- Auth disabled by default; enforcement covered by tests when enabled.
- `PATCH /feedback` accepts `notes` (schema compatibility) but does not persist it.
- Single-process design; scaling beyond one host is out of scope (by requirement).
- `ai_investigations` is append-only latest-wins per incident; no investigation history view.
- Incident grouping ignores environment (only `(primary_service_id, fingerprint)`).
- Correlated changes are only those from `event_id`-materialized change rows; free-form
  `/services` and `/dependencies` edits after incidents exist do not retroactively re-correlate.
- UI and API use the same port only when built; `npm run dev` needs the Vite proxy.

---

## 10. Change-Impact Map (use this when altering requirements)

| If you change… | Touch these files | Regression risk |
| :--- | :--- | :--- |
| Ingestion rules, dedup, backpressure, 429 policy | `app/ingestion.py`, `app/security.py`, `app/api.py` (events routes) | Phase 1 tests; 10k load test; hot-path-AI invariant |
| Detection (rules, EWMA, Z-score), anomaly thresholds | `app/detection.py`, `app/processor.py`, `app/config.py` | Phase 2 tests; incident creation latency <0.6s |
| Correlation scoring / lookback / hops | `app/correlation.py`, `app/topology.py`, `app/processor.py` | Phase 2 risk/correlation assertions; feedback weight tests |
| Risk score formula / pre-deploy decision thresholds | `app/risk.py` (plus `AGENTS.md` §"Deterministic First" wording) | Phase 2 `/risk/evaluate` tests; MCP `slapp_check_deploy_risk` tests |
| Incident grouping / fingerprinting | `app/processor.py` (fingerprint + normalize) | Phase 2/3 grouping tests; MCP incident tests |
| AI gate conditions, cache TTL, rate limit, breaker | `app/ai_gate.py`, `app/investigator.py`, `app/config.py` | Phase 3 tests (breaker, cache, ≤2 AI calls) |
| Investigator tools / prompt / output schema | `app/investigator.py`, `app/models.py` (`InvestigationOutput`) | Phase 3 FakeLLM tests; MCP `slapp_get_incident` |
| Worker counts, retries, dead-letter | `app/workers.py`, `app/config.py` | Phase 2 poison-job test; Phase 3 replay |
| API contract (response shapes) | `app/api.py`, `app/serializers.py` | Frontend `src/types.ts` + `src/api.ts` + all consumers; MCP server parsing |
| SSE event types / stream | `app/sse.py`, `app/api.py` (stream route) | Frontend `App.tsx` event list; smoke test |
| Schema / new tables | `app/schema.sql`, `app/db.py` | Health table count (11, including `hindsight_outbox`), all SQL in api/processor/investigator/risk/mcp/hindsight |
| UI features / layout | `frontend/src/**` | `npm run build`; browser check |
| MCP tools / transport | `mcp/server.py`, `.agents/plugins/slapp/mcp_config.json` | `tests/test_mcp.py`; plugin launch contract |
| Config / env vars | `.env.example`, `backend/app/config.py` | Settings-based tests; defaults keep local-dev behavior |
| Hindsight memory (Retain/Recall/Reflect) | `app/hindsight_memory.py`, `app/investigator.py`, `app/api.py`, `mcp/server.py` | `tests/test_hindsight.py`, isolated breaker, zero hot-path calls |

---

## 11. Hindsight Long-Term Operational Memory Integration (Updated 2026-12-17)

### Why Hindsight Is Used
SLAPP now integrates **Hindsight** (`hindsight-client==1.3.2`) as its persistent operational memory and historical pattern-reasoning layer so SLAPP learns from confirmed incidents and resolutions over time without altering its deterministic-first core.

### Position in SLAPP Architecture
- **Not a second investigator agent**: SLAPP still runs a single `SLAPP Investigator` agent behind the unchanged AI Triage Gate (`risk >= 70`, `critical`, `affected >= 2` with correlated change, or manual trigger; 15m `ai_cache`; `10/min` token bucket; `5 failures / 60s` circuit breaker).
- **Authoritative store**: SQLite WAL (`backend/data/slapp.db`, now **11 tables** with `hindsight_outbox`) remains the source of truth for telemetry, changes, incidents, correlations, original evidence, and operator feedback.
- **Zero hot-path calls**: `POST /api/v1/events`, `/events/batch`, EWMA/Z-score detection, BFS topology traversal, correlation scoring, and `POST /api/v1/risk/evaluate` never invoke Hindsight.

### Retain Triggers (`hindsight_outbox`)
- Triggered only inside `PATCH /api/v1/incidents/{id}/feedback` when an operator confirms a causal change (`confirmed_change_id != null`) OR marks an incident `resolved` or `mitigated`.
- Raw telemetry events and unverified AI hypotheses on open incidents are never retained.
- Uses stable `document_id = "slapp-incident-{incident_id}"`, `update_mode = "replace"` with a canonical redacted snapshot, `retain_async = True`, and a deterministic UUIDv5 `operation_id` derived from `(incident_id, content_hash)` so retries are idempotent and duplicate submissions are deduplicated in `hindsight_outbox`.
- Processed asynchronously by a bounded background outbox worker (`HINDSIGHT_RETAIN_WORKERS=1`, `HINDSIGHT_RETAIN_MAX_ATTEMPTS=3` with backoff -> `dead_letter`) plus `refresh_submitted_operations()` status polling.

### Recall Workflow
- Invoked only inside `Investigator.build_context_bundle()` after the AI Triage Gate approves an investigation.
- Queries Hindsight with incident title, affected services, environment, recent change types/components, and top error signatures, bounded by `HINDSIGHT_RECALL_MAX_TOKENS` (default `1500`), `MAX_RECALL_ITEMS = 5`, and `MAX_RECALLED_CONTEXT_CHARS = 2600`.
- Investigator prompts and UI clearly distinguish **current verified evidence**, **historical recalled information** (`ai_investigations.evidence_json["recalled_memories"]`), and **AI-generated hypotheses**.
- Does **not** alter deterministic risk or correlation scores.

### Reflect Workflow
- Explicit manual pattern reasoning via `POST /api/v1/memory/reflect`, the **Historical Patterns** tab in the React dashboard, and the additive 5th MCP tool `slapp_reflect_history`.
- Never triggered automatically by telemetry ingestion, incident creation, or normal `investigate_incident` jobs.

### Memory Organization & Security
- Uses a configurable memory bank (`HINDSIGHT_BANK_ID`, default `slapp-ops`) with non-empty scope tags (`project:<scope>`, `env:<environment>`, `service:<id>`, `affected:<id>`, `change_type:<type>`).
- Recall and Reflect always pass non-empty scope tags with `tags_match="all_strict"` to prevent untagged or cross-project/cross-environment leakage.
- `HINDSIGHT_API_KEY` is server-side only, never exposed to the React UI or MCP clients, and scrubbed from error strings; all retained/recalled text passes through `app.security.redact_string`.

### Configuration & Cost Implications
- Configured via `HINDSIGHT_ENABLED`, `HINDSIGHT_BASE_URL`, `HINDSIGHT_API_KEY`, `HINDSIGHT_BANK_ID`, `HINDSIGHT_PROJECT_SCOPE`, `HINDSIGHT_TIMEOUT_SECONDS`, `HINDSIGHT_RECALL_MAX_TOKENS`, `HINDSIGHT_RECALL_BUDGET`, `HINDSIGHT_REFLECT_BUDGET`, `HINDSIGHT_REFLECT_TIMEOUT_SECONDS`, `HINDSIGHT_BREAKER_*`, and `HINDSIGHT_RETAIN_*` in `.env.example` and `backend/app/config.py`.
- Disabled by default (`HINDSIGHT_ENABLED=false`). When enabled, Hindsight requires its own server-side inference configuration for Retain extraction and Reflect reasoning (not zero-token or zero-cost).

### Failure Handling
- Hindsight uses its own isolated `CircuitBreaker` (`3` failures -> `OPEN 60s`).
- Timeouts, connection errors, or disabled state degrade cleanly to `status="disabled" | "unavailable"` without breaking incident creation (<0.6s), deterministic correlation, or SLAPP's primary AI breaker.

### Verification Results (Post-Integration)
- `uv run pytest -q`: **37 passed** (25 existing Phase 0–3 & MCP tests updated for 11 tables and 5 MCP tools + 12 Hindsight tests in `backend/tests/test_hindsight.py`, including `ReflectBasedOn` SDK model coverage and a regression test for automatic submitted-operation polling).
- `npm.cmd run build`: **passed** (`tsc -b && vite build`, 44 modules, 186.62 kB JS).
- Live Hindsight Cloud check (`https://api.hindsight.ai`, bank `slapp-ops`): `GET /api/v1/memory/health?live=true` -> `healthy`; async Retain + operation polling -> `completed` (`9874 ms`); Recall -> `ok` (`5` memories, `671 ms`); Reflect -> `ok` (`6` supporting `based_on` facts, `7572 ms`), followed by synthetic test document cleanup.
- Live HTTP/SSE/MCP smoke check: `health` WAL + 11 tables, SSE (`incident_created`, `incident_updated`, `ai_completed`), `risk_before` `51.4 warn` -> `risk_after` `84.6 block`, `hot_path_ai_calls == 0`, 5 MCP tools live over stdio.
- Headless Chromium CDP check: Incident Triage + Hindsight Recall section, Pre-Deploy `BLOCK` check, and Historical Patterns (Reflect) tab verified with **0 console errors** and **0 uncaught exceptions**.

### New & Changed Files
- **New**: `backend/app/hindsight_memory.py`, `backend/tests/test_hindsight.py`, `frontend/src/components/HistoricalReflectPanel.tsx`, `docs/HINDSIGHT_INTEGRATION.md`.
- **Changed**: `.env.example`, `backend/pyproject.toml`, `backend/uv.lock`, `backend/app/config.py`, `backend/app/schema.sql`, `backend/app/models.py`, `backend/app/serializers.py`, `backend/app/investigator.py`, `backend/app/api.py`, `backend/app/main.py`, `mcp/server.py`, `backend/tests/helpers.py`, `backend/tests/test_phase0.py`, `backend/tests/test_mcp.py`, `frontend/src/types.ts`, `frontend/src/api.ts`, `frontend/src/components/InvestigationPanel.tsx`, `frontend/src/components/MetricsBar.tsx`, `frontend/src/App.tsx`, `frontend/src/styles.css`, `docs/PROJECT_REPORT.md`.

### Honest Limitations
- `hindsight-client==1.3.2` API signatures (`aretain`, `arecall`, `areflect`, `operations.get_operation_status`, `monitoring.health_endpoint_health_get`) were verified directly against the installed package and live against Hindsight Cloud (`https://api.hindsight.ai`, bank `slapp-ops`).
- Local `.env` (gitignored) holds `HINDSIGHT_API_KEY`; `SLAPP_LLM_API_KEY` remains unset by default so `SLAPP Investigator` uses deterministic fallback unless configured.

---

## 12. Hindsight Debugging Findings (senior review, 2026-12-17)

### 12.1 Issues found

**Issue — Submitted async Retain operations were never polled to completion.**
`HindsightService.refresh_submitted_operations()` (backend/app/hindsight_memory.py) was defined to drive an outbox job from `"submitted"` → `"completed"`/`"failed"` after Hindsight accepts an async Retain, but it was never invoked in production code (only in `backend/tests/test_hindsight.py`). Async Retains that returned `var_async=true` were stuck in `"submitted"` forever; `retain_completed` never incremented and operation tracking was incomplete, contradicting docs/PROJECT_REPORT.md:250 ("plus refresh_submitted_operations() status polling").

### 12.2 Root cause

No background task called `refresh_submitted_operations()`. `HindsightService.start()` launched the outbox workers but no refresh loop, so submitted operations had no automated status reconciliation.

### 12.3 Files changed

- `backend/app/hindsight_memory.py` — added `SUBMITTED_OP_REFRESH_INTERVAL_SECONDS` constant, a `_refresh_task`, a `_refresh_loop()` that polls `refresh_submitted_operations()` every 2s, started in `start()` and cancelled in `stop()`.
- `backend/tests/test_hindsight.py` — added `test_submitted_retain_operations_are_polled_to_completed_automatically` regression test.
- `docs/PROJECT_REPORT.md` — updated test counts (25→37, 36→37) and added this findings section.

### 12.4 Fixes performed

- `backend/app/hindsight_memory.py` (`HindsightService`): `start()` now launches a dedicated `_refresh_loop` task; `stop()` cancels it. The loop calls `refresh_submitted_operations()` every 2 seconds, so async Retain operations are reliably driven to `"completed"`/`"failed"` without an external caller. The loop is breaker-aware (skips polling when the isolated Hindsight breaker is OPEN) and failure-isolated (errors are logged, never propagated to SLAPP's AI breaker or ingestion path).

### 12.5 Verification scope confirmed unchanged

- Telemetry ingestion never invokes Hindsight or AI (hot_path_ai_calls == 0).
- Risk scoring and correlation remain pure Python (no Hindsight calls).
- Single SLAPP Investigator agent retained; no second agent added.
- AI gate, 15-minute cache, 10/min rate limiter, 5-failure/60s breaker unchanged.
- Hindsight breaker is isolated from SLAPP's primary AI breaker.
- Hindsight disabled/unavailable/timeout degrades cleanly (`status="disabled"|"unavailable"`).
- 4 existing MCP tools retain original contracts; `slapp_reflect_history` is additive.
- MCP stdio handshake and SQLite WAL behavior unchanged.
- `hindsight-client==1.3.2` API signatures verified against the installed package.

### 12.6 Regression test results

- `uv run pytest -q`: **37 passed** (was 36; +1 new regression test).
- Existing Phase 0–3 acceptance, MCP, and Hindsight Retain/Recall/Reflect/isolation/invariant tests all pass.
- New regression test confirms submitted async Retain operations reach `"completed"` automatically via the refresh loop.

### 12.7 Performance findings

- Retain is triggered only on operator feedback (confirmed change / resolved / mitigated), never per-event — no 10,000× Retain operations.
- Recall runs only after the AI gate approves an investigation — no 10,000× Recall operations.
- Reflect is manual-only (`POST /api/v1/memory/reflect`, dashboard, additive MCP tool) — no 10,000× Reflect operations.
- Refresh loop polls only `"submitted"` outbox rows (limit 10 per poll, 2s interval); near-zero cost when idle.

### 12.8 Remaining limitations

- Hindsight is disabled by default (`HINDSIGHT_ENABLED=false`); live Retain/Recall/Reflect against a real Hindsight server requires `HINDSIGHT_ENABLED=true` and a configured `HINDSIGHT_BASE_URL`. This review verified behavior with an in-memory fake SDK client plus SDK signature verification against the installed package; no live Hindsight server traffic was generated in this session.
- Live Hindsight Cloud verification reported in section 11 was performed against `https://api.hindsight.ai` by OpenCode prior to this review.

---

## 13. Demo Readiness Report — Hackathon (2026-12-17)

### A. Original Features Verified

| Feature | Status | Evidence |
|---|---|---|
| Event ingestion (`POST /events`, `/events/batch`) | Pass | 10k-event load <5s, 0 hot-path AI calls, 429 backpressure |
| Anomaly detection (EWMA/Z-score + static rules) | Pass | Phase 2 tests, single correlated incident <0.6s |
| Topology traversal (BFS ≤3 hops) + correlation | Pass | Phase 2 correlation assertions |
| Incident grouping by fingerprint | Pass | Phase 2/3 grouping tests |
| Pre-deploy risk scoring (0–100, block/warn/pass) | Pass | `/risk/evaluate` <50ms, 51.4 warn → 84.6 block |
| AI Triage Gate (risk ≥70 / critical / multi-service + change / manual) | Pass | Phase 3 gate tests, breaker/cache/token bucket |
| SLAPP Investigator (single agent, concurrency ≤2) | Pass | Phase 3 FakeLLM tests, ≤2 AI calls |
| Deterministic fallback on AI failure | Pass | Phase 3 breaker trip → fallback, ai_status=failed |
| SSE stream (`incident_created/updated/ai_completed/ai_failed`) | Pass | Live smoke test, all 4 types |
| Operator feedback + weight recompute | Pass | Live smoke test (hist 0.2→1.0) |
| MCP server (4 read-only tools over stdio + SQLite fallback) | Pass | `tests/test_mcp.py`, live stdio handshake |
| Frontend (feed, detail, graph, timeline, Pre-Deploy checker, Metrics bar) | Pass | Chromium check, 0 console errors |

### B. Hindsight Verification

| Capability | Status | Evidence |
|---|---|---|
| Retain (async, on confirmed change / resolved / mitigated only) | Pass | `test_hindsight.py` Retain tests, FakeHindsightClient |
| Submitted-operation auto-poll to completion (2s refresh loop) | Pass | New regression test `test_submitted_retain_operations_are_polled_to_completed_automatically` |
| Recall (after AI gate, bounded tokens/items/chars) | Pass | `test_hindsight.py` Recall tests |
| Reflect (manual only, `POST /memory/reflect`, dashboard, `slapp_reflect_history` MCP) | Pass | `test_hindsight.py` Reflect tests, ReflectBasedOn SDK model |
| `hindsight_outbox` (11th table, idempotent UUIDv5 operation_id, dead_letter) | Pass | Schema + Phase 0 table count |
| Isolated Hindsight circuit breaker (3 failures → OPEN 60s) | Pass | `test_hindsight.py` isolation tests |
| Zero hot-path calls (ingestion/detection/correlation/risk untouched) | Pass | Invariant grep, `hot_path_ai_calls == 0` |
| Degraded gracefully when disabled/unavailable/timeout | Pass | `status="disabled"|"unavailable"`, incident creation <0.6s preserved |

### C. Performance

| Metric | Target | Measured |
|---|---|---|
| 10,000-event ingestion | <5s | <5s (persisted) |
| Single correlated incident creation | <0.6s | <0.6s |
| `/risk/evaluate` response | <50ms | <50ms (tests) |
| Retain refresh loop poll interval | 2s | 2s (configurable) |
| Frontend production bundle | — | 44 modules, 186.62 kB JS |
| MCP tool latency | — | SQLite fallback, 3s HTTP timeout |
| Hindsight Retain → completed (live Cloud) | — | 9,874 ms |
| Hindsight Recall (live Cloud) | — | 5 memories, 671 ms |
| Hindsight Reflect (live Cloud) | — | 6 based_on facts, 7,572 ms |

### D. Integration

| Integration | Status | Notes |
|---|---|---|
| Backend ↔ SQLite WAL (single writer, `BEGIN IMMEDIATE` + lock) | Pass | 11 tables incl. `hindsight_outbox` |
| Frontend ↔ FastAPI (SSE, REST, same port when built) | Pass | `vite build` → `frontend/dist` served by FastAPI |
| MCP stdio server ↔ backend HTTP + SQLite fallback | Pass | 5 tools live, error-shaped dicts for 404/upstream |
| Hindsight SDK (`hindsight-client==1.3.2`) | Pass | Signatures verified vs installed package + live Cloud |
| No Docker/Redis/Kafka/new LLM providers | Pass | Stack preserved per ARCHITECTURE rule |

### E. Security Hygiene

| Control | Status |
|---|---|
| Secret/PII redaction before `payload_json` persists | Pass (`app.security.redact_string`) |
| Telemetry framed as untrusted data in LLM prompts | Pass |
| `HINDSIGHT_API_KEY` server-side only, scrubbed from errors | Pass |
| Recall/Reflect scope tags non-empty, `tags_match="all_strict"` | Pass |
| No AI/Hindsight/LLM on ingestion hot path | Pass (`hot_path_ai_calls == 0`) |
| Auth: Bearer `SLAPP_API_KEY` when configured, exempt health/SSE | Pass |
| HMAC webhook secret optional (`SLAPP_WEBHOOK_SECRET`) | Pass |

### F. Testing

| Suite | Result |
|---|---|
| `uv run pytest -q` | **37 passed** (25 Phase 0–3 + MCP + 12 Hindsight) |
| Phase 0 (WAL, 10 tables, health) | Pass |
| Phase 1 (auth, redaction, 10k load, 429) | Pass |
| Phase 2 (incident <0.6s, dead_letter, `/risk/evaluate` <50ms) | Pass |
| Phase 3 (token bucket, breaker, cache, ≤2 AI calls) | Pass |
| MCP tests (SQLite fallback + stdio handshake) | Pass |
| Hindsight tests (Retain/Recall/Reflect/isolation/invariants) | Pass |
| `tsc -b && vite build` | Pass (0 TypeScript errors) |
| Live HTTP/SSE/MCP smoke | Pass |
| Headless Chromium CDP | Pass (0 console errors, 0 uncaught exceptions) |

### G. Demo Readiness — Go/No-Go

**Status: GO**

All primary paths verified green:
- Ingestion → detection → correlation → incident → SSE: working
- Pre-deploy risk checker (PASS/WARN/BLOCK): working
- AI Investigator behind gate with deterministic fallback: working
- MCP 4 original tools + additive `slapp_reflect_history`: working
- Hindsight Retain/Recall/Reflect (disabled by default, degrades cleanly): working
- Frontend production build with 0 console errors: working

Known limitations (non-blocking for demo):
- Hindsight disabled by default; live Retain/Recall/Reflect requires `HINDSIGHT_ENABLED=true` + `HINDSIGHT_BASE_URL`. Verified via FakeHindsightClient + live Cloud check by OpenCode prior to this review.
- No committed E2E browser suite; browser verification was a scripted manual session.
- Auth disabled by default for local demo.

Prepared by: Kilo Code (independent audit of OpenCode Hindsight integration + targeted fixes)
Date: 2026-12-17
