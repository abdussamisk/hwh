"""SLAPP stdio MCP server exposing 4 read/evaluation tools.

Tools:
  - slapp_list_high_risk_incidents(status="open", min_risk=50.0)
  - slapp_get_incident(incident_id)
  - slapp_check_deploy_risk(service, change_type, changed_components)
  - slapp_get_service_blast_radius(service)

The server prefers the live SLAPP HTTP API (SLAPP_API_URL) and transparently
falls back to reading the SQLite database (SLAPP_DB_PATH) with the same
deterministic backend functions when the API is not reachable. Read-only: no
tool mutates state and none of them call an LLM.
"""

from __future__ import annotations

import asyncio
import os
import sqlite3
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
from mcp.server.mcpserver import MCPServer

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_ROOT = REPO_ROOT / "backend"
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.api import _incident_detail_data  # noqa: E402
from app.correlation import correlation_score, historical_failure_rate  # noqa: E402
from app.db import InlineWriteConnection, execute, fetch_all, fetch_one  # noqa: E402
from app.risk import evaluate_predeploy_risk  # noqa: E402
from app.serializers import (  # noqa: E402
    correlation_public,
    incident_public,
    parse_list_json,
)
from app.topology import compute_blast_radius, get_blast_radius, public_blast_radius, resolve_service  # noqa: E402

DEFAULT_API_URL = "http://127.0.0.1:8000/api/v1"
DEFAULT_DB_PATH = "backend/data/slapp.db"
HTTP_TIMEOUT_SECONDS = 3.0

server = MCPServer(
    name="slapp-mcp",
    instructions=(
        "SLAPP incident intelligence and deterministic pre-deploy risk tools. "
        "Read-only access to incidents, correlated changes, AI investigations, "
        "service blast radius, and deterministic deploy risk evaluation."
    ),
)


# ----------------------------------------------------------------------
# Configuration / transport helpers
# ----------------------------------------------------------------------
def _api_url() -> str:
    return os.environ.get("SLAPP_API_URL", DEFAULT_API_URL).rstrip("/")


def _db_path() -> Path:
    raw = os.environ.get("SLAPP_DB_PATH", DEFAULT_DB_PATH).strip() or DEFAULT_DB_PATH
    path = Path(raw)
    if path.is_absolute():
        return path
    candidate = REPO_ROOT / path
    if candidate.exists() or (REPO_ROOT / "backend").is_dir():
        return candidate
    return Path.cwd() / path


def _api_headers() -> dict[str, str]:
    api_key = os.environ.get("SLAPP_API_KEY", "").strip()
    headers = {"Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    return headers


def _api_call(
    method: str,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
    timeout: float = HTTP_TIMEOUT_SECONDS,
) -> tuple[Any | None, int | None]:
    """Return (payload, status_code). status_code None means API unreachable."""
    url = f"{_api_url()}{path}"
    try:
        with httpx.Client(timeout=timeout) as client:
            response = client.request(
                method, url, params=params, json=json_body, headers=_api_headers()
            )
    except Exception:
        return None, None
    try:
        payload = response.json()
    except ValueError:
        payload = {"error": response.text[:500]}
    return payload, response.status_code


class _InlineReadDatabase:
    """Minimal async-shaped read-only SQLite adapter for backend functions."""

    def __init__(self, path: Path) -> None:
        self.path = path

    @asynccontextmanager
    async def read(self):
        conn = sqlite3.connect(str(self.path), timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.execute("PRAGMA query_only = ON")
        wrapped = InlineWriteConnection(conn)
        try:
            yield wrapped
        finally:
            conn.close()

    async def fetch_one(self, sql: str, params: tuple[Any, ...] = ()) -> dict[str, Any] | None:
        async with self.read() as conn:
            return await fetch_one(conn, sql, params)

    async def fetch_all(self, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        async with self.read() as conn:
            return await fetch_all(conn, sql, params)


def _run_sqlite(coro_factory):
    path = _db_path()
    if not path.exists():
        raise FileNotFoundError(
            f"SLAPP database not found at {path}. Start the backend or set SLAPP_DB_PATH."
        )

    async def runner():
        db = _InlineReadDatabase(path)
        return await coro_factory(db)

    return asyncio.run(runner())


# ----------------------------------------------------------------------
# SQLite fallback implementations (same deterministic logic as the API)
# ----------------------------------------------------------------------
async def _sqlite_list_high_risk(db: _InlineReadDatabase, status: str, min_risk: float) -> dict[str, Any]:
    where = ["i.risk_score >= ?"]
    params: list[Any] = [float(min_risk)]
    statuses = [s.strip() for s in (status or "").split(",") if s.strip()]
    if statuses:
        placeholders = ",".join("?" for _ in statuses)
        where.append(f"i.status IN ({placeholders})")
        params.extend(statuses)
    where_sql = "WHERE " + " AND ".join(where)
    async with db.read() as conn:
        total_row = await fetch_one(conn, f"SELECT COUNT(*) AS total FROM incidents i {where_sql}", tuple(params))
        total = int(total_row["total"]) if total_row else 0
        rows = await fetch_all(
            conn,
            "SELECT i.*, s.name AS primary_service_name FROM incidents i "
            "LEFT JOIN services s ON s.id = i.primary_service_id "
            f"{where_sql} ORDER BY i.risk_score DESC, i.last_seen_at DESC, i.id DESC LIMIT 100",
            tuple(params),
        )
        top_by_incident: dict[str, dict[str, Any]] = {}
        ids = [row["id"] for row in rows]
        if ids:
            placeholders = ",".join("?" for _ in ids)
            corr_rows = await fetch_all(
                conn,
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
                top_by_incident.setdefault(corr["incident_id"], correlation_public(corr))
    items = []
    for row in rows:
        item = incident_public(row)
        item["top_correlation"] = top_by_incident.get(row["id"])
        items.append(item)
    return {"items": items, "total": total}


async def _sqlite_get_incident(db: _InlineReadDatabase, incident_id: str) -> dict[str, Any] | None:
    return await _incident_detail_data(db, incident_id)  # type: ignore[arg-type]


async def _sqlite_check_deploy_risk(
    db: _InlineReadDatabase, service: str, change_type: str, changed_components: list[str]
) -> dict[str, Any]:
    async with db.read() as conn:
        return await evaluate_predeploy_risk(
            conn,  # type: ignore[arg-type]
            service_ref=service,
            change_type=change_type,
            changed_components=changed_components,
            environment="production",
        )


async def _sqlite_blast_radius(db: _InlineReadDatabase, service: str) -> dict[str, Any] | None:
    async with db.read() as conn:
        svc = await resolve_service(conn, service)  # type: ignore[arg-type]
        if svc is None:
            return None
        radius = await get_blast_radius(conn, svc["id"], 3)  # type: ignore[arg-type]
        active_rows = await fetch_all(
            conn,
            "SELECT primary_service_id, COUNT(*) AS active_incidents, "
            "MAX(risk_score) AS max_risk_score, "
            "SUM(CASE WHEN severity = 'critical' THEN 1 ELSE 0 END) AS critical_incidents "
            "FROM incidents WHERE status IN ('open', 'investigating') GROUP BY primary_service_id",
        )
    active_map = {row["primary_service_id"]: row for row in active_rows}
    result = public_blast_radius(radius)
    for node in result.get("services", []):
        active = active_map.get(node["id"])
        active_count = int(active["active_incidents"]) if active else 0
        max_risk = float(active["max_risk_score"]) if active and active["max_risk_score"] is not None else 0.0
        critical_count = int(active["critical_incidents"] or 0) if active else 0
        if active_count == 0:
            status = "healthy"
        elif max_risk >= 70.0 or critical_count > 0:
            status = "critical"
        else:
            status = "degraded"
        node["status"] = status
        node["active_incidents"] = active_count
        node["max_risk_score"] = max_risk
    return result


# ----------------------------------------------------------------------
# MCP tools
# ----------------------------------------------------------------------
@server.tool(
    name="slapp_list_high_risk_incidents",
    description=(
        "List SLAPP incidents filtered by status and minimum risk score, ordered by risk "
        "descending. Each incident includes its top correlated change when available. "
        "Defaults: status='open', min_risk=50.0. Use status='' (empty) to include all statuses."
    ),
)
def slapp_list_high_risk_incidents(status: str = "open", min_risk: float = 50.0) -> dict[str, Any]:
    params: dict[str, Any] = {"min_risk": float(min_risk), "limit": 100}
    if status and status.strip():
        params["status"] = status.strip()
    payload, code = _api_call("GET", "/incidents", params=params)
    if code == 200 and isinstance(payload, dict):
        return payload
    if code is not None and code != 200:
        return {"error": f"SLAPP API returned HTTP {code}", "detail": payload}
    try:
        return _run_sqlite(lambda db: _sqlite_list_high_risk(db, status, float(min_risk)))
    except Exception as exc:
        return {"error": f"{type(exc).__name__}: {exc}"}


@server.tool(
    name="slapp_get_incident",
    description=(
        "Get full detail for one SLAPP incident: incident summary, ranked correlated changes "
        "(with reason codes), the latest AI investigation (or deterministic fallback), and the "
        "service blast radius."
    ),
)
def slapp_get_incident(incident_id: str) -> dict[str, Any]:
    incident_id = (incident_id or "").strip()
    if not incident_id:
        return {"error": "incident_id is required"}
    payload, code = _api_call("GET", f"/incidents/{quote(incident_id, safe='')}")
    if code == 200 and isinstance(payload, dict):
        return payload
    if code == 404:
        return {"error": f"Incident not found: {incident_id}", "status_code": 404}
    if code is not None and code != 200:
        return {"error": f"SLAPP API returned HTTP {code}", "detail": payload}
    try:
        data = _run_sqlite(lambda db: _sqlite_get_incident(db, incident_id))
        if data is None:
            return {"error": f"Incident not found: {incident_id}", "status_code": 404}
        return data
    except Exception as exc:
        return {"error": f"{type(exc).__name__}: {exc}"}


@server.tool(
    name="slapp_check_deploy_risk",
    description=(
        "Deterministically evaluate pre-deploy risk (zero AI calls) for a proposed service "
        "change. Returns risk_score (0-100), decision ('pass' | 'warn' | 'block'), "
        "historical_matches and contributing factors. change_type is one of deploy, config, "
        "config_change, infra, infra_change, build, build_failure."
    ),
)
def slapp_check_deploy_risk(
    service: str, change_type: str, changed_components: list[str] | None = None
) -> dict[str, Any]:
    components = [str(c) for c in (changed_components or []) if str(c).strip()]
    body = {
        "service": service,
        "change_type": change_type,
        "changed_components": components,
        "environment": "production",
    }
    payload, code = _api_call("POST", "/risk/evaluate", json_body=body)
    if code == 200 and isinstance(payload, dict):
        return payload
    if code is not None and code not in (200, 422):
        return {"error": f"SLAPP API returned HTTP {code}", "detail": payload}
    try:
        return _run_sqlite(
            lambda db: _sqlite_check_deploy_risk(db, service, change_type, components)
        )
    except ValueError as exc:
        return {"error": str(exc)}
    except Exception as exc:
        return {"error": f"{type(exc).__name__}: {exc}"}


@server.tool(
    name="slapp_get_service_blast_radius",
    description=(
        "Get the deterministic dependency blast radius (up to 3 hops) for a service: "
        "reachable services with distance/direction/current status, upstream and downstream "
        "ids, and subgraph edges."
    ),
)
def slapp_get_service_blast_radius(service: str) -> dict[str, Any]:
    service = (service or "").strip()
    if not service:
        return {"error": "service is required"}
    topology, code = _api_call("GET", "/topology")
    if code == 200 and isinstance(topology, dict) and isinstance(topology.get("nodes"), list):
        nodes = topology["nodes"]
        edges = topology.get("edges", [])
        target = next((n for n in nodes if n.get("id") == service), None)
        if target is None:
            target = next((n for n in nodes if n.get("name") == service), None)
        if target is None:
            return {"error": f"Service not found: {service}", "status_code": 404}
        graph = {
            "services": [{"id": n["id"], "name": n.get("name", n["id"]), "tier": n.get("tier", "standard")} for n in nodes],
            "edges": edges,
        }
        radius = compute_blast_radius(graph, target["id"], 3)
        result = public_blast_radius(radius)
        status_map = {n["id"]: n for n in nodes}
        for node in result.get("services", []):
            src = status_map.get(node["id"], {})
            node["status"] = src.get("status", "healthy")
            node["active_incidents"] = src.get("active_incidents", 0)
            node["max_risk_score"] = src.get("max_risk_score", 0.0)
        return result
    if code is not None and code != 200:
        return {"error": f"SLAPP API returned HTTP {code}", "detail": topology}
    try:
        result = _run_sqlite(lambda db: _sqlite_blast_radius(db, service))
        if result is None:
            return {"error": f"Service not found: {service}", "status_code": 404}
        return result
    except Exception as exc:
        return {"error": f"{type(exc).__name__}: {exc}"}


@server.tool(
    name="slapp_reflect_history",
    description=(
        "Explicitly run Hindsight Reflect over retained historical SLAPP incidents to answer "
        "cross-incident pattern questions (e.g. risky deploy patterns, repeat service failures, "
        "effective preventive actions). Additive manual tool; requires the SLAPP HTTP API and "
        "Hindsight configured server-side."
    ),
)
def slapp_reflect_history(
    query: str,
    service: str = "",
    environment: str = "",
    budget: str = "low",
) -> dict[str, Any]:
    cleaned_query = (query or "").strip()
    if len(cleaned_query) < 3:
        return {"error": "query must be at least 3 characters"}
    normalized_budget = (budget or "low").strip().lower()
    if normalized_budget not in ("low", "mid", "high"):
        normalized_budget = "low"
    body: dict[str, Any] = {
        "query": cleaned_query,
        "budget": normalized_budget,
    }
    if service and service.strip():
        body["service"] = service.strip()
    if environment and environment.strip():
        body["environment"] = environment.strip()
    payload, code = _api_call("POST", "/memory/reflect", json_body=body, timeout=20.0)
    if code == 200 and isinstance(payload, dict):
        return payload
    if code is not None:
        return {"error": f"SLAPP API returned HTTP {code}", "detail": payload}
    return {
        "status": "unavailable",
        "query": cleaned_query,
        "answer": None,
        "based_on": [],
        "error": "SLAPP HTTP API is unreachable; start the backend to run Hindsight Reflect.",
    }


def main() -> None:
    server.run("stdio")


if __name__ == "__main__":
    main()
