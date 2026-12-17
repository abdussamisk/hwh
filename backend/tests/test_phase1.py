"""Phase 1 acceptance: auth, redaction, dedup, 10k-event micro-batch load, backpressure."""

from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone

import pytest

from app.security import compute_hmac_signature
from tests.helpers import (
    FakeLLM,
    register_service,
    send_batch,
    send_event,
    start_env,
    wait_until,
)


@pytest.mark.asyncio
async def test_bearer_and_hmac_auth(tmp_path):
    headers = {"Authorization": "Bearer test-api-key"}
    async with start_env(
        tmp_path, api_key="test-api-key", webhook_secret="test-webhook-secret"
    ) as (client, app, settings):
        event = {
            "event_id": "auth-1",
            "service": "auth-svc",
            "event_type": "deploy",
            "environment": "production",
            "severity": "info",
            "payload": {"version_tag": "v1"},
        }
        # Health remains accessible for probes.
        assert (await client.get("/api/v1/health")).status_code == 200

        # Missing bearer + signature
        assert (await client.post("/api/v1/events", json=event)).status_code == 401

        # Bearer only, missing HMAC signature
        resp = await client.post("/api/v1/events", json=event, headers=headers)
        assert resp.status_code == 401
        assert "X-SLAPP-Signature" in resp.json()["detail"]

        # Bad signature
        raw = json.dumps(event).encode("utf-8")
        resp = await client.post(
            "/api/v1/events",
            content=raw,
            headers={
                **headers,
                "Content-Type": "application/json",
                "X-SLAPP-Signature": "sha256=" + compute_hmac_signature(raw, "wrong-secret"),
            },
        )
        assert resp.status_code == 401

        # Valid bearer + valid HMAC signature
        signature = compute_hmac_signature(raw, "test-webhook-secret")
        resp = await client.post(
            "/api/v1/events",
            content=raw,
            headers={
                **headers,
                "Content-Type": "application/json",
                "X-SLAPP-Signature": f"sha256={signature}",
            },
        )
        assert resp.status_code == 202, resp.text
        assert resp.json()["deduplicated"] is False

        # Protected read endpoints require bearer
        assert (await client.get("/api/v1/incidents")).status_code == 401
        assert (await client.get("/api/v1/incidents", headers=headers)).status_code == 200

        # Batch also enforces HMAC
        batch_raw = json.dumps({"events": [event]}).encode("utf-8")
        resp = await client.post(
            "/api/v1/events/batch",
            content=batch_raw,
            headers={**headers, "Content-Type": "application/json"},
        )
        assert resp.status_code == 401
        resp = await client.post(
            "/api/v1/events/batch",
            content=batch_raw,
            headers={
                **headers,
                "Content-Type": "application/json",
                "X-SLAPP-Signature": compute_hmac_signature(batch_raw, "test-webhook-secret"),
            },
        )
        assert resp.status_code == 202
        # Duplicate key already remembered from the single-event ingest
        assert resp.json()["deduplicated"] == 1


@pytest.mark.asyncio
async def test_secret_redaction_before_persistence(tmp_path):
    async with start_env(tmp_path) as (client, app, settings):
        payload = {
            "message": "upstream call failed with Authorization: Bearer sk-test123456",
            "password": "hunter2",
            "api_key": "abc123secret",
            "contact": "oncall@example.com",
            "dsn": "postgres://admin:supersecret@db.internal:5432/app",
            "nested": {"x": "token=ghp_abcdefghijklmnopqrstuvwxyz0123456789"},
        }
        event = {
            "event_id": "redact-1",
            "service": "redact-svc",
            "event_type": "error_log",
            "severity": "info",
            "payload": payload,
        }
        resp = await send_event(client, event)
        assert resp.status_code == 202
        awaited = await send_event(client, event)
        assert awaited.status_code == 202
        assert awaited.json()["deduplicated"] is True

        async def stored() -> bool:
            row = await app.state.db.fetch_one(
                "SELECT payload_json FROM events WHERE idempotency_key = ?", ("redact-1",)
            )
            return row is not None

        await wait_until(stored, timeout=3.0, description="event persisted")
        row = await app.state.db.fetch_one(
            "SELECT payload_json FROM events WHERE idempotency_key = ?", ("redact-1",)
        )
        stored_payload = row["payload_json"]
        for secret in (
            "sk-test123456",
            "hunter2",
            "abc123secret",
            "oncall@example.com",
            "supersecret",
            "ghp_abcdefghijklmnopqrstuvwxyz0123456789",
        ):
            assert secret not in stored_payload, f"secret leaked: {secret}"
        assert "[REDACTED]" in stored_payload
        assert "[REDACTED_EMAIL]" in stored_payload


@pytest.mark.asyncio
async def test_idempotency_without_event_id(tmp_path):
    async with start_env(tmp_path) as (client, app, settings):
        occurred = "2026-12-17T10:00:15.000Z"
        base = {
            "service": "dedup-svc",
            "event_type": "error_log",
            "environment": "production",
            "severity": "info",
            "occurred_at": occurred,
            "source": "webhook",
            "payload": {"message": "timeout contacting cache 42"},
        }
        first = await send_event(client, base)
        assert first.status_code == 202
        key = first.json()["idempotency_key"]
        assert len(key) == 64  # sha256 hex

        second = await send_event(client, base)
        assert second.status_code == 202
        assert second.json()["deduplicated"] is True
        assert second.json()["idempotency_key"] == key

        # Different minute bucket -> different idempotency key
        later = {**base, "occurred_at": "2026-12-17T10:01:15.000Z"}
        third = await send_event(client, later)
        assert third.status_code == 202
        assert third.json()["idempotency_key"] != key
        assert third.json()["deduplicated"] is False


@pytest.mark.asyncio
async def test_validation_and_batch_limits(tmp_path):
    async with start_env(tmp_path) as (client, app, settings):
        # Single invalid event
        bad = await send_event(client, {"service": "", "event_type": "nope"})
        assert bad.status_code == 422

        # Batch with one valid and one invalid event
        resp = await send_batch(
            client,
            [
                {
                    "event_id": "v-1",
                    "service": "batch-svc",
                    "event_type": "deploy",
                    "payload": {},
                },
                {"event_id": "bad-1", "service": "batch-svc", "event_type": "invalid"},
            ],
        )
        assert resp.status_code == 202
        body = resp.json()
        assert body["accepted"] == 1
        assert body["rejected"] == 1
        assert body["validation_rejected"] == 1
        assert body["deduplicated"] == 0

        # Over 500 events rejected outright
        too_many = [
            {"event_id": f"big-{i}", "service": "batch-svc", "event_type": "deploy"}
            for i in range(501)
        ]
        resp = await send_batch(client, too_many)
        assert resp.status_code == 422


@pytest.mark.asyncio
async def test_10000_event_load_test_zero_ai(tmp_path):
    fake_llm = FakeLLM()
    async with start_env(tmp_path, llm=fake_llm) as (client, app, settings):
        base_time = datetime.now(timezone.utc)
        batches: list[list[dict]] = []
        total_events = 0
        for batch_index in range(20):
            events: list[dict] = []
            # 450 unique events
            for j in range(450):
                i = batch_index * 450 + j
                events.append(
                    {
                        "event_id": f"load-{i}",
                        "service": "load-svc",
                        "event_type": "error_log",
                        "environment": "production",
                        "severity": "info",
                        "occurred_at": (base_time + timedelta(milliseconds=i)).isoformat(),
                        "payload": {
                            "message": f"cache miss shard={i % 10}",
                            "detail": "Authorization: Bearer sk-test123",
                            "email": "ops@example.com",
                        },
                    }
                )
            # 50 duplicates of events already present in this batch
            for j in range(50):
                events.append(dict(events[j]))
            total_events += len(events)
            batches.append(events)

        assert total_events == 10_000

        started = time.perf_counter()
        totals = {"accepted": 0, "deduplicated": 0, "rejected": 0}
        for batch in batches:
            response = await send_batch(client, batch)
            assert response.status_code == 202, response.text
            body = response.json()
            for key in totals:
                totals[key] += body[key]
        assert totals == {"accepted": 9_000, "deduplicated": 1_000, "rejected": 0}

        async def persisted() -> bool:
            row = await app.state.db.fetch_one("SELECT COUNT(*) AS count FROM events")
            return int(row["count"]) >= 9_000

        await wait_until(persisted, timeout=5.0, interval=0.005, description="9,000 events persisted")
        elapsed = time.perf_counter() - started
        assert elapsed < 5.0, f"Persistence took {elapsed:.2f}s"

        rows = await app.state.db.fetch_all("SELECT payload_json FROM events LIMIT 25")
        for row in rows:
            assert "sk-test123" not in row["payload_json"]
            assert "ops@example.com" not in row["payload_json"]
            assert "[REDACTED]" in row["payload_json"]

        count_row = await app.state.db.fetch_one(
            "SELECT COUNT(*) AS count FROM events WHERE idempotency_key LIKE 'load-%'"
        )
        assert int(count_row["count"]) == 9_000
        change_rows = await app.state.db.fetch_one("SELECT COUNT(*) AS count FROM changes")
        assert int(change_rows["count"]) == 0

        metrics = (await client.get("/api/v1/metrics/pipeline")).json()
        assert metrics["ai_calls_total"] == 0
        assert metrics["hot_path_ai_calls"] == 0
        assert metrics["ingestion_accepted"] == 9_000
        assert metrics["ingestion_deduplicated"] == 1_000
        assert fake_llm.calls == []
        assert metrics["batches_persisted"] <= 110  # ~100 micro-batches, not 10k commits


@pytest.mark.asyncio
async def test_backpressure_429_admits_high_priority(tmp_path):
    async with start_env(
        tmp_path,
        queue_maxsize=10,
        queue_backpressure_threshold=0.8,
        batch_max_latency_ms=3000,
        batch_max_events=100,
    ) as (client, app, settings):
        # Fill queue to 80% (8 / 10) with low-priority info telemetry.
        for i in range(8):
            resp = await send_event(
                client,
                {
                    "event_id": f"bp-info-{i}",
                    "service": "bp-svc",
                    "event_type": "error_log",
                    "severity": "info",
                    "payload": {"message": "steady state"},
                },
            )
            assert resp.status_code == 202, resp.text

        # Above 80%: info telemetry rejected with 429 + Retry-After: 5
        resp = await send_event(
            client,
            {
                "event_id": "bp-info-rejected",
                "service": "bp-svc",
                "event_type": "metric",
                "severity": "info",
                "payload": {"metric_name": "cpu", "value": 10},
            },
        )
        assert resp.status_code == 429
        assert resp.headers.get("Retry-After") == "5"

        # High-priority deploy still admitted
        resp = await send_event(
            client,
            {
                "event_id": "bp-deploy",
                "service": "bp-svc",
                "event_type": "deploy",
                "severity": "info",
                "payload": {"version_tag": "v2"},
            },
        )
        assert resp.status_code == 202

        # Critical severity event still admitted
        resp = await send_event(
            client,
            {
                "event_id": "bp-critical",
                "service": "bp-svc",
                "event_type": "error_log",
                "severity": "critical",
                "payload": {"message": "fatal crash"},
            },
        )
        assert resp.status_code == 202

        metrics = (await client.get("/api/v1/metrics/pipeline")).json()
        assert metrics["queue_depth"] == 10
        assert metrics["backpressure_rejections"] == 1

        # Physically full queue rejects even high-priority events
        resp = await send_event(
            client,
            {
                "event_id": "bp-deploy-full",
                "service": "bp-svc",
                "event_type": "deploy",
                "severity": "critical",
                "payload": {},
            },
        )
        assert resp.status_code == 429


@pytest.mark.asyncio
async def test_batch_partial_admission_under_backpressure(tmp_path):
    async with start_env(
        tmp_path,
        queue_maxsize=10,
        queue_backpressure_threshold=0.8,
        batch_max_latency_ms=3000,
        batch_max_events=100,
    ) as (client, app, settings):
        for i in range(8):
            resp = await send_event(
                client,
                {
                    "event_id": f"pb-{i}",
                    "service": "pb-svc",
                    "event_type": "error_log",
                    "severity": "info",
                    "payload": {"message": "steady"},
                },
            )
            assert resp.status_code == 202

        resp = await send_batch(
            client,
            [
                {"event_id": "pb-1-info", "service": "pb-svc", "event_type": "error_log", "severity": "info", "payload": {}},
                {"event_id": "pb-2-info", "service": "pb-svc", "event_type": "error_log", "severity": "info", "payload": {}},
                {"event_id": "pb-3-deploy", "service": "pb-svc", "event_type": "deploy", "severity": "info", "payload": {}},
            ],
        )
        assert resp.status_code == 202
        body = resp.json()
        assert body["accepted"] == 1
        assert body["rejected"] == 2
        assert body["backpressure_rejected"] == 2

        # Fill remaining slot then a batch of only low-priority events returns 429.
        resp = await send_event(
            client,
            {"event_id": "pb-4-deploy", "service": "pb-svc", "event_type": "config_change", "severity": "info", "payload": {}},
        )
        assert resp.status_code == 202
        resp = await send_batch(
            client,
            [
                {"event_id": "pb-5-info", "service": "pb-svc", "event_type": "error_log", "severity": "info", "payload": {}},
                {"event_id": "pb-6-info", "service": "pb-svc", "event_type": "metric", "severity": "info", "payload": {}},
            ],
        )
        assert resp.status_code == 429
        assert resp.headers.get("Retry-After") == "5"
        assert resp.json()["accepted"] == 0
        assert resp.json()["rejected"] == 2
