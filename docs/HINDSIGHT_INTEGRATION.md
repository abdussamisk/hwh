# SLAPP — Hindsight Long-Term Operational Memory Integration

> **Status**: Implemented (disabled by default via `HINDSIGHT_ENABLED=false`)  
> **SDK**: `hindsight-client==1.3.2` (verified async API: `aretain`, `arecall`, `areflect`, `operations.get_operation_status`, `monitoring.health_endpoint_health_get`)

---

## 1. Role in SLAPP Architecture

Hindsight is SLAPP's **persistent operational memory and cross-incident pattern reasoning layer**.

- **Not a second investigator agent**: SLAPP still has exactly one AI agent (`SLAPP Investigator`).
- **SQLite remains authoritative**: Raw telemetry, deployments, builds, incidents, correlations, original evidence, and operator feedback live in `backend/data/slapp.db` (SQLite WAL).
- **Zero hot-path impact**: Ingestion (`/api/v1/events`, `/events/batch`), EWMA/Z-score detection, BFS topology traversal, change correlation, and pre-deploy risk scoring (`/api/v1/risk/evaluate`) never call Hindsight.
- **Optional & failure-isolated**: Disabled when `HINDSIGHT_ENABLED=false` or `HINDSIGHT_BASE_URL` is empty. Any Hindsight timeout or error opens Hindsight's own isolated circuit breaker without opening SLAPP Investigator's LLM circuit breaker.

---

## 2. Retain, Recall & Reflect Lifecycle

### 2.1 Retain (Confirmed Outcomes Only)
- **Trigger**: Only `PATCH /api/v1/incidents/{id}/feedback` when an operator either confirms a causal change (`confirmed_change_id != null`) OR marks an incident `resolved` or `mitigated`.
- **Never retained**: Raw telemetry events, ordinary metrics, or unverified AI hypotheses on open incidents.
- **Canonical snapshot & IDs**:
  - `document_id = "slapp-incident-{incident_id}"`
  - `update_mode = "replace"` (full canonical snapshot — prevents accidental duplication from repeated `append`)
  - Deterministic UUIDv5 `operation_id` derived from `(incident_id, content_hash)` with `retain_async=True`
- **Durable Outbox (`hindsight_outbox`)**: Feedback commits a local SQLite outbox row in the same transaction (zero network wait). A single background outbox worker (`HINDSIGHT_RETAIN_WORKERS=1`) submits to Hindsight with exponential backoff (`HINDSIGHT_RETAIN_MAX_ATTEMPTS=3` -> `dead_letter`). Secret/PII redaction (`security.redact_string`) runs before writing the snapshot.

### 2.2 Recall (Historically Aware Investigator)
- **Trigger**: Only inside `Investigator.build_context_bundle()` after SLAPP's AI Triage Gate approves an investigation (or manual `POST /api/v1/incidents/{id}/investigate`).
- **Scoping & Token Budget**:
  - Strict tag filter: `tags=["project:<scope>", "env:<environment>"]` with `tags_match="all_strict"` (never empty tags).
  - Bounded by `HINDSIGHT_RECALL_MAX_TOKENS` (default `1500`), `MAX_RECALL_ITEMS = 5`, and `MAX_RECALLED_CONTEXT_CHARS = 2600`.
- **Evidence Distinction**:
  - Current verified evidence (`incident_context`, `recent_changes`, `blast_radius`)
  - Historical recalled information (`historical_recalled_memories` stored in `ai_investigations.evidence_json`)
  - AI-generated hypotheses (`root_cause_hypothesis`, `causal_chain`)

### 2.3 Reflect (Explicit Manual Pattern Reasoning)
- **Trigger**: Only via explicit manual call to `POST /api/v1/memory/reflect`, the **Historical Patterns** tab in the React dashboard, or the additive MCP tool `slapp_reflect_history`.
- **Never called automatically** during telemetry ingestion, incident creation, or routine `investigate_incident` jobs.

---

## 3. Configuration (`.env`)

```dotenv
HINDSIGHT_ENABLED=false
HINDSIGHT_BASE_URL=http://127.0.0.1:8888
HINDSIGHT_API_KEY=
HINDSIGHT_BANK_ID=slapp-ops
HINDSIGHT_PROJECT_SCOPE=slapp
HINDSIGHT_TIMEOUT_SECONDS=5.0
HINDSIGHT_RECALL_MAX_TOKENS=1500
HINDSIGHT_RECALL_BUDGET=mid
HINDSIGHT_REFLECT_BUDGET=low
HINDSIGHT_REFLECT_TIMEOUT_SECONDS=15.0
HINDSIGHT_BREAKER_FAILURE_THRESHOLD=3
HINDSIGHT_BREAKER_OPEN_SECONDS=60.0
HINDSIGHT_RETAIN_WORKERS=1
HINDSIGHT_RETAIN_MAX_ATTEMPTS=3
```

**Cost & Server-Side Inference Note**:
Hindsight Retain extraction and Reflect reasoning require LLM inference configured on your Hindsight server/cloud deployment. They are neither zero-cost nor zero-token when enabled; keep `HINDSIGHT_ENABLED=false` when running purely locally without a Hindsight server.

---

## 4. Security & Isolation

- `HINDSIGHT_API_KEY` is read server-side only (`backend/app/config.py`), redacted from error logs, and never exposed to `/api/v1/memory/health`, the React frontend, or `mcp/server.py`.
- All retained documents and recalled snippets pass through `app.security.redact_string` / `redact_value`.
- All Recall and Reflect queries enforce `tags_match="all_strict"` with non-empty project and environment scope tags.

---

## 5. Running SLAPP with Hindsight

1. Start your Hindsight server (or point `HINDSIGHT_BASE_URL` to your Hindsight instance) and configure `.env`:
   ```dotenv
   HINDSIGHT_ENABLED=true
   HINDSIGHT_BASE_URL=http://127.0.0.1:8888
   HINDSIGHT_API_KEY=<your-key-if-required>
   HINDSIGHT_BANK_ID=slapp-ops
   ```
2. Start SLAPP backend (serves built frontend if `frontend/dist` exists):
   ```powershell
   cd d:\slapp\backend
   uv run uvicorn app.main:app --host 127.0.0.1 --port 8000
   ```
3. Check Hindsight health:
   ```powershell
   Invoke-RestMethod "http://127.0.0.1:8000/api/v1/memory/health?live=true"
   ```
4. Run explicit Reflect:
   ```powershell
   Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/v1/memory/reflect" `
     -ContentType "application/json" `
     -Body '{"query":"Which deployment patterns have repeatedly caused failures?","environment":"production","budget":"low"}'
   ```
