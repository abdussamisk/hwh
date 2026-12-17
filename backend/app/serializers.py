"""Row -> API/dict serializers shared by API, investigator and worker."""

from __future__ import annotations

from typing import Any

from .utils import json_loads


def parse_list_json(value: Any) -> list[Any]:
    parsed = json_loads(value, [])
    return parsed if isinstance(parsed, list) else []


def incident_public(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "primary_service_id": row["primary_service_id"],
        "primary_service_name": row.get("primary_service_name") or row["primary_service_id"],
        "fingerprint": row["fingerprint"],
        "title": row["title"],
        "status": row["status"],
        "severity": row["severity"],
        "risk_score": float(row["risk_score"]),
        "affected_services": parse_list_json(row.get("affected_services_json")),
        "ai_status": row["ai_status"],
        "started_at": row["started_at"],
        "last_seen_at": row["last_seen_at"],
        "resolved_at": row.get("resolved_at"),
    }


def incident_sse(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "primary_service_id": row["primary_service_id"],
        "title": row["title"],
        "status": row["status"],
        "severity": row["severity"],
        "risk_score": float(row["risk_score"]),
        "ai_status": row["ai_status"],
        "started_at": row["started_at"],
        "last_seen_at": row["last_seen_at"],
    }


def change_public(row: dict[str, Any]) -> dict[str, Any]:
    result = {
        "id": row["id"],
        "event_id": row["event_id"],
        "service_id": row["service_id"],
        "service_name": row.get("service_name") or row["service_id"],
        "change_type": row["change_type"],
        "actor": row["actor"],
        "commit_sha": row["commit_sha"],
        "version_tag": row["version_tag"],
        "changed_components": parse_list_json(row.get("changed_components_json")),
        "diff_summary": row["diff_summary"],
        "status": row["status"],
        "pre_risk_score": float(row["pre_risk_score"]),
        "occurred_at": row["occurred_at"],
    }
    if "environment" in row:
        result["environment"] = row["environment"]
    return result


def correlation_public(row: dict[str, Any]) -> dict[str, Any]:
    confirmed = row.get("confirmed_by_operator")
    return {
        "id": row["id"],
        "incident_id": row["incident_id"],
        "change_id": row["change_id"],
        "correlation_score": float(row["correlation_score"]),
        "temporal_distance_sec": int(row["temporal_distance_sec"]),
        "topology_hops": int(row["topology_hops"]),
        "reason_codes": parse_list_json(row.get("reason_codes_json")),
        "confirmed_by_operator": None if confirmed is None else bool(confirmed),
        "change": {
            "id": row["change_id"],
            "service_id": row.get("change_service_id") or row.get("service_id"),
            "service_name": row.get("change_service_name") or row.get("change_service_id"),
            "change_type": row.get("change_type"),
            "actor": row.get("actor", ""),
            "commit_sha": row.get("commit_sha", ""),
            "version_tag": row.get("version_tag", ""),
            "changed_components": parse_list_json(row.get("changed_components_json")),
            "diff_summary": row.get("diff_summary", ""),
            "status": row.get("change_status") or row.get("status"),
            "pre_risk_score": float(row.get("pre_risk_score") or 0.0),
            "occurred_at": row.get("change_occurred_at") or row.get("occurred_at"),
        },
    }


def investigation_public(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    evidence = json_loads(row.get("evidence_json"), {}) or {}
    preventive = parse_list_json(row.get("preventive_actions_json"))
    return {
        "id": row["id"],
        "incident_id": row["incident_id"],
        "cache_key": row["cache_key"],
        "model_name": row["model_name"],
        "root_cause_hypothesis": row["root_cause_hypothesis"],
        "suspected_change_ids": evidence.get("suspected_change_ids", []),
        "confidence": float(row["confidence"]),
        "causal_chain": evidence.get("causal_chain", []),
        "immediate_mitigation": evidence.get("immediate_mitigation", ""),
        "evidence": evidence,
        "recalled_memories": evidence.get("recalled_memories", []),
        "hindsight_recall": evidence.get("hindsight_recall"),
        "preventive_actions": preventive,
        "latency_ms": int(row["latency_ms"]),
        "created_at": row["created_at"],
    }


def investigation_sse(row: dict[str, Any], incident_id: str, cached: bool = False) -> dict[str, Any]:
    evidence = json_loads(row.get("evidence_json"), {}) or {}
    return {
        "incident_id": incident_id,
        "investigation_id": row["id"],
        "ai_status": "cached" if cached else None,
        "model_name": row["model_name"],
        "confidence": float(row["confidence"]),
        "root_cause_hypothesis": row["root_cause_hypothesis"],
        "causal_chain": evidence.get("causal_chain", []),
        "immediate_mitigation": evidence.get("immediate_mitigation", ""),
        "preventive_actions": parse_list_json(row.get("preventive_actions_json")),
    }
