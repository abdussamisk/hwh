"""Deterministic change-failure correlation and incident risk scoring."""

from __future__ import annotations

import math
from typing import Any

import aiosqlite

from .db import fetch_all, fetch_one
from .utils import iso_shift, json_loads, parse_ts

TIER_WEIGHTS = {"critical": 1.0, "high": 0.7, "standard": 0.4}
MAX_LOOKBACK_SECONDS = 3600.0


async def historical_failure_rate(
    conn: aiosqlite.Connection,
    service_id: str,
    change_type: str,
    cold_rate: float = 0.2,
) -> float:
    """Operator-confirmed failure ratio for (service_id, change_type), prior when cold."""
    total_row = await fetch_one(
        conn,
        "SELECT COUNT(*) AS total FROM changes WHERE service_id = ? AND change_type = ?",
        (service_id, change_type),
    )
    total = int(total_row["total"]) if total_row else 0
    if total == 0:
        return cold_rate
    confirmed_row = await fetch_one(
        conn,
        "SELECT COUNT(DISTINCT c.id) AS confirmed FROM changes c "
        "JOIN incident_correlations ic ON ic.change_id = c.id "
        "WHERE c.service_id = ? AND c.change_type = ? AND ic.confirmed_by_operator = 1",
        (service_id, change_type),
    )
    confirmed = int(confirmed_row["confirmed"]) if confirmed_row else 0
    if confirmed == 0:
        return cold_rate
    return max(0.0, min(1.0, confirmed / total))


def correlation_score(
    delta_seconds: float,
    hops: int,
    hist_rate: float,
    fail_bonus: float,
) -> float:
    delta = max(0.0, min(MAX_LOOKBACK_SECONDS, float(delta_seconds)))
    temporal = math.exp(-delta / 1200.0)
    topology = 1.0 / (1.0 + max(0, hops))
    score = 0.40 * temporal + 0.30 * topology + 0.20 * hist_rate + 0.10 * fail_bonus
    return round(max(0.0, min(1.0, score)), 4)


def incident_risk_score(
    top_correlation: float,
    z_score: float,
    affected_count: int,
    tier: str,
) -> float:
    tier_weight = TIER_WEIGHTS.get(tier, TIER_WEIGHTS["standard"])
    score = (
        35.0 * max(0.0, min(1.0, top_correlation))
        + 25.0 * min(1.0, max(0.0, z_score) / 6.0)
        + 20.0 * min(1.0, max(0, affected_count) / 4.0)
        + 20.0 * tier_weight
    )
    return round(min(100.0, max(0.0, score)), 2)


async def compute_candidate_correlations(
    conn: aiosqlite.Connection,
    *,
    primary_service_id: str,
    incident_started_at: str,
    window_end_at: str,
    service_distances: dict[str, int],
    lookback_minutes: int = 60,
    cold_hist_rate: float = 0.2,
) -> list[dict[str, Any]]:
    """Match changes in [T - lookback, T] across the blast radius, ranked by score."""
    if not service_distances:
        return []
    window_start = iso_shift(window_end_at, -lookback_minutes * 60)
    service_ids = list(service_distances.keys())
    placeholders = ",".join("?" for _ in service_ids)
    changes = await fetch_all(
        conn,
        f"SELECT * FROM changes WHERE service_id IN ({placeholders}) "
        "AND occurred_at >= ? AND occurred_at <= ? ORDER BY occurred_at DESC LIMIT 100",
        (*service_ids, window_start, window_end_at),
    )
    if not changes:
        return []

    started_dt = parse_ts(incident_started_at)
    hist_cache: dict[tuple[str, str], float] = {}
    results: list[dict[str, Any]] = []
    for change in changes:
        key = (change["service_id"], change["change_type"])
        if key not in hist_cache:
            hist_cache[key] = await historical_failure_rate(
                conn, change["service_id"], change["change_type"], cold_hist_rate
            )
        hist_rate = hist_cache[key]
        fail_bonus = 1.0 if change["status"] == "failed" or change["change_type"] == "infra" else 0.3
        raw_delta = (started_dt - parse_ts(change["occurred_at"])).total_seconds()
        delta = max(0.0, min(MAX_LOOKBACK_SECONDS, raw_delta))
        hops = int(service_distances.get(change["service_id"], 0))
        score = correlation_score(delta, hops, hist_rate, fail_bonus)
        reason_codes = [
            "temporal_proximity" if delta <= 600 else "within_lookback_window",
            "same_service" if hops == 0 else f"topology_hop_{hops}",
            "historical_precedent" if hist_rate > cold_hist_rate else "cold_history_prior",
        ]
        if change["status"] == "failed":
            reason_codes.append("failed_change")
        if change["change_type"] == "infra":
            reason_codes.append("infra_change")
        if change["change_type"] == "build_failure":
            reason_codes.append("build_failure")
        results.append(
            {
                "change": change,
                "correlation_score": score,
                "temporal_distance_sec": int(round(delta)),
                "topology_hops": hops,
                "reason_codes": reason_codes,
                "hist_rate": hist_rate,
                "fail_bonus": fail_bonus,
            }
        )

    results.sort(
        key=lambda item: (
            -item["correlation_score"],
            item["temporal_distance_sec"],
            item["change"]["change_id"] if "change_id" in item["change"] else item["change"]["id"],
        )
    )
    return results[:100]


def change_components(change_row: dict[str, Any]) -> list[str]:
    raw = change_row.get("changed_components_json")
    parsed = json_loads(raw, [])
    if isinstance(parsed, list):
        return [str(item) for item in parsed]
    return []
