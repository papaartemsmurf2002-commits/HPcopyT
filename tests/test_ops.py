from __future__ import annotations

from copy import deepcopy

from hyperliquid_copytrader.ops import prometheus_metrics, readiness_snapshot


def _dashboard() -> dict:
    return {
        "mode": "shadow",
        "safe_mode": {"enabled": False, "reason": "none", "detail": ""},
        "ops": {
            "kill_switch_active": False,
            "kill_switch_path": "data/KILL_SWITCH",
            "pending_intent_count": 0,
            "max_exchange_actions_per_minute": 30,
            "source_websocket_idle_timeout_ms": 55_000,
            "source_websocket_heartbeat_timeout_ms": 5_000,
        },
        "runtime": {
            "exchange_lease_status": "clear",
            "exchange_lease_ms_remaining": 0,
            "circuit_breaker_open": False,
            "circuit_breaker_failures": 0,
            "persistent_circuit_breaker_failures": 0,
            "rate_limiter_events": 0,
            "persistent_rate_limiter_events": 0,
        },
        "security": {
            "passed": True,
            "configured_secret_occurrences": [],
            "sensitive_value_findings": [],
            "cached": True,
            "cache_age_ms": 10,
        },
    }


def test_readiness_snapshot_passes_for_clear_shadow_dashboard():
    snapshot = readiness_snapshot(_dashboard())
    assert snapshot["ready"] is True
    assert snapshot["readiness_label"] == "shadow_operational"
    assert {check["name"] for check in snapshot["checks"]} >= {
        "safe_mode_clear",
        "kill_switch_absent",
        "security_audit_passed",
    }


def test_readiness_snapshot_hides_stale_safe_mode_detail_when_clear():
    dashboard = _dashboard()
    dashboard["safe_mode"]["detail"] = "previous clearance detail"
    snapshot = readiness_snapshot(dashboard)
    safe_check = next(check for check in snapshot["checks"] if check["name"] == "safe_mode_clear")
    assert safe_check["passed"] is True
    assert safe_check["detail"] == "clear"


def test_readiness_snapshot_never_marks_live_production_ready():
    dashboard = deepcopy(_dashboard())
    dashboard["mode"] = "live"
    snapshot = readiness_snapshot(dashboard)
    assert snapshot["ready"] is False
    assert snapshot["readiness_label"].startswith("live_blocked")
    live_check = next(
        check for check in snapshot["checks"] if check["name"] == "live_production_review_complete"
    )
    assert live_check["passed"] is False


def test_readiness_snapshot_allows_clear_testnet_dashboard():
    dashboard = deepcopy(_dashboard())
    dashboard["mode"] = "testnet"
    snapshot = readiness_snapshot(dashboard)
    assert snapshot["ready"] is True
    assert snapshot["readiness_label"] == "testnet_operational"
    testnet_check = next(
        check
        for check in snapshot["checks"]
        if check["name"] == "testnet_local_gates_clear"
    )
    assert testnet_check["passed"] is True


def test_prometheus_metrics_escape_labels_and_report_core_gauges():
    dashboard = _dashboard()
    dashboard["safe_mode"] = {
        "enabled": True,
        "reason": 'operator_"kill"',
        "detail": "blocked",
    }
    dashboard["runtime"]["exchange_lease_status"] = "active"
    dashboard["runtime"]["exchange_lease_ms_remaining"] = 12_345
    dashboard["runtime"]["persistent_circuit_breaker_failures"] = 2
    text = prometheus_metrics(dashboard)
    assert 'hlct_safe_mode_enabled{mode="shadow",reason="operator_\\"kill\\""} 1' in text
    assert 'hlct_pending_intents{mode="shadow"} 0' in text
    assert 'hlct_security_audit_passed{mode="shadow"} 1' in text
    assert 'hlct_security_audit_cached{mode="shadow"} 1' in text
    assert 'hlct_security_audit_cache_age_ms{mode="shadow"} 10' in text
    assert 'hlct_runtime_lease_active{mode="shadow",status="active"} 1' in text
    assert 'hlct_runtime_lease_ms_remaining{mode="shadow",status="active"} 12345' in text
    assert 'hlct_persistent_circuit_breaker_failures{mode="shadow"} 2' in text
    assert 'hlct_max_exchange_actions_per_minute{mode="shadow"} 30' in text
    assert 'hlct_source_websocket_idle_timeout_seconds{mode="shadow"} 55' in text
    assert 'hlct_source_websocket_heartbeat_timeout_seconds{mode="shadow"} 5' in text
