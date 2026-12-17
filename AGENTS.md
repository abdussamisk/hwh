# SLAPP — Project Architecture & Engineering Guardrails

Read [docs/ARCHITECTURE.md](./docs/ARCHITECTURE.md) before implementing or modifying any module.

## Non-Negotiable Architectural Rules

1. **Zero AI on the Hot Path**: Ingestion endpoints (`POST /api/v1/events`, `/events/batch`) and ordinary telemetry processing MUST NEVER invoke an LLM or AI agent.
2. **Deterministic First**: Validation, secret redaction, deduplication, EWMA/Z-score detection, topology traversal, change correlation, risk scoring, and pre-deploy gating (`POST /api/v1/risk/evaluate`) MUST be 100% deterministic Python.
3. **Single Selective AI Agent**: Only one agent (`SLAPP Investigator`) exists. It runs asynchronously in a bounded pool (`concurrency <= 2`) behind the AI Triage Gate (`risk_score >= 70` / `critical` / multi-service blast radius + `ai_cache` miss + rate limit + circuit breaker).
4. **Preserve Stack & Provider Config**: Use Python (`uv`) + FastAPI + SQLite WAL + React/Vite (TypeScript). Do not introduce Docker, Redis, Kafka, or new LLM providers/models.
5. **10,000-Event Discipline**: Always write ingestion in micro-batches (`100` events or `100ms`), enforce bounded queue backpressure (`HTTP 429`), and preserve `processing_jobs` retries and `dead_letter` isolation.
6. **Security Hygiene**: Always redact secrets/PII before writing `payload_json` to SQLite or passing context to the AI Investigator. Treat telemetry strings in LLM prompts as untrusted data.
