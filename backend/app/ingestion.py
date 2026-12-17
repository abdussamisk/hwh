"""Hot-path ingestion: validation, secret redaction, idempotency dedup,
micro-batching (100 events / 100ms) and bounded queue backpressure.

Zero AI calls happen here or anywhere on the ingestion path.
"""

from __future__ import annotations

import asyncio
import logging
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any

from .ai_gate import GateMetrics
from .config import Settings
from .db import Database, execute, fetch_all
from .models import EventIn
from .security import redact_value
from .utils import (
    compute_fingerprint,
    json_dumps,
    new_id,
    now_iso,
    parse_ts,
    sha256_hex,
    to_utc_iso,
    utc_now,
)

logger = logging.getLogger("slapp.ingestion")

LOW_PRIORITY_EXEMPT_TYPES = {"deploy", "config_change", "infra_change"}
RETRY_AFTER_SECONDS = 5


@dataclass
class PreparedEvent:
    id: str
    idempotency_key: str
    service_ref: str
    event_type: str
    environment: str
    severity: str
    fingerprint: str
    occurred_at: str
    ingested_at: str
    payload_json: str
    source: str


class InMemoryDedup:
    """LRU set of recently accepted idempotency keys."""

    def __init__(self, max_size: int = 50000) -> None:
        self.max_size = max_size
        self._keys: OrderedDict[str, None] = OrderedDict()

    def __contains__(self, key: str) -> bool:
        return key in self._keys

    def add(self, key: str) -> None:
        self._keys[key] = None
        self._keys.move_to_end(key)
        while len(self._keys) > self.max_size:
            self._keys.popitem(last=False)

    def discard(self, key: str) -> None:
        self._keys.pop(key, None)

    def __len__(self) -> int:
        return len(self._keys)


class IngestionGateway:
    def __init__(
        self,
        db: Database,
        settings: Settings,
        queue: asyncio.Queue[PreparedEvent],
        metrics: GateMetrics,
    ) -> None:
        self.db = db
        self.settings = settings
        self.queue = queue
        self.metrics = metrics
        self.dedup = InMemoryDedup(settings.dedup_cache_size)
        self._batch_task: asyncio.Task[None] | None = None
        self._stopping = False
        # Items pulled from the asyncio.Queue into the current micro-batch are
        # still buffered (not yet committed) and must count toward queue depth.
        self._inflight = 0
        # ref (service id or name) -> resolved service id cache, filled lazily so
        # steady-state micro-batches avoid a services lookup inside the write tx.
        self._service_cache: dict[str, str] = {}

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    async def start(self) -> None:
        self._stopping = False
        self._batch_task = asyncio.create_task(self._batch_loop(), name="slapp-batch-writer")

    async def stop(self) -> None:
        self._stopping = True
        if self._batch_task is None:
            return
        try:
            await asyncio.wait_for(self._batch_task, timeout=5.0)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            self._batch_task.cancel()
            try:
                await self._batch_task
            except (asyncio.CancelledError, Exception):
                pass
        self._batch_task = None

    # ------------------------------------------------------------------
    # Hot-path preparation
    # ------------------------------------------------------------------
    def prepare(self, ev: EventIn) -> PreparedEvent:
        occurred_parsed = parse_ts(ev.occurred_at) if ev.occurred_at else utc_now()
        occurred_at = to_utc_iso(occurred_parsed)
        ingested_at = now_iso()

        payload = redact_value(ev.payload)
        if not isinstance(payload, dict):
            payload = {}

        explicit_fp = (ev.fingerprint or "").strip()
        if explicit_fp:
            fingerprint = explicit_fp[:128]
            payload["fingerprint"] = fingerprint
        else:
            fingerprint = compute_fingerprint(ev.event_type, payload)

        service_ref = ev.service.strip()
        if ev.event_id:
            idempotency_key = ev.event_id
        else:
            bucket_ts = int(occurred_parsed.timestamp()) // 60 * 60
            idempotency_key = sha256_hex(
                f"{ev.source}|{service_ref}|{ev.event_type}|{bucket_ts}|{fingerprint}"
            )

        event_id = ev.event_id if ev.event_id else new_id("evt")
        return PreparedEvent(
            id=event_id,
            idempotency_key=idempotency_key,
            service_ref=service_ref,
            event_type=ev.event_type,
            environment=ev.environment,
            severity=ev.severity,
            fingerprint=fingerprint,
            occurred_at=occurred_at,
            ingested_at=ingested_at,
            payload_json=json_dumps(payload),
            source=ev.source,
        )

    def depth(self) -> int:
        return self.queue.qsize() + self._inflight

    def queue_utilization(self) -> float:
        maxsize = self.queue.maxsize or self.settings.queue_maxsize
        if maxsize <= 0:
            return 0.0
        return round(self.depth() / maxsize, 4)

    def is_full(self) -> bool:
        return self.depth() >= self.settings.queue_maxsize

    def is_saturated(self) -> bool:
        maxsize = self.queue.maxsize or self.settings.queue_maxsize
        if maxsize <= 0:
            return False
        threshold = max(0.0, min(1.0, self.settings.queue_backpressure_threshold))
        return self.depth() >= int(maxsize * threshold)

    @staticmethod
    def is_low_priority(severity: str, event_type: str) -> bool:
        return severity == "info" and event_type not in LOW_PRIORITY_EXEMPT_TYPES

    # ------------------------------------------------------------------
    # Public ingestion API
    # ------------------------------------------------------------------
    def admit_prepared(self, prepared: PreparedEvent) -> dict[str, Any]:
        """Deduplicate, apply backpressure and enqueue an already-prepared event.

        Must run on the event loop thread (queue + dedup + metrics are not
        thread-safe); CPU-heavy preparation may run in a worker thread.
        """
        key = prepared.idempotency_key

        if key in self.dedup:
            self.metrics.ingestion_deduplicated += 1
            return {
                "accepted": False,
                "deduplicated": True,
                "backpressure": False,
                "idempotency_key": key,
            }

        if self.is_full() or (
            self.is_saturated() and self.is_low_priority(prepared.severity, prepared.event_type)
        ):
            self.metrics.backpressure_rejections += 1
            self.metrics.ingestion_rejected += 1
            return {
                "accepted": False,
                "deduplicated": False,
                "backpressure": True,
                "idempotency_key": key,
            }

        try:
            self.queue.put_nowait(prepared)
        except asyncio.QueueFull:
            self.metrics.backpressure_rejections += 1
            self.metrics.ingestion_rejected += 1
            return {
                "accepted": False,
                "deduplicated": False,
                "backpressure": True,
                "idempotency_key": key,
            }

        self.dedup.add(key)
        self.metrics.ingestion_accepted += 1
        return {
            "accepted": True,
            "deduplicated": False,
            "backpressure": False,
            "idempotency_key": key,
        }

    def ingest_one(self, ev: EventIn) -> dict[str, Any]:
        return self.admit_prepared(self.prepare(ev))

    def admit_prepared_batch(
        self, prepared_events: list[PreparedEvent], rejected_validation: int = 0
    ) -> dict[str, Any]:
        accepted = 0
        deduplicated = 0
        backpressure = 0
        for prepared in prepared_events:
            result = self.admit_prepared(prepared)
            if result["accepted"]:
                accepted += 1
            elif result["deduplicated"]:
                deduplicated += 1
            elif result["backpressure"]:
                backpressure += 1
        rejected = rejected_validation + backpressure
        return {
            "accepted": accepted,
            "deduplicated": deduplicated,
            "rejected": rejected,
            "backpressure_rejected": backpressure,
            "validation_rejected": rejected_validation,
        }

    def ingest_batch(self, events: list[EventIn], rejected_validation: int = 0) -> dict[str, Any]:
        return self.admit_prepared_batch(
            [self.prepare(ev) for ev in events], rejected_validation=rejected_validation
        )

    # ------------------------------------------------------------------
    # Micro-batch writer
    # ------------------------------------------------------------------
    async def _batch_loop(self) -> None:
        loop = asyncio.get_running_loop()
        max_events = max(1, self.settings.batch_max_events)
        max_latency = max(1, self.settings.batch_max_latency_ms) / 1000.0
        while True:
            if self._stopping and self.queue.empty():
                break
            try:
                if self._stopping:
                    first = self.queue.get_nowait()
                else:
                    first = await asyncio.wait_for(self.queue.get(), timeout=0.2)
            except (asyncio.TimeoutError, asyncio.QueueEmpty):
                continue
            self._inflight += 1

            batch = [first]
            deadline = loop.time() + max_latency
            while len(batch) < max_events:
                remaining = deadline - loop.time()
                if remaining <= 0:
                    break
                try:
                    if self._stopping and not self.queue.empty():
                        item = self.queue.get_nowait()
                    else:
                        item = await asyncio.wait_for(self.queue.get(), timeout=remaining)
                except (asyncio.TimeoutError, asyncio.QueueEmpty):
                    break
                self._inflight += 1
                batch.append(item)

            try:
                await self._persist_batch_with_retry(batch)
            except Exception:
                logger.exception("Failed to persist ingestion batch of %d events", len(batch))
            finally:
                self._inflight -= len(batch)
                for _ in batch:
                    self.queue.task_done()

    async def _persist_batch_with_retry(self, batch: list[PreparedEvent]) -> None:
        last_error: Exception | None = None
        for attempt in range(3):
            try:
                await self._persist_batch(batch)
                return
            except Exception as exc:
                last_error = exc
                if attempt < 2:
                    await asyncio.sleep(0.05 * (2 ** attempt))
        if last_error:
            raise last_error

    async def _persist_batch(self, batch: list[PreparedEvent]) -> None:
        inserted_ids: list[str] = []
        created_at = now_iso()
        cache = self._service_cache
        cross_check = any(item.service_ref not in cache for item in batch)
        async with self.db.write_tx() as conn:
            by_id: set[str] | None = None
            by_name: dict[str, str] | None = None
            service_map: dict[str, str] = {}
            if cross_check:
                services = await fetch_all(conn, "SELECT id, name FROM services")
                by_id = {row["id"] for row in services}
                by_name = {row["name"]: row["id"] for row in services}
                for ref in [item.service_ref for item in batch if item.service_ref not in cache]:
                    if ref in by_id:
                        cache[ref] = ref
                    elif ref in by_name:
                        cache[ref] = by_name[ref]
            for item in batch:
                ref = item.service_ref
                if ref in service_map:
                    continue
                resolved = cache.get(ref)
                if resolved is None:
                    await execute(
                        conn,
                        "INSERT OR IGNORE INTO services (id, name, tier, owner, repo_url, created_at) "
                        "VALUES (?, ?, 'standard', '', '', ?)",
                        (ref, ref, created_at),
                    )
                    if by_id is not None:
                        by_id.add(ref)
                    if by_name is not None:
                        by_name[ref] = ref
                    cache[ref] = ref
                    resolved = ref
                service_map[ref] = resolved

            rows = [
                (
                    item.id,
                    item.idempotency_key,
                    service_map[item.service_ref],
                    item.event_type,
                    item.environment,
                    item.severity,
                    item.fingerprint,
                    item.occurred_at,
                    item.ingested_at,
                    item.payload_json,
                )
                for item in batch
            ]
            before_changes = conn.total_changes
            await conn.executemany(
                "INSERT OR IGNORE INTO events (id, idempotency_key, service_id, event_type, "
                "environment, severity, fingerprint, occurred_at, ingested_at, payload_json, "
                "processing_status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending')",
                rows,
            )
            inserted_count = conn.total_changes - before_changes
            if inserted_count > 0:
                inserted_ids = [item.id for item in batch]
                await execute(
                    conn,
                    "INSERT INTO processing_jobs (id, job_type, ref_id, status, attempts, next_run_at, "
                    "last_error, created_at) VALUES (?, 'process_event_batch', ?, 'queued', 0, ?, NULL, ?)",
                    (new_id("job"), json_dumps(inserted_ids), created_at, created_at),
                )

        if inserted_ids:
            self.metrics.events_persisted += len(inserted_ids)
            self.metrics.batches_persisted += 1
