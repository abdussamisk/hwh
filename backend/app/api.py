"""REST + SSE API routes (all under /api/v1)."""

from __future__ import annotations

import asyncio
import hmac
import time
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse

from . import __version__
from .config import Settings
from .correlation import correlation_score, historical_failure_rate
from .db import Database, execute, fetch_all, fetch_one
from .models import (
    DependencyIn,
    EventIn,
    FeedbackIn,
    MemoryReflectIn,
    RiskEvaluateIn,
    ServiceIn,
)
from .risk import evaluate_predeploy_risk, normalize_change_type
from .security import verify_bearer_token, verify_hmac_signature
from .serializers import (
    change_public,
    correlation_public,
    incident_public,
    incident_sse,
    investigation_public,
)
from .sse import SSEBroker
from .topology import get_blast_radius, load_graph, public_blast_radius, resolve_service
from .utils import new_id, now_iso, sha256_hex, slugify

router = APIRouter(prefix="/api/v1")


# ----------------------------------------------------------------------
# Dependencies / state accessors
# ----------------------------------------------------------------------
def _settings(request: Request) -> Settings:
    return request.app.state.settings


def _db(request: Request) -> Database:
    return request.app.state.db


def require_auth(request: Request) -> None:
    settings = _settings(request)
    if not settings.api_key:
        return
    header_auth = request.headers.get("authorization")
    header_key = request.headers.get("x-api-key")
    ok = verify_bearer_token(header_auth, settings.api_key)
    if not ok and header_key:
        ok = hmac.compare_digest(header_key.strip(), settings.api_key)
    if not ok:
        raise HTTPException(
            status_code=401,
            detail="Invalid or missing API key (Authorization: Bearer <key>)",
            headers={"WWW-Authenticate": "Bearer"},
        )


def _check_sse_auth(request: Request) -> None:
    settings = _settings(request)
    if not settings.api_key:
        return
    header_auth = request.headers.get("authorization")
    query_key = request.query_params.get("api_key")
    ok = verify_bearer_token(header_auth, settings.api_key)
    if not ok and query_key:
        ok = hmac.compare_digest(query_key.strip(), settings.api_key)
    if not ok:
        raise HTTPException(status_code=401, detail="Invalid or missing API key")


def _check_webhook_signature(request: Request, body: bytes) -> None:
    settings = _settings(request)
    if not settings.webhook_secret:
        return
    signature = request.headers.get("x-slapp-signature")
    if not verify_hmac_signature(body, signature, settings.webhook_secret):
        raise HTTPException(status_code=401, detail="Invalid or missing X-SLAPP-Signature")


# ----------------------------------------------------------------------
# Health & metrics
# ----------------------------------------------------------------------
@router.get("/health")
async def health(request: Request) -> dict[str, Any]:
    db: Database = _db(request)
    mode = await db.journal_mode()
    tables = await db.table_names()
    uptime = time.monotonic() - request.app.state.started_at
    return {
        "status": "ok" if mode == "wal" else "degraded",
        "db_mode": mode,
        "db_path": str(_settings(request).resolved_db_path),
        "tables": tables,
        "table_count": len(tables),
        "uptime_seconds": round(uptime, 3),
        "version": __version__,
    }


@router.get("/metrics/pipeline", dependencies=[Depends(require_auth)])
async def pipeline_metrics(request: Request) -> dict[str, Any]:
    db: Database = _db(request)
    metrics = request.app.state.metrics
    queue: asyncio.Queue[Any] = request.app.state.ingestion_queue
    gateway = request.app.state.gateway
    breaker = request.app.state.breaker
    broker: SSEBroker = request.app.state.broker
    maxsize = queue.maxsize or _settings(request).queue_maxsize
    depth = gateway.depth()

    job_rows = await db.fetch_all(
        "SELECT job_type, status, COUNT(*) AS count FROM processing_jobs GROUP BY job_type, status"
    )
    job_counts = {f"{row['job_type']}:{row['status']}": int(row["count"]) for row in job_rows}
    dlq_row = await db.fetch_one(
        "SELECT COUNT(*) AS count FROM processing_jobs WHERE status = 'dead_letter'"
    )
    pending_events_row = await db.fetch_one(
        "SELECT COUNT(*) AS count FROM events WHERE processing_status = 'pending'"
    )

    return {
        "queue_depth": depth,
        "queue_capacity": maxsize,
        "queue_utilization": round(depth / maxsize, 4) if maxsize else 0.0,
        "backpressure_threshold": _settings(request).queue_backpressure_threshold,
        "dlq_count": int(dlq_row["count"]) if dlq_row else 0,
        "ai_breaker": breaker.state(),
        "ai_breaker_detail": breaker.snapshot(),
        "cache_hit_rate": metrics.cache_hit_rate,
        "ai_cache_hits": metrics.cache_hits,
        "ai_cache_misses": metrics.cache_misses,
        "ai_calls_total": metrics.llm_calls,
        "ai_successes": metrics.llm_successes,
        "ai_failures": metrics.llm_failures,
        "hot_path_ai_calls": metrics.hot_path_ai_calls,
        "gate_evaluations": metrics.gate_evaluations,
        "gate_enqueued": metrics.gate_enqueued,
        "gate_threshold_failed": metrics.gate_threshold_failed,
        "gate_escalation_skipped": metrics.gate_escalation_skipped,
        "gate_blocked_breaker": metrics.gate_blocked_breaker,
        "gate_blocked_rate_limit": metrics.gate_blocked_rate_limit,
        "fallback_written": metrics.fallback_written,
        "ingestion_accepted": metrics.ingestion_accepted,
        "ingestion_deduplicated": metrics.ingestion_deduplicated,
        "ingestion_rejected": metrics.ingestion_rejected,
        "backpressure_rejections": metrics.backpressure_rejections,
        "events_persisted": metrics.events_persisted,
        "batches_persisted": metrics.batches_persisted,
        "pending_events": int(pending_events_row["count"]) if pending_events_row else 0,
        "jobs_done": metrics.jobs_done,
        "jobs_failed": metrics.jobs_failed,
        "jobs_dead_lettered": metrics.jobs_dead_lettered,
        "jobs": job_counts,
        "sse_subscribers": broker.subscriber_count,
        "ai_concurrency_limit": request.app.state.ai_pool.worker_count,
        "deterministic_worker_count": request.app.state.det_pool.worker_count,
        "hindsight": await request.app.state.hindsight.health(live_check=False),
    }


# ----------------------------------------------------------------------
# Ingestion (zero AI on hot path)
# ----------------------------------------------------------------------
@router.post("/events", dependencies=[Depends(require_auth)])
async def ingest_event(request: Request) -> JSONResponse:
    raw_body = await request.body()
    _check_webhook_signature(request, raw_body)
    try:
        payload = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"Invalid JSON body: {exc}") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=422, detail="Event body must be a JSON object")
    gateway = request.app.state.gateway

    def _validate_and_prepare() -> Any:
        try:
            event = EventIn.model_validate(payload)
        except Exception as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return gateway.prepare(event)

    # CPU-heavy validation/redaction runs off the event loop so ingestion I/O
    # and persistence continue concurrently under load.
    prepared = await asyncio.to_thread(_validate_and_prepare)
    result = gateway.admit_prepared(prepared)
    if result["backpressure"]:
        return JSONResponse(
            status_code=429,
            content={
                "status": "rejected",
                "reason": "queue_backpressure",
                "idempotency_key": result["idempotency_key"],
                "deduplicated": False,
                "retry_after_seconds": 5,
            },
            headers={"Retry-After": "5"},
        )
    return JSONResponse(
        status_code=202,
        content={
            "status": "duplicate" if result["deduplicated"] else "accepted",
            "idempotency_key": result["idempotency_key"],
            "deduplicated": bool(result["deduplicated"]),
        },
    )


@router.post("/events/batch", dependencies=[Depends(require_auth)])
async def ingest_event_batch(request: Request) -> JSONResponse:
    raw_body = await request.body()
    _check_webhook_signature(request, raw_body)
    try:
        payload = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"Invalid JSON body: {exc}") from exc

    if isinstance(payload, dict):
        raw_events = payload.get("events")
    else:
        raw_events = payload
    if not isinstance(raw_events, list):
        raise HTTPException(status_code=422, detail="Body must be a JSON list or {\"events\": [...]}")
    if len(raw_events) > 500:
        raise HTTPException(status_code=422, detail="Batch may contain at most 500 events")

    gateway = request.app.state.gateway

    def _validate_and_prepare_batch() -> tuple[list[Any], int]:
        prepared_events: list[Any] = []
        validation_rejected = 0
        for raw_event in raw_events:
            if not isinstance(raw_event, dict):
                validation_rejected += 1
                continue
            try:
                valid = EventIn.model_validate(raw_event)
            except Exception:
                validation_rejected += 1
                continue
            prepared_events.append(gateway.prepare(valid))
        return prepared_events, validation_rejected

    prepared_events, validation_rejected = await asyncio.to_thread(_validate_and_prepare_batch)
    result = gateway.admit_prepared_batch(
        prepared_events, rejected_validation=validation_rejected
    )
    body = {
        "accepted": result["accepted"],
        "deduplicated": result["deduplicated"],
        "rejected": result["rejected"],
        "backpressure_rejected": result["backpressure_rejected"],
        "validation_rejected": result["validation_rejected"],
    }
    if result["accepted"] == 0 and result["deduplicated"] == 0 and result["backpressure_rejected"] > 0:
        body["retry_after_seconds"] = 5
        return JSONResponse(status_code=429, content=body, headers={"Retry-After": "5"})
    return JSONResponse(status_code=202, content=body)


# ----------------------------------------------------------------------
# Services, dependencies, topology, changes
# ----------------------------------------------------------------------
@router.post("/services", dependencies=[Depends(require_auth)])
async def upsert_service(body: ServiceIn, request: Request) -> dict[str, Any]:
    db = _db(request)
    async with db.write_tx() as conn:
        existing = None
        if body.id:
            existing = await fetch_one(conn, "SELECT * FROM services WHERE id = ?", (body.id,))
        if existing is None:
            existing = await fetch_one(conn, "SELECT * FROM services WHERE name = ?", (body.name,))
        if existing:
            await execute(
                conn,
                "UPDATE services SET name = ?, tier = ?, owner = ?, repo_url = ? WHERE id = ?",
                (body.name, body.tier, body.owner, body.repo_url, existing["id"]),
            )
            service = await fetch_one(conn, "SELECT * FROM services WHERE id = ?", (existing["id"],))
        else:
            service_id = body.id.strip() if body.id and body.id.strip() else slugify(body.name)
            clash = await fetch_one(conn, "SELECT id FROM services WHERE id = ?", (service_id,))
            if clash:
                service_id = f"{service_id}-{sha256_hex(body.name)[:6]}"
            await execute(
                conn,
                "INSERT INTO services (id, name, tier, owner, repo_url, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (service_id, body.name, body.tier, body.owner, body.repo_url, now_iso()),
            )
            service = await fetch_one(conn, "SELECT * FROM services WHERE id = ?", (service_id,))
    return {"service": service}


@router.get("/services", dependencies=[Depends(require_auth)])
async def list_services(request: Request) -> dict[str, Any]:
    db = _db(request)
    items = await db.fetch_all(
        "SELECT s.*, "
        "(SELECT COUNT(*) FROM incidents i WHERE i.primary_service_id = s.id AND i.status IN ('open','investigating')) AS active_incidents, "
        "(SELECT COALESCE(MAX(risk_score), 0) FROM incidents i WHERE i.primary_service_id = s.id AND i.status IN ('open','investigating')) AS max_risk_score "
        "FROM services s ORDER BY s.name"
    )
    return {"items": items, "total": len(items)}


@router.post("/dependencies", dependencies=[Depends(require_auth)])
async def upsert_dependency(body: DependencyIn, request: Request) -> dict[str, Any]:
    db = _db(request)
    async with db.write_tx() as conn:
        upstream = await resolve_service(conn, body.upstream_service_id)
        downstream = await resolve_service(conn, body.downstream_service_id)
        if upstream is None:
            raise HTTPException(status_code=404, detail=f"Upstream service not found: {body.upstream_service_id}")
        if downstream is None:
            raise HTTPException(status_code=404, detail=f"Downstream service not found: {body.downstream_service_id}")
        if upstream["id"] == downstream["id"]:
            raise HTTPException(status_code=422, detail="A service cannot depend on itself")
        await execute(
            conn,
            "INSERT INTO service_dependencies (upstream_service_id, downstream_service_id, dependency_type, criticality) "
            "VALUES (?, ?, ?, ?) ON CONFLICT(upstream_service_id, downstream_service_id) DO UPDATE SET "
            "dependency_type = excluded.dependency_type, criticality = excluded.criticality",
            (upstream["id"], downstream["id"], body.dependency_type, body.criticality),
        )
        edge = await fetch_one(
            conn,
            "SELECT * FROM service_dependencies WHERE upstream_service_id = ? AND downstream_service_id = ?",
            (upstream["id"], downstream["id"]),
        )
    return {"edge": edge}


@router.get("/topology", dependencies=[Depends(require_auth)])
async def topology(request: Request) -> dict[str, Any]:
    db = _db(request)
    async with db.read() as conn:
        graph = await load_graph(conn)
        active_rows = await fetch_all(
            conn,
            "SELECT primary_service_id, COUNT(*) AS active_incidents, MAX(risk_score) AS max_risk_score, "
            "SUM(CASE WHEN severity = 'critical' THEN 1 ELSE 0 END) AS critical_incidents "
            "FROM incidents WHERE status IN ('open', 'investigating') GROUP BY primary_service_id",
        )
    active_map = {row["primary_service_id"]: row for row in active_rows}
    nodes = []
    for svc in graph["services"]:
        active = active_map.get(svc["id"])
        active_count = int(active["active_incidents"]) if active else 0
        max_risk = float(active["max_risk_score"]) if active and active["max_risk_score"] is not None else 0.0
        critical_count = int(active["critical_incidents"] or 0) if active else 0
        if active_count == 0:
            status = "healthy"
        elif max_risk >= 70.0 or critical_count > 0:
            status = "critical"
        else:
            status = "degraded"
        nodes.append(
            {
                **svc,
                "status": status,
                "active_incidents": active_count,
                "max_risk_score": max_risk,
            }
        )
    return {"nodes": nodes, "edges": graph["edges"]}


@router.get("/changes", dependencies=[Depends(require_auth)])
async def list_changes(
    request: Request,
    service: str | None = Query(default=None),
    change_type: str | None = Query(default=None),
    status: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    db = _db(request)
    where: list[str] = []
    params: list[Any] = []
    if service:
        row = await db.fetch_one(
            "SELECT id FROM services WHERE id = ? OR name = ? LIMIT 1", (service, service)
        )
        if row is None:
            return {"items": [], "total": 0}
        where.append("ch.service_id = ?")
        params.append(row["id"])
    if change_type:
        try:
            normalized = normalize_change_type(change_type)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        where.append("ch.change_type = ?")
        params.append(normalized)
    if status:
        if status not in ("success", "failed", "rolled_back"):
            raise HTTPException(status_code=422, detail="status must be success, failed or rolled_back")
        where.append("ch.status = ?")
        params.append(status)
    where_sql = ("WHERE " + " AND ".join(where)) if where else ""

    total_row = await db.fetch_one(f"SELECT COUNT(*) AS total FROM changes ch {where_sql}", tuple(params))
    total = int(total_row["total"]) if total_row else 0
    rows = await db.fetch_all(
        "SELECT ch.*, s.name AS service_name, e.environment AS environment FROM changes ch "
        "LEFT JOIN services s ON s.id = ch.service_id "
        "LEFT JOIN events e ON e.id = ch.event_id "
        f"{where_sql} ORDER BY ch.occurred_at DESC, ch.id DESC LIMIT ? OFFSET ?",
        (*params, limit, offset),
    )
    return {"items": [change_public(row) for row in rows], "total": total}


# ----------------------------------------------------------------------
# Pre-deploy risk gate (deterministic, zero AI)
# ----------------------------------------------------------------------
@router.post("/risk/evaluate", dependencies=[Depends(require_auth)])
async def risk_evaluate(body: RiskEvaluateIn, request: Request) -> dict[str, Any]:
    ref = body.service_id or body.service
    if not ref or not ref.strip():
        raise HTTPException(status_code=422, detail="service or service_id is required")
    db = _db(request)
    try:
        async with db.read() as conn:
            result = await evaluate_predeploy_risk(
                conn,
                service_ref=body.service,
                service_id=body.service_id,
                change_type=body.change_type,
                changed_components=body.changed_components,
                environment=body.environment,
            )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return result


# ----------------------------------------------------------------------
# Incidents
# ----------------------------------------------------------------------
async def _incident_detail_data(db: Database, incident_id: str) -> dict[str, Any] | None:
    async with db.read() as conn:
        incident_row = await fetch_one(
            conn,
            "SELECT i.*, s.name AS primary_service_name FROM incidents i "
            "LEFT JOIN services s ON s.id = i.primary_service_id WHERE i.id = ?",
            (incident_id,),
        )
        if incident_row is None:
            return None
        corr_rows = await fetch_all(
            conn,
            "SELECT ic.*, ch.service_id AS change_service_id, ch.change_type, ch.actor, "
            "ch.commit_sha, ch.version_tag, ch.changed_components_json, ch.diff_summary, "
            "ch.status AS change_status, ch.pre_risk_score, ch.occurred_at AS change_occurred_at, "
            "s.name AS change_service_name "
            "FROM incident_correlations ic "
            "JOIN changes ch ON ch.id = ic.change_id "
            "LEFT JOIN services s ON s.id = ch.service_id "
            "WHERE ic.incident_id = ? "
            "ORDER BY ic.correlation_score DESC, ic.temporal_distance_sec ASC, ic.change_id ASC",
            (incident_id,),
        )
        ai_row = await fetch_one(
            conn,
            "SELECT * FROM ai_investigations WHERE incident_id = ? "
            "ORDER BY created_at DESC, id DESC LIMIT 1",
            (incident_id,),
        )
        radius = await get_blast_radius(conn, incident_row["primary_service_id"], 3)
    return {
        "incident": incident_public(incident_row),
        "correlations": [correlation_public(row) for row in corr_rows],
        "ai_investigation": investigation_public(ai_row),
        "blast_radius": public_blast_radius(radius),
    }


@router.get("/incidents", dependencies=[Depends(require_auth)])
async def list_incidents(
    request: Request,
    status: str | None = Query(default=None),
    min_risk: float = Query(default=0.0, ge=0.0, le=100.0),
    service: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    db = _db(request)
    where: list[str] = ["i.risk_score >= ?"]
    params: list[Any] = [min_risk]
    if status:
        statuses = [s.strip() for s in status.split(",") if s.strip()]
        allowed = {"open", "investigating", "mitigated", "resolved"}
        if not statuses or any(s not in allowed for s in statuses):
            raise HTTPException(status_code=422, detail="Invalid status filter")
        placeholders = ",".join("?" for _ in statuses)
        where.append(f"i.status IN ({placeholders})")
        params.extend(statuses)
    if service:
        row = await db.fetch_one(
            "SELECT id FROM services WHERE id = ? OR name = ? LIMIT 1", (service, service)
        )
        if row is None:
            return {"items": [], "total": 0}
        where.append("i.primary_service_id = ?")
        params.append(row["id"])
    where_sql = "WHERE " + " AND ".join(where)

    total_row = await db.fetch_one(f"SELECT COUNT(*) AS total FROM incidents i {where_sql}", tuple(params))
    total = int(total_row["total"]) if total_row else 0
    rows = await db.fetch_all(
        "SELECT i.*, s.name AS primary_service_name FROM incidents i "
        "LEFT JOIN services s ON s.id = i.primary_service_id "
        f"{where_sql} ORDER BY i.risk_score DESC, i.last_seen_at DESC, i.id DESC LIMIT ? OFFSET ?",
        (*params, limit, offset),
    )
    ids = [row["id"] for row in rows]
    top_by_incident: dict[str, dict[str, Any]] = {}
    if ids:
        placeholders = ",".join("?" for _ in ids)
        corr_rows = await db.fetch_all(
            "SELECT ic.*, ch.service_id AS change_service_id, ch.change_type, ch.actor, "
            "ch.commit_sha, ch.version_tag, ch.changed_components_json, ch.diff_summary, "
            "ch.status AS change_status, ch.pre_risk_score, ch.occurred_at AS change_occurred_at, "
            "s.name AS change_service_name "
            "FROM incident_correlations ic "
            "JOIN changes ch ON ch.id = ic.change_id "
            "LEFT JOIN services s ON s.id = ch.service_id "
            f"WHERE ic.incident_id IN ({placeholders}) "
            "ORDER BY ic.correlation_score DESC, ic.temporal_distance_sec ASC, ic.change_id ASC",
            tuple(ids),
        )
        for corr in corr_rows:
            inc_id = corr["incident_id"]
            if inc_id not in top_by_incident:
                top_by_incident[inc_id] = correlation_public(corr)
    items = []
    for row in rows:
        item = incident_public(row)
        item["top_correlation"] = top_by_incident.get(row["id"])
        items.append(item)
    return {"items": items, "total": total}


@router.get("/incidents/{incident_id}", dependencies=[Depends(require_auth)])
async def get_incident(incident_id: str, request: Request) -> dict[str, Any]:
    data = await _incident_detail_data(_db(request), incident_id)
    if data is None:
        raise HTTPException(status_code=404, detail=f"Incident not found: {incident_id}")
    return data


@router.post("/incidents/{incident_id}/investigate", dependencies=[Depends(require_auth)])
async def manual_investigate(incident_id: str, request: Request) -> JSONResponse:
    db = _db(request)
    broker: SSEBroker = request.app.state.broker
    metrics = request.app.state.metrics
    async with db.write_tx() as conn:
        incident = await fetch_one(
            conn,
            "SELECT i.*, s.name AS primary_service_name FROM incidents i "
            "LEFT JOIN services s ON s.id = i.primary_service_id WHERE i.id = ?",
            (incident_id,),
        )
        if incident is None:
            raise HTTPException(status_code=404, detail=f"Incident not found: {incident_id}")
        existing = await fetch_one(
            conn,
            "SELECT id FROM processing_jobs WHERE job_type = 'investigate_incident' "
            "AND ref_id = ? AND status IN ('queued', 'running') ORDER BY created_at DESC LIMIT 1",
            (incident_id,),
        )
        if existing:
            job_id = existing["id"]
            ai_status = incident["ai_status"]
            already = True
        else:
            job_id = new_id("job")
            now = now_iso()
            await execute(
                conn,
                "INSERT INTO processing_jobs (id, job_type, ref_id, status, attempts, next_run_at, "
                "last_error, created_at) VALUES (?, 'investigate_incident', ?, 'queued', 0, ?, NULL, ?)",
                (job_id, incident_id, now, now),
            )
            await execute(
                conn, "UPDATE incidents SET ai_status = 'queued' WHERE id = ?", (incident_id,)
            )
            incident["ai_status"] = "queued"
            ai_status = "queued"
            already = False
            metrics.gate_enqueued += 1
    if not already:
        await broker.publish("incident_updated", incident_sse(incident))
    return JSONResponse(
        status_code=202,
        content={"ai_status": ai_status, "job_id": job_id, "already_queued": already},
    )


@router.patch("/incidents/{incident_id}/feedback", dependencies=[Depends(require_auth)])
async def incident_feedback(incident_id: str, body: FeedbackIn, request: Request) -> dict[str, Any]:
    db = _db(request)
    broker: SSEBroker = request.app.state.broker
    settings = _settings(request)
    fields_set = body.model_fields_set
    updated_weights: list[dict[str, Any]] = []

    async with db.write_tx() as conn:
        incident = await fetch_one(
            conn,
            "SELECT i.*, s.name AS primary_service_name FROM incidents i "
            "LEFT JOIN services s ON s.id = i.primary_service_id WHERE i.id = ?",
            (incident_id,),
        )
        if incident is None:
            raise HTTPException(status_code=404, detail=f"Incident not found: {incident_id}")

        corr_rows = await fetch_all(
            conn,
            "SELECT ic.*, ch.service_id, ch.change_type, ch.status AS change_status "
            "FROM incident_correlations ic JOIN changes ch ON ch.id = ic.change_id "
            "WHERE ic.incident_id = ?",
            (incident_id,),
        )
        pairs: dict[tuple[str, str], dict[str, Any]] = {}
        for row in corr_rows:
            pair = (row["service_id"], row["change_type"])
            if pair not in pairs:
                pairs[pair] = {
                    "service_id": row["service_id"],
                    "change_type": row["change_type"],
                    "previous_hist_rate": round(
                        await historical_failure_rate(conn, pair[0], pair[1], settings.cold_hist_rate), 4
                    ),
                }

        if "confirmed_change_id" in fields_set:
            if body.confirmed_change_id is None:
                await execute(
                    conn,
                    "UPDATE incident_correlations SET confirmed_by_operator = NULL WHERE incident_id = ?",
                    (incident_id,),
                )
            else:
                match = next(
                    (r for r in corr_rows if r["change_id"] == body.confirmed_change_id), None
                )
                if match is None:
                    raise HTTPException(
                        status_code=404,
                        detail="confirmed_change_id is not correlated with this incident",
                    )
                await execute(
                    conn,
                    "UPDATE incident_correlations SET confirmed_by_operator = "
                    "CASE WHEN change_id = ? THEN 1 ELSE 0 END WHERE incident_id = ?",
                    (body.confirmed_change_id, incident_id),
                )

        # Recompute correlation scores with updated historical weights.
        for row in corr_rows:
            fresh_rate = await historical_failure_rate(conn, row["service_id"], row["change_type"], settings.cold_hist_rate)
            fail_bonus = 1.0 if row["change_status"] == "failed" or row["change_type"] == "infra" else 0.3
            new_score = correlation_score(
                float(row["temporal_distance_sec"]), int(row["topology_hops"]), fresh_rate, fail_bonus
            )
            await execute(
                conn,
                "UPDATE incident_correlations SET correlation_score = ? WHERE id = ?",
                (new_score, row["id"]),
            )

        for (svc_id, ch_type), info in pairs.items():
            new_rate = await historical_failure_rate(conn, svc_id, ch_type, settings.cold_hist_rate)
            total_row = await fetch_one(
                conn,
                "SELECT COUNT(*) AS total FROM changes WHERE service_id = ? AND change_type = ?",
                (svc_id, ch_type),
            )
            confirmed_row = await fetch_one(
                conn,
                "SELECT COUNT(DISTINCT c.id) AS confirmed FROM changes c "
                "JOIN incident_correlations ic ON ic.change_id = c.id "
                "WHERE c.service_id = ? AND c.change_type = ? AND ic.confirmed_by_operator = 1",
                (svc_id, ch_type),
            )
            updated_weights.append(
                {
                    "service_id": svc_id,
                    "change_type": ch_type,
                    "previous_hist_rate": info["previous_hist_rate"],
                    "new_hist_rate": round(new_rate, 4),
                    "confirmed_changes": int(confirmed_row["confirmed"]) if confirmed_row else 0,
                    "total_changes": int(total_row["total"]) if total_row else 0,
                }
            )

        if body.status is not None:
            now = now_iso()
            if body.status in ("resolved", "mitigated"):
                await execute(
                    conn,
                    "UPDATE incidents SET status = ?, resolved_at = COALESCE(resolved_at, ?), last_seen_at = ? "
                    "WHERE id = ?",
                    (body.status, now, incident["last_seen_at"], incident_id),
                )
            else:
                await execute(
                    conn,
                    "UPDATE incidents SET status = ?, resolved_at = NULL WHERE id = ?",
                    (body.status, incident_id),
                )
        incident_row = await fetch_one(
            conn,
            "SELECT i.*, s.name AS primary_service_name FROM incidents i "
            "LEFT JOIN services s ON s.id = i.primary_service_id WHERE i.id = ?",
            (incident_id,),
        )

        retain_result: dict[str, Any] = {"queued": False, "reason": "not_verified_for_retain"}
        hindsight = getattr(request.app.state, "hindsight", None)
        trigger_reason: str | None = None
        if "confirmed_change_id" in fields_set and body.confirmed_change_id is not None:
            trigger_reason = "confirmed_root_cause"
        elif body.status == "resolved":
            trigger_reason = "incident_resolved"
        elif body.status == "mitigated":
            trigger_reason = "incident_mitigated"

        if hindsight is not None and trigger_reason is not None:
            retain_result = await hindsight.enqueue_incident_retain(
                conn,
                incident_id,
                trigger_reason=trigger_reason,
                operator_notes=body.notes,
            )

    await broker.publish("incident_updated", incident_sse(incident_row))
    return {
        "incident": incident_public(incident_row),
        "updated_weights": updated_weights,
        "hindsight_retain": retain_result,
    }


# ----------------------------------------------------------------------
# Hindsight Long-Term Memory (Health & Explicit Manual Reflect)
# ----------------------------------------------------------------------
@router.get("/memory/health", dependencies=[Depends(require_auth)])
async def memory_health(
    request: Request,
    live: bool = Query(default=False),
) -> dict[str, Any]:
    hindsight = request.app.state.hindsight
    return await hindsight.health(live_check=live)


@router.post("/memory/reflect", dependencies=[Depends(require_auth)])
async def memory_reflect(body: MemoryReflectIn, request: Request) -> dict[str, Any]:
    hindsight = request.app.state.hindsight
    return await hindsight.reflect(
        query=body.query,
        service=body.service,
        environment=body.environment,
        budget=body.budget,
    )


# ----------------------------------------------------------------------
# SSE stream
# ----------------------------------------------------------------------
@router.get("/stream/incidents")
async def stream_incidents(request: Request) -> StreamingResponse:
    _check_sse_auth(request)
    broker: SSEBroker = request.app.state.broker
    heartbeat = max(1.0, _settings(request).sse_heartbeat_seconds)

    async def event_generator():
        queue = broker.subscribe()
        try:
            yield ": connected\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    message = await asyncio.wait_for(queue.get(), timeout=heartbeat)
                except asyncio.TimeoutError:
                    yield ": heartbeat\n\n"
                    continue
                except asyncio.CancelledError:
                    raise
                yield SSEBroker.encode(message["event"], message["data"])
        finally:
            broker.unsubscribe(queue)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
