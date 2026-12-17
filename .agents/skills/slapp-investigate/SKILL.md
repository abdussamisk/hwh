---
name: slapp-investigate
description: >-
  Investigate SLAPP incidents, evaluate pre-deploy change risk, and confirm causal changes
  against the SLAPP backend without triggering redundant AI calls. Use when the user asks
  to triage an outage, inspect change-failure correlations, check deployment risk for a
  service, or verify blast radius.
---

# SLAPP Incident Triage & Pre-Deploy Risk Workflow

Follow [ARCHITECTURE.md](../../../docs/ARCHITECTURE.md) strictly. Prefer deterministic
endpoints and existing cached investigations before requesting a new AI run.

## Workflow A: Incident Triage

1. **List active high-risk incidents**:
   Query `GET /api/v1/incidents?status=open&min_risk=50` (or `slapp_list_high_risk_incidents`
   if `slapp-mcp` is enabled).
2. **Inspect deterministic correlation & blast radius first**:
   Query `GET /api/v1/incidents/{id}` (or `slapp_get_incident`). Review:
   - `incident.risk_score` and `incident.ai_status`
   - `correlations` (ranked candidate changes within `[T - 60m, T]` and `topology_hops`)
   - `blast_radius` (affected upstream/downstream services)
   - `ai_investigation` (if `ai_status` is `completed` or `cached`)
3. **Only escalate to AI when warranted**:
   Do NOT call `POST /api/v1/incidents/{id}/investigate` if `ai_investigation` is already
   present or if deterministic `correlations` already isolate a single failed deploy/config
   change (`correlation_score >= 0.80`). Trigger manual investigation only when `ai_status`
   is `not_needed` or `failed` and deeper synthesis is explicitly needed.
4. **Close the feedback loop**:
   Once root cause is verified, record it via `PATCH /api/v1/incidents/{id}/feedback` with
   `confirmed_change_id` and `status` (`mitigated` or `resolved`) so historical correlation
   weights improve for future deploys.

## Workflow B: Pre-Deploy Risk Gate (Zero AI Calls)

Before deploying or proposing a risky fix:
1. Call `POST /api/v1/risk/evaluate` (or `slapp_check_deploy_risk`) with `service`,
   `change_type`, `changed_components`, and `environment`.
2. Interpret the deterministic `decision`:
   - `pass`: Proceed normally.
   - `warn`: Highlight `historical_matches` and `factors` to the user before proceeding.
   - `block`: Stop and recommend mitigation, canarying, or rolling back conflicting changes.

## Validation

- Confirm every cited incident ID, change ID, risk score, and correlation score came
  directly from SLAPP API/MCP responses.
- Confirm pipeline health via `GET /api/v1/metrics/pipeline` if `ai_status == 'failed'`
  (check whether the LLM circuit breaker is `OPEN`).
