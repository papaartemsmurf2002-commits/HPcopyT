from __future__ import annotations

from fastapi.testclient import TestClient

from hyperliquid_copytrader.web.app import create_app


def test_gui_dashboard_and_status_render(monkeypatch, tmp_path):
    monkeypatch.setenv("HLCT_DB_PATH", str(tmp_path / "gui.sqlite3"))
    client = TestClient(create_app())
    html = client.get("/")
    assert html.status_code == 200
    assert "Hyperliquid Copytrader" in html.text
    assert "Incident severity" in html.text
    assert "Monitor source and follower state." in html.text
    assert "Run Once" in html.text
    assert "Settle Pending" in html.text
    status = client.get("/api/status")
    assert status.status_code == 200
    assert status.json()["mode"] == "shadow"
    assert status.json()["safe_mode"]["incident"]["severity"] == "normal"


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
