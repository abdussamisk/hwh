# SLAPP Plugin Rules

When the `slapp` plugin is enabled:

- Prefer deterministic `slapp-mcp` read/check tools (`slapp_list_high_risk_incidents`, `slapp_get_incident`, `slapp_check_deploy_risk`, `slapp_get_service_blast_radius`) before suggesting manual API calls or LLM escalation.
- Never instruct the backend to bypass the AI Triage Gate (`risk_score >= 70`, novelty cache, rate limiter, circuit breaker) for routine telemetry.
- Always present `correlation_score`, `risk_score`, and `decision` values verbatim from tool output.
