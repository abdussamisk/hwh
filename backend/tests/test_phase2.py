"""Phase 2 acceptance: deterministic detection, correlation, grouping, DLQ, risk gate."""

from __future__ import annotations

import json
import time

import pytest

from tests.helpers import (
    FakeLLM,
    get_db_counts,
    register_dependency,
    register_service,
    send_batch,
    send_event,
    start_env,
    wait_processed,
    wait_until,
)


async def seed_outage(
    client,
    *,
    deploy_id: str = "deploy-1",
    burst_event_id: str = "err-burst-1",
    count: int = 25,
    message: str = "payment 5xx rate high",
    deploy_service: str = "checkout-api",
    error_service: str = "payments-db",
):
    deploy = await send_event(
        client,
        {
            "event_id": deploy_id,
            "service": deploy_service,
            "event_type": "deploy",
            "environment": "production",
            "severity": "info",
            "payload": {
                "actor": "ci-bot",
                "commit_sha": "abc123def",
                "version_tag": "v2.4.0",
                "changed_components": ["payment_client", "checkout_flow"],
                "diff_summary": "Update payment_client retry logic",
                "status": "success",
            },
        },
    )
    assert deploy.status_code == 202, deploy.text
    burst = await send_event(
        client,
        {
            "event_id": burst_event_id,
            "service": error_service,
            "event_type": "error_log",
            "environment": "production",
            "severity": "error",
            "payload": {"message": message, "count": count},
        },
    )
    assert burst.status_code == 202, burst.text


@pytest.mark.asyncio
async def test_deploy_then_downstream_burst_creates_single_correlated_incident(tmp_path):
    fake_llm = FakeLLM()
    async with start_env(tmp_path, llm=fake_llm) as (client, app, settings):
        await register_service(client, "checkout-api", tier="critical", service_id="checkout-api")
        await register_service(client, "payments-db", tier="high", service_id="payments-db")
        await register_dependency(client, "checkout-api", "payments-db", "sync_api", 5)

        await seed_outage(client)
        started = time.perf_counter()

        async def incident_open() -> bool:
            resp = await client.get("/api/v1/incidents", params={"status": "open"})
            data = resp.json()
            return data["total"] == 1 and data["items"][0]["ai_status"] in (
                "completed",
                "queued",
                "running",
                "failed",
                "cached",
            )

        await wait_until(incident_open, timeout=0.5, interval=0.01, description="incident creation")
        elapsed = time.perf_counter() - started
        assert elapsed < 0.6, f"Incident creation took {elapsed:.3f}s"

        incidents = (await client.get("/api/v1/incidents", params={"status": "open"})).json()
        assert incidents["total"] == 1
        item = incidents["items"][0]
        assert item["primary_service_id"] == "payments-db"
        assert item["severity"] in ("error", "critical")
        assert item["risk_score"] > 0
        assert set(item["affected_services"]) == {"checkout-api", "payments-db"}

        detail = (await client.get(f"/api/v1/incidents/{item['id']}")).json()
        incident = detail["incident"]
        assert incident["status"] == "open"
        correlations = detail["correlations"]
        assert len(correlations) == 1
        corr = correlations[0]
        assert corr["change"]["change_type"] == "deploy"
        assert corr["change"]["service_id"] == "checkout-api"
        assert corr["change"]["commit_sha"] == "abc123def"
        assert corr["topology_hops"] == 1
        assert corr["correlation_score"] > 0.5
        assert "topology_hop_1" in corr["reason_codes"]
        assert "temporal_proximity" in corr["reason_codes"]
        assert corr["confirmed_by_operator"] is None

        blast = detail["blast_radius"]
        assert blast["service_id"] == "payments-db"
        assert "checkout-api" in blast["upstream"]
        assert blast["service_ids"] and len(blast["service_ids"]) == 2

        # Repeated anomalies on the same fingerprint group into the same incident.
        for index in range(3):
            resp = await send_event(
                client,
                {
                    "event_id": f"burst-extra-{index}",
                    "service": "payments-db",
                    "event_type": "error_log",
                    "severity": "error",
                    "payload": {"message": "payment 5xx rate high", "count": 30 + index},
                },
            )
            assert resp.status_code == 202
        await wait_processed(client, app)
        incidents_after = (await client.get("/api/v1/incidents")).json()
        assert incidents_after["total"] == 1
        counts = await get_db_counts(app)
        assert counts["incidents"] == 1
        assert counts["changes"] == 1

        # Deterministic gate enqueued the single Investigator at most once.
        assert len(fake_llm.calls) <= 1


@pytest.mark.asyncio
async def test_ewma_zscore_metric_anomaly(tmp_path):
    async with start_env(tmp_path) as (client, app, settings):
        await register_service(client, "metrics-svc", tier="standard")
        events = []
        for i in range(6):
            events.append(
                {
                    "event_id": f"lat-base-{i}",
                    "service": "metrics-svc",
                    "event_type": "metric",
                    "severity": "info",
                    "payload": {"metric_name": "latency_ms", "value": 100 + (i % 2)},
                }
            )
        resp = await send_batch(client, events)
        assert resp.status_code == 202
        await wait_processed(client, app)
        assert (await client.get("/api/v1/incidents")).json()["total"] == 0

        resp = await send_event(
            client,
            {
                "event_id": "lat-spike",
                "service": "metrics-svc",
                "event_type": "metric",
                "severity": "warning",
                "payload": {"metric_name": "latency_ms", "value": 5000},
            },
        )
        assert resp.status_code == 202
        await wait_processed(client, app)

        incidents = (await client.get("/api/v1/incidents", params={"status": "open"})).json()
        assert incidents["total"] == 1
        incident = incidents["items"][0]
        assert "latency_ms" in incident["title"].lower()
        assert incident["risk_score"] < 70  # isolated standard service, no correlated change

        baseline = await app.state.db.fetch_one(
            "SELECT * FROM service_baselines WHERE service_id = ? AND metric_name = ?",
            ("metrics-svc", "latency_ms"),
        )
        assert baseline is not None
        assert baseline["sample_count"] == 7
        assert baseline["ewma_mean"] > 100


@pytest.mark.asyncio
async def test_poison_job_dead_letters_without_blocking(tmp_path):
    async with start_env(tmp_path) as (client, app, settings):
        await register_service(client, "dlq-svc", tier="standard")
        # Insert a poison job with invalid ref_id directly into the queue table.
        async with app.state.db.write_tx() as conn:
            await conn.execute(
                "INSERT INTO processing_jobs (id, job_type, ref_id, status, attempts, next_run_at, "
                "last_error, created_at) VALUES ('job_poison', 'process_event_batch', 'not-json', "
                "'queued', 0, '2000-01-01T00:00:00.000000Z', NULL, '2000-01-01T00:00:00.000000Z')"
            )

        # A healthy event should still be processed while the poison job retries.
        resp = await send_event(
            client,
            {
                "event_id": "healthy-during-poison",
                "service": "dlq-svc",
                "event_type": "deploy",
                "severity": "info",
                "payload": {"version_tag": "v1"},
            },
        )
        assert resp.status_code == 202

        async def poison_dead() -> bool:
            row = await app.state.db.fetch_one(
                "SELECT * FROM processing_jobs WHERE id = 'job_poison'"
            )
            return row is not None and row["status"] == "dead_letter"

        await wait_until(poison_dead, timeout=5.0, description="poison job dead_letter")
        row = await app.state.db.fetch_one(
            "SELECT * FROM processing_jobs WHERE id = 'job_poison'"
        )
        assert row["attempts"] == 3
        assert row["last_error"] and "invalid process_event_batch ref_id" in row["last_error"]

        await wait_processed(client, app)
        healthy = await app.state.db.fetch_one(
            "SELECT processing_status FROM events WHERE id = 'healthy-during-poison'"
        )
        assert healthy["processing_status"] == "processed"

        metrics = (await client.get("/api/v1/metrics/pipeline")).json()
        assert metrics["dlq_count"] == 1
        assert metrics["jobs_dead_lettered"] == 1


@pytest.mark.asyncio
async def test_predeploy_risk_evaluate_deterministic_fast_block(tmp_path):
    fake_llm = FakeLLM()
    async with start_env(tmp_path, llm=fake_llm) as (client, app, settings):
        await register_service(client, "checkout-api", tier="critical", service_id="checkout-api")
        await register_service(client, "payments-db", tier="high", service_id="payments-db")
        await register_service(client, "quiet-svc", tier="standard", service_id="quiet-svc")
        await register_dependency(client, "checkout-api", "payments-db", "sync_api", 5)

        # Fresh isolated standard service → pass
        started = time.perf_counter()
        resp = await client.post(
            "/api/v1/risk/evaluate",
            json={
                "service": "quiet-svc",
                "change_type": "deploy",
                "changed_components": ["readme"],
                "environment": "production",
            },
        )
        elapsed_ms = (time.perf_counter() - started) * 1000
        assert resp.status_code == 200
        body = resp.json()
        assert body["decision"] == "pass"
        assert body["historical_matches"] == []
        assert isinstance(body["factors"], list)
        assert elapsed_ms < 50.0, f"risk/evaluate took {elapsed_ms:.1f}ms"
        assert len(fake_llm.calls) == 0

        # Generate a real incident with a correlated deploy, then confirm via feedback.
        await seed_outage(client)
        await wait_processed(client, app)
        incidents = (await client.get("/api/v1/incidents")).json()
        assert incidents["total"] == 1
        incident_id = incidents["items"][0]["id"]
        detail = (await client.get(f"/api/v1/incidents/{incident_id}")).json()
        change_id = detail["correlations"][0]["change_id"]

        feedback = await client.patch(
            f"/api/v1/incidents/{incident_id}/feedback",
            json={"confirmed_change_id": change_id, "status": "open"},
        )
        assert feedback.status_code == 200, feedback.text
        fb = feedback.json()
        assert fb["incident"]["status"] == "open"
        weight = fb["updated_weights"][0]
        assert weight["service_id"] == "checkout-api"
        assert weight["change_type"] == "deploy"
        assert weight["previous_hist_rate"] == 0.2
        assert weight["new_hist_rate"] == 1.0
        assert weight["confirmed_changes"] == 1
        assert weight["total_changes"] == 1

        detail_after = (await client.get(f"/api/v1/incidents/{incident_id}")).json()
        assert detail_after["correlations"][0]["confirmed_by_operator"] is True

        # Now pre-deploy check on the same service/type/components must be deterministic & block.
        started = time.perf_counter()
        resp = await client.post(
            "/api/v1/risk/evaluate",
            json={
                "service": "checkout-api",
                "change_type": "deploy",
                "changed_components": ["payment_client"],
                "environment": "production",
            },
        )
        elapsed_ms = (time.perf_counter() - started) * 1000
        assert resp.status_code == 200
        body = resp.json()
        assert elapsed_ms < 50.0, f"risk/evaluate took {elapsed_ms:.1f}ms"
        assert body["decision"] == "block", body
        assert body["risk_score"] >= 70.0
        assert len(body["historical_matches"]) == 1
        match = body["historical_matches"][0]
        assert match["confirmed_by_operator"] is True
        assert match["component_overlap"] == ["payment_client"]
        assert "confirmed_precedent" in {f["factor"] for f in body["factors"]}
        assert "component_overlap" in {f["factor"] for f in body["factors"]}
        assert "downstream_blast_radius" in {f["factor"] for f in body["factors"]}
        assert "active_incident" in {f["factor"] for f in body["factors"]}
        # Still zero AI calls from risk evaluation.
        metrics_before = (await client.get("/api/v1/metrics/pipeline")).json()["ai_calls_total"]
        await client.post(
            "/api/v1/risk/evaluate",
            json={"service": "checkout-api", "change_type": "config", "changed_components": []},
        )
        metrics_after = (await client.get("/api/v1/metrics/pipeline")).json()["ai_calls_total"]
        assert metrics_after == metrics_before

        # Invalid change type -> 422
        bad = await client.post(
            "/api/v1/risk/evaluate",
            json={"service": "checkout-api", "change_type": "banana"},
        )
        assert bad.status_code == 422


@pytest.mark.asyncio
async def test_services_dependencies_topology_and_changes_feed(tmp_path):
    async with start_env(tmp_path) as (client, app, settings):
        svc = await register_service(client, "Edge Gateway", tier="critical")
        assert svc["id"] == "edge-gateway"
        # Upsert same name updates tier/owner without duplicating
        svc2 = await register_service(client, "Edge Gateway", tier="high", owner="platform")
        assert svc2["id"] == "edge-gateway"
        assert svc2["tier"] == "high"
        await register_service(client, "orders-api", tier="standard")
        edge = await register_dependency(client, "Edge Gateway", "orders-api", "async_queue", 3)
        assert edge["upstream_service_id"] == "edge-gateway"

        missing = await client.post(
            "/api/v1/dependencies",
            json={"upstream_service_id": "nope", "downstream_service_id": "orders-api"},
        )
        assert missing.status_code == 404

        topo = (await client.get("/api/v1/topology")).json()
        assert len(topo["nodes"]) == 2
        assert len(topo["edges"]) == 1
        node = next(n for n in topo["nodes"] if n["id"] == "edge-gateway")
        assert node["status"] == "healthy"

        # Ingest deploy + config change + failed build and check change feed filters.
        for event in (
            {
                "event_id": "chg-1",
                "service": "edge-gateway",
                "event_type": "deploy",
                "severity": "info",
                "payload": {"version_tag": "v1.2.3", "changed_components": ["routes"]},
            },
            {
                "event_id": "chg-2",
                "service": "orders-api",
                "event_type": "config_change",
                "severity": "info",
                "payload": {"diff_summary": "timeout 5s -> 15s", "changed_components": ["timeout"]},
            },
            {
                "event_id": "chg-3",
                "service": "orders-api",
                "event_type": "build",
                "severity": "error",
                "payload": {"status": "failed", "stage": "test", "error": "unit tests failed"},
            },
            {
                "event_id": "chg-4",
                "service": "orders-api",
                "event_type": "build",
                "severity": "info",
                "payload": {"status": "success", "stage": "build"},
            },
        ):
            resp = await send_event(client, event)
            assert resp.status_code == 202
        await wait_processed(client, app)

        feed = (await client.get("/api/v1/changes")).json()
        assert feed["total"] == 3  # successful build materializes no change row
        types = {item["change_type"] for item in feed["items"]}
        assert types == {"deploy", "config", "build_failure"}

        filtered = (await client.get("/api/v1/changes", params={"service": "orders-api"})).json()
        assert filtered["total"] == 2
        config_only = (
            await client.get("/api/v1/changes", params={"change_type": "config_change"})
        ).json()
        assert config_only["total"] == 1
        assert config_only["items"][0]["changed_components"] == ["timeout"]
        assert config_only["items"][0]["environment"] == "production"

        # Failed build creates an incident with title indicating build failure.
        incidents = (await client.get("/api/v1/incidents")).json()
        assert incidents["total"] >= 1
        assert any("Build failure" in item["title"] for item in incidents["items"])
