"""Deterministic async event processor: materialize changes, detect anomalies,
correlate, score, group incidents and apply the AI Triage Gate.

This module NEVER invokes an LLM. It only enqueues investigate_incident jobs
(when the gate passes) or writes deterministic cache/fallback results.
"""

from __future__ import annotations

from typing import Any

import aiosqlite

from .ai_gate import CircuitBreaker, GateMetrics, TokenBucket, make_cache_key
from .config import Settings
from .correlation import (
    change_components,
    compute_candidate_correlations,
    incident_risk_score,
)
from .db import Database, execute, fetch_all, fetch_one
from .detection import DetectionResult, apply_detection, metric_descriptor
from .investigator import build_deterministic_fallback
from .models import InvestigationOutput
from .risk import evaluate_predeploy_risk
from .serializers import incident_public, incident_sse, parse_list_json
from .sse import SSEBroker
from .topology import compute_blast_radius, load_graph, public_blast_radius
from .utils import (
    compact_text,
    iso_shift,
    json_dumps,
    json_loads,
    new_id,
    now_iso,
)

CHANGE_EVENT_TYPES = {"deploy", "build", "config_change", "infra_change"}
SEVERITY_RANK = {"warning": 1, "error": 2, "critical": 3}


def _map_severity(severity: str) -> str:
    if severity == "critical":
        return "critical"
    if severity == "error":
        return "error"
    return "warning"


def _max_severity(current: str | None, candidate: str) -> str:
    if current is None:
        return candidate
    return current if SEVERITY_RANK.get(current, 0) >= SEVERITY_RANK.get(candidate, 0) else candidate


def _components_from_payload(payload: dict[str, Any]) -> list[str]:
    raw = payload.get("changed_components")
    if raw is None:
        raw = payload.get("components")
    if raw is None and payload.get("component"):
        raw = [payload.get("component")]
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list):
        return []
    result: list[str] = []
    for item in raw[:50]:
        text = str(item).strip()
        if text and text not in result:
            result.append(text[:120])
    return result


def _normalized_change_status(payload: dict[str, Any]) -> str:
    raw = str(payload.get("status", "success")).strip().lower()
    if raw in ("failed", "failure", "error", "broken"):
        return "failed"
    if raw in ("rolled_back", "rolled-back", "rollback", "reverted"):
        return "rolled_back"
    return "success"


def _diff_summary(payload: dict[str, Any]) -> str:
    for key in ("diff_summary", "diff", "summary", "message", "change_summary", "reason"):
        value = payload.get(key)
        if value is None:
            continue
        if isinstance(value, (dict, list)):
            text = compact_text(value, 1000)
        else:
            text = str(value).strip()
        if text:
            return text[:1000]
    return ""


class EventProcessor:
    def __init__(
        self,
        db: Database,
        settings: Settings,
        broker: SSEBroker,
        metrics: GateMetrics,
        rate_limiter: TokenBucket,
        breaker: CircuitBreaker,
    ) -> None:
        self.db = db
        self.settings = settings
        self.broker = broker
        self.metrics = metrics
        self.rate_limiter = rate_limiter
        self.breaker = breaker

    # ------------------------------------------------------------------
    # Public entry points
    # ------------------------------------------------------------------
    async def process_event(self, event_id: str) -> None:
        await self.process_event_batch([event_id])

    async def process_event_batch(self, event_ids: list[str], job_id: str | None = None) -> None:
        """Process a micro-batch of events in one SQLite WAL transaction.

        Baselines are preloaded and updated in memory, then flushed with
        executemany. Only anomalies/changes hit the heavier correlation path.
        When `job_id` is supplied the processing job is marked done in the same
        transaction, avoiding a separate completion write transaction.
        """
        if not event_ids:
            return
        publishes: list[tuple[str, dict[str, Any]]] = []
        async with self.db.write_tx() as conn:
            placeholders = ",".join("?" for _ in event_ids)
            rows = await fetch_all(
                conn,
                f"SELECT * FROM events WHERE id IN ({placeholders})",
                tuple(event_ids),
            )
            by_id = {row["id"]: row for row in rows}
            missing = [eid for eid in event_ids if eid not in by_id]
            if missing:
                raise ValueError(f"events not found: {missing[:3]}")
            pending = [
                by_id[eid] for eid in event_ids if by_id[eid]["processing_status"] == "pending"
            ]
            if not pending:
                if job_id is not None:
                    await execute(
                        conn,
                        "UPDATE processing_jobs SET status = 'done', last_error = NULL WHERE id = ?",
                        (job_id,),
                    )
                return

            service_rows = await fetch_all(conn, "SELECT * FROM services")
            services = {row["id"]: row for row in service_rows}
            for row in pending:
                if row["service_id"] not in services:
                    raise ValueError(
                        f"service not found for event {row['id']}: {row['service_id']}"
                    )

            service_ids = sorted({row["service_id"] for row in pending})
            svc_placeholders = ",".join("?" for _ in service_ids)
            baseline_rows = await fetch_all(
                conn,
                f"SELECT * FROM service_baselines WHERE service_id IN ({svc_placeholders})",
                tuple(service_ids),
            )
            baseline_cache: dict[tuple[str, str], dict[str, Any]] = {
                (b["service_id"], b["metric_name"]): dict(b) for b in baseline_rows
            }
            baseline_updates: dict[tuple[str, str], dict[str, Any]] = {}
            processed_ids: list[str] = []

            for event in pending:
                service = services[event["service_id"]]
                payload = json_loads(event["payload_json"], {}) or {}
                event_type = event["event_type"]

                if event_type in CHANGE_EVENT_TYPES:
                    change = await self._materialize_change(conn, event, payload, service)
                    if event_type != "build" or change is None:
                        processed_ids.append(event["id"])
                        continue

                metric_name, _ = metric_descriptor(event_type, event["severity"], payload)
                baseline_key = (service["id"], metric_name) if metric_name else None
                baseline_row = None
                if baseline_key is not None:
                    baseline_row = baseline_updates.get(baseline_key) or baseline_cache.get(
                        baseline_key
                    )
                detection, baseline_update = apply_detection(
                    service_id=service["id"],
                    service_name=service["name"],
                    event_type=event_type,
                    severity=event["severity"],
                    payload=payload,
                    baseline_row=baseline_row,
                    alpha=self.settings.ewma_alpha,
                    min_samples=self.settings.ewma_min_samples,
                    z_threshold=self.settings.zscore_threshold,
                )
                if baseline_key is not None and baseline_update is not None:
                    baseline_updates[baseline_key] = baseline_update

                if not detection.is_anomaly:
                    processed_ids.append(event["id"])
                    continue

                event_publishes = await self._handle_anomaly(
                    conn, event, service, payload, detection
                )
                publishes.extend(event_publishes)
                processed_ids.append(event["id"])

            if baseline_updates:
                stamp = now_iso()
                await conn.executemany(
                    "INSERT INTO service_baselines (service_id, metric_name, ewma_mean, ewma_std, "
                    "sample_count, updated_at) VALUES (?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(service_id, metric_name) DO UPDATE SET "
                    "ewma_mean = excluded.ewma_mean, ewma_std = excluded.ewma_std, "
                    "sample_count = excluded.sample_count, updated_at = excluded.updated_at",
                    [
                        (
                            update["service_id"],
                            update["metric_name"],
                            float(update["ewma_mean"]),
                            float(update["ewma_std"]),
                            int(update["sample_count"]),
                            stamp,
                        )
                        for update in baseline_updates.values()
                    ],
                )
            if processed_ids:
                id_placeholders = ",".join("?" for _ in processed_ids)
                await conn.execute(
                    f"UPDATE events SET processing_status = 'processed' WHERE id IN ({id_placeholders})",
                    processed_ids,
                )
            if job_id is not None:
                await execute(
                    conn,
                    "UPDATE processing_jobs SET status = 'done', last_error = NULL WHERE id = ?",
                    (job_id,),
                )

        for event_name, data in publishes:
            await self.broker.publish(event_name, data)

    # ------------------------------------------------------------------
    # Change materialization
    # ------------------------------------------------------------------
    async def _materialize_change(
        self,
        conn: aiosqlite.Connection,
        event: dict[str, Any],
        payload: dict[str, Any],
        service: dict[str, Any],
    ) -> str | None:
        existing = await fetch_one(
            conn, "SELECT id FROM changes WHERE event_id = ?", (event["id"],)
        )
        if existing:
            return existing["id"]

        event_type = event["event_type"]
        severity = event["severity"]
        status = _normalized_change_status(payload)
        components = _components_from_payload(payload)
        actor = str(payload.get("actor") or payload.get("deployed_by") or payload.get("user") or "")[:120]
        commit_sha = str(
            payload.get("commit_sha") or payload.get("sha") or payload.get("commit") or ""
        )[:80]
        version_tag = str(
            payload.get("version_tag") or payload.get("version") or payload.get("tag") or ""
        )[:80]
        diff_summary = _diff_summary(payload)

        if event_type == "deploy":
            change_type = "deploy"
        elif event_type == "config_change":
            change_type = "config"
        elif event_type == "infra_change":
            change_type = "infra"
        elif event_type == "build":
            failed = severity in ("error", "critical") or status == "failed"
            if not failed:
                return None
            change_type = "build_failure"
            status = "failed"
        else:
            return None

        pre_risk = 0.0
        try:
            evaluation = await evaluate_predeploy_risk(
                conn,
                service_id=service["id"],
                change_type=change_type,
                changed_components=components,
                environment=event["environment"],
            )
            pre_risk = float(evaluation["risk_score"])
        except Exception:
            pre_risk = 0.0

        change_id = new_id("chg")
        await execute(
            conn,
            "INSERT INTO changes (id, event_id, service_id, change_type, actor, commit_sha, "
            "version_tag, changed_components_json, diff_summary, status, pre_risk_score, occurred_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                change_id,
                event["id"],
                service["id"],
                change_type,
                actor,
                commit_sha,
                version_tag,
                json_dumps(components),
                diff_summary,
                status,
                pre_risk,
                event["occurred_at"],
            ),
        )
        return change_id

    # ------------------------------------------------------------------
    # Anomaly handling
    # ------------------------------------------------------------------
    async def _fetch_incident(self, conn: aiosqlite.Connection, incident_id: str) -> dict[str, Any]:
        row = await fetch_one(
            conn,
            "SELECT i.*, s.name AS primary_service_name FROM incidents i "
            "LEFT JOIN services s ON s.id = i.primary_service_id WHERE i.id = ?",
            (incident_id,),
        )
        if row is None:
            raise RuntimeError(f"incident disappeared: {incident_id}")
        return row

    async def _fetch_correlations_joined(
        self, conn: aiosqlite.Connection, incident_id: str
    ) -> list[dict[str, Any]]:
        return await fetch_all(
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

    async def _handle_anomaly(
        self,
        conn: aiosqlite.Connection,
        event: dict[str, Any],
        service: dict[str, Any],
        payload: dict[str, Any],
        detection: DetectionResult,
    ) -> list[tuple[str, dict[str, Any]]]:
        publishes: list[tuple[str, dict[str, Any]]] = []
        event_time = event["occurred_at"]
        now = now_iso()
        fingerprint = event["fingerprint"]

        graph = await load_graph(conn)
        radius = compute_blast_radius(graph, service["id"], self.settings.topology_max_hops)
        distances: dict[str, int] = radius.get("distances", {})
        affected_now: list[str] = list(radius.get("service_ids", []) or [service["id"]])

        active = await fetch_one(
            conn,
            "SELECT * FROM incidents WHERE primary_service_id = ? AND fingerprint = ? "
            "AND status IN ('open', 'investigating') ORDER BY started_at DESC LIMIT 1",
            (service["id"], fingerprint),
        )
        is_new = active is None
        old_risk = float(active["risk_score"]) if active else 0.0
        old_ai_status = active["ai_status"] if active else "not_needed"
        old_affected = parse_list_json(active["affected_services_json"]) if active else []
        old_top = 0.0
        if active:
            top_row = await fetch_one(
                conn,
                "SELECT MAX(correlation_score) AS top FROM incident_correlations WHERE incident_id = ?",
                (active["id"],),
            )
            old_top = float(top_row["top"]) if top_row and top_row["top"] is not None else 0.0

        started_at = active["started_at"] if active else event_time
        candidates = await compute_candidate_correlations(
            conn,
            primary_service_id=service["id"],
            incident_started_at=started_at,
            window_end_at=event_time,
            service_distances=distances,
            lookback_minutes=self.settings.incident_lookback_minutes,
            cold_hist_rate=self.settings.cold_hist_rate,
        )
        top_new = float(candidates[0]["correlation_score"]) if candidates else 0.0
        top_for_risk = max(top_new, old_top)

        affected_union = sorted(set(old_affected) | set(affected_now))

        severity = _map_severity(event["severity"])
        rule_names = set(detection.rules)
        if "critical_severity" in rule_names:
            severity = "critical"
        elif severity == "warning" and rule_names & {
            "build_failure",
            "crash_loop",
            "error_spike",
            "health_check_failure",
        }:
            severity = "error"

        risk = incident_risk_score(
            top_for_risk, detection.z_score, len(affected_union), service["tier"]
        )
        if active:
            risk = max(old_risk, risk)
            incident_severity = _max_severity(active["severity"], severity)
            await execute(
                conn,
                "UPDATE incidents SET severity = ?, risk_score = ?, affected_services_json = ?, "
                "last_seen_at = ? WHERE id = ?",
                (
                    incident_severity,
                    risk,
                    json_dumps(affected_union),
                    max(active["last_seen_at"], event_time),
                    active["id"],
                ),
            )
            incident_id = active["id"]
        else:
            incident_id = new_id("inc")
            incident_severity = severity
            await execute(
                conn,
                "INSERT INTO incidents (id, primary_service_id, fingerprint, title, status, severity, "
                "risk_score, affected_services_json, ai_status, started_at, last_seen_at, resolved_at) "
                "VALUES (?, ?, ?, ?, 'open', ?, ?, ?, 'not_needed', ?, ?, NULL)",
                (
                    incident_id,
                    service["id"],
                    fingerprint,
                    detection.title or f"Anomaly on {service['name']}",
                    incident_severity,
                    risk,
                    json_dumps(affected_union),
                    started_at,
                    event_time,
                ),
            )

        # Upsert correlations
        existing_rows = await fetch_all(
            conn,
            "SELECT * FROM incident_correlations WHERE incident_id = ?",
            (incident_id,),
        )
        existing_by_change = {row["change_id"]: row for row in existing_rows}
        new_corr_added = False
        payload_component = str(payload.get("component") or "").strip()
        for candidate in candidates:
            change = candidate["change"]
            reason_codes = list(candidate["reason_codes"])
            if payload_component:
                comps = change_components(change)
                if any(c.lower() == payload_component.lower() for c in comps):
                    reason_codes.append("component_match")
            score = float(candidate["correlation_score"])
            delta = int(candidate["temporal_distance_sec"])
            hops = int(candidate["topology_hops"])
            existing = existing_by_change.get(change["id"])
            if existing is None:
                await execute(
                    conn,
                    "INSERT INTO incident_correlations (id, incident_id, change_id, correlation_score, "
                    "temporal_distance_sec, topology_hops, reason_codes_json, confirmed_by_operator) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, NULL)",
                    (
                        new_id("corr"),
                        incident_id,
                        change["id"],
                        score,
                        delta,
                        hops,
                        json_dumps(reason_codes),
                    ),
                )
                new_corr_added = True
            elif score > float(existing["correlation_score"]):
                await execute(
                    conn,
                    "UPDATE incident_correlations SET correlation_score = ?, temporal_distance_sec = ?, "
                    "topology_hops = ?, reason_codes_json = ? WHERE id = ?",
                    (score, delta, hops, json_dumps(reason_codes), existing["id"]),
                )

        corr_count_row = await fetch_one(
            conn,
            "SELECT COUNT(*) AS count FROM incident_correlations WHERE incident_id = ?",
            (incident_id,),
        )
        corr_count = int(corr_count_row["count"]) if corr_count_row else 0
        top_change_row = await fetch_one(
            conn,
            "SELECT ch.change_type FROM incident_correlations ic "
            "JOIN changes ch ON ch.id = ic.change_id WHERE ic.incident_id = ? "
            "ORDER BY ic.correlation_score DESC, ic.temporal_distance_sec ASC, ic.change_id ASC LIMIT 1",
            (incident_id,),
        )
        top_change_type = top_change_row["change_type"] if top_change_row else "none"

        risk_jump = risk - old_risk if active else risk

        gate_attempt = True
        if active:
            if old_ai_status in ("queued", "running"):
                gate_attempt = False
                self.metrics.gate_escalation_skipped += 1
            elif old_ai_status in ("completed", "cached", "failed"):
                if not (new_corr_added or risk_jump >= 20.0):
                    gate_attempt = False
                    self.metrics.gate_escalation_skipped += 1

        gate_publishes: list[tuple[str, dict[str, Any]]] = []
        if gate_attempt:
            gate_publishes = await self._apply_ai_triage_gate(
                conn,
                incident_id=incident_id,
                service=service,
                radius=radius,
                affected_union=affected_union,
                corr_count=corr_count,
                top_change_type=top_change_type,
                risk=risk,
                severity=incident_severity,
                fingerprint=fingerprint,
                now=now,
            )

        incident_row = await self._fetch_incident(conn, incident_id)
        sse_payload = incident_sse(incident_row)
        if is_new:
            publishes.append(("incident_created", sse_payload))
        else:
            publishes.append(("incident_updated", sse_payload))
        publishes.extend(gate_publishes)
        return publishes

    async def _apply_ai_triage_gate(
        self,
        conn: aiosqlite.Connection,
        *,
        incident_id: str,
        service: dict[str, Any],
        radius: dict[str, Any],
        affected_union: list[str],
        corr_count: int,
        top_change_type: str,
        risk: float,
        severity: str,
        fingerprint: str,
        now: str,
    ) -> list[tuple[str, dict[str, Any]]]:
        publishes: list[tuple[str, dict[str, Any]]] = []
        self.metrics.gate_evaluations += 1

        threshold_met = (
            risk >= self.settings.ai_risk_threshold
            or severity == "critical"
            or (len(affected_union) >= 2 and corr_count >= 1)
        )
        if not threshold_met:
            self.metrics.gate_threshold_failed += 1
            return publishes

        cache_key = make_cache_key(service["id"], fingerprint, top_change_type)
        cache_row = await fetch_one(
            conn,
            "SELECT response_json, expires_at FROM ai_cache WHERE cache_key = ? AND expires_at > ?",
            (cache_key, now),
        )
        cached_output: dict[str, Any] | None = None
        if cache_row is not None:
            try:
                cached_output = InvestigationOutput.model_validate(
                    json_loads(cache_row["response_json"], {})
                ).model_dump()
            except Exception:
                cached_output = None

        if cached_output is not None:
            self.metrics.cache_hits += 1
            row = await self._write_investigation_row(
                conn,
                incident_id=incident_id,
                cache_key=cache_key,
                model_name="cache",
                output=cached_output,
                latency_ms=0,
                source="cache",
                failure_reason=None,
            )
            await execute(
                conn, "UPDATE incidents SET ai_status = 'cached' WHERE id = ?", (incident_id,)
            )
            return self._investigation_publishes(row, incident_id, ai_status="cached", cached=True)

        self.metrics.cache_misses += 1
        breaker_state = self.breaker.state()
        blocked_reason: str | None = None
        if breaker_state == "OPEN":
            blocked_reason = "circuit_breaker_open"
            self.metrics.gate_blocked_breaker += 1
        elif self.rate_limiter.available() < 1.0:
            blocked_reason = "rate_limit_exceeded"
            self.metrics.gate_blocked_rate_limit += 1

        if blocked_reason is not None:
            incident_row = await self._fetch_incident(conn, incident_id)
            joined = await self._fetch_correlations_joined(conn, incident_id)
            output = build_deterministic_fallback(
                incident_public(incident_row), joined, public_blast_radius(radius)
            )
            row = await self._write_investigation_row(
                conn,
                incident_id=incident_id,
                cache_key=cache_key,
                model_name="deterministic-fallback",
                output=output,
                latency_ms=0,
                source="fallback",
                failure_reason=blocked_reason,
            )
            await self._upsert_cache(conn, cache_key, output, now)
            await execute(
                conn, "UPDATE incidents SET ai_status = 'failed' WHERE id = ?", (incident_id,)
            )
            self.metrics.fallback_written += 1
            self.metrics.cache_writes += 1
            return self._investigation_publishes(
                row, incident_id, ai_status="failed", cached=False, failure_reason=blocked_reason
            )

        existing_job = await fetch_one(
            conn,
            "SELECT id FROM processing_jobs WHERE job_type = 'investigate_incident' "
            "AND ref_id = ? AND status IN ('queued', 'running') LIMIT 1",
            (incident_id,),
        )
        if existing_job is None:
            await execute(
                conn,
                "INSERT INTO processing_jobs (id, job_type, ref_id, status, attempts, next_run_at, "
                "last_error, created_at) VALUES (?, 'investigate_incident', ?, 'queued', 0, ?, NULL, ?)",
                (new_id("job"), incident_id, now, now),
            )
            await execute(
                conn, "UPDATE incidents SET ai_status = 'queued' WHERE id = ?", (incident_id,)
            )
            self.metrics.gate_enqueued += 1
        return publishes

    async def _upsert_cache(
        self, conn: aiosqlite.Connection, cache_key: str, output: dict[str, Any], now: str
    ) -> None:
        expires_at = iso_shift(now, self.settings.ai_cache_ttl_seconds)
        await execute(
            conn,
            "INSERT INTO ai_cache (cache_key, response_json, expires_at) VALUES (?, ?, ?) "
            "ON CONFLICT(cache_key) DO UPDATE SET response_json = excluded.response_json, "
            "expires_at = excluded.expires_at",
            (cache_key, json_dumps(output), expires_at),
        )

    async def _write_investigation_row(
        self,
        conn: aiosqlite.Connection,
        *,
        incident_id: str,
        cache_key: str,
        model_name: str,
        output: dict[str, Any],
        latency_ms: int,
        source: str,
        failure_reason: str | None,
    ) -> dict[str, Any]:
        investigation_id = new_id("ai")
        created_at = now_iso()
        evidence = {
            "suspected_change_ids": output.get("suspected_change_ids", []),
            "causal_chain": output.get("causal_chain", []),
            "immediate_mitigation": output.get("immediate_mitigation", ""),
            "source": source,
            "failure_reason": failure_reason,
        }
        await execute(
            conn,
            "INSERT INTO ai_investigations (id, incident_id, cache_key, model_name, "
            "root_cause_hypothesis, confidence, evidence_json, preventive_actions_json, "
            "latency_ms, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                investigation_id,
                incident_id,
                cache_key,
                model_name,
                str(output.get("root_cause_hypothesis", "")),
                float(output.get("confidence", 0.0)),
                json_dumps(evidence),
                json_dumps(output.get("preventive_actions", [])),
                int(latency_ms),
                created_at,
            ),
        )
        return {
            "id": investigation_id,
            "incident_id": incident_id,
            "cache_key": cache_key,
            "model_name": model_name,
            "root_cause_hypothesis": str(output.get("root_cause_hypothesis", "")),
            "confidence": float(output.get("confidence", 0.0)),
            "evidence_json": json_dumps(evidence),
            "preventive_actions_json": json_dumps(output.get("preventive_actions", [])),
            "latency_ms": int(latency_ms),
            "created_at": created_at,
        }

    def _investigation_publishes(
        self,
        row: dict[str, Any],
        incident_id: str,
        *,
        ai_status: str,
        cached: bool,
        failure_reason: str | None = None,
    ) -> list[tuple[str, dict[str, Any]]]:
        evidence = json_loads(row["evidence_json"], {}) or {}
        data: dict[str, Any] = {
            "incident_id": incident_id,
            "investigation_id": row["id"],
            "ai_status": ai_status,
            "model_name": row["model_name"],
            "confidence": float(row["confidence"]),
            "root_cause_hypothesis": row["root_cause_hypothesis"],
            "causal_chain": evidence.get("causal_chain", []),
            "immediate_mitigation": evidence.get("immediate_mitigation", ""),
            "preventive_actions": parse_list_json(row["preventive_actions_json"]),
            "cached": cached,
            "fallback": row["model_name"] == "deterministic-fallback",
            "latency_ms": int(row["latency_ms"]),
        }
        if failure_reason:
            data["failure_reason"] = failure_reason
        publishes: list[tuple[str, dict[str, Any]]] = [("ai_completed", data)]
        if ai_status == "failed":
            publishes.append(
                (
                    "ai_failed",
                    {
                        "incident_id": incident_id,
                        "reason": failure_reason or "llm_failure",
                        "model_name": row["model_name"],
                    },
                )
            )
        return publishes
