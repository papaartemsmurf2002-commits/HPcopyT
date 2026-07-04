# Monitoring

The monitoring surfaces are read-only. They do not run exchange preflight, do not sign auth probes,
and do not place or cancel orders.

## Endpoints

When the GUI is running:

- `GET /api/status`: full dashboard state, recent journals, safe-mode incident guidance, runtime
  lease diagnostics, pending intent counts, and cached security audit status.
- `GET /api/readiness`: compact machine-readable readiness checks derived from lightweight local
  dashboard state without recent journal tables.
- `GET /metrics`: Prometheus text metrics for readiness, safe mode, kill switch, pending intents,
  security audit, circuit breaker, persistent exchange failures, runtime lease, and local
  action-rate counters plus configured action-rate and source-websocket heartbeat budgets.

The `hl-copytrader verify` command includes the same readiness snapshot plus preflight and security
audit output. `verify` runs an exact uncached security scan. GUI status and metrics cache the
expensive security scan for `HLCT_DASHBOARD_SECURITY_AUDIT_TTL_MS` and report
`hlct_security_audit_cached` plus `hlct_security_audit_cache_age_ms`. Use
`hl-copytrader readiness` for a read-only CLI health probe that does not run preflight auth probes.

## Suggested Alerts

Use labels and severities that match your incident process, but alert on at least:

```text
hlct_safe_mode_enabled == 1
hlct_pending_intents > 0
hlct_kill_switch_active == 1
hlct_security_audit_passed == 0
hlct_security_audit_cache_age_ms > HLCT_DASHBOARD_SECURITY_AUDIT_TTL_MS * 2
hlct_circuit_breaker_open == 1
hlct_persistent_circuit_breaker_failures approaching HLCT_CIRCUIT_BREAKER_FAILURE_THRESHOLD
hlct_runtime_lease_active{status="active"} == 1 for longer than the lease TTL
hlct_runtime_lease_ms_remaining{status="active"} staying high while no operator action is expected
hlct_persistent_rate_limiter_events approaching HLCT_MAX_EXCHANGE_ACTIONS_PER_MINUTE
hlct_source_websocket_idle_timeout_seconds >= 60
```

Also poll `/api/status` or the SQLite journal for these safe-mode reasons because they need
operator-specific runbooks:

- `stale_source`
- `stale_follower`
- `restart_mid_fill`
- `rate_limit`
- `circuit_breaker`
- `manual_intervention`
- `ambiguous_exchange_response`
- `operator_kill_switch`

For safe-mode transitions, query `recent_safe_mode` from `/api/status` or alert on new rows in the
`safe_mode_transitions` table. The row payload is append-only and redacted.

## Operational Dashboards

Minimum panels:

- current mode and readiness label;
- safe-mode enabled/reason/detail and incident required action;
- pending intent count;
- kill-switch state and path;
- circuit-breaker open/failure count;
- persistent circuit-breaker failure count;
- persistent and in-process rate limiter event counts;
- configured exchange action budget;
- source websocket idle and heartbeat-response timeouts;
- runtime lease status and remaining TTL;
- security audit pass/fail;
- recent execution reports and pending cloids.

Readiness is a local gate snapshot. In testnet it can go green when local blockers are clear, while
the automated canary script performs the active signed preflight and smoke checks. Live remains
blocked until canary, monitoring, alerting, deployment, and security reviews are complete.
