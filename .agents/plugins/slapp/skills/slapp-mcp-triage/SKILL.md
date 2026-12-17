---
name: slapp-mcp-triage
description: >-
  Use slapp-mcp tools to inspect active high-risk incidents, correlated infrastructure/deploy
  changes, downstream blast radius, and pre-deploy risk scores from the IDE. Trigger when
  the slapp plugin is enabled and the user asks about live SLAPP incidents or deploy safety.
---

# SLAPP MCP Triage Runbook

Use the 4 `slapp-mcp` tools directly instead of scraping logs or guessing correlations.

## Steps

1. **Discover active incidents**:
   Call `slapp_list_high_risk_incidents(status="open", min_risk=50)`.
2. **Inspect full context**:
   For the target `incident_id`, call `slapp_get_incident(incident_id)` to retrieve:
   - Ranked `correlations` (recent deploys, build failures, config/infra diffs)
   - `ai_investigation` (if `ai_status` is `completed` or `cached`)
   - `risk_score` and `severity`
3. **Trace downstream impact**:
   Call `slapp_get_service_blast_radius(service)` to see upstream/downstream services
   within 3 topology hops.
4. **Gate any remediation deploy**:
   Before recommending a rollout or config fix, call
   `slapp_check_deploy_risk(service, change_type, changed_components)` and report the
   deterministic `decision` (`pass` | `warn` | `block`) and `historical_matches`.
