from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def readiness_snapshot(dashboard: Mapping[str, Any]) -> dict[str, Any]:
    """Build a read-only operational readiness snapshot from dashboard state."""

    mode = str(dashboard.get("mode") or "unknown")
    safe_mode = _mapping(dashboard.get("safe_mode"))
    ops = _mapping(dashboard.get("ops"))
    runtime = _mapping(dashboard.get("runtime"))
    security = _mapping(dashboard.get("security"))
    safe_mode_enabled = bool(safe_mode.get("enabled"))

    mode_gate_check = _mode_gate_check(mode)
    checks = [
        {
            "name": "safe_mode_clear",
            "passed": not safe_mode_enabled,
            "detail": (
                str(safe_mode.get("detail") or safe_mode.get("reason") or "")
                if safe_mode_enabled
                else "clear"
            ),
        },
        {
            "name": "kill_switch_absent",
            "passed": not bool(ops.get("kill_switch_active")),
            "detail": str(ops.get("kill_switch_path") or ""),
        },
        {
            "name": "no_pending_intents",
            "passed": _int(ops.get("pending_intent_count")) == 0,
            "detail": str(ops.get("pending_intent_count") or 0),
        },
        {
            "name": "security_audit_passed",
            "passed": bool(security.get("passed", False)),
            "detail": _security_detail(security),
        },
        {
            "name": "runtime_lease_available",
            "passed": runtime.get("exchange_lease_status") in {None, "clear", "stale"},
            "detail": str(runtime.get("exchange_lease_status") or "clear"),
        },
        {
            "name": "circuit_breaker_closed",
            "passed": not bool(runtime.get("circuit_breaker_open")),
            "detail": str(runtime.get("circuit_breaker_failures") or 0),
        },
        mode_gate_check,
    ]
    ready = all(bool(check["passed"]) for check in checks)
    return {
        "mode": mode,
        "ready": ready,
        "status": "ready" if ready else "blocked",
        "readiness_label": _readiness_label(mode, ready),
        "checks": checks,
    }


def prometheus_metrics(dashboard: Mapping[str, Any]) -> str:
    readiness = readiness_snapshot(dashboard)
    mode = _label(str(dashboard.get("mode") or "unknown"))
    safe_mode = _mapping(dashboard.get("safe_mode"))
    ops = _mapping(dashboard.get("ops"))
    runtime = _mapping(dashboard.get("runtime"))
    security = _mapping(dashboard.get("security"))
    reason = _label(str(safe_mode.get("reason") or "none"))
    lease_status = _label(str(runtime.get("exchange_lease_status") or "clear"))

    samples = [
        "# HELP hlct_readiness_ready Read-only operational readiness from local gates.",
        "# TYPE hlct_readiness_ready gauge",
        f'hlct_readiness_ready{{mode="{mode}"}} {_bool(readiness["ready"])}',
        "# HELP hlct_safe_mode_enabled Whether safe mode is currently enabled.",
        "# TYPE hlct_safe_mode_enabled gauge",
        f'hlct_safe_mode_enabled{{mode="{mode}",reason="{reason}"}} '
        f'{_bool(safe_mode.get("enabled"))}',
        "# HELP hlct_kill_switch_active Whether the configured kill-switch file exists.",
        "# TYPE hlct_kill_switch_active gauge",
        f'hlct_kill_switch_active{{mode="{mode}"}} {_bool(ops.get("kill_switch_active"))}',
        "# HELP hlct_pending_intents Active-mode unresolved pending, sent, or acked intents.",
        "# TYPE hlct_pending_intents gauge",
        f'hlct_pending_intents{{mode="{mode}"}} {_int(ops.get("pending_intent_count"))}',
        "# HELP hlct_security_audit_passed Whether dashboard journal secret scans passed; "
        "expensive scans may be cached.",
        "# TYPE hlct_security_audit_passed gauge",
        f'hlct_security_audit_passed{{mode="{mode}"}} {_bool(security.get("passed"))}',
        "# HELP hlct_security_audit_cached Whether the dashboard security audit came from cache.",
        "# TYPE hlct_security_audit_cached gauge",
        f'hlct_security_audit_cached{{mode="{mode}"}} {_bool(security.get("cached"))}',
        "# HELP hlct_security_audit_cache_age_ms Dashboard security audit cache age in milliseconds.",
        "# TYPE hlct_security_audit_cache_age_ms gauge",
        f'hlct_security_audit_cache_age_ms{{mode="{mode}"}} {_int(security.get("cache_age_ms"))}',
        "# HELP hlct_circuit_breaker_open Whether the runtime circuit breaker is open.",
        "# TYPE hlct_circuit_breaker_open gauge",
        f'hlct_circuit_breaker_open{{mode="{mode}"}} '
        f'{_bool(runtime.get("circuit_breaker_open"))}',
        "# HELP hlct_circuit_breaker_failures Current in-memory consecutive exchange failures.",
        "# TYPE hlct_circuit_breaker_failures gauge",
        f'hlct_circuit_breaker_failures{{mode="{mode}"}} '
        f'{_int(runtime.get("circuit_breaker_failures"))}',
        "# HELP hlct_persistent_circuit_breaker_failures Journal-backed consecutive exchange failures.",
        "# TYPE hlct_persistent_circuit_breaker_failures gauge",
        f'hlct_persistent_circuit_breaker_failures{{mode="{mode}"}} '
        f'{_int(runtime.get("persistent_circuit_breaker_failures"))}',
        "# HELP hlct_runtime_lease_active Whether an active runtime lease exists.",
        "# TYPE hlct_runtime_lease_active gauge",
        f'hlct_runtime_lease_active{{mode="{mode}",status="{lease_status}"}} '
        f'{_bool(runtime.get("exchange_lease_status") == "active")}',
        "# HELP hlct_runtime_lease_ms_remaining Remaining milliseconds on the exchange runtime lease.",
        "# TYPE hlct_runtime_lease_ms_remaining gauge",
        f'hlct_runtime_lease_ms_remaining{{mode="{mode}",status="{lease_status}"}} '
        f'{_int(runtime.get("exchange_lease_ms_remaining"))}',
        "# HELP hlct_rate_limiter_events In-process exchange actions in the local window.",
        "# TYPE hlct_rate_limiter_events gauge",
        f'hlct_rate_limiter_events{{mode="{mode}"}} '
        f'{_int(runtime.get("rate_limiter_events"))}',
        "# HELP hlct_persistent_rate_limiter_events Journal-backed exchange actions in the local window.",
        "# TYPE hlct_persistent_rate_limiter_events gauge",
        f'hlct_persistent_rate_limiter_events{{mode="{mode}"}} '
        f'{_int(runtime.get("persistent_rate_limiter_events"))}',
        "# HELP hlct_max_exchange_actions_per_minute Configured exchange action rate budget.",
        "# TYPE hlct_max_exchange_actions_per_minute gauge",
        f'hlct_max_exchange_actions_per_minute{{mode="{mode}"}} '
        f'{_int(ops.get("max_exchange_actions_per_minute"))}',
        "# HELP hlct_source_websocket_idle_timeout_seconds Configured idle period before source "
        "websocket heartbeat ping.",
        "# TYPE hlct_source_websocket_idle_timeout_seconds gauge",
        f'hlct_source_websocket_idle_timeout_seconds{{mode="{mode}"}} '
        f'{_ms_to_seconds(ops.get("source_websocket_idle_timeout_ms"))}',
        "# HELP hlct_source_websocket_heartbeat_timeout_seconds Configured wait for source "
        "websocket heartbeat response.",
        "# TYPE hlct_source_websocket_heartbeat_timeout_seconds gauge",
        f'hlct_source_websocket_heartbeat_timeout_seconds{{mode="{mode}"}} '
        f'{_ms_to_seconds(ops.get("source_websocket_heartbeat_timeout_ms"))}',
    ]
    return "\n".join(samples) + "\n"


def _readiness_label(mode: str, ready: bool) -> str:
    if mode == "shadow":
        return "shadow_operational" if ready else "shadow_blocked"
    if mode == "paper":
        return "paper_locally_testable" if ready else "paper_blocked"
    if mode == "testnet":
        return "testnet_operational" if ready else "testnet_blocked"
    if mode == "live":
        return "live_blocked_pending_canary_monitoring_alerting_deployment_security_review"
    return "unknown_mode"


def _mode_gate_check(mode: str) -> dict[str, Any]:
    if mode in {"shadow", "paper"}:
        return {
            "name": "mode_operator_review",
            "passed": True,
            "detail": f"{mode} readiness can be assessed from local fail-closed gates",
        }
    if mode == "testnet":
        return {
            "name": "testnet_local_gates_clear",
            "passed": True,
            "detail": (
                "testnet readiness is derived from local safety gates; run the automated "
                "testnet canary to exercise signed preflight and smoke placement/cancel"
            ),
        }
    if mode == "live":
        return {
            "name": "live_production_review_complete",
            "passed": False,
            "detail": (
                "live mode remains blocked for production readiness until canary, monitoring, "
                "alerting, deployment, and security review are complete"
            ),
        }
    return {
        "name": "mode_known",
        "passed": False,
        "detail": f"unknown mode: {mode}",
    }


def _security_detail(security: Mapping[str, Any]) -> str:
    configured = security.get("configured_secret_occurrences") or []
    sensitive = security.get("sensitive_value_findings") or []
    if configured or sensitive:
        return f"configured_secret_occurrences={len(configured)} sensitive_findings={len(sensitive)}"
    return "no configured secret or sensitive-field findings"


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _bool(value: Any) -> int:
    return 1 if bool(value) else 0


def _int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _ms_to_seconds(value: Any) -> str:
    milliseconds = _int(value)
    sign = "-" if milliseconds < 0 else ""
    whole, remainder = divmod(abs(milliseconds), 1000)
    if remainder == 0:
        return f"{sign}{whole}"
    fraction = str(remainder).rjust(3, "0").rstrip("0")
    return f"{sign}{whole}.{fraction}"


def _label(value: str) -> str:
    return value.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')
