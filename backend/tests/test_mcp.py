"""Phase 4 acceptance: stdio MCP server exposes the 4 read/evaluation tools."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.helpers import (
    FakeLLM,
    register_dependency,
    register_service,
    send_event,
    start_env,
    wait_processed,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
MCP_SERVER_PATH = REPO_ROOT / "mcp" / "server.py"


def _load_mcp_module():
    spec = importlib.util.spec_from_file_location("slapp_mcp_server", MCP_SERVER_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["slapp_mcp_server"] = module
    spec.loader.exec_module(module)
    return module


def _parse_result(result: Any) -> dict[str, Any]:
    structured = getattr(result, "structured_content", None)
    if isinstance(structured, dict):
        if "result" in structured and len(structured) == 1:
            return structured["result"]
        return structured
    for item in getattr(result, "content", []):
        text = getattr(item, "text", None)
        if text:
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                return parsed
    raise AssertionError(f"Could not parse tool result: {result!r}")


async def _seed_incident_db(tmp_path: Path) -> tuple[str, str]:
    fake_llm = FakeLLM()
    async with start_env(tmp_path, llm=fake_llm) as (client, app, settings):
        await register_service(client, "checkout-api", tier="critical", service_id="checkout-api")
        await register_service(client, "payments-db", tier="high", service_id="payments-db")
        await register_dependency(client, "checkout-api", "payments-db", "sync_api", 5)

        deploy = await send_event(
            client,
            {
                "event_id": "mcp-deploy-1",
                "service": "checkout-api",
                "event_type": "deploy",
                "environment": "production",
                "severity": "info",
                "payload": {
                    "actor": "ci-bot",
                    "commit_sha": "abc123def",
                    "version_tag": "v2.4.0",
                    "changed_components": ["payment_client", "checkout_flow"],
                    "diff_summary": "Update payment_client retry logic",
                    "status": "success",
                },
            },
        )
        assert deploy.status_code == 202
        burst = await send_event(
            client,
            {
                "event_id": "mcp-burst-1",
                "service": "payments-db",
                "event_type": "error_log",
                "environment": "production",
                "severity": "error",
                "payload": {"message": "payment gateway timeout errors", "count": 40},
            },
        )
        assert burst.status_code == 202
        await wait_processed(client, app)

        incidents = (await client.get("/api/v1/incidents")).json()
        assert incidents["total"] == 1
        incident_id = incidents["items"][0]["id"]
        detail = (await client.get(f"/api/v1/incidents/{incident_id}")).json()
        change_id = detail["correlations"][0]["change_id"]
        feedback = await client.patch(
            f"/api/v1/incidents/{incident_id}/feedback",
            json={"confirmed_change_id": change_id, "status": "open"},
        )
        assert feedback.status_code == 200
        db_path = str(settings.resolved_db_path)
    return incident_id, db_path


@pytest.mark.asyncio
async def test_mcp_sqlite_fallback_tools(tmp_path, monkeypatch):
    incident_id, db_path = await _seed_incident_db(tmp_path)
    # Point at a dead port so every tool exercises the read-only SQLite fallback.
    monkeypatch.setenv("SLAPP_API_URL", "http://127.0.0.1:9/api/v1")
    monkeypatch.setenv("SLAPP_DB_PATH", db_path)

    module = _load_mcp_module()
    server = module.server

    tool_names = {tool.name for tool in await server.list_tools()}
    assert {
        "slapp_list_high_risk_incidents",
        "slapp_get_incident",
        "slapp_check_deploy_risk",
        "slapp_get_service_blast_radius",
    }.issubset(tool_names)
    assert "slapp_reflect_history" in tool_names
    assert len(tool_names) == 5

    listed = _parse_result(
        await server.call_tool(
            "slapp_list_high_risk_incidents", {"status": "open", "min_risk": 50.0}
        )
    )
    assert listed["total"] == 1
    item = listed["items"][0]
    assert item["id"] == incident_id
    assert item["risk_score"] >= 50.0
    assert item["top_correlation"]["change"]["service_id"] == "checkout-api"

    detail = _parse_result(
        await server.call_tool("slapp_get_incident", {"incident_id": incident_id})
    )
    assert detail["incident"]["id"] == incident_id
    assert len(detail["correlations"]) == 1
    assert detail["correlations"][0]["confirmed_by_operator"] is True
    assert detail["ai_investigation"]["model_name"] == "fake-free-model"
    assert "payments-db" in detail["blast_radius"]["service_ids"]

    missing = _parse_result(
        await server.call_tool("slapp_get_incident", {"incident_id": "inc-does-not-exist"})
    )
    assert missing["status_code"] == 404

    risk = _parse_result(
        await server.call_tool(
            "slapp_check_deploy_risk",
            {
                "service": "checkout-api",
                "change_type": "deploy",
                "changed_components": ["payment_client"],
            },
        )
    )
    assert risk["decision"] == "block"
    assert risk["risk_score"] >= 70.0
    assert risk["historical_matches"][0]["confirmed_by_operator"] is True

    radius = _parse_result(
        await server.call_tool("slapp_get_service_blast_radius", {"service": "payments-db"})
    )
    assert radius["service_id"] == "payments-db"
    assert "checkout-api" in radius["upstream"]
    by_id = {svc["id"]: svc for svc in radius["services"]}
    assert by_id["payments-db"]["active_incidents"] == 1
    assert by_id["payments-db"]["status"] in ("critical", "degraded")

    unknown = _parse_result(
        await server.call_tool("slapp_get_service_blast_radius", {"service": "nope-svc"})
    )
    assert unknown["status_code"] == 404

    reflect_offline = _parse_result(
        await server.call_tool(
            "slapp_reflect_history",
            {"query": "Which deploy patterns repeatedly fail?"},
        )
    )
    assert reflect_offline["status"] == "unavailable"
    assert reflect_offline["answer"] is None


@pytest.mark.asyncio
async def test_mcp_stdio_handshake_live_db(tmp_path, monkeypatch):
    from mcp.client.session import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

    incident_id, db_path = await _seed_incident_db(tmp_path)
    env = {
        "SLAPP_API_URL": "http://127.0.0.1:9/api/v1",
        "SLAPP_DB_PATH": db_path,
    }
    params = StdioServerParameters(
        command="uv",
        args=["run", "--project", "backend", "python", "mcp/server.py"],
        env=env,
        cwd=str(REPO_ROOT),
    )
    async with stdio_client(params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            tools = await session.list_tools()
            names = {tool.name for tool in tools.tools}
            assert {
                "slapp_list_high_risk_incidents",
                "slapp_get_incident",
                "slapp_check_deploy_risk",
                "slapp_get_service_blast_radius",
            }.issubset(names)
            assert "slapp_reflect_history" in names
            assert len(names) == 5
            result = await session.call_tool(
                "slapp_get_service_blast_radius", {"service": "payments-db"}
            )
            data = _parse_result(result)
            assert data["service_id"] == "payments-db"
            assert "checkout-api" in data["upstream"]
