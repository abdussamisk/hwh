"""Hindsight long-term memory integration tests (Retain, Recall, Reflect, isolation, invariants)."""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

import pytest

from app.config import Settings
from app.hindsight_memory import (
    MAX_RECALL_ITEMS,
    MAX_RECALLED_CONTEXT_CHARS,
    HindsightService,
    SDKHindsightClient,
    build_recall_filter_tags,
    build_scope_tags,
    deterministic_operation_uuid,
)
from tests.helpers import (
    FakeLLM,
    register_dependency,
    register_service,
    send_batch,
    send_event,
    start_env,
    wait_processed,
    wait_until,
)


class FakeHindsightClient:
    """In-memory mock of the Hindsight async SDK client."""

    def __init__(
        self,
        *,
        retain_async: bool = True,
        fail_retain: Exception | None = None,
        fail_recall: Exception | None = None,
        fail_reflect: Exception | None = None,
        fail_health: Exception | None = None,
        recall_results: list[dict[str, Any]] | None = None,
        reflect_text: str = "Deploy changes touching payment_client preceded 3 historical outages.",
        reflect_based_on: list[dict[str, Any]] | None = None,
        operation_status: str = "completed",
        delay_seconds: float = 0.0,
    ) -> None:
        self.retain_async = retain_async
        self.fail_retain = fail_retain
        self.fail_recall = fail_recall
        self.fail_reflect = fail_reflect
        self.fail_health = fail_health
        self.recall_results = recall_results if recall_results is not None else []
        self.reflect_text = reflect_text
        self.reflect_based_on = reflect_based_on if reflect_based_on is not None else []
        self.operation_status = operation_status
        self.delay_seconds = delay_seconds

        self.retain_calls: list[dict[str, Any]] = []
        self.recall_calls: list[dict[str, Any]] = []
        self.reflect_calls: list[dict[str, Any]] = []
        self.operation_checks: list[dict[str, Any]] = []
        self.health_calls: int = 0
        self.closed: bool = False

    async def aretain(self, **kwargs: Any) -> dict[str, Any]:
        self.retain_calls.append(kwargs)
        if self.delay_seconds:
            await asyncio.sleep(self.delay_seconds)
        if self.fail_retain is not None:
            raise self.fail_retain
        return {
            "success": True,
            "bank_id": kwargs["bank_id"],
            "items_count": 1,
            "var_async": self.retain_async,
            "operation_id": kwargs.get("operation_id") or "op-generated-1",
        }

    async def arecall(self, **kwargs: Any) -> dict[str, Any]:
        self.recall_calls.append(kwargs)
        if self.delay_seconds:
            await asyncio.sleep(self.delay_seconds)
        if self.fail_recall is not None:
            raise self.fail_recall
        return {"results": list(self.recall_results)}

    async def areflect(self, **kwargs: Any) -> dict[str, Any]:
        self.reflect_calls.append(kwargs)
        if self.delay_seconds:
            await asyncio.sleep(self.delay_seconds)
        if self.fail_reflect is not None:
            raise self.fail_reflect
        return {
            "text": self.reflect_text,
            "based_on": list(self.reflect_based_on),
        }

    async def get_operation_status(self, **kwargs: Any) -> dict[str, Any]:
        self.operation_checks.append(kwargs)
        return {
            "operation_id": kwargs["operation_id"],
            "status": self.operation_status,
            "error_message": "op failed" if self.operation_status == "failed" else None,
        }

    async def health(self, **kwargs: Any) -> dict[str, Any]:
        self.health_calls += 1
        if self.fail_health is not None:
            raise self.fail_health
        return {"status": "healthy", "database": "connected"}

    async def aclose(self) -> None:
        self.closed = True


# ----------------------------------------------------------------------
# A. Configuration, client adapter, tag scoping & sanitization
# ----------------------------------------------------------------------
def test_hindsight_env_config_and_sdk_adapter(monkeypatch):
    monkeypatch.setenv("HINDSIGHT_ENABLED", "true")
    monkeypatch.setenv("HINDSIGHT_BASE_URL", "http://127.0.0.1:8888")
    monkeypatch.setenv("HINDSIGHT_API_KEY", "hs_secret_token_value")
    monkeypatch.setenv("HINDSIGHT_BANK_ID", "slapp-prod-bank")
    monkeypatch.setenv("HINDSIGHT_TIMEOUT_SECONDS", "4.5")
    monkeypatch.setenv("HINDSIGHT_RECALL_MAX_TOKENS", "1200")

    s = Settings()
    assert s.hindsight_enabled is True
    assert s.hindsight_base_url == "http://127.0.0.1:8888"
    assert s.hindsight_api_key == "hs_secret_token_value"
    assert s.hindsight_bank_id == "slapp-prod-bank"
    assert s.hindsight_timeout_seconds == 4.5
    assert s.hindsight_recall_max_tokens == 1200

    sdk = SDKHindsightClient("http://127.0.0.1:8888/", "hs_secret_token_value", 4.5)
    assert sdk._base_url == "http://127.0.0.1:8888"


def test_scope_tags_and_deterministic_operation_uuid():
    tags = build_scope_tags(
        project_scope="slapp",
        environment="production",
        service_id="checkout-api",
        extra_services=["payments-db", "checkout-api"],
        change_type="deploy",
    )
    assert tags == [
        "project:slapp",
        "env:production",
        "service:checkout-api",
        "affected:payments-db",
        "change_type:deploy",
    ]
    filter_tags = build_recall_filter_tags(project_scope="slapp", environment="production")
    assert filter_tags == ["project:slapp", "env:production"]
    assert build_recall_filter_tags(project_scope="slapp", environment=None) == ["project:slapp"]

    op1 = deterministic_operation_uuid("inc_1", "hash_a")
    op2 = deterministic_operation_uuid("inc_1", "hash_a")
    op3 = deterministic_operation_uuid("inc_1", "hash_b")
    assert op1 == op2
    assert op1 != op3


@pytest.mark.asyncio
async def test_hindsight_disabled_mode_is_safe(tmp_path):
    async with start_env(tmp_path, hindsight_enabled=False) as (client, app, settings):
        resp = await client.get("/api/v1/memory/health")
        assert resp.status_code == 200
        health = resp.json()
        assert health["enabled"] is False
        assert health["configured"] is False
        assert health["status"] == "disabled"

        reflect = await client.post(
            "/api/v1/memory/reflect",
            json={"query": "Which deploys failed repeatedly?"},
        )
        assert reflect.status_code == 200
        assert reflect.json()["status"] == "disabled"
        assert reflect.json()["answer"] is None


@pytest.mark.asyncio
async def test_hindsight_health_live_check_and_no_secret_leak(tmp_path):
    fake_hs = FakeHindsightClient()
    async with start_env(
        tmp_path,
        hindsight_client=fake_hs,
        hindsight_enabled=True,
        hindsight_base_url="http://127.0.0.1:8888",
        hindsight_api_key="hs_super_secret_999",
    ) as (client, app, settings):
        resp = await client.get("/api/v1/memory/health", params={"live": "true"})
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "healthy"
        assert body["api_key_configured"] is True
        assert "hs_super_secret_999" not in json.dumps(body)
        assert fake_hs.health_calls == 1

    # Error path must never leak api key
    failing_hs = FakeHindsightClient(
        fail_health=RuntimeError("connection error using hs_super_secret_999")
    )
    async with start_env(
        tmp_path,
        hindsight_client=failing_hs,
        hindsight_enabled=True,
        hindsight_base_url="http://127.0.0.1:8888",
        hindsight_api_key="hs_super_secret_999",
    ) as (client, app, settings):
        resp = await client.get("/api/v1/memory/health", params={"live": "true"})
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "unavailable"
        assert "hs_super_secret_999" not in json.dumps(body)


# ----------------------------------------------------------------------
# B. Retain: confirmed triggers only, stable doc id, replace, dedup, retries
# ----------------------------------------------------------------------
@pytest.mark.asyncio
async def test_retain_only_on_confirmed_or_resolved_not_telemetry_or_unverified(tmp_path):
    fake_hs = FakeHindsightClient()
    fake_llm = FakeLLM()
    async with start_env(
        tmp_path,
        llm=fake_llm,
        hindsight_client=fake_hs,
        hindsight_enabled=True,
        hindsight_base_url="http://127.0.0.1:8888",
        hindsight_retain_workers=1,
    ) as (client, app, settings):
        await register_service(client, "checkout-api", tier="critical", service_id="checkout-api")
        await register_service(client, "payments-db", tier="high", service_id="payments-db")
        await register_dependency(client, "checkout-api", "payments-db", "sync_api", 5)

        # Raw telemetry + unverified incident must NOT enqueue Retain
        batch_events = [
            {
                "event_id": f"ok-m-{i}",
                "service": "payments-db",
                "event_type": "metric",
                "environment": "production",
                "severity": "info",
                "payload": {"metric_name": "latency_ms", "value": 20.0 + (i % 3)},
            }
            for i in range(40)
        ]
        assert (await send_batch(client, batch_events)).status_code == 202
        assert (
            await send_event(
                client,
                {
                    "event_id": "dep-ret-1",
                    "service": "checkout-api",
                    "event_type": "deploy",
                    "environment": "production",
                    "severity": "info",
                    "payload": {
                        "actor": "ci-bot",
                        "commit_sha": "deadbeef123",
                        "version_tag": "v3.1.0",
                        "changed_components": ["payment_client"],
                        "diff_summary": "Pool timeout change Bearer sk-leaktest999",
                        "status": "success",
                    },
                },
            )
        ).status_code == 202
        assert (
            await send_event(
                client,
                {
                    "event_id": "err-ret-1",
                    "service": "payments-db",
                    "event_type": "error_log",
                    "environment": "production",
                    "severity": "error",
                    "payload": {"message": "connection pool exhausted", "count": 30},
                },
            )
        ).status_code == 202

        await wait_processed(client, app)
        assert len(fake_hs.retain_calls) == 0
        outbox_rows = await app.state.db.fetch_all("SELECT * FROM hindsight_outbox")
        assert len(outbox_rows) == 0

        incidents = (await client.get("/api/v1/incidents")).json()["items"]
        assert len(incidents) == 1
        inc_id = incidents[0]["id"]
        detail = (await client.get(f"/api/v1/incidents/{inc_id}")).json()
        change_id = detail["correlations"][0]["change_id"]

        # Unverified status update to "investigating" with no confirmed change -> no Retain
        r_inv = await client.patch(
            f"/api/v1/incidents/{inc_id}/feedback",
            json={"status": "investigating"},
        )
        assert r_inv.status_code == 200
        assert r_inv.json()["hindsight_retain"]["queued"] is False
        assert len(fake_hs.retain_calls) == 0

        # Confirm root cause -> queues Retain with stable document_id & replace mode
        r_conf = await client.patch(
            f"/api/v1/incidents/{inc_id}/feedback",
            json={"confirmed_change_id": change_id, "status": "resolved", "notes": "Rolled back pool timeout"},
        )
        assert r_conf.status_code == 200
        assert r_conf.json()["hindsight_retain"]["queued"] is True

        await wait_until(lambda: len(fake_hs.retain_calls) == 1, timeout=3.0, description="retain sent")
        call = fake_hs.retain_calls[0]
        assert call["bank_id"] == "slapp-ops"
        assert call["document_id"] == f"slapp-incident-{inc_id}"
        assert call["update_mode"] == "replace"
        assert call["retain_async"] is True
        assert call["operation_id"]
        assert "project:slapp" in call["tags"]
        assert "env:production" in call["tags"]
        assert "sk-leaktest999" not in call["content"]
        assert "Rolled back pool timeout" in call["content"]
        assert call["metadata"]["slapp_incident_id"] == inc_id
        assert call["metadata"]["confirmed_change_id"] == change_id

        # Identical repeat feedback -> deduplicated (no second outbox row or retain call)
        r_dup = await client.patch(
            f"/api/v1/incidents/{inc_id}/feedback",
            json={"confirmed_change_id": change_id, "status": "resolved", "notes": "Rolled back pool timeout"},
        )
        assert r_dup.status_code == 200
        assert r_dup.json()["hindsight_retain"]["deduplicated"] is True
        assert len(fake_hs.retain_calls) == 1

        # Poll operation status -> submitted transitions to completed
        updates = await app.state.hindsight.refresh_submitted_operations()
        assert updates and updates[0]["status"] == "completed"
        row = await app.state.db.fetch_one("SELECT status FROM hindsight_outbox WHERE incident_id = ?", (inc_id,))
        assert row["status"] == "completed"


@pytest.mark.asyncio
async def test_retain_retries_with_same_operation_id_and_dead_letters(tmp_path):
    failing_hs = FakeHindsightClient(fail_retain=asyncio.TimeoutError("hindsight timed out"))
    async with start_env(
        tmp_path,
        hindsight_client=failing_hs,
        hindsight_enabled=True,
        hindsight_base_url="http://127.0.0.1:8888",
        hindsight_retain_workers=1,
        hindsight_retain_max_attempts=3,
        hindsight_breaker_failure_threshold=10,
        job_backoff_base_ms=1,
    ) as (client, app, settings):
        await register_service(client, "api-svc", tier="critical", service_id="api-svc")
        await send_event(
            client,
            {
                "event_id": "api-err-1",
                "service": "api-svc",
                "event_type": "error_log",
                "environment": "production",
                "severity": "critical",
                "payload": {"message": "panic crash loop", "count": 50},
            },
        )
        await wait_processed(client, app)
        inc_id = (await client.get("/api/v1/incidents")).json()["items"][0]["id"]
        await client.patch(
            f"/api/v1/incidents/{inc_id}/feedback",
            json={"status": "resolved", "notes": "Restarted pods"},
        )

        async def dlq_reached() -> bool:
            row = await app.state.db.fetch_one(
                "SELECT status, attempts FROM hindsight_outbox WHERE incident_id = ?", (inc_id,)
            )
            return row is not None and row["status"] == "dead_letter"

        await wait_until(dlq_reached, timeout=3.0, description="outbox dead letter")
        assert len(failing_hs.retain_calls) == 3
        op_ids = {call["operation_id"] for call in failing_hs.retain_calls}
        assert len(op_ids) == 1  # deterministic operation_id reused across all retries


@pytest.mark.asyncio
async def test_submitted_retain_operations_are_polled_to_completed_automatically(tmp_path):
    fake_hs = FakeHindsightClient()  # aretain returns async; get_operation_status -> completed
    fake_llm = FakeLLM()
    async with start_env(
        tmp_path,
        llm=fake_llm,
        hindsight_client=fake_hs,
        hindsight_enabled=True,
        hindsight_base_url="http://127.0.0.1:8888",
        hindsight_retain_workers=1,
        hindsight_retain_max_attempts=3,
        job_backoff_base_ms=1,
    ) as (client, app, settings):
        await register_service(client, "checkout-api", tier="critical", service_id="checkout-api")
        await register_service(client, "payments-db", tier="high", service_id="payments-db")
        await register_dependency(client, "checkout-api", "payments-db", "sync_api", 5)

        await send_event(client, {
            "event_id": "dep-auto-1", "service": "checkout-api", "event_type": "deploy",
            "environment": "production", "severity": "info",
            "payload": {"changed_components": ["payment_client"], "diff_summary": "pool timeout", "status": "success"},
        })
        await send_event(client, {
            "event_id": "err-auto-1", "service": "payments-db", "event_type": "error_log",
            "environment": "production", "severity": "error",
            "payload": {"message": "connection pool exhausted", "count": 40},
        })
        await wait_processed(client, app)

        inc_id = (await client.get("/api/v1/incidents")).json()["items"][0]["id"]
        detail = (await client.get(f"/api/v1/incidents/{inc_id}")).json()
        change_id = detail["correlations"][0]["change_id"]

        await client.patch(
            f"/api/v1/incidents/{inc_id}/feedback",
            json={"confirmed_change_id": change_id, "status": "resolved"},
        )

        # Outbox worker submits the async retain -> status "submitted".
        async def submitted() -> bool:
            row = await app.state.db.fetch_one(
                "SELECT status FROM hindsight_outbox WHERE incident_id = ?", (inc_id,)
            )
            return row is not None and row["status"] == "submitted"
        await wait_until(submitted, timeout=3.0, description="outbox submitted")

        # Without calling refresh_submitted_operations explicitly, the refresh
        # loop drives the job from "submitted" to "completed".
        async def completed() -> bool:
            row = await app.state.db.fetch_one(
                "SELECT status, hindsight_op_id FROM hindsight_outbox WHERE incident_id = ?", (inc_id,)
            )
            return row is not None and row["status"] == "completed" and row["hindsight_op_id"] is not None
        await wait_until(completed, timeout=6.0, description="refresh loop polled to completed")

        row = await app.state.db.fetch_one(
            "SELECT status FROM hindsight_outbox WHERE incident_id = ?", (inc_id,)
        )
        assert row["status"] == "completed"
        metrics = (await client.get("/api/v1/metrics/pipeline")).json()
        assert metrics["hindsight"]["metrics"]["retain_submitted"] >= 1
        assert metrics["hindsight"]["metrics"]["retain_completed"] >= 1


# ----------------------------------------------------------------------
# C. Recall: gate required, strict scoping, token cap, isolation
# ----------------------------------------------------------------------
@pytest.mark.asyncio
async def test_recall_gated_scoped_bounded_and_passed_to_investigator(tmp_path):
    recalled_fixtures = [
        {
            "id": f"mem-{i}",
            "text": f"Past incident inc-old-{i}: deploy touching payment_client caused timeout; fixed by rollback."
            + (" x" * 400),
            "type": "experience",
            "document_id": f"slapp-incident-inc-old-{i}",
            "context": "SLAPP incident history",
            "tags": ["project:slapp", "env:production", "service:checkout-api"],
            "metadata": {"slapp_incident_id": f"inc-old-{i}"},
            "mentioned_at": "2026-12-01T10:00:00Z",
        }
        for i in range(8)  # more than MAX_RECALL_ITEMS to test truncation
    ]
    fake_hs = FakeHindsightClient(recall_results=recalled_fixtures)
    fake_llm = FakeLLM()
    async with start_env(
        tmp_path,
        llm=fake_llm,
        hindsight_client=fake_hs,
        hindsight_enabled=True,
        hindsight_base_url="http://127.0.0.1:8888",
        hindsight_recall_max_tokens=1400,
    ) as (client, app, settings):
        await register_service(client, "low-svc", tier="standard", service_id="low-svc")
        await register_service(client, "checkout-api", tier="critical", service_id="checkout-api")
        await register_service(client, "payments-db", tier="high", service_id="payments-db")
        await register_dependency(client, "checkout-api", "payments-db", "sync_api", 5)

        # Low-risk incident must NOT trigger AI gate or Recall
        await send_event(
            client,
            {
                "event_id": "low-warn-1",
                "service": "low-svc",
                "event_type": "error_log",
                "environment": "staging",
                "severity": "warning",
                "payload": {"message": "minor retry warning", "count": 5},
            },
        )
        await wait_processed(client, app)
        assert len(fake_hs.recall_calls) == 0

        # High-risk multi-service incident triggers AI gate -> Recall runs once
        await send_event(
            client,
            {
                "event_id": "dep-c-1",
                "service": "checkout-api",
                "event_type": "deploy",
                "environment": "production",
                "severity": "info",
                "payload": {
                    "changed_components": ["payment_client"],
                    "diff_summary": "Update retry jitter",
                    "status": "success",
                },
            },
        )
        await send_event(
            client,
            {
                "event_id": "err-c-1",
                "service": "payments-db",
                "event_type": "error_log",
                "environment": "production",
                "severity": "error",
                "payload": {"message": "payment gateway timeout spike", "count": 40},
            },
        )
        await wait_processed(client, app)

        assert len(fake_hs.recall_calls) == 1
        rc = fake_hs.recall_calls[0]
        assert rc["tags_match"] == "all_strict"
        assert "project:slapp" in rc["tags"]
        assert "env:production" in rc["tags"]
        assert rc["max_tokens"] == 1400

        assert len(fake_llm.calls) == 1
        user_prompt = fake_llm.calls[0]["user"]
        assert "historical_recalled_memories" in user_prompt
        assert "inc-old-0" in user_prompt

        inc_id = [
            it["id"]
            for it in (await client.get("/api/v1/incidents")).json()["items"]
            if it["primary_service_id"] == "payments-db"
        ][0]
        detail = (await client.get(f"/api/v1/incidents/{inc_id}")).json()
        inv = detail["ai_investigation"]
        assert inv["hindsight_recall"]["status"] == "ok"
        assert 1 <= len(inv["recalled_memories"]) <= MAX_RECALL_ITEMS
        total_recalled_chars = sum(len(m["text"]) for m in inv["recalled_memories"])
        assert total_recalled_chars <= MAX_RECALLED_CONTEXT_CHARS


@pytest.mark.asyncio
async def test_recall_failure_is_isolated_from_ai_breaker_and_incident_creation(tmp_path):
    failing_hs = FakeHindsightClient(
        fail_recall=RuntimeError("hindsight connection refused"),
    )
    fake_llm = FakeLLM()
    async with start_env(
        tmp_path,
        llm=fake_llm,
        hindsight_client=failing_hs,
        hindsight_enabled=True,
        hindsight_base_url="http://127.0.0.1:8888",
        hindsight_breaker_failure_threshold=2,
    ) as (client, app, settings):
        await register_service(client, "checkout-api", tier="critical", service_id="checkout-api")
        await register_service(client, "payments-db", tier="high", service_id="payments-db")
        await register_dependency(client, "checkout-api", "payments-db", "sync_api", 5)

        started = time.perf_counter()
        await send_event(
            client,
            {
                "event_id": "iso-dep-1",
                "service": "checkout-api",
                "event_type": "deploy",
                "environment": "production",
                "severity": "info",
                "payload": {"changed_components": ["payment_client"], "status": "success"},
            },
        )
        await send_event(
            client,
            {
                "event_id": "iso-err-1",
                "service": "payments-db",
                "event_type": "error_log",
                "environment": "production",
                "severity": "error",
                "payload": {"message": "db timeout", "count": 40},
            },
        )

        async def inc_ready() -> bool:
            return (await client.get("/api/v1/incidents")).json()["total"] == 1

        await wait_until(inc_ready, timeout=0.6, interval=0.01, description="incident latency")
        assert time.perf_counter() - started < 0.6

        await wait_processed(client, app)
        metrics = (await client.get("/api/v1/metrics/pipeline")).json()
        # Primary AI breaker stays CLOSED even though Hindsight failed!
        assert metrics["ai_breaker"] == "CLOSED"
        assert metrics["hot_path_ai_calls"] == 0
        assert metrics["hindsight"]["metrics"]["recall_failures"] == 1

        inc_id = (await client.get("/api/v1/incidents")).json()["items"][0]["id"]
        detail = (await client.get(f"/api/v1/incidents/{inc_id}")).json()
        assert detail["incident"]["ai_status"] == "completed"
        assert detail["ai_investigation"]["hindsight_recall"]["status"] == "unavailable"
        assert detail["ai_investigation"]["recalled_memories"] == []


# ----------------------------------------------------------------------
# D. Reflect: manual explicit only, strict scoping, graceful failure
# ----------------------------------------------------------------------
@pytest.mark.asyncio
async def test_reflect_is_manual_only_and_graceful_on_failure(tmp_path):
    fake_hs = FakeHindsightClient(
        reflect_based_on=[
            {
                "id": "fact-1",
                "text": "checkout-api deploys modifying payment_client caused 2 timeouts.",
                "type": "experience",
                "document_id": "slapp-incident-inc_1",
                "tags": ["project:slapp", "env:production"],
            }
        ]
    )
    async with start_env(
        tmp_path,
        hindsight_client=fake_hs,
        hindsight_enabled=True,
        hindsight_base_url="http://127.0.0.1:8888",
    ) as (client, app, settings):
        await register_service(client, "checkout-api", tier="critical", service_id="checkout-api")
        await send_event(
            client,
            {
                "event_id": "ref-err-1",
                "service": "checkout-api",
                "event_type": "error_log",
                "environment": "production",
                "severity": "critical",
                "payload": {"message": "panic", "count": 40},
            },
        )
        await wait_processed(client, app)
        # Normal incident investigation never invokes Reflect
        assert len(fake_hs.reflect_calls) == 0

        resp = await client.post(
            "/api/v1/memory/reflect",
            json={
                "query": "Which deployment patterns have repeatedly caused failures?",
                "service": "checkout-api",
                "environment": "production",
                "budget": "mid",
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "ok"
        assert "payment_client" in body["answer"]
        assert len(body["based_on"]) == 1
        assert fake_hs.reflect_calls[0]["tags_match"] == "all_strict"
        assert fake_hs.reflect_calls[0]["tags"] == [
            "project:slapp",
            "env:production",
            "service:checkout-api",
        ]

    # SDK ReflectBasedOn model extraction
    from hindsight_client_api.models import ReflectBasedOn, ReflectFact, ReflectResponse

    sdk_hs = FakeHindsightClient()

    async def sdk_reflect(**kwargs):
        sdk_hs.reflect_calls.append(kwargs)
        return ReflectResponse(
            text="Confirmed payment_client regression.",
            based_on=ReflectBasedOn(
                memories=[
                    ReflectFact(
                        id="rf-1",
                        text="Deploy v9.0.0 broke payment_client pool.",
                        type="experience",
                        document_id="slapp-incident-inc_9",
                        tags=["project:slapp", "env:production"],
                    )
                ]
            ),
        )

    sdk_hs.areflect = sdk_reflect  # type: ignore[method-assign]
    async with start_env(
        tmp_path / "sdk_reflect",
        hindsight_client=sdk_hs,
        hindsight_enabled=True,
        hindsight_base_url="http://127.0.0.1:8888",
    ) as (client, app, settings):
        resp = await client.post(
            "/api/v1/memory/reflect",
            json={"query": "What broke payment_client?"},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "ok"
        assert len(data["based_on"]) == 1
        assert data["based_on"][0]["document_id"] == "slapp-incident-inc_9"

    # Graceful failure when Hindsight Reflect errors
    failing_hs = FakeHindsightClient(fail_reflect=RuntimeError("reflect backend 503"))
    async with start_env(
        tmp_path,
        hindsight_client=failing_hs,
        hindsight_enabled=True,
        hindsight_base_url="http://127.0.0.1:8888",
    ) as (client, app, settings):
        resp = await client.post(
            "/api/v1/memory/reflect",
            json={"query": "Which infra changes were risky?"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "unavailable"
        assert body["answer"] is None
        assert "RuntimeError" in body["error"]


# ----------------------------------------------------------------------
# F. Performance & invariants: deterministic risk + 1,000-event batch = 0 Hindsight calls
# ----------------------------------------------------------------------
@pytest.mark.asyncio
async def test_ingestion_and_predeploy_risk_make_zero_hindsight_calls(tmp_path):
    fake_hs = FakeHindsightClient()
    async with start_env(
        tmp_path,
        hindsight_client=fake_hs,
        hindsight_enabled=True,
        hindsight_base_url="http://127.0.0.1:8888",
    ) as (client, app, settings):
        await register_service(client, "orders-api", tier="critical", service_id="orders-api")
        batch = [
            {
                "event_id": f"perf-{i}",
                "service": "orders-api",
                "event_type": "metric",
                "environment": "production",
                "severity": "info",
                "payload": {"metric_name": "cpu_pct", "value": 30.0 + (i % 5)},
            }
            for i in range(500)
        ]
        r1 = await send_batch(client, batch)
        r2 = await send_batch(client, batch)
        assert r1.status_code == 202 and r2.status_code == 202
        await wait_processed(client, app)

        risk = await client.post(
            "/api/v1/risk/evaluate",
            json={
                "service": "orders-api",
                "change_type": "deploy",
                "changed_components": ["orders_repo"],
                "environment": "production",
            },
        )
        assert risk.status_code == 200
        metrics = (await client.get("/api/v1/metrics/pipeline")).json()
        assert metrics["hot_path_ai_calls"] == 0
        assert len(fake_hs.retain_calls) == 0
        assert len(fake_hs.recall_calls) == 0
        assert len(fake_hs.reflect_calls) == 0


@pytest.mark.asyncio
async def test_recall_empty_and_timeout_continue_normal_investigation(tmp_path):
    empty_hs = FakeHindsightClient(recall_results=[])
    fake_llm = FakeLLM()
    async with start_env(
        tmp_path,
        llm=fake_llm,
        hindsight_client=empty_hs,
        hindsight_enabled=True,
        hindsight_base_url="http://127.0.0.1:8888",
    ) as (client, app, settings):
        await register_service(client, "edge-gw", tier="critical", service_id="edge-gw")
        await send_event(
            client,
            {
                "event_id": "empty-err-1",
                "service": "edge-gw",
                "event_type": "error_log",
                "environment": "production",
                "severity": "critical",
                "payload": {"message": "502 bad gateway burst", "count": 40},
            },
        )
        await wait_processed(client, app)
        inc_id = (await client.get("/api/v1/incidents")).json()["items"][0]["id"]
        detail = (await client.get(f"/api/v1/incidents/{inc_id}")).json()
        assert detail["incident"]["ai_status"] == "completed"
        assert detail["ai_investigation"]["hindsight_recall"]["status"] == "empty"
        assert detail["ai_investigation"]["recalled_memories"] == []
        assert len(fake_llm.calls) == 1

    timeout_hs = FakeHindsightClient(fail_recall=asyncio.TimeoutError("recall timed out"))
    fake_llm_2 = FakeLLM()
    async with start_env(
        tmp_path / "t2",
        llm=fake_llm_2,
        hindsight_client=timeout_hs,
        hindsight_enabled=True,
        hindsight_base_url="http://127.0.0.1:8888",
    ) as (client, app, settings):
        await register_service(client, "edge-gw", tier="critical", service_id="edge-gw")
        await send_event(
            client,
            {
                "event_id": "to-err-1",
                "service": "edge-gw",
                "event_type": "error_log",
                "environment": "production",
                "severity": "critical",
                "payload": {"message": "504 timeout burst", "count": 40},
            },
        )
        await wait_processed(client, app)
        inc_id = (await client.get("/api/v1/incidents")).json()["items"][0]["id"]
        detail = (await client.get(f"/api/v1/incidents/{inc_id}")).json()
        assert detail["incident"]["ai_status"] == "completed"
        assert detail["ai_investigation"]["hindsight_recall"]["status"] == "unavailable"
        metrics = (await client.get("/api/v1/metrics/pipeline")).json()
        assert metrics["ai_breaker"] == "CLOSED"
        assert metrics["hindsight"]["metrics"]["recall_failures"] == 1
