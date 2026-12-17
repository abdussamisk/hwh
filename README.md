# SLAPP — Service Lifecycle & Anomaly Prevention Platform

SLAPP ingests deploys, build failures, config/infra changes and service telemetry, then
**deterministically** detects anomalies, correlates them with recent changes across the service
topology, groups them into incidents, and scores pre-deploy risk. A single bounded **SLAPP
Investigator** AI agent runs only asynchronously behind a strict triage gate and degrades to a
deterministic fallback when unavailable.

Full design and formulas: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md). Engineering rules:
[`AGENTS.md`](AGENTS.md).

## Stack

- **Backend**: Python 3.12+ (`uv`), FastAPI, uvicorn, SQLite WAL (`aiosqlite` reads + single inline
  sqlite3 writer), pydantic / pydantic-settings.
- **Frontend**: React 18 + TypeScript + Vite (`frontend/`), built into `frontend/dist` and served by
  FastAPI at `/` when present.
- **AI**: one `SLAPP Investigator` agent using an OpenAI-compatible chat-completions endpoint
  (default free model `deepseek-v4.1-flash-free`, configurable via `SLAPP_LLM_*`). No new providers.
- **MCP**: stdio server `mcp/server.py` exposing 4 read-only/evaluation tools; bundled with the
  enabled `.agents/plugins/slapp` workspace plugin.
- Zero Docker, Redis, Kafka, or paid dependencies.

## Quick Start

### 1. Backend

```powershell
# from D:\slapp
uv run --project backend uvicorn app.main:app --app-dir backend --port 8000
```

- Health: <http://127.0.0.1:8000/api/v1/health> → `200` with `db_mode: "wal"`.
- Interactive API docs: <http://127.0.0.1:8000/docs>.
- SQLite database defaults to `backend/data/slapp.db` (created on startup, 10 tables).
- Optional config: copy `.env.example` to `.env`.

### 2. Frontend

The backend serves the pre-built dashboard from `frontend/dist` at <http://127.0.0.1:8000/>.

For frontend hot-reload development:

```powershell
cd frontend
npm.cmd install
npm.cmd run dev        # http://127.0.0.1:5173, proxies /api -> 127.0.0.1:8000
npm.cmd run build      # type-check + production bundle into frontend/dist
```

### 3. MCP server

The plugin config (`.agents/plugins/slapp/mcp_config.json`) launches:

```powershell
uv run --project backend python mcp/server.py
```

with env `SLAPP_API_URL=http://127.0.0.1:8000/api/v1` and
`SLAPP_DB_PATH=backend/data/slapp.db`. The server:

- prefers the live HTTP API (`SLAPP_API_URL`, adding `Authorization: Bearer $SLAPP_API_KEY` when
  set), and
- transparently falls back to read-only SQLite (`SLAPP_DB_PATH`) using the same deterministic
  backend functions when the API is unreachable.

Tools:

| Tool | Purpose |
| :--- | :--- |
| `slapp_list_high_risk_incidents(status="open", min_risk=50.0)` | Ranked open/high-risk incidents with top correlated change |
| `slapp_get_incident(incident_id)` | Incident + correlations + AI investigation + blast radius |
| `slapp_check_deploy_risk(service, change_type, changed_components)` | Deterministic pre-deploy risk (`pass`/`warn`/`block`), zero AI |
| `slapp_get_service_blast_radius(service)` | ≤3-hop upstream/downstream subgraph with live service status |

The plugin is enabled in `.agents/plugins/slapp/plugin.json` (`"disabled": false`); reload
workspace plugins in Antigravity to pick it up.

## Try It Out

With the backend running (auth disabled by default, AI key optional), seed a deploy followed by a
downstream error burst:

```powershell
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/v1/services -ContentType application/json -Body '{"id":"checkout-api","name":"Checkout API","tier":"critical"}'
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/v1/services -ContentType application/json -Body '{"id":"payments-db","name":"Payments DB","tier":"high"}'
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/v1/dependencies -ContentType application/json -Body '{"upstream_service_id":"checkout-api","downstream_service_id":"payments-db","dependency_type":"sync_api","criticality":5}'
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/v1/events -ContentType application/json -Body '{"event_id":"deploy-1","service":"checkout-api","event_type":"deploy","severity":"info","payload":{"actor":"ci-bot","commit_sha":"abc123def","version_tag":"v2.4.0","changed_components":["payment_client"],"diff_summary":"Update payment_client retry logic"}}'
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/v1/events -ContentType application/json -Body '{"event_id":"err-1","service":"payments-db","event_type":"error_log","severity":"error","payload":{"message":"payment 5xx rate high","count":40}}'
```

Open <http://127.0.0.1:8000/> — the Incident Feed should show a correlated incident on
`payments-db`; click it for the AI panel, ranked correlations, blast-radius graph, timeline, and
operator feedback form. Confirm the root cause, then run the Pre-Deploy Checker for `checkout-api`
(`deploy`, component `payment_client`) to see a deterministic `block` decision.

## Configuration

All backend settings use the `SLAPP_` prefix (see `.env.example` and `backend/app/config.py`).
Key settings:

| Variable | Default | Notes |
| :--- | :--- | :--- |
| `SLAPP_DB_PATH` | `backend/data/slapp.db` | SQLite database file |
| `SLAPP_API_KEY` | `""` | Empty disables Bearer auth; when set, send `Authorization: Bearer <key>` (frontend has an API key box) |
| `SLAPP_WEBHOOK_SECRET` | `""` | Empty disables HMAC; when set, ingestion requires `X-SLAPP-Signature: sha256=<hmac>` |
| `SLAPP_QUEUE_MAXSIZE` | `20000` | Bounded ingestion queue; above 80% `info` telemetry gets `429 Retry-After: 5` |
| `SLAPP_BATCH_MAX_EVENTS` / `SLAPP_BATCH_MAX_LATENCY_MS` | `100` / `100` | Micro-batch commit thresholds |
| `SLAPP_DETERMINISTIC_WORKERS` / `SLAPP_AI_WORKERS` | `4` / `2` | Bounded worker pools |
| `SLAPP_AI_RISK_THRESHOLD` | `70` | AI gate risk threshold |
| `SLAPP_AI_CACHE_TTL_SECONDS` | `900` | AI cache TTL (15m) |
| `SLAPP_AI_MAX_CALLS_PER_MIN` | `10` | Token-bucket LLM budget |
| `SLAPP_AI_BREAKER_FAILURE_THRESHOLD` / `SLAPP_AI_BREAKER_OPEN_SECONDS` | `5` / `60` | Circuit breaker |
| `SLAPP_LLM_MODEL` | `deepseek-v4.1-flash-free` | Existing OpenAI-compatible model |
| `SLAPP_LLM_BASE_URL` | `https://opencode.ai/zen/v1` | OpenAI-compatible base URL |
| `SLAPP_LLM_API_KEY` | `""` | Empty → deterministic fallback, no network call |

## API Reference (`/api/v1`)

| Method | Endpoint | Purpose |
| :--- | :--- | :--- |
| `GET` | `/health` | Public WAL + table count + uptime check |
| `POST` | `/events` | Ingest one event (`202` / `429` + `Retry-After: 5`) — zero AI |
| `POST` | `/events/batch` | Ingest up to 500 events — zero AI |
| `POST` | `/services` | Upsert service metadata |
| `GET` | `/services` | List services with active incident counts |
| `POST` | `/dependencies` | Upsert dependency edge |
| `GET` | `/topology` | Services + dependency edges + live status |
| `GET` | `/changes` | Filterable change feed |
| `POST` | `/risk/evaluate` | Deterministic pre-deploy risk, zero AI, <50ms |
| `GET` | `/incidents` | Filter by status / min_risk / service with top correlation |
| `GET` | `/incidents/{id}` | Incident + correlations + AI investigation + blast radius |
| `POST` | `/incidents/{id}/investigate` | Manual AI investigation override (`202`) |
| `PATCH` | `/incidents/{id}/feedback` | Confirm causal change / update status, recompute weights |
| `GET` | `/stream/incidents` | SSE stream (`incident_created`, `incident_updated`, `ai_completed`, `ai_failed`) |
| `GET` | `/metrics/pipeline` | Queue, DLQ, breaker, cache hit rate, gate counters, worker counts |

## Tests

```powershell
cd backend
uv run pytest -q
```

Current verified result: **25 passed** (Phase 0–3 acceptance suites + MCP server tests using both
SQLite fallback and a real stdio MCP client handshake).

- `tests/test_phase0.py` — WAL, 10 tables, health.
- `tests/test_phase1.py` — Bearer + HMAC auth, redaction, dedup, 10k-event load (<5s persisted, 0
  AI calls, 1,000 duplicates), queue backpressure + 429 admission rules.
- `tests/test_phase2.py` — deploy→downstream burst single grouped incident <0.6s, EWMA/Z-score
  anomaly, poison job → `dead_letter` after 3 attempts, `/risk/evaluate` <50ms & zero AI,
  services/dependencies/topology/changes, operator feedback weight update.
- `tests/test_phase3.py` — token bucket, circuit breaker, output validation, AI gate threshold /
  escalation guard, cache hit, 5-failure breaker trip + fallback without breaking reads, rate-limit
  fallback, manual override, AI concurrency ≤2, 10,000 mixed-event replay with 2 outages → 2 AI
  calls, 0 DLQ.
- `tests/test_mcp.py` — all 4 MCP tools via read-only SQLite fallback and full stdio client
  handshake (`uv run --project backend python mcp/server.py`).

## Phase 4 Feature Checklist (Honest Status)

| Feature | Status | Verification |
| :--- | :--- | :--- |
| Incident Feed UI with status / min-risk / service filters | Implemented | Production build passes; exercised in Chromium against live server (filter to "All statuses" loaded the resolved incident, SSE pill `connected`, 0 console errors) |
| Incident detail: AI investigation, correlations, causal chain | Implemented | Rendered from `GET /api/v1/incidents/{id}`; exercised in Chromium with a seeded correlated incident and deterministic fallback |
| Blast Radius Graph (SVG) with live service status | Implemented | Renders 3 nodes / 2 edges from incident `blast_radius` + `GET /api/v1/topology`; exercised in Chromium |
| Incident Timeline | Implemented | Rendered 4 timeline items (change → incident → fallback investigation) in Chromium |
| Pre-Deploy Checker | Implemented | Submitted `checkout-api` / `deploy` / `payment_client` in Chromium → displayed `BLOCK — do not deploy`, score 75, factors + historical match table |
| Operator feedback (confirm root cause / change status) | Implemented + tested | Backend update/weight recomputation covered by Phase 2 tests; live smoke test confirmed root cause + resolved via HTTP; UI form calls the same `PATCH /feedback` endpoint |
| Live SSE updates (`incident_created`, `incident_updated`, `ai_completed`, `ai_failed`) | Implemented | Live SSE stream captured all event types over HTTP (12 events); UI `EventSource` connected and refreshes feed/detail/metrics on events |
| Pipeline metrics bar (queue, DLQ, breaker, cache, hot-path AI calls) | Implemented | Polls `GET /api/v1/metrics/pipeline` every 3s and on SSE events; rendered live values in Chromium |
| Health badge | Implemented | Polls `GET /api/v1/health` every 10s; rendered `API OK · SQLite WAL · 10 tables` |
| MCP server (4 tools, HTTP-first + SQLite fallback) | Implemented + tested | `tests/test_mcp.py` passes (SQLite fallback + real stdio client handshake); live HTTP path exercised for all 4 tools against running uvicorn |
| Antigravity plugin enabled | Done | `.agents/plugins/slapp/plugin.json` `"disabled": false`; plugin README updated |
| `.env.example`, `.gitignore`, README | Done | This file |

### Verified in this environment vs. not covered

- **Automated tests**: 25 passing Python tests (including real stdio MCP handshake and 10k-event
  load/replay tests).
- **Live smoke test**: uvicorn started with the built frontend; health, services, dependencies,
  deploy+burst ingestion, incident detail, SSE stream (all event types), feedback, pre-deploy
  evaluation, static dashboard serving, and all 4 MCP tools against the live API were exercised
  over real HTTP.
- **Browser check**: the production bundle was opened in the in-app Chromium browser and driven
  through the incident feed/filter, incident detail (AI panel, correlations, blast-radius SVG,
  timeline), and Pre-Deploy Checker with zero console errors.
- **Not covered by automated browser tests**: there is no Playwright/Cypress suite; the browser
  check above was a manual scripted session, not a committed E2E suite.
- **Operator feedback notes**: `PATCH /feedback` accepts a `notes` field for schema compatibility
  but does not persist it; confirmed cause and status are persisted.
- **AI provider**: live LLM calls require `SLAPP_LLM_API_KEY`; without it the Investigator
  deterministically falls back (`ai_status = "failed"` with fallback summary). Fake LLM injection is
  used in tests. No paid API calls were made.
- **Auth**: disabled by default (`SLAPP_API_KEY` / `SLAPP_WEBHOOK_SECRET` empty); both Bearer and
  HMAC enforcement are covered by automated tests when configured.

## Project Layout

```
backend/
  app/
    main.py          FastAPI app factory, lifespan, static frontend mount
    api.py           REST + SSE routes and auth
    ingestion.py     validation/redaction handoff, dedup, micro-batch writer, backpressure
    processor.py     deterministic detection, change materialization, correlation, AI gate
    workers.py       bounded worker pools, retries, dead_letter
    investigator.py  selective SLAPP Investigator with 4 read-only tools + fallback
    ai_gate.py       token bucket, circuit breaker, cache keys, metrics
    risk.py          deterministic pre-deploy risk scoring
    correlation.py   change-failure correlation + EWMA/Z-score helpers
    topology.py      dependency graph + BFS blast radius
    security.py      secret/PII redaction, HMAC/Bearer verification
    db.py            SQLite WAL access (inline writer + aiosqlite read pool)
    schema.sql       10-table schema
  tests/             Phase 0–3 + MCP tests
frontend/            React + TypeScript + Vite dashboard
mcp/server.py        stdio MCP server (slapp-mcp)
.agents/plugins/slapp/   enabled workspace plugin + mcp_config.json
.agents/skills/          workspace verification/investigation runbooks
docs/ARCHITECTURE.md     architecture specification
```
