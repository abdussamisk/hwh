"""FastAPI application factory and lifespan wiring."""

from __future__ import annotations

import asyncio
import logging
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from . import __version__
from .ai_gate import CircuitBreaker, GateMetrics, TokenBucket
from .api import router
from .config import PROJECT_ROOT, Settings, get_settings
from .db import Database
from .hindsight_memory import HindsightClientProtocol, HindsightService
from .ingestion import IngestionGateway, PreparedEvent
from .investigator import Investigator
from .llm import LLMClient, OpenAICompatibleLLMClient
from .processor import EventProcessor
from .sse import SSEBroker
from .workers import WorkerPool, build_event_batch_handler


def create_app(
    settings: Settings | None = None,
    llm_client: LLMClient | None = None,
    hindsight_client: HindsightClientProtocol | None = None,
) -> FastAPI:
    resolved_settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        logging.basicConfig(
            level=getattr(logging, resolved_settings.log_level.upper(), logging.INFO),
            format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        )
        db = Database(resolved_settings.resolved_db_path)
        await db.init()

        broker = SSEBroker(resolved_settings.sse_queue_size)
        metrics = GateMetrics()
        rate_limiter = TokenBucket(resolved_settings.ai_max_calls_per_min, 60.0)
        breaker = CircuitBreaker(
            resolved_settings.ai_breaker_failure_threshold,
            resolved_settings.ai_breaker_open_seconds,
        )
        llm: LLMClient = llm_client or OpenAICompatibleLLMClient(resolved_settings)
        hindsight = HindsightService(db, resolved_settings, client=hindsight_client)

        investigator = Investigator(
            db, resolved_settings, broker, metrics, rate_limiter, breaker, llm, hindsight=hindsight
        )
        processor = EventProcessor(db, resolved_settings, broker, metrics, rate_limiter, breaker)
        ingestion_queue: asyncio.Queue[PreparedEvent] = asyncio.Queue(
            maxsize=resolved_settings.queue_maxsize
        )
        gateway = IngestionGateway(db, resolved_settings, ingestion_queue, metrics)

        det_pool = WorkerPool(
            name="slapp-deterministic",
            db=db,
            settings=resolved_settings,
            metrics=metrics,
            job_types=["process_event_batch"],
            worker_count=resolved_settings.deterministic_workers,
            handler=build_event_batch_handler(db, processor),
        )

        async def ai_handler(job: dict) -> None:
            await investigator.run_investigation(job["ref_id"])

        ai_pool = WorkerPool(
            name="slapp-ai",
            db=db,
            settings=resolved_settings,
            metrics=metrics,
            job_types=["investigate_incident"],
            worker_count=max(1, min(2, resolved_settings.ai_workers)),
            handler=ai_handler,
        )

        app.state.settings = resolved_settings
        app.state.db = db
        app.state.broker = broker
        app.state.metrics = metrics
        app.state.rate_limiter = rate_limiter
        app.state.breaker = breaker
        app.state.llm = llm
        app.state.hindsight = hindsight
        app.state.investigator = investigator
        app.state.processor = processor
        app.state.ingestion_queue = ingestion_queue
        app.state.gateway = gateway
        app.state.det_pool = det_pool
        app.state.ai_pool = ai_pool
        app.state.started_at = time.monotonic()

        await gateway.start()
        await det_pool.start()
        await ai_pool.start()
        await hindsight.start()
        try:
            yield
        finally:
            await gateway.stop()
            await ai_pool.stop()
            await det_pool.stop()
            await hindsight.stop()
            await db.close()

    app = FastAPI(
        title="SLAPP — Service Lifecycle & Anomaly Prevention Platform",
        description=(
            "Deterministic infrastructure monitoring, change-failure correlation, "
            "pre-deploy risk gating and selective AI incident investigation."
        ),
        version=__version__,
        lifespan=lifespan,
    )

    origins = resolved_settings.cors_origin_list
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.include_router(router)

    # Optionally serve the built React dashboard from the same origin.
    dist_dir = PROJECT_ROOT / "frontend" / "dist"
    if dist_dir.is_dir() and (dist_dir / "index.html").is_file():
        app.mount("/", StaticFiles(directory=str(dist_dir), html=True), name="frontend")

    return app


app = create_app()
