"""Phase 0 acceptance: WAL mode, all 10 tables, health endpoint."""

from __future__ import annotations

import pytest

from tests.helpers import start_env

EXPECTED_TABLES = {
    "services",
    "service_dependencies",
    "events",
    "changes",
    "service_baselines",
    "incidents",
    "incident_correlations",
    "ai_investigations",
    "processing_jobs",
    "ai_cache",
    "hindsight_outbox",
}


@pytest.mark.asyncio
async def test_health_wal_and_all_tables(tmp_path):
    async with start_env(tmp_path) as (client, app, settings):
        response = await client.get("/api/v1/health")
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "ok"
        assert body["db_mode"] == "wal"
        assert body["table_count"] == 11
        assert EXPECTED_TABLES.issubset(set(body["tables"]))

        # Confirm PRAGMA journal_mode directly through the DB layer.
        assert await app.state.db.journal_mode() == "wal"

        # All architecture tables exist with the expected key columns.
        events_cols = {
            row["name"] for row in await app.state.db.fetch_all("PRAGMA table_info(events)")
        }
        assert {"idempotency_key", "payload_json", "processing_status"}.issubset(events_cols)
        incidents_cols = {
            row["name"] for row in await app.state.db.fetch_all("PRAGMA table_info(incidents)")
        }
        assert {"risk_score", "affected_services_json", "ai_status"}.issubset(incidents_cols)


@pytest.mark.asyncio
async def test_pipeline_metrics_shape(tmp_path):
    async with start_env(tmp_path) as (client, app, settings):
        response = await client.get("/api/v1/metrics/pipeline")
        assert response.status_code == 200
        body = response.json()
        for key in (
            "queue_depth",
            "dlq_count",
            "ai_breaker",
            "cache_hit_rate",
            "hot_path_ai_calls",
        ):
            assert key in body
        assert body["queue_depth"] == 0
        assert body["dlq_count"] == 0
        assert body["ai_breaker"] == "CLOSED"
        assert body["hot_path_ai_calls"] == 0
        assert body["ai_concurrency_limit"] <= 2
        assert body["deterministic_worker_count"] == 4
