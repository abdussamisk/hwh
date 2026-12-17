"""Isolated Hindsight AI long-term operational memory integration for SLAPP.

Hindsight serves ONLY as persistent operational memory (Retain, Recall, Reflect).
It is NOT a second SLAPP investigator agent and NEVER sits on the ingestion hot
path or inside deterministic risk scoring / correlation. All failures are
isolated from SLAPP's primary AI breaker and SQLite state.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from hindsight_client import Hindsight

from .ai_gate import CircuitBreaker
from .config import Settings
from .db import Database, execute, fetch_all, fetch_one
from .security import redact_string, redact_value
from .serializers import parse_list_json
from .utils import iso_shift, json_dumps, json_loads, new_id, now_iso, sha256_hex

logger = logging.getLogger("slapp.hindsight")

MAX_RECALL_ITEMS = 5
MAX_RECALL_TEXT_CHARS = 500
MAX_RECALLED_CONTEXT_CHARS = 2600
VALID_RETAIN_TRIGGER_REASONS = ("confirmed_root_cause", "incident_resolved", "incident_mitigated")
# Interval (seconds) at which submitted async Retain operations are polled to
# completion. Retain is fire-and-forget on submission; status polling is what
# drives an outbox job from "submitted" to "completed"/"failed".
SUBMITTED_OP_REFRESH_INTERVAL_SECONDS = 2.0


def _sanitize_error(exc: Exception, api_key: str = "") -> str:
    text = f"{type(exc).__name__}: {exc}"
    if api_key:
        text = text.replace(api_key, "[REDACTED]")
    return redact_string(text)[:400]


def _val(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def deterministic_operation_uuid(incident_id: str, content_hash: str) -> str:
    """Return a deterministic UUID string for idempotent Hindsight async Retain."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"slapp:retain:{incident_id}:{content_hash}"))


def build_scope_tags(
    *,
    project_scope: str,
    environment: str | None = None,
    service_id: str | None = None,
    extra_services: list[str] | None = None,
    change_type: str | None = None,
) -> list[str]:
    """Build non-empty, deterministic scope tags for Hindsight isolation."""
    proj = (project_scope or "slapp").strip().lower() or "slapp"
    tags = [f"project:{proj}"]
    env = (environment or "").strip().lower()
    if env:
        tags.append(f"env:{env}")
    svc = (service_id or "").strip().lower()
    if svc:
        tags.append(f"service:{svc}")
    for affected in (extra_services or [])[:5]:
        cleaned = str(affected).strip().lower()
        if cleaned and cleaned != svc:
            tag = f"affected:{cleaned}"
            if tag not in tags:
                tags.append(tag)
    ch = (change_type or "").strip().lower()
    if ch and ch != "none":
        tags.append(f"change_type:{ch}")
    return tags


def build_recall_filter_tags(
    *,
    project_scope: str,
    environment: str | None = None,
) -> list[str]:
    """Strict scope filter tags for Recall/Reflect (never empty)."""
    proj = (project_scope or "slapp").strip().lower() or "slapp"
    tags = [f"project:{proj}"]
    env = (environment or "").strip().lower()
    if env and env != "unknown":
        tags.append(f"env:{env}")
    return tags


class HindsightClientProtocol(Protocol):
    async def aretain(
        self,
        *,
        bank_id: str,
        content: str,
        timestamp: str | None,
        context: str,
        document_id: str,
        metadata: dict[str, str],
        tags: list[str],
        update_mode: str,
        retain_async: bool,
        operation_id: str,
        timeout: float,
    ) -> Any: ...

    async def arecall(
        self,
        *,
        bank_id: str,
        query: str,
        max_tokens: int,
        budget: str,
        tags: list[str],
        tags_match: Literal["any", "all", "any_strict", "all_strict", "exact"],
        timeout: float,
    ) -> Any: ...

    async def areflect(
        self,
        *,
        bank_id: str,
        query: str,
        budget: str,
        context: str | None,
        max_tokens: int,
        tags: list[str],
        tags_match: Literal["any", "all", "any_strict", "all_strict", "exact"],
        include_facts: bool,
        timeout: float,
    ) -> Any: ...

    async def get_operation_status(
        self, *, bank_id: str, operation_id: str, timeout: float
    ) -> Any: ...

    async def health(self, *, timeout: float) -> Any: ...

    async def aclose(self) -> None: ...


class SDKHindsightClient:
    """Thin async adapter over the official hindsight-client SDK (v1.3.x)."""

    def __init__(self, base_url: str, api_key: str, timeout: float) -> None:
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key.strip() or None
        self._timeout = max(0.5, float(timeout))
        self._client = Hindsight(
            base_url=self._base_url,
            api_key=self._api_key,
            timeout=self._timeout,
            user_agent="slapp/0.1.0",
            max_attempts=1,
        )

    async def aretain(
        self,
        *,
        bank_id: str,
        content: str,
        timestamp: str | None,
        context: str,
        document_id: str,
        metadata: dict[str, str],
        tags: list[str],
        update_mode: str,
        retain_async: bool,
        operation_id: str,
        timeout: float,
    ) -> Any:
        return await asyncio.wait_for(
            self._client.aretain(
                bank_id=bank_id,
                content=content,
                timestamp=timestamp,
                context=context,
                document_id=document_id,
                metadata=metadata,
                tags=tags,
                update_mode=update_mode,
                retain_async=retain_async,
                operation_id=operation_id if retain_async else None,
            ),
            timeout=timeout,
        )

    async def arecall(
        self,
        *,
        bank_id: str,
        query: str,
        max_tokens: int,
        budget: str,
        tags: list[str],
        tags_match: Literal["any", "all", "any_strict", "all_strict", "exact"],
        timeout: float,
    ) -> Any:
        return await asyncio.wait_for(
            self._client.arecall(
                bank_id=bank_id,
                query=query,
                max_tokens=max_tokens,
                budget=budget,
                tags=tags,
                tags_match=tags_match,
            ),
            timeout=timeout,
        )

    async def areflect(
        self,
        *,
        bank_id: str,
        query: str,
        budget: str,
        context: str | None,
        max_tokens: int,
        tags: list[str],
        tags_match: Literal["any", "all", "any_strict", "all_strict", "exact"],
        include_facts: bool,
        timeout: float,
    ) -> Any:
        return await asyncio.wait_for(
            self._client.areflect(
                bank_id=bank_id,
                query=query,
                budget=budget,
                context=context,
                max_tokens=max_tokens,
                tags=tags,
                tags_match=tags_match,
                include_facts=include_facts,
            ),
            timeout=timeout,
        )

    async def get_operation_status(
        self, *, bank_id: str, operation_id: str, timeout: float
    ) -> Any:
        return await asyncio.wait_for(
            self._client.operations.get_operation_status(
                bank_id=bank_id,
                operation_id=operation_id,
                _request_timeout=timeout,
            ),
            timeout=timeout,
        )

    async def health(self, *, timeout: float) -> Any:
        return await asyncio.wait_for(
            self._client.monitoring.health_endpoint_health_get(_request_timeout=timeout),
            timeout=timeout,
        )

    async def aclose(self) -> None:
        await self._client.aclose()


@dataclass
class HindsightMetrics:
    retain_enqueued: int = 0
    retain_deduplicated: int = 0
    retain_submitted: int = 0
    retain_completed: int = 0
    retain_failed: int = 0
    retain_dead_lettered: int = 0
    retain_total_ms: int = 0
    recall_calls: int = 0
    recall_hits: int = 0
    recall_empty: int = 0
    recall_failures: int = 0
    recall_skipped_disabled: int = 0
    recall_skipped_breaker: int = 0
    recall_total_ms: int = 0
    reflect_calls: int = 0
    reflect_successes: int = 0
    reflect_failures: int = 0
    reflect_total_ms: int = 0

    def snapshot(self) -> dict[str, Any]:
        return {
            "retain_enqueued": self.retain_enqueued,
            "retain_deduplicated": self.retain_deduplicated,
            "retain_submitted": self.retain_submitted,
            "retain_completed": self.retain_completed,
            "retain_failed": self.retain_failed,
            "retain_dead_lettered": self.retain_dead_lettered,
            "retain_avg_ms": round(self.retain_total_ms / max(1, self.retain_submitted), 1)
            if self.retain_submitted
            else 0.0,
            "recall_calls": self.recall_calls,
            "recall_hits": self.recall_hits,
            "recall_empty": self.recall_empty,
            "recall_failures": self.recall_failures,
            "recall_skipped_disabled": self.recall_skipped_disabled,
            "recall_skipped_breaker": self.recall_skipped_breaker,
            "recall_avg_ms": round(self.recall_total_ms / max(1, self.recall_calls), 1)
            if self.recall_calls
            else 0.0,
            "reflect_calls": self.reflect_calls,
            "reflect_successes": self.reflect_successes,
            "reflect_failures": self.reflect_failures,
            "reflect_avg_ms": round(self.reflect_total_ms / max(1, self.reflect_calls), 1)
            if self.reflect_calls
            else 0.0,
        }


class HindsightService:
    """Coordinates Retain outbox, bounded Recall, and explicit Reflect."""

    def __init__(
        self,
        db: Database,
        settings: Settings,
        client: HindsightClientProtocol | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self.metrics = HindsightMetrics()
        self.breaker = CircuitBreaker(
            threshold=max(1, settings.hindsight_breaker_failure_threshold),
            open_seconds=max(1.0, settings.hindsight_breaker_open_seconds),
        )
        self._owns_client = False
        self._client: HindsightClientProtocol | None = client
        if self._client is None and self.configured:
            self._client = SDKHindsightClient(
                base_url=settings.hindsight_base_url,
                api_key=settings.hindsight_api_key,
                timeout=settings.hindsight_timeout_seconds,
            )
            self._owns_client = True

        self._worker_tasks: list[asyncio.Task[None]] = []
        self._refresh_task: asyncio.Task[None] | None = None
        self._stopping = False

    @property
    def enabled(self) -> bool:
        return bool(self.settings.hindsight_enabled)

    @property
    def configured(self) -> bool:
        return bool(self.settings.hindsight_enabled and self.settings.hindsight_base_url.strip())

    @property
    def available(self) -> bool:
        return self.configured and self._client is not None

    async def start(self) -> None:
        if not self.available or self._worker_tasks:
            return
        self._stopping = False
        workers = max(1, min(2, int(self.settings.hindsight_retain_workers)))
        for idx in range(workers):
            task = asyncio.create_task(
                self._outbox_loop(idx), name=f"slapp-hindsight-outbox-{idx}"
            )
            self._worker_tasks.append(task)
        if self._refresh_task is None:
            self._refresh_task = asyncio.create_task(
                self._refresh_loop(), name="slapp-hindsight-refresh"
            )

    async def stop(self) -> None:
        self._stopping = True
        if self._worker_tasks:
            done, pending = await asyncio.wait(self._worker_tasks, timeout=5.0)
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
            for task in done:
                if not task.cancelled() and task.exception() is not None:
                    logger.warning("Hindsight outbox worker exited with error: %r", task.exception())
            self._worker_tasks.clear()
        if self._refresh_task is not None:
            self._refresh_task.cancel()
            try:
                await self._refresh_task
            except asyncio.CancelledError:
                pass
            except Exception as exc:
                logger.warning("Hindsight refresh task exited with error: %r", exc)
            self._refresh_task = None
        if self._owns_client and self._client is not None:
            try:
                await self._client.aclose()
            except Exception as exc:
                logger.warning(
                    "Failed to close Hindsight client cleanly: %s",
                    _sanitize_error(exc, self.settings.hindsight_api_key),
                )

    # ------------------------------------------------------------------
    # Canonical document construction & Retain outbox
    # ------------------------------------------------------------------
    async def _detect_incident_environment(
        self, conn: Any, primary_service_id: str, started_at: str, last_seen_at: str
    ) -> str:
        row = await fetch_one(
            conn,
            "SELECT environment FROM events WHERE service_id = ? "
            "AND occurred_at >= ? AND occurred_at <= ? "
            "ORDER BY occurred_at DESC LIMIT 1",
            (primary_service_id, iso_shift(started_at, -3600), iso_shift(last_seen_at, 60)),
        )
        if row and row.get("environment"):
            return str(row["environment"]).strip().lower()
        fallback = await fetch_one(
            conn,
            "SELECT environment FROM events WHERE service_id = ? ORDER BY occurred_at DESC LIMIT 1",
            (primary_service_id,),
        )
        if fallback and fallback.get("environment"):
            return str(fallback["environment"]).strip().lower()
        return "production"

    async def build_canonical_incident_snapshot(
        self,
        conn: Any,
        incident_id: str,
        *,
        trigger_reason: str,
        operator_notes: str | None = None,
    ) -> dict[str, Any] | None:
        incident = await fetch_one(
            conn,
            "SELECT i.*, s.name AS primary_service_name FROM incidents i "
            "LEFT JOIN services s ON s.id = i.primary_service_id WHERE i.id = ?",
            (incident_id,),
        )
        if incident is None:
            return None

        corr_rows = await fetch_all(
            conn,
            "SELECT ic.*, ch.service_id AS change_service_id, ch.change_type, ch.actor, "
            "ch.commit_sha, ch.version_tag, ch.changed_components_json, ch.diff_summary, "
            "ch.status AS change_status, ch.occurred_at AS change_occurred_at, "
            "s.name AS change_service_name "
            "FROM incident_correlations ic "
            "JOIN changes ch ON ch.id = ic.change_id "
            "LEFT JOIN services s ON s.id = ch.service_id "
            "WHERE ic.incident_id = ? "
            "ORDER BY ic.correlation_score DESC, ic.temporal_distance_sec ASC, ic.change_id ASC",
            (incident_id,),
        )
        confirmed_corrs = [r for r in corr_rows if r.get("confirmed_by_operator") == 1]
        has_confirmed_change = len(confirmed_corrs) > 0
        is_resolved_or_mitigated = incident["status"] in ("resolved", "mitigated")

        # Never retain unverified incidents/hypotheses on their own.
        if not has_confirmed_change and not is_resolved_or_mitigated:
            return None

        env = await self._detect_incident_environment(
            conn,
            incident["primary_service_id"],
            incident["started_at"],
            incident["last_seen_at"],
        )
        affected = parse_list_json(incident.get("affected_services_json")) or [
            incident["primary_service_id"]
        ]
        ai_row = await fetch_one(
            conn,
            "SELECT * FROM ai_investigations WHERE incident_id = ? "
            "ORDER BY created_at DESC, id DESC LIMIT 1",
            (incident_id,),
        )

        # Pull bounded build/error evidence references from SQLite.
        evidence_events = await fetch_all(
            conn,
            "SELECT id, event_type, severity, occurred_at, payload_json FROM events "
            "WHERE service_id = ? AND occurred_at >= ? AND occurred_at <= ? "
            "AND (severity IN ('error', 'critical') OR event_type = 'build') "
            "ORDER BY occurred_at DESC LIMIT 5",
            (
                incident["primary_service_id"],
                iso_shift(incident["started_at"], -600),
                iso_shift(incident["last_seen_at"], 60),
            ),
        )
        evidence_refs = [ev["id"] for ev in evidence_events]
        build_notes: list[str] = []
        for ev in evidence_events:
            if ev["event_type"] == "build":
                p = json_loads(ev.get("payload_json"), {}) or {}
                b_status = p.get("status") or p.get("build_status") or "unknown"
                b_msg = str(p.get("diff_summary") or p.get("message") or p.get("reason") or "")[:120]
                build_notes.append(f"build {ev['id']} status={b_status} {b_msg}".strip())

        top_change = confirmed_corrs[0] if confirmed_corrs else (corr_rows[0] if corr_rows else None)
        top_change_type = top_change["change_type"] if top_change else None
        tags = build_scope_tags(
            project_scope=self.settings.hindsight_project_scope,
            environment=env,
            service_id=incident["primary_service_id"],
            extra_services=affected,
            change_type=top_change_type,
        )

        confirmation_status = (
            "operator_confirmed_root_cause"
            if has_confirmed_change
            else f"operator_marked_{incident['status']}_no_specific_change_confirmed"
        )

        lines = [
            f"SLAPP Operational Incident Memory: {incident['id']}",
            f"Confirmation status: {confirmation_status}",
            f"Trigger: {trigger_reason}",
            f"Title: {incident['title']}",
            f"Primary service: {incident.get('primary_service_name') or incident['primary_service_id']} ({incident['primary_service_id']})",
            f"Affected services: {', '.join(str(s) for s in affected)}",
            f"Environment: {env}",
            f"Severity: {incident['severity']} | Status: {incident['status']} | Deterministic risk score: {float(incident['risk_score']):.1f}",
            f"Timeline: started_at={incident['started_at']} | last_seen_at={incident['last_seen_at']} | resolved_at={incident.get('resolved_at') or 'unrecorded'}",
        ]

        if confirmed_corrs:
            lines.append("Confirmed causal changes:")
            for corr in confirmed_corrs[:3]:
                comps = parse_list_json(corr.get("changed_components_json"))
                lines.append(
                    f"- Change {corr['change_id']} ({corr['change_type']}, status={corr['change_status']}) "
                    f"on {corr.get('change_service_name') or corr['change_service_id']} "
                    f"at {corr['change_occurred_at']}: commit={corr.get('commit_sha') or 'n/a'} "
                    f"version={corr.get('version_tag') or 'n/a'} components={', '.join(comps) or 'n/a'} "
                    f"diff={corr.get('diff_summary') or 'n/a'} "
                    f"(correlation_score={float(corr['correlation_score']):.3f}, "
                    f"temporal_distance_sec={corr['temporal_distance_sec']}, hops={corr['topology_hops']})"
                )
        elif corr_rows:
            lines.append("Candidate correlated changes (not individually confirmed as sole root cause):")
            for corr in corr_rows[:2]:
                comps = parse_list_json(corr.get("changed_components_json"))
                lines.append(
                    f"- Candidate {corr['change_id']} ({corr['change_type']}, status={corr['change_status']}) "
                    f"on {corr.get('change_service_name') or corr['change_service_id']}: "
                    f"components={', '.join(comps) or 'n/a'} diff={corr.get('diff_summary') or 'n/a'} "
                    f"(score={float(corr['correlation_score']):.3f})"
                )

        if build_notes:
            lines.append("Build signals: " + "; ".join(build_notes))

        # Include preventive actions / resolution notes ONLY from validated/resolved context
        if ai_row and (has_confirmed_change or is_resolved_or_mitigated):
            ai_evidence = json_loads(ai_row.get("evidence_json"), {}) or {}
            preventive = parse_list_json(ai_row.get("preventive_actions_json"))
            mitigation = str(ai_evidence.get("immediate_mitigation") or "").strip()
            if mitigation:
                lines.append(f"Recorded mitigation guidance: {mitigation[:300]}")
            if preventive:
                lines.append("Preventive actions: " + "; ".join(str(p)[:160] for p in preventive[:4]))
            if has_confirmed_change:
                lines.append(
                    f"Confirmed investigation summary (model={ai_row['model_name']}): "
                    f"{str(ai_row['root_cause_hypothesis'])[:400]}"
                )

        if operator_notes and operator_notes.strip():
            lines.append(f"Operator resolution notes: {operator_notes.strip()[:400]}")

        if evidence_refs:
            lines.append(f"SLAPP SQLite evidence event IDs: {', '.join(evidence_refs)}")

        canonical_text = redact_string("\n".join(lines))
        metadata = redact_value(
            {
                "slapp_incident_id": str(incident["id"]),
                "primary_service_id": str(incident["primary_service_id"]),
                "environment": env,
                "incident_status": str(incident["status"]),
                "confirmation_status": confirmation_status,
                "confirmed_change_id": str(confirmed_corrs[0]["change_id"]) if confirmed_corrs else "",
                "evidence_event_ids": ",".join(evidence_refs),
                "source": "slapp-sqlite",
            }
        )
        metadata_str = {str(k): str(v) for k, v in metadata.items()}

        document_id = f"slapp-incident-{incident['id']}"
        content_hash = sha256_hex(canonical_text + "|" + ",".join(tags) + "|" + json_dumps(metadata_str))
        operation_id = deterministic_operation_uuid(incident["id"], content_hash)

        return {
            "incident_id": incident["id"],
            "document_id": document_id,
            "operation_id": operation_id,
            "content_hash": content_hash,
            "content": canonical_text,
            "timestamp": incident["started_at"],
            "context": (
                f"SLAPP incident {incident['id']} on {incident['primary_service_id']} "
                f"({env}, {confirmation_status})"
            ),
            "tags": tags,
            "metadata": metadata_str,
            "update_mode": "replace",
            "trigger_reason": trigger_reason,
        }

    async def enqueue_incident_retain(
        self,
        conn: Any,
        incident_id: str,
        *,
        trigger_reason: str,
        operator_notes: str | None = None,
    ) -> dict[str, Any]:
        """Queue an idempotent Retain job in SQLite outbox (never awaits Hindsight)."""
        if not self.configured:
            return {"queued": False, "reason": "hindsight_disabled"}

        snapshot = await self.build_canonical_incident_snapshot(
            conn,
            incident_id,
            trigger_reason=trigger_reason,
            operator_notes=operator_notes,
        )
        if snapshot is None:
            return {"queued": False, "reason": "not_verified_for_retain"}

        existing = await fetch_one(
            conn,
            "SELECT id, status FROM hindsight_outbox WHERE incident_id = ? AND content_hash = ? "
            "AND status IN ('queued', 'running', 'submitted', 'completed') LIMIT 1",
            (incident_id, snapshot["content_hash"]),
        )
        if existing is not None:
            self.metrics.retain_deduplicated += 1
            return {
                "queued": False,
                "deduplicated": True,
                "outbox_id": existing["id"],
                "status": existing["status"],
            }

        outbox_id = new_id("hs")
        now = now_iso()
        await execute(
            conn,
            "INSERT INTO hindsight_outbox (id, incident_id, document_id, operation_id, "
            "trigger_reason, content_hash, payload_json, status, hindsight_op_id, "
            "attempts, next_run_at, last_error, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 'queued', NULL, 0, ?, NULL, ?, ?)",
            (
                outbox_id,
                incident_id,
                snapshot["document_id"],
                snapshot["operation_id"],
                trigger_reason,
                snapshot["content_hash"],
                json_dumps(snapshot),
                now,
                now,
                now,
            ),
        )
        self.metrics.retain_enqueued += 1
        return {
            "queued": True,
            "deduplicated": False,
            "outbox_id": outbox_id,
            "document_id": snapshot["document_id"],
            "operation_id": snapshot["operation_id"],
        }

    # ------------------------------------------------------------------
    # Outbox background execution & operation status tracking
    # ------------------------------------------------------------------
    async def _outbox_loop(self, index: int) -> None:
        poll = max(0.05, self.settings.job_poll_interval_ms / 1000.0)
        while not self._stopping:
            try:
                worked = await self.process_next_outbox_job()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning(
                    "Hindsight outbox loop %d error: %s",
                    index,
                    _sanitize_error(exc, self.settings.hindsight_api_key),
                )
                worked = False
            if not worked:
                await asyncio.sleep(poll)

    async def _refresh_loop(self) -> None:
        """Periodically poll submitted async Retain operations to completion.

        Retain submission is fire-and-forget; this loop is what drives an outbox
        job from "submitted" to "completed"/"failed" so operation tracking is not
        left dangling after Hindsight accepts the request.
        """
        interval = max(1.0, SUBMITTED_OP_REFRESH_INTERVAL_SECONDS)
        while not self._stopping:
            try:
                await self.refresh_submitted_operations()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning(
                    "Hindsight submitted-operation refresh error: %s",
                    _sanitize_error(exc, self.settings.hindsight_api_key),
                )
            await asyncio.sleep(interval)

    async def process_next_outbox_job(self) -> bool:
        """Process at most one queued outbox job (exposed for deterministic testing)."""
        if not self.available:
            return False
        if not self.breaker.allow():
            return False

        now = now_iso()
        async with self.db.read() as conn:
            candidate = await fetch_one(
                conn,
                "SELECT id FROM hindsight_outbox WHERE status = 'queued' AND next_run_at <= ? "
                "ORDER BY created_at ASC, id ASC LIMIT 1",
                (now,),
            )
        if candidate is None:
            return False

        async with self.db.write_tx() as conn:
            row = await fetch_one(
                conn,
                "SELECT * FROM hindsight_outbox WHERE id = ? AND status = 'queued' AND next_run_at <= ?",
                (candidate["id"], now),
            )
            if row is None:
                return False
            await execute(
                conn,
                "UPDATE hindsight_outbox SET status = 'running', updated_at = ? WHERE id = ?",
                (now, row["id"]),
            )

        started = time.perf_counter()
        try:
            payload = json_loads(row["payload_json"], {}) or {}
            response = await self._client.aretain(
                bank_id=self.settings.hindsight_bank_id,
                content=str(payload["content"]),
                timestamp=payload.get("timestamp"),
                context=str(payload.get("context") or ""),
                document_id=str(payload["document_id"]),
                metadata=dict(payload.get("metadata") or {}),
                tags=list(payload.get("tags") or build_scope_tags(project_scope=self.settings.hindsight_project_scope)),
                update_mode="replace",
                retain_async=True,
                operation_id=str(row["operation_id"]),
                timeout=max(0.5, float(self.settings.hindsight_timeout_seconds)),
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            await self._fail_outbox_job(row, exc)
            return True

        latency_ms = int((time.perf_counter() - started) * 1000)
        self.metrics.retain_total_ms += latency_ms
        self.metrics.retain_submitted += 1
        self.breaker.record_success()

        is_async = bool(_val(response, "var_async", _val(response, "async", False)))
        op_id = _val(response, "operation_id") or row["operation_id"]
        next_status = "submitted" if is_async else "completed"
        if next_status == "completed":
            self.metrics.retain_completed += 1
        done_now = now_iso()
        async with self.db.write_tx() as conn:
            await execute(
                conn,
                "UPDATE hindsight_outbox SET status = ?, hindsight_op_id = ?, last_error = NULL, "
                "updated_at = ? WHERE id = ?",
                (next_status, str(op_id), done_now, row["id"]),
            )
        return True

    async def _fail_outbox_job(self, row: dict[str, Any], exc: Exception) -> None:
        err = _sanitize_error(exc, self.settings.hindsight_api_key)
        attempts = int(row.get("attempts") or 0) + 1
        max_attempts = max(1, int(self.settings.hindsight_retain_max_attempts))
        now = now_iso()
        dead = attempts >= max_attempts
        if dead:
            status = "dead_letter"
            next_run = now
            self.metrics.retain_dead_lettered += 1
        else:
            status = "queued"
            base = max(0.05, self.settings.job_backoff_base_ms / 1000.0)
            jitter = (sum(ord(c) for c in f"{row['id']}:{attempts}") % 50) / 1000.0
            next_run = iso_shift(now, base * (2 ** (attempts - 1)) + jitter)
        self.metrics.retain_failed += 1
        self.breaker.record_failure()

        async with self.db.write_tx() as conn:
            await execute(
                conn,
                "UPDATE hindsight_outbox SET status = ?, attempts = ?, next_run_at = ?, "
                "last_error = ?, updated_at = ? WHERE id = ?",
                (status, attempts, next_run, err, now, row["id"]),
            )
        logger.warning("Hindsight retain job %s failed (attempt %d/%d): %s", row["id"], attempts, max_attempts, err)

    async def refresh_submitted_operations(self, limit: int = 10) -> list[dict[str, Any]]:
        """Poll operation status for submitted async Retain jobs."""
        if not self.available or not self.breaker.allow():
            return []
        rows = await self.db.fetch_all(
            "SELECT id, hindsight_op_id, operation_id FROM hindsight_outbox "
            "WHERE status = 'submitted' ORDER BY updated_at ASC LIMIT ?",
            (max(1, min(50, limit)),),
        )
        updates: list[dict[str, Any]] = []
        for row in rows:
            op_id = row.get("hindsight_op_id") or row["operation_id"]
            try:
                res = await self._client.get_operation_status(
                    bank_id=self.settings.hindsight_bank_id,
                    operation_id=str(op_id),
                    timeout=max(0.5, float(self.settings.hindsight_timeout_seconds)),
                )
            except Exception as exc:
                self.breaker.record_failure()
                updates.append({"outbox_id": row["id"], "status": "submitted", "error": _sanitize_error(exc, self.settings.hindsight_api_key)})
                continue
            op_status = str(_val(res, "status", "")).lower()
            now = now_iso()
            if op_status == "completed":
                self.metrics.retain_completed += 1
                async with self.db.write_tx() as conn:
                    await execute(
                        conn,
                        "UPDATE hindsight_outbox SET status = 'completed', last_error = NULL, updated_at = ? WHERE id = ?",
                        (now, row["id"]),
                    )
                updates.append({"outbox_id": row["id"], "status": "completed"})
            elif op_status in ("failed", "cancelled"):
                err_msg = str(_val(res, "error_message", "") or f"operation {op_status}")[:400]
                async with self.db.write_tx() as conn:
                    await execute(
                        conn,
                        "UPDATE hindsight_outbox SET status = 'failed', last_error = ?, updated_at = ? WHERE id = ?",
                        (err_msg, now, row["id"]),
                    )
                updates.append({"outbox_id": row["id"], "status": "failed", "error": err_msg})
        return updates

    # ------------------------------------------------------------------
    # Recall (only inside gated AI investigation)
    # ------------------------------------------------------------------
    async def recall_for_incident(
        self,
        *,
        incident: dict[str, Any],
        recent_changes: list[dict[str, Any]],
        incident_context: dict[str, Any] | None,
        environment: str | None = None,
    ) -> dict[str, Any]:
        """Recall bounded historical operational memories for an approved investigation."""
        if not self.available:
            self.metrics.recall_skipped_disabled += 1
            return {"status": "disabled", "items": [], "latency_ms": 0, "error": None}
        if not self.breaker.allow():
            self.metrics.recall_skipped_breaker += 1
            return {
                "status": "breaker_open",
                "items": [],
                "latency_ms": 0,
                "error": "Hindsight circuit breaker is OPEN",
            }

        service_name = incident.get("primary_service_name") or incident.get("primary_service_id") or "unknown"
        affected = incident.get("affected_services") or []
        change_types = sorted({str(c.get("change_type") or "") for c in recent_changes[:5] if c.get("change_type")})
        components = sorted(
            {
                str(comp)
                for c in recent_changes[:5]
                for comp in (c.get("changed_components") or [])[:4]
                if comp
            }
        )
        signatures = [
            str(sig.get("sample_message") or sig.get("fingerprint") or "")
            for sig in ((incident_context or {}).get("top_error_signatures") or [])[:3]
        ]
        env_value = (environment or "").strip().lower()
        if not env_value:
            for ch in recent_changes:
                if ch.get("environment"):
                    env_value = str(ch["environment"]).strip().lower()
                    break

        query_parts = [
            "Find historical incidents involving similar deployment changes, affected services, "
            "build failures, infrastructure configurations and confirmed root causes. "
            "Identify previous resolutions and preventive measures relevant to this incident.",
            f"Service: {service_name}.",
            f"Title: {incident.get('title', '')}.",
        ]
        if affected:
            query_parts.append(f"Affected services: {', '.join(str(s) for s in affected[:5])}.")
        if change_types:
            query_parts.append(f"Recent change types: {', '.join(change_types)}.")
        if components:
            query_parts.append(f"Changed components: {', '.join(components[:6])}.")
        if signatures:
            query_parts.append(f"Error signatures: {'; '.join(s[:100] for s in signatures if s)}.")
        query = redact_string(" ".join(query_parts))[:1200]

        filter_tags = build_recall_filter_tags(
            project_scope=self.settings.hindsight_project_scope,
            environment=env_value or None,
        )
        self.metrics.recall_calls += 1
        started = time.perf_counter()
        try:
            response = await self._client.arecall(
                bank_id=self.settings.hindsight_bank_id,
                query=query,
                max_tokens=max(128, int(self.settings.hindsight_recall_max_tokens)),
                budget=self.settings.hindsight_recall_budget or "mid",
                tags=filter_tags,
                tags_match="all_strict",
                timeout=max(0.5, float(self.settings.hindsight_timeout_seconds)),
            )
        except Exception as exc:
            latency_ms = int((time.perf_counter() - started) * 1000)
            self.metrics.recall_total_ms += latency_ms
            self.metrics.recall_failures += 1
            self.breaker.record_failure()
            err = _sanitize_error(exc, self.settings.hindsight_api_key)
            logger.warning("Hindsight recall failed for incident %s: %s", incident.get("id"), err)
            return {"status": "unavailable", "items": [], "latency_ms": latency_ms, "error": err}

        latency_ms = int((time.perf_counter() - started) * 1000)
        self.metrics.recall_total_ms += latency_ms
        self.breaker.record_success()

        raw_results = _val(response, "results", None)
        if raw_results is None and isinstance(response, list):
            raw_results = response
        raw_results = raw_results or []

        bounded_items: list[dict[str, Any]] = []
        total_chars = 0
        for item in raw_results:
            if len(bounded_items) >= MAX_RECALL_ITEMS:
                break
            text = redact_string(str(_val(item, "text", "") or "").strip())[:MAX_RECALL_TEXT_CHARS]
            if not text:
                continue
            if total_chars + len(text) > MAX_RECALLED_CONTEXT_CHARS:
                break
            total_chars += len(text)
            metadata = redact_value(_val(item, "metadata", {}) or {})
            bounded_items.append(
                {
                    "id": str(_val(item, "id", "") or ""),
                    "text": text,
                    "type": str(_val(item, "type", "experience") or "experience"),
                    "document_id": _val(item, "document_id"),
                    "context": redact_string(str(_val(item, "context", "") or ""))[:200] or None,
                    "tags": list(_val(item, "tags", []) or []),
                    "metadata": metadata if isinstance(metadata, dict) else {},
                    "mentioned_at": _val(item, "mentioned_at"),
                }
            )

        if bounded_items:
            self.metrics.recall_hits += 1
            status = "ok"
        else:
            self.metrics.recall_empty += 1
            status = "empty"

        return {
            "status": status,
            "items": bounded_items,
            "latency_ms": latency_ms,
            "filter_tags": filter_tags,
            "error": None,
        }

    # ------------------------------------------------------------------
    # Reflect (explicit manual historical pattern reasoning only)
    # ------------------------------------------------------------------
    async def reflect(
        self,
        *,
        query: str,
        service: str | None = None,
        environment: str | None = None,
        budget: str | None = None,
    ) -> dict[str, Any]:
        if not self.available:
            return {
                "status": "disabled",
                "query": query,
                "answer": None,
                "based_on": [],
                "bank_id": self.settings.hindsight_bank_id,
                "tags": [],
                "latency_ms": 0,
                "error": "Hindsight is disabled or HINDSIGHT_BASE_URL is not configured.",
            }
        if not self.breaker.allow():
            return {
                "status": "unavailable",
                "query": query,
                "answer": None,
                "based_on": [],
                "bank_id": self.settings.hindsight_bank_id,
                "tags": [],
                "latency_ms": 0,
                "error": "Hindsight circuit breaker is OPEN; try again after cooldown.",
            }

        tags = build_recall_filter_tags(
            project_scope=self.settings.hindsight_project_scope,
            environment=environment,
        )
        if service:
            tags.append(f"service:{service.strip().lower()}")

        resolved_budget = (budget or self.settings.hindsight_reflect_budget or "low").lower()
        if resolved_budget not in ("low", "mid", "high"):
            resolved_budget = "low"

        self.metrics.reflect_calls += 1
        started = time.perf_counter()
        try:
            response = await self._client.areflect(
                bank_id=self.settings.hindsight_bank_id,
                query=redact_string(query.strip()),
                budget=resolved_budget,
                context="SLAPP explicit historical operational pattern analysis",
                max_tokens=max(256, int(self.settings.hindsight_recall_max_tokens)),
                tags=tags,
                tags_match="all_strict",
                include_facts=True,
                timeout=max(1.0, float(self.settings.hindsight_reflect_timeout_seconds)),
            )
        except Exception as exc:
            latency_ms = int((time.perf_counter() - started) * 1000)
            self.metrics.reflect_total_ms += latency_ms
            self.metrics.reflect_failures += 1
            self.breaker.record_failure()
            err = _sanitize_error(exc, self.settings.hindsight_api_key)
            logger.warning("Hindsight reflect failed: %s", err)
            return {
                "status": "unavailable",
                "query": query,
                "answer": None,
                "based_on": [],
                "bank_id": self.settings.hindsight_bank_id,
                "tags": tags,
                "latency_ms": latency_ms,
                "error": err,
            }

        latency_ms = int((time.perf_counter() - started) * 1000)
        self.metrics.reflect_total_ms += latency_ms
        self.metrics.reflect_successes += 1
        self.breaker.record_success()

        answer_text = redact_string(str(_val(response, "text", "") or "").strip())
        raw_based_on = _val(response, "based_on", []) or []
        based_on: list[dict[str, Any]] = []
        iterable: list[Any] = []
        if isinstance(raw_based_on, dict):
            for entries in raw_based_on.values():
                if isinstance(entries, list):
                    iterable.extend(entries)
        elif isinstance(raw_based_on, list):
            iterable = raw_based_on
        else:
            for attr in ("memories", "mental_models", "directives"):
                entries = getattr(raw_based_on, attr, None)
                if isinstance(entries, list):
                    iterable.extend(entries)

        for fact in iterable[:10]:
            based_on.append(
                {
                    "id": str(_val(fact, "id", "") or ""),
                    "text": redact_string(str(_val(fact, "text", "") or ""))[:400],
                    "type": str(_val(fact, "type", "") or ""),
                    "document_id": _val(fact, "document_id"),
                    "tags": list(_val(fact, "tags", []) or []),
                }
            )

        return {
            "status": "ok" if answer_text else "empty",
            "query": query,
            "answer": answer_text or None,
            "based_on": based_on,
            "bank_id": self.settings.hindsight_bank_id,
            "tags": tags,
            "budget": resolved_budget,
            "latency_ms": latency_ms,
            "error": None,
        }

    # ------------------------------------------------------------------
    # Health & metrics snapshot
    # ------------------------------------------------------------------
    async def health(self, *, live_check: bool = False) -> dict[str, Any]:
        rows = await self.db.fetch_all(
            "SELECT status, COUNT(*) AS count FROM hindsight_outbox GROUP BY status"
        )
        outbox_counts = {row["status"]: int(row["count"]) for row in rows}
        info: dict[str, Any] = {
            "enabled": self.enabled,
            "configured": self.configured,
            "status": "disabled" if not self.configured else ("degraded" if self.breaker.state() == "OPEN" else "configured"),
            "bank_id": self.settings.hindsight_bank_id,
            "project_scope": self.settings.hindsight_project_scope,
            "base_url_configured": bool(self.settings.hindsight_base_url.strip()),
            "api_key_configured": bool(self.settings.hindsight_api_key.strip()),
            "recall_max_tokens": self.settings.hindsight_recall_max_tokens,
            "breaker": self.breaker.snapshot(),
            "outbox": outbox_counts,
            "metrics": self.metrics.snapshot(),
        }
        if live_check and self.available:
            try:
                live = await self._client.health(
                    timeout=min(3.0, max(0.5, float(self.settings.hindsight_timeout_seconds)))
                )
                info["status"] = "healthy"
                info["live"] = live if isinstance(live, dict) else {"raw": str(live)}
            except Exception as exc:
                info["status"] = "unavailable"
                info["live_error"] = _sanitize_error(exc, self.settings.hindsight_api_key)
        return info
