# SLAPP Antigravity Plugin

This workspace plugin bundles the `slapp-mcp` server configuration, plugin-level triage rules, and the `slapp-mcp-triage` skill.

## Status

Enabled (`"disabled": false` in `plugin.json`). `mcp_config.json` launches the stdio MCP server implemented in [`mcp/server.py`](../../../mcp/server.py) with:

```json
{
  "command": "uv",
  "args": ["run", "--project", "backend", "python", "mcp/server.py"],
  "env": {
    "SLAPP_API_URL": "http://127.0.0.1:8000/api/v1",
    "SLAPP_DB_PATH": "backend/data/slapp.db"
  }
}
```

## `slapp-mcp` Tool Surface

1. `slapp_list_high_risk_incidents(status: str = "open", min_risk: float = 50.0)`
2. `slapp_get_incident(incident_id: str)`
3. `slapp_check_deploy_risk(service: str, change_type: str, changed_components: list[str] = [])`
4. `slapp_get_service_blast_radius(service: str)`

The server prefers the live SLAPP HTTP API when reachable, falls back to read-only SQLite
(`SLAPP_DB_PATH`) with the same deterministic backend logic when the API is down, and sends
`Authorization: Bearer <SLAPP_API_KEY>` when `SLAPP_API_KEY` is set. None of the tools mutate state
or call an LLM.

To use the live server, start the backend first:

```powershell
uv run --project backend uvicorn app.main:app --app-dir backend --port 8000
```

Then enable the **SLAPP Incident & Risk Intelligence** plugin in Antigravity's Customizations /
Plugins panel (or reload workspace plugins).
