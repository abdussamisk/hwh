---
name: slapp-verify-pipeline
description: >-
  Verify SLAPP backend architecture invariants and phase acceptance criteria after code
  changes, including SQLite WAL mode, 10,000-event batch ingestion with zero hot-path AI
  calls, deterministic correlation, and selective AI gating. Use when validating a phase
  milestone or checking for architectural regressions.
---

# SLAPP Pipeline & Scalability Verification Workflow

Use this runbook to verify implementations built against [ARCHITECTURE.md](../../../docs/ARCHITECTURE.md).

## Phase Verification Checklist

### 1. Database & Runtime Sanity (Phase 0)
- Verify SQLite runs in WAL mode (`PRAGMA journal_mode;` returns `wal`).
- Verify all 10 required tables exist: `services`, `service_dependencies`, `events`,
  `changes`, `service_baselines`, `incidents`, `incident_correlations`,
  `ai_investigations`, `processing_jobs`, `ai_cache`.
- Call `GET /api/v1/health` and confirm HTTP `200` with `db_mode == "wal"`.

### 2. 10,000-Event Ingestion & Backpressure (Phase 1)
- Run or execute a synthetic load test sending **10,000 events** (including `1,000`
  duplicate `idempotency_key` values and sample secret patterns like `Bearer sk-test123`).
- Verify:
  1. `0` LLM/AI calls occurred during ingestion (`GET /api/v1/metrics/pipeline`).
  2. `1,000` duplicates were dropped cleanly (`deduplicated == 1000`).
  3. Secrets are masked in `events.payload_json`.
  4. Saturated queue (`> 80%` of `SLAPP_QUEUE_MAXSIZE`) returns HTTP `429` with
     `Retry-After` for `info` telemetry while still admitting `deploy` / `critical`.

### 3. Deterministic Detection & Correlation (Phase 2)
- Seed a `deploy` change on an upstream service followed by downstream `error_log` /
  `metric` spikes (`z >= 3.0`).
- Verify **1 grouped incident** is created linking the upstream `deploy` in
  `incident_correlations` with `correlation_score` and `risk_score`.
- Verify `POST /api/v1/risk/evaluate` responds in `< 50ms` with `0` AI calls.
- Verify a failing job moves to `processing_jobs.status = 'dead_letter'` after `3`
  attempts without stalling healthy workers.

### 4. Selective AI Gate & Circuit Breaker (Phase 3)
- Replay 10,000 mixed events containing `2` distinct high-risk outages (`risk_score >= 70`).
- Verify total AI investigations created is `<= 2` (and `0` additional AI calls when the
  same outage fingerprint repeats within the `ai_cache` TTL).
- Simulate LLM failure/timeout (`30s` or mocked error `5` times) and verify the circuit
  breaker opens while `GET /api/v1/incidents/{id}` still returns full deterministic
  correlations.

### 5. UI, SSE & MCP Check (Phase 4)
- Confirm `GET /api/v1/stream/incidents` streams `incident_created` / `ai_completed`.
- Once `mcp/server.py` exists, enable the `slapp` plugin and verify all 4 tools
  (`slapp_list_high_risk_incidents`, `slapp_get_incident`, `slapp_check_deploy_risk`,
  `slapp_get_service_blast_radius`) respond against live SQLite/API state.
