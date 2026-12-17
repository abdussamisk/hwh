"""Bounded async job pools (4 deterministic workers + 2 AI workers) with
exponential backoff + jitter retries and dead_letter isolation."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Awaitable, Callable

from .ai_gate import GateMetrics
from .config import Settings
from .db import Database, execute, fetch_one
from .processor import EventProcessor
from .utils import iso_shift, now_iso

logger = logging.getLogger("slapp.workers")

JobHandler = Callable[[dict[str, Any]], Awaitable[Any]]


class WorkerPool:
    def __init__(
        self,
        *,
        name: str,
        db: Database,
        settings: Settings,
        metrics: GateMetrics,
        job_types: list[str],
        worker_count: int,
        handler: JobHandler,
    ) -> None:
        self.name = name
        self.db = db
        self.settings = settings
        self.metrics = metrics
        self.job_types = job_types
        self.worker_count = max(1, worker_count)
        self.handler = handler
        self._tasks: list[asyncio.Task[None]] = []
        self._stopping = False

    async def start(self) -> None:
        self._stopping = False
        for index in range(self.worker_count):
            task = asyncio.create_task(self._worker_loop(index), name=f"{self.name}-{index}")
            self._tasks.append(task)

    async def stop(self) -> None:
        self._stopping = True
        if not self._tasks:
            return
        done, pending = await asyncio.wait(self._tasks, timeout=5.0)
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        for task in done:
            if not task.cancelled() and task.exception() is not None:
                logger.error("Worker task error: %r", task.exception())
        self._tasks.clear()

    async def _worker_loop(self, index: int) -> None:
        poll = max(0.005, self.settings.job_poll_interval_ms / 1000.0)
        while not self._stopping:
            try:
                job = await self._claim_next()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("%s worker %d failed to poll jobs", self.name, index)
                await asyncio.sleep(poll)
                continue

            if job is None:
                await asyncio.sleep(poll)
                continue

            try:
                completed_in_handler = await self.handler(job)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning(
                    "%s job %s (%s) failed: %s", self.name, job["id"], job["job_type"], exc
                )
                await self._fail_job(job, exc)
            else:
                if completed_in_handler is not True:
                    await self._complete_job(job)

    async def _claim_next(self) -> dict[str, Any] | None:
        placeholders = ",".join("?" for _ in self.job_types)
        now = now_iso()
        # Poll on a read connection first so idle workers never contend for the
        # single write lock; only a candidate triggers a short claim tx.
        async with self.db.read() as conn:
            candidate = await fetch_one(
                conn,
                f"SELECT id FROM processing_jobs WHERE job_type IN ({placeholders}) "
                "AND status = 'queued' AND next_run_at <= ? "
                "ORDER BY created_at ASC, id ASC LIMIT 1",
                (*self.job_types, now),
            )
        if candidate is None:
            return None
        async with self.db.write_tx() as conn:
            row = await fetch_one(
                conn,
                f"SELECT * FROM processing_jobs WHERE id = ? AND job_type IN ({placeholders}) "
                "AND status = 'queued' AND next_run_at <= ?",
                (candidate["id"], *self.job_types, now),
            )
            if row is None:
                return None
            await execute(
                conn,
                "UPDATE processing_jobs SET status = 'running' WHERE id = ?",
                (row["id"],),
            )
            row["status"] = "running"
            return row

    async def _complete_job(self, job: dict[str, Any]) -> None:
        async with self.db.write_tx() as conn:
            await execute(
                conn,
                "UPDATE processing_jobs SET status = 'done', last_error = NULL WHERE id = ?",
                (job["id"],),
            )
        self.metrics.jobs_done += 1

    async def _fail_job(self, job: dict[str, Any], exc: Exception) -> None:
        error_text = f"{type(exc).__name__}: {exc}"[:1000]
        attempts = int(job.get("attempts") or 0) + 1
        max_attempts = max(1, self.settings.job_max_attempts)
        now = now_iso()
        dead = attempts >= max_attempts
        if dead:
            next_run_at = now
            status = "dead_letter"
        else:
            base = max(1, self.settings.job_backoff_base_ms) / 1000.0
            # deterministic jitter 0..50ms derived from job id + attempt
            jitter = (sum(ord(ch) for ch in f"{job['id']}:{attempts}") % 50) / 1000.0
            delay = base * (2 ** (attempts - 1)) + jitter
            next_run_at = iso_shift(now, delay)
            status = "queued"

        async with self.db.write_tx() as conn:
            await execute(
                conn,
                "UPDATE processing_jobs SET status = ?, attempts = ?, next_run_at = ?, last_error = ? "
                "WHERE id = ?",
                (status, attempts, next_run_at, error_text, job["id"]),
            )
            if dead and job["job_type"] == "process_event_batch":
                try:
                    event_ids = json.loads(job["ref_id"])
                    if isinstance(event_ids, list) and event_ids:
                        placeholders = ",".join("?" for _ in event_ids)
                        await execute(
                            conn,
                            f"UPDATE events SET processing_status = 'failed' "
                            f"WHERE id IN ({placeholders}) AND processing_status = 'pending'",
                            tuple(str(eid) for eid in event_ids),
                        )
                except (ValueError, TypeError):
                    pass

        self.metrics.jobs_failed += 1
        if dead:
            self.metrics.jobs_dead_lettered += 1


def build_event_batch_handler(db: Database, processor: EventProcessor) -> JobHandler:
    async def handle(job: dict[str, Any]) -> None:
        try:
            event_ids = json.loads(job["ref_id"])
        except (ValueError, TypeError) as exc:
            raise ValueError(f"invalid process_event_batch ref_id: {job['ref_id'][:80]}") from exc
        if not isinstance(event_ids, list) or not event_ids:
            raise ValueError("process_event_batch ref_id must be a non-empty JSON list")
        await processor.process_event_batch(
            [str(event_id) for event_id in event_ids], job_id=str(job["id"])
        )
        return True

    return handle
