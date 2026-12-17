"""Shared async test helpers and a deterministic fake LLM client."""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Awaitable, Callable

import httpx

from app.config import Settings
from app.llm import LLMError
from app.main import create_app


class FakeLLM:
    """Deterministic fake LLM client for tests (no network, no paid dependencies)."""

    model_name = "fake-free-model"

    def __init__(
        self,
        *,
        fail: bool = False,
        response_text: str | None = None,
        delay: float = 0.0,
    ) -> None:
        self.fail = fail
        self.response_text = response_text
        self.delay = delay
        self.calls: list[dict[str, Any]] = []
        self.active = 0
        self.max_concurrent = 0

    @property
    def available(self) -> bool:
        return True

    async def complete_json(self, system_prompt: str, user_prompt: str, timeout: float) -> tuple[str, str]:
        self.calls.append({"system": system_prompt, "user": user_prompt})
        self.active += 1
        self.max_concurrent = max(self.max_concurrent, self.active)
        try:
            if self.delay:
                await asyncio.sleep(self.delay)
            if self.fail:
                raise LLMError("simulated LLM failure")
            if self.response_text is not None:
                return self.response_text, self.model_name
            return json.dumps(
                {
                    "root_cause_hypothesis": "Fake LLM hypothesis: correlated change triggered the anomaly.",
                    "suspected_change_ids": ["chg-from-llm"],
                    "confidence": 0.82,
                    "causal_chain": ["change deployed", "downstream errors spiked"],
                    "immediate_mitigation": "Roll back the suspected change.",
                    "preventive_actions": ["Add canary rollout", "Run pre-deploy risk gate"],
                }
            ), self.model_name
        finally:
            self.active -= 1


def make_settings(tmp_path: Path, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "db_path": str(tmp_path / f"slapp-{uuid.uuid4().hex[:8]}.db"),
        "log_level": "WARNING",
        "llm_api_key": "",
        "job_poll_interval_ms": 10,
        "job_backoff_base_ms": 50,
        "sse_heartbeat_seconds": 1.0,
    }
    values.update(overrides)
    return Settings(**values)


@asynccontextmanager
async def start_env(
    tmp_path: Path,
    *,
    llm: FakeLLM | None = None,
    hindsight_client: Any = None,
    headers: dict[str, str] | None = None,
    **overrides: Any,
):
    settings = make_settings(tmp_path, **overrides)
    app = create_app(settings, llm_client=llm or FakeLLM(), hindsight_client=hindsight_client)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver", headers=headers or {}
        ) as client:
            yield client, app, settings


async def wait_until(
    predicate: Callable[[], Awaitable[bool]] | Callable[[], bool],
    *,
    timeout: float = 5.0,
    interval: float = 0.01,
    description: str = "condition",
) -> None:
    deadline = time.monotonic() + timeout
    last_exc: Exception | None = None
    while time.monotonic() < deadline:
        try:
            result = predicate()
            if asyncio.iscoroutine(result):
                result = await result
            if result:
                return
        except Exception as exc:  # pragma: no cover - diagnostic aid
            last_exc = exc
        await asyncio.sleep(interval)
    raise AssertionError(f"Timed out waiting for {description} (last_exc={last_exc!r})")


async def register_service(
    client: httpx.AsyncClient,
    name: str,
    tier: str = "standard",
    service_id: str | None = None,
    owner: str = "test",
) -> dict[str, Any]:
    payload: dict[str, Any] = {"name": name, "tier": tier, "owner": owner}
    if service_id:
        payload["id"] = service_id
    response = await client.post("/api/v1/services", json=payload)
    assert response.status_code == 200, response.text
    return response.json()["service"]


async def register_dependency(
    client: httpx.AsyncClient,
    upstream: str,
    downstream: str,
    dependency_type: str = "sync_api",
    criticality: int = 4,
) -> dict[str, Any]:
    response = await client.post(
        "/api/v1/dependencies",
        json={
            "upstream_service_id": upstream,
            "downstream_service_id": downstream,
            "dependency_type": dependency_type,
            "criticality": criticality,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()["edge"]


async def send_event(client: httpx.AsyncClient, event: dict[str, Any]) -> httpx.Response:
    return await client.post("/api/v1/events", json=event)


async def send_batch(client: httpx.AsyncClient, events: list[dict[str, Any]]) -> httpx.Response:
    return await client.post("/api/v1/events/batch", json={"events": events})


async def get_db_counts(app) -> dict[str, int]:
    db = app.state.db
    rows = await db.fetch_all(
        "SELECT "
        "(SELECT COUNT(*) FROM events) AS events, "
        "(SELECT COUNT(*) FROM changes) AS changes, "
        "(SELECT COUNT(*) FROM incidents) AS incidents, "
        "(SELECT COUNT(*) FROM ai_investigations) AS investigations, "
        "(SELECT COUNT(*) FROM processing_jobs WHERE status = 'dead_letter') AS dead_letters, "
        "(SELECT COUNT(*) FROM processing_jobs WHERE status = 'queued') AS queued_jobs"
    )
    return {k: int(v) for k, v in rows[0].items()}


async def wait_processed(client: httpx.AsyncClient, app, timeout: float = 30.0) -> None:
    async def done() -> bool:
        response = await client.get("/api/v1/metrics/pipeline")
        data = response.json()
        return (
            data["queue_depth"] == 0
            and data["pending_events"] == 0
            and data["jobs"].get("process_event_batch:queued", 0) == 0
            and data["jobs"].get("process_event_batch:running", 0) == 0
            and data["jobs"].get("investigate_incident:queued", 0) == 0
            and data["jobs"].get("investigate_incident:running", 0) == 0
        )

    await wait_until(done, timeout=timeout, interval=0.02, description="pipeline to drain")
