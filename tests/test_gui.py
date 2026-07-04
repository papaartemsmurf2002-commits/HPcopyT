from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from hyperliquid_copytrader.models import SourceEvent, SourceEventType
from hyperliquid_copytrader.web.app import create_app


def test_gui_dashboard_and_status_render(monkeypatch, tmp_path):
    monkeypatch.setenv("HLCT_DB_PATH", str(tmp_path / "gui.sqlite3"))
    monkeypatch.setenv("HLCT_LEADERBOARD_ENABLE", "false")
    monkeypatch.setenv("HLCT_ADDRESS_ANALYTICS_ENABLE", "false")
    client = TestClient(create_app())
    html = client.get("/")
    assert html.status_code == 200
    assert "Hyperliquid Copytrader" in html.text
    assert "Incident severity" in html.text
    assert "Preflight & Readiness" in html.text
    assert "Source Health" in html.text
    assert "Connection Integrity" in html.text
    assert "Sizing & Execution" in html.text
    assert "Subaccount Monitor" in html.text
    assert "Local preflight" in html.text
    assert "Monitor source and follower state." in html.text
    assert "Run Once" in html.text
    assert "Settle Pending" in html.text
    assert "Active Smoke" in html.text
    assert "7D Profit Leaderboard" in html.text
    assert "Address Analyzer" in html.text
    assert "Source idle ping" in html.text
    assert "Source heartbeat" in html.text
    assert "Subtype" in html.text
    assert "Dexs" in html.text
    assert "Leverage" in html.text
    assert "Avail" in html.text
    status = client.get("/api/status")
    assert status.status_code == 200
    assert status.json()["mode"] == "shadow"
    assert status.json()["preflight"]["passed"] is True
    assert status.json()["preflight"]["scope"] == "local_config"
    assert status.json()["preflight"]["signed_account_probe"] is False
    assert status.json()["source_health"]["event_count"] == 0
    assert status.json()["safe_mode"]["incident"]["severity"] == "normal"
    assert status.json()["ops"]["source_websocket_idle_timeout_ms"] == 55_000
    assert status.json()["ops"]["source_websocket_heartbeat_timeout_ms"] == 5_000
    assert status.json()["ops"]["connection_siren_after_ms"] == 30_000
    assert status.json()["connection_integrity"]["status"] == "waiting_for_source"
    assert status.json()["sizing"]["mode"] == "not_calculated"
    assert status.json()["subaccount_monitoring"][0]["slot"] == "primary"
    readiness = client.get("/api/readiness")
    assert readiness.status_code == 200
    assert readiness.json()["readiness_label"] == "shadow_operational"
    leaderboard = client.get("/api/leaderboard")
    assert leaderboard.status_code == 200
    assert leaderboard.json()["status"] == "disabled"
    address_analysis = client.get(
        "/api/address-analysis?address=0x1111111111111111111111111111111111111111"
    )
    assert address_analysis.status_code == 200
    assert address_analysis.json()["status"] == "disabled"
    metrics = client.get("/metrics")
    assert metrics.status_code == 200
    assert 'hlct_safe_mode_enabled{mode="shadow",reason="none"} 0' in metrics.text
    assert 'hlct_source_websocket_idle_timeout_seconds{mode="shadow"} 55' in metrics.text
    assert 'hlct_source_websocket_heartbeat_timeout_seconds{mode="shadow"} 5' in metrics.text


def test_leaderboard_renderer_avoids_dynamic_inner_html():
    template = (
        Path(__file__).resolve().parents[1]
        / "src"
        / "hyperliquid_copytrader"
        / "web"
        / "templates"
        / "index.html"
    ).read_text(encoding="utf-8")

    assert ".innerHTML" not in template
    assert "textContent" in template
    assert "/api/status?include_recent=false" in template
    assert "window.setInterval(refreshStatus, STATUS_REFRESH_MS)" in template
    assert "window.setInterval(refreshReadiness, READINESS_REFRESH_MS)" in template
    assert "/api/readiness" in template
    assert "readinessRefreshInFlight" in template
    assert "renderReadiness" in template
    assert "renderPreflight" in template
    assert "preflight-blockers-list" in template
    assert "source-health-age-value" in template
    assert "control-status-pill" in template
    assert "/controls/testnet-active-smoke" in template
    assert "new AbortController()" in template
    assert "typeof AbortController" in template
    assert "createAbortGuard" in template
    assert "statusRefreshInFlight" in template
    assert "leaderboardRefreshInFlight" in template
    assert "addressAnalysisInFlight" in template
    assert "clearAbortGuard(requestGuard.timeoutId)" in template
    assert "/api/address-analysis" in template
    assert "selectAnalysisAddress" in template
    assert "refreshEl.disabled = true" in template
    assert "analysisRefreshEl.disabled = true" in template
    assert "source-ws-idle-value" in template
    assert "source_websocket_idle_timeout_ms" in template
    assert "source-ws-heartbeat-value" in template
    assert "source_websocket_heartbeat_timeout_ms" in template
    assert "connection-siren-pill" in template
    assert "siren-audio-toggle" in template
    assert "AudioContext" in template
    assert "pulseSirenTone" in template
    assert "setSirenActive" in template
    assert "updateSirenButton" in template
    assert "analysis-timeframe-controls" in template
    assert "bindChartInteractions" in template
    assert "zoomChart" in template
    assert "leaderboardSparkPoints" in template
    assert "analysis-coverage-panel" in template
    assert "appendTopLossOrders" in template
    assert "appendDriverRows" in template
    assert "subaccount-monitor-rows" in template


def test_address_analysis_endpoint_rejects_invalid_address(monkeypatch, tmp_path):
    monkeypatch.setenv("HLCT_DB_PATH", str(tmp_path / "gui.sqlite3"))
    monkeypatch.setenv("HLCT_LEADERBOARD_ENABLE", "false")
    monkeypatch.setenv("HLCT_ADDRESS_ANALYTICS_ENABLE", "false")
    client = TestClient(create_app())

    response = client.get("/api/address-analysis?address=not-an-address")

    assert response.status_code == 422


def test_dashboard_exposes_preloaded_subaccount_assignments(monkeypatch, tmp_path):
    monkeypatch.setenv("HLCT_DB_PATH", str(tmp_path / "gui.sqlite3"))
    monkeypatch.setenv("HLCT_LEADERBOARD_ENABLE", "false")
    monkeypatch.setenv(
        "HLCT_SUBACCOUNT_ASSIGNMENTS_JSON",
        (
            '[{"slot":"btc-copy","subaccount":"0xf000000000000000000000000000000000000000",'
            '"source_wallet":"0x1111111111111111111111111111111111111111",'
            '"mode":"testnet","enabled":true,"note":"manual BTC source"}]'
        ),
    )
    client = TestClient(create_app())

    payload = client.get("/api/status?include_recent=false").json()

    rows = payload["subaccount_monitoring"]
    assert any(row["slot"] == "btc-copy" for row in rows)
    assert next(row for row in rows if row["slot"] == "btc-copy")["status"] == "enabled"


def test_status_endpoint_can_skip_recent_journal_rows(monkeypatch, tmp_path):
    monkeypatch.setenv("HLCT_DB_PATH", str(tmp_path / "gui.sqlite3"))
    monkeypatch.setenv("HLCT_LEADERBOARD_ENABLE", "false")
    client = TestClient(create_app())

    def unexpected_recent(*_args, **_kwargs):
        raise AssertionError("recent journal rows should not be read for lightweight status")

    client.app.state.service.store.recent = unexpected_recent
    client.app.state.service.store.recent_intents = unexpected_recent
    client.app.state.service.store.rebuild_runtime_state = unexpected_recent

    response = client.get("/api/status?include_recent=false")

    assert response.status_code == 200
    payload = response.json()
    assert payload["recent_source_events"] == []
    assert payload["recent_intents"] == []
    assert payload["runtime_state"]["latest_source_events"] == []
    assert payload["source_health"]["event_count"] == 0


def test_status_enriches_active_asset_data_events(monkeypatch, tmp_path):
    monkeypatch.setenv("HLCT_DB_PATH", str(tmp_path / "gui.sqlite3"))
    monkeypatch.setenv("HLCT_LEADERBOARD_ENABLE", "false")
    client = TestClient(create_app())
    client.app.state.service.store.append_source_event(
        SourceEvent(
            idempotency_key="active-asset-data",
            event_type=SourceEventType.LEVERAGE,
            exchange_ts_ms=7777,
            observed_ts_ms=7777,
            payload={
                "event_subtype": "active_asset_data",
                "coins": ["BTC"],
                "leverage": "cross:3",
                "available_to_trade": "0.5/0.75",
                "event_count": 1,
                "timestamp_source": "observed",
            },
        )
    )

    row = client.get("/api/status").json()["recent_source_events"][0]

    assert row["event_subtype"] == "active_asset_data"
    assert row["event_leverage"] == "cross:3"
    assert row["event_available_to_trade"] == "0.5/0.75"


def test_gui_blocks_cross_origin_control_post(monkeypatch, tmp_path):
    monkeypatch.setenv("HLCT_DB_PATH", str(tmp_path / "gui.sqlite3"))
    client = TestClient(create_app())
    response = client.post(
        "/controls/pause",
        headers={"origin": "http://evil.example"},
        data={"reason": "csrf"},
        follow_redirects=False,
    )
    assert response.status_code == 403


def test_gui_allows_same_origin_control_post(monkeypatch, tmp_path):
    monkeypatch.setenv("HLCT_DB_PATH", str(tmp_path / "gui.sqlite3"))
    client = TestClient(create_app(), base_url="http://testserver")
    response = client.post(
        "/controls/pause",
        headers={"origin": "http://testserver"},
        data={"reason": "operator"},
        follow_redirects=False,
    )
    assert response.status_code == 303


def test_gui_requires_operator_token_when_configured(monkeypatch, tmp_path):
    token = "a-very-long-operator-token"
    monkeypatch.setenv("HLCT_DB_PATH", str(tmp_path / "gui.sqlite3"))
    monkeypatch.setenv("HLCT_GUI_TOKEN", token)
    client = TestClient(create_app(), base_url="http://testserver")
    missing = client.post(
        "/controls/pause",
        headers={"origin": "http://testserver"},
        data={"reason": "missing"},
        follow_redirects=False,
    )
    assert missing.status_code == 403
    ok = client.post(
        "/controls/pause",
        headers={"origin": "http://testserver"},
        data={"reason": "ok", "operator_token": token},
        follow_redirects=False,
    )
    assert ok.status_code == 303


def test_gui_renders_hidden_operator_token_when_configured(monkeypatch, tmp_path):
    token = "a-very-long-operator-token"
    monkeypatch.setenv("HLCT_DB_PATH", str(tmp_path / "gui.sqlite3"))
    monkeypatch.setenv("HLCT_GUI_TOKEN", token)
    client = TestClient(create_app())
    html = client.get("/")
    assert html.status_code == 200
    assert f'value="{token}"' in html.text


def test_gui_control_invalid_form_value_trips_safe_mode(monkeypatch, tmp_path):
    monkeypatch.setenv("HLCT_DB_PATH", str(tmp_path / "gui.sqlite3"))
    client = TestClient(create_app(), base_url="http://testserver")
    response = client.post(
        "/controls/testnet-smoke",
        headers={"origin": "http://testserver"},
        data={"coin": "BTC", "size": "not-a-decimal"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    status = client.get("/api/status").json()
    assert status["safe_mode"]["enabled"] is True
    assert status["safe_mode"]["reason"] == "config_invalid"
    assert "GUI control testnet-smoke failed" in status["safe_mode"]["detail"]


def test_gui_active_smoke_invalid_form_value_trips_safe_mode(monkeypatch, tmp_path):
    monkeypatch.setenv("HLCT_DB_PATH", str(tmp_path / "gui.sqlite3"))
    client = TestClient(create_app(), base_url="http://testserver")
    response = client.post(
        "/controls/testnet-active-smoke",
        headers={"origin": "http://testserver"},
        data={"coin": "BTC", "size": "not-a-decimal"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    status = client.get("/api/status").json()
    assert status["safe_mode"]["enabled"] is True
    assert status["safe_mode"]["reason"] == "config_invalid"
    assert "GUI control testnet-active-smoke failed" in status["safe_mode"]["detail"]


def test_gui_control_unexpected_exception_trips_safe_mode(monkeypatch, tmp_path):
    monkeypatch.setenv("HLCT_DB_PATH", str(tmp_path / "gui.sqlite3"))
    client = TestClient(create_app(), base_url="http://testserver")

    def boom():
        raise RuntimeError("operator action exploded")

    client.app.state.service.run_once = boom
    response = client.post(
        "/controls/run-once",
        headers={"origin": "http://testserver"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    status = client.get("/api/status").json()
    assert status["safe_mode"]["enabled"] is True
    assert status["safe_mode"]["reason"] == "config_invalid"
    assert "GUI control run-once failed: operator action exploded" in status["safe_mode"]["detail"]
