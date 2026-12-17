"""Deterministic pre-deploy risk evaluation (zero AI, <50ms target)."""

from __future__ import annotations

from typing import Any

import aiosqlite

from .correlation import change_components
from .db import fetch_all
from .topology import compute_blast_radius, load_graph, resolve_service
from .utils import json_loads, utc_now

PREDEPLOY_TYPE_MAP = {
    "deploy": "deploy",
    "deployment": "deploy",
    "config": "config",
    "config_change": "config",
    "config-change": "config",
    "infra": "infra",
    "infra_change": "infra",
    "infra-change": "infra",
    "build": "build_failure",
    "build_failure": "build_failure",
    "build-failure": "build_failure",
}

BASE_POINTS = {"deploy": 10.0, "config": 15.0, "infra": 20.0, "build_failure": 0.0}
TIER_POINTS = {"critical": 10.0, "high": 5.0, "standard": 0.0}


def normalize_change_type(value: str) -> str:
    key = (value or "").strip().lower()
    if key not in PREDEPLOY_TYPE_MAP:
        raise ValueError(
            "change_type must be one of deploy, config, config_change, infra, infra_change, build, build_failure"
        )
    return PREDEPLOY_TYPE_MAP[key]


async def evaluate_predeploy_risk(
    conn: aiosqlite.Connection,
    *,
    service_ref: str | None = None,
    service_id: str | None = None,
    change_type: str,
    changed_components: list[str] | None = None,
    environment: str = "production",
) -> dict[str, Any]:
    """Deterministic pre-deploy gate. Never calls an LLM."""
    normalized_type = normalize_change_type(change_type)
    components = [str(c) for c in (changed_components or []) if str(c).strip()]
    ref = service_id or service_ref or ""
    service = await resolve_service(conn, ref)

    if service:
        sid = service["id"]
        sname = service["name"]
        tier = service["tier"]
    else:
        sid = ref
        sname = ref
        tier = "standard"

    graph = await load_graph(conn)
    radius = compute_blast_radius(graph, sid, 3) if service else {
        "services": [],
        "downstream": [],
        "upstream": [],
        "downstream_count": 0,
        "upstream_count": 0,
        "service_ids": [],
    }
    downstream_count = int(radius.get("downstream_count", 0))
    upstream_count = int(radius.get("upstream_count", 0))

    matches: list[dict[str, Any]] = []
    if service:
        rows = await fetch_all(
            conn,
            "SELECT ic.id AS correlation_id, ic.incident_id, ic.change_id, ic.correlation_score, "
            "ic.temporal_distance_sec, ic.topology_hops, ic.reason_codes_json, ic.confirmed_by_operator, "
            "ch.change_type, ch.changed_components_json, ch.status AS change_status, "
            "ch.occurred_at AS change_occurred_at, ch.diff_summary, ch.version_tag, ch.commit_sha, "
            "i.risk_score AS incident_risk_score, i.severity AS incident_severity, "
            "i.status AS incident_status, i.started_at AS incident_started_at, i.title AS incident_title "
            "FROM incident_correlations ic "
            "JOIN changes ch ON ch.id = ic.change_id "
            "JOIN incidents i ON i.id = ic.incident_id "
            "WHERE ch.service_id = ? AND ch.change_type = ? AND ic.correlation_score >= 0.4 "
            "ORDER BY ic.correlation_score DESC, i.started_at DESC LIMIT 100",
            (sid, normalized_type),
        )
        wanted = {c.lower() for c in components}
        for row in rows:
            change_comps = change_components({"changed_components_json": row["changed_components_json"]})
            overlap = (
                [c for c in change_comps if c.lower() in wanted] if wanted else []
            )
            matches.append(
                {
                    "incident_id": row["incident_id"],
                    "change_id": row["change_id"],
                    "correlation_id": row["correlation_id"],
                    "correlation_score": float(row["correlation_score"]),
                    "confirmed_by_operator": (
                        None
                        if row["confirmed_by_operator"] is None
                        else bool(row["confirmed_by_operator"])
                    ),
                    "component_overlap": overlap,
                    "change_type": row["change_type"],
                    "change_status": row["change_status"],
                    "changed_components": change_comps,
                    "change_occurred_at": row["change_occurred_at"],
                    "diff_summary": row["diff_summary"],
                    "incident_risk_score": float(row["incident_risk_score"]),
                    "incident_severity": row["incident_severity"],
                    "incident_status": row["incident_status"],
                    "incident_title": row["incident_title"],
                    "incident_started_at": row["incident_started_at"],
                    "reason_codes": json_loads(row["reason_codes_json"], []),
                }
            )

    # Active incidents affecting primary or blast radius.
    primary_active: list[dict[str, Any]] = []
    radius_active: list[dict[str, Any]] = []
    if service:
        now = utc_now().isoformat()
        primary_active = await fetch_all(
            conn,
            "SELECT id, title, severity, risk_score, status FROM incidents "
            "WHERE primary_service_id = ? AND status IN ('open', 'investigating') "
            "ORDER BY risk_score DESC LIMIT 10",
            (sid,),
        )
        affected_ids = [s["id"] for s in radius.get("services", []) if s["id"] != sid]
        if affected_ids:
            placeholders = ",".join("?" for _ in affected_ids)
            radius_active = await fetch_all(
                conn,
                f"SELECT id, primary_service_id, title, severity, risk_score, status FROM incidents "
                f"WHERE primary_service_id IN ({placeholders}) AND status IN ('open', 'investigating') "
                "ORDER BY risk_score DESC LIMIT 10",
                tuple(affected_ids),
            )

    factors: list[dict[str, Any]] = []

    def add_factor(name: str, points: float, detail: str) -> None:
        if points <= 0:
            return
        factors.append({"factor": name, "points": round(points, 2), "detail": detail})

    add_factor(
        "change_type",
        BASE_POINTS[normalized_type],
        f"Base risk for {normalized_type} change",
    )
    add_factor(
        "service_tier",
        TIER_POINTS.get(tier, 0.0),
        f"Service tier: {tier}",
    )

    confirmed = [m for m in matches if m["confirmed_by_operator"] is True]
    if confirmed:
        top_confirmed = max(m["correlation_score"] for m in confirmed)
        add_factor(
            "confirmed_precedent",
            25.0 + 20.0 * top_confirmed,
            f"{len(confirmed)} operator-confirmed failure precedent(s); top correlation {top_confirmed:.2f}",
        )
    elif matches:
        top_match = max(m["correlation_score"] for m in matches)
        add_factor(
            "historical_matches",
            20.0 * top_match,
            f"{len(matches)} unconfirmed historical incident correlation(s); top correlation {top_match:.2f}",
        )

    overlap_matches = [m for m in matches if m["component_overlap"]]
    if overlap_matches:
        top_overlap_confirmed = any(m["confirmed_by_operator"] is True for m in overlap_matches)
        add_factor(
            "component_overlap",
            10.0 if top_overlap_confirmed else 5.0,
            f"Changed component(s) overlap {len(overlap_matches)} historical correlation(s)",
        )

    if downstream_count:
        add_factor(
            "downstream_blast_radius",
            min(1.0, downstream_count / 5.0) * 20.0,
            f"{downstream_count} downstream service(s) reachable within 3 hops",
        )

    if primary_active or radius_active:
        points = min(len(primary_active), 2) * 10.0 + (10.0 if radius_active else 0.0)
        detail_parts = []
        if primary_active:
            detail_parts.append(f"{len(primary_active)} active incident(s) on {sname}")
        if radius_active:
            detail_parts.append(
                f"{len(radius_active)} active incident(s) in downstream/upstream blast radius"
            )
        add_factor("active_incident", points, "; ".join(detail_parts))

    raw_score = sum(f["points"] for f in factors)
    risk_score = round(min(100.0, max(0.0, raw_score)), 2)
    if risk_score >= 70.0:
        decision = "block"
    elif risk_score >= 35.0:
        decision = "warn"
    else:
        decision = "pass"

    return {
        "risk_score": risk_score,
        "decision": decision,
        "historical_matches": matches[:10],
        "factors": factors,
        "service_id": sid,
        "service_name": sname,
        "service_tier": tier,
        "change_type": normalized_type,
        "changed_components": components,
        "environment": environment,
        "active_incidents": {
            "primary": primary_active,
            "blast_radius": radius_active,
        },
        "blast_radius": {
            "downstream_count": downstream_count,
            "upstream_count": upstream_count,
            "total_services": len(radius.get("services", [])),
        },
    }
