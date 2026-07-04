from __future__ import annotations

import threading
from decimal import Decimal

from hyperliquid_copytrader.config import LeaderboardConfig
from hyperliquid_copytrader.leaderboard import LeaderboardService, normalize_leaderboard_rows


def _row(
    address: str,
    *,
    week_roi: str,
    week_vlm: str,
    pnl: str = "10",
    display_name: object = None,
) -> dict:
    return {
        "ethAddress": address,
        "accountValue": "1000",
        "displayName": display_name,
        "windowPerformances": [
            ["day", {"pnl": "1", "roi": "0.01", "vlm": "100"}],
            ["week", {"pnl": pnl, "roi": week_roi, "vlm": week_vlm}],
            ["month", {"pnl": "2", "roi": "0.02", "vlm": "200"}],
            ["allTime", {"pnl": "3", "roi": "0.03", "vlm": "300"}],
        ],
    }


def test_normalize_leaderboard_filters_active_volume_and_sorts_by_week_roi():
    rows, warnings = normalize_leaderboard_rows(
        {
            "leaderboardRows": [
                _row("0x1111111111111111111111111111111111111111", week_roi="0.05", week_vlm="0"),
                _row("0x2222222222222222222222222222222222222222", week_roi="0.03", week_vlm="100"),
                _row("0x3333333333333333333333333333333333333333", week_roi="0.12", week_vlm="50"),
            ]
        },
        limit=20,
        min_volume_usd=Decimal("1"),
    )

    assert warnings == []
    assert [row.address for row in rows] == [
        "0x3333333333333333333333333333333333333333",
        "0x2222222222222222222222222222222222222222",
    ]
    assert rows[0].rank == 1
    assert rows[0].roi_7d_pct == Decimal("12.00")
    assert len(rows[0].chart) == 7
    assert rows[0].chart[-1]["label"] == "Today"
    assert rows[0].chart[-1]["roi_pct"] == Decimal("12.00")


def test_normalize_leaderboard_includes_exact_minimum_active_volume():
    rows, warnings = normalize_leaderboard_rows(
        {
            "leaderboardRows": [
                _row("0x1111111111111111111111111111111111111111", week_roi="0.05", week_vlm="0"),
                _row("0x2222222222222222222222222222222222222222", week_roi="0.04", week_vlm="0.99"),
                _row("0x3333333333333333333333333333333333333333", week_roi="0.03", week_vlm="1"),
            ]
        },
        limit=20,
        min_volume_usd=Decimal("1"),
    )

    assert warnings == []
    assert [row.address for row in rows] == ["0x3333333333333333333333333333333333333333"]
    assert rows[0].volume_7d_usd == Decimal("1")


def test_normalize_leaderboard_never_returns_more_than_top_twenty():
    rows, warnings = normalize_leaderboard_rows(
        {
            "leaderboardRows": [
                _row(
                    f"0x{index:040x}",
                    week_roi=str(Decimal(index) / Decimal("100")),
                    week_vlm="100",
                )
                for index in range(1, 31)
            ]
        },
        limit=30,
        min_volume_usd=Decimal("1"),
    )

    assert warnings == []
    assert len(rows) == 20
    assert rows[0].rank == 1
    assert rows[-1].rank == 20
    assert rows[0].address == "0x000000000000000000000000000000000000001e"


def test_normalize_leaderboard_cleans_public_display_names():
    rows, warnings = normalize_leaderboard_rows(
        {
            "leaderboardRows": [
                _row(
                    "0x1111111111111111111111111111111111111111",
                    week_roi="0.05",
                    week_vlm="100",
                    display_name="  <img src=x onerror=alert(1)>\nTop\tTrader  " + "x" * 80,
                )
            ]
        },
        limit=20,
        min_volume_usd=Decimal("1"),
    )

    assert warnings == []
    assert rows[0].display_name == "img src=x onerror=alert(1) Top Trader " + "x" * 26
    assert len(rows[0].display_name) == 64


def test_leaderboard_service_uses_cache_and_returns_stale_on_refresh_failure():
    calls = {"count": 0}

    def fetch(_url: str, _timeout_s: Decimal):
        calls["count"] += 1
        if calls["count"] > 1:
            raise RuntimeError("upstream down")
        return {
            "leaderboardRows": [
                _row("0x4444444444444444444444444444444444444444", week_roi="0.04", week_vlm="10")
            ]
        }

    now = {"ms": 1000}
    service = LeaderboardService(
        LeaderboardConfig(cache_ttl_ms=50, limit=20),
        fetch_json=fetch,
        clock_ms=lambda: now["ms"],
    )

    fresh = service.snapshot()
    cached = service.snapshot()
    now["ms"] = 2000
    stale = service.snapshot()

    assert fresh["status"] == "fresh"
    assert cached["status"] == "cached"
    assert stale["status"] == "stale"
    assert stale["rows"][0]["address"] == "0x4444444444444444444444444444444444444444"
    assert "refresh failed: upstream down" in stale["warnings"][-1]
    assert calls["count"] == 2


def test_leaderboard_service_can_be_disabled():
    service = LeaderboardService(LeaderboardConfig(enabled=False), fetch_json=lambda _url, _timeout: {})

    snapshot = service.snapshot()

    assert snapshot["status"] == "disabled"
    assert snapshot["rows"] == []


def test_leaderboard_service_returns_refreshing_without_cache_when_refresh_active():
    started = threading.Event()
    release = threading.Event()
    results: list[dict] = []
    errors: list[BaseException] = []

    def fetch(_url: str, _timeout_s: Decimal):
        started.set()
        release.wait(timeout=2)
        return {
            "leaderboardRows": [
                _row("0x5555555555555555555555555555555555555555", week_roi="0.05", week_vlm="10")
            ]
        }

    service = LeaderboardService(LeaderboardConfig(cache_ttl_ms=50, limit=20), fetch_json=fetch)

    def refresh() -> None:
        try:
            results.append(service.snapshot(force_refresh=True))
        except BaseException as exc:  # pragma: no cover - surfaced by assertion below
            errors.append(exc)

    thread = threading.Thread(target=refresh)
    thread.start()
    try:
        assert started.wait(timeout=1)

        snapshot = service.snapshot(force_refresh=True)
    finally:
        release.set()
        thread.join(timeout=2)

    assert not thread.is_alive()
    assert errors == []
    assert results[0]["status"] == "fresh"
    assert snapshot["status"] == "refreshing"
    assert snapshot["rows"] == []
    assert snapshot["cache_age_ms"] is None
    assert snapshot["warnings"] == ["refresh already in progress"]


def test_leaderboard_service_returns_cached_rows_when_refresh_active():
    started = threading.Event()
    release = threading.Event()
    mode = {"block": False}
    now = {"ms": 1000}
    results: list[dict] = []
    errors: list[BaseException] = []

    def fetch(_url: str, _timeout_s: Decimal):
        if mode["block"]:
            started.set()
            release.wait(timeout=2)
            return {
                "leaderboardRows": [
                    _row(
                        "0x7777777777777777777777777777777777777777",
                        week_roi="0.07",
                        week_vlm="10",
                    )
                ]
            }
        return {
            "leaderboardRows": [
                _row("0x6666666666666666666666666666666666666666", week_roi="0.06", week_vlm="10")
            ]
        }

    service = LeaderboardService(
        LeaderboardConfig(cache_ttl_ms=50, limit=20),
        fetch_json=fetch,
        clock_ms=lambda: now["ms"],
    )
    assert service.snapshot()["status"] == "fresh"

    mode["block"] = True
    now["ms"] = 2000

    def refresh() -> None:
        try:
            results.append(service.snapshot(force_refresh=True))
        except BaseException as exc:  # pragma: no cover - surfaced by assertion below
            errors.append(exc)

    thread = threading.Thread(target=refresh)
    thread.start()
    try:
        assert started.wait(timeout=1)

        snapshot = service.snapshot(force_refresh=True)
    finally:
        release.set()
        thread.join(timeout=2)

    assert not thread.is_alive()
    assert errors == []
    assert results[0]["status"] == "fresh"
    assert snapshot["status"] == "refreshing"
    assert snapshot["rows"][0]["address"] == "0x6666666666666666666666666666666666666666"
    assert snapshot["cache_age_ms"] == 1000
    assert "refresh already in progress" in snapshot["warnings"]
