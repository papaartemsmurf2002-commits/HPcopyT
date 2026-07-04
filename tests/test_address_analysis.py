from __future__ import annotations

from decimal import Decimal
from typing import Any

from hyperliquid_copytrader.address_analysis import (
    AddressAnalysisService,
    analyze_address_payloads,
    compact_fills,
    daily_trade_points,
)
from hyperliquid_copytrader.config import AddressAnalyticsConfig


ADDRESS = "0x1111111111111111111111111111111111111111"


def _fills() -> list[dict[str, Any]]:
    return [
        {
            "time": 1000,
            "coin": "BTC",
            "px": "100",
            "sz": "1",
            "side": "B",
            "dir": "Close Short",
            "closedPnl": "10",
            "fee": "1",
            "oid": 7,
            "hash": "0xaaa",
        },
        {
            "time": 1000,
            "coin": "BTC",
            "px": "110",
            "sz": "2",
            "side": "B",
            "dir": "Close Short",
            "closedPnl": "20",
            "fee": "2",
            "oid": 7,
            "hash": "0xaaa",
        },
        {
            "time": 2000,
            "coin": "ETH",
            "px": "10",
            "sz": "5",
            "side": "A",
            "dir": "Close Long",
            "closedPnl": "-5",
            "fee": "0.5",
            "oid": 8,
            "hash": "0xbbb",
        },
    ]


def test_compact_fills_groups_same_order_time_and_sums_pnl():
    trades = compact_fills(_fills())

    assert len(trades) == 2
    assert trades[0].coin == "BTC"
    assert trades[0].size == Decimal("3")
    assert trades[0].notional_usd == Decimal("320")
    assert trades[0].closed_pnl_usd == Decimal("30")
    assert trades[0].fee_usd == Decimal("3")
    assert trades[0].net_pnl_usd == Decimal("27")
    assert trades[0].fill_count == 2


def test_analyze_address_payloads_returns_compact_stats_and_charts():
    calls: list[dict[str, Any]] = []

    def fetch(_base_url: str, payload: dict[str, Any], _timeout_s: Decimal):
        calls.append(payload)
        request_type = payload["type"]
        if request_type == "userFillsByTime":
            return _fills()
        if request_type == "portfolio":
            return [
                [
                    "week",
                    {
                        "accountValueHistory": [[0, "1000"], [1000, "1030"], [2000, "1010"]],
                        "pnlHistory": [[0, "0"], [1000, "30"], [2000, "21.5"]],
                        "vlm": "370",
                    },
                ]
            ]
        if request_type == "clearinghouseState":
            return {
                "marginSummary": {"accountValue": "1010"},
                "assetPositions": [
                    {
                        "position": {
                            "coin": "BTC",
                            "szi": "0.1",
                            "entryPx": "100",
                            "unrealizedPnl": "2",
                            "leverage": {"type": "cross", "value": 2},
                        }
                    }
                ],
            }
        raise AssertionError(f"unexpected payload {payload}")

    payload = analyze_address_payloads(
        address=ADDRESS,
        start_ms=0,
        end_ms=86_400_000,
        base_url="https://api.hyperliquid.xyz",
        timeout_s=Decimal("1"),
        max_pages=1,
        fetch_info_json=fetch,
    )

    assert [call["type"] for call in calls] == [
        "userFillsByTime",
        "portfolio",
        "clearinghouseState",
    ]
    assert payload["summary"]["compacted_trades"] == 2
    assert payload["summary"]["fills"] == 3
    assert payload["summary"]["net_pnl_usd"] == "21.5"
    assert payload["summary"]["fill_page_limit"] == 2000
    assert payload["summary"]["max_fill_pages"] == 1
    assert payload["summary"]["recent_trade_limit"] == 120
    assert payload["summary"]["point_order_limit"] == 12
    assert payload["summary"]["first_fill_time_ms"] == 1000
    assert payload["summary"]["last_fill_time_ms"] == 2000
    assert payload["summary"]["max_trade_pnl_drawdown_usd"] == "5.5"
    assert payload["summary"]["max_account_drawdown_usd"] == "20"
    assert payload["summary"]["current_account_value_usd"] == "1010"
    assert payload["asset_stats"][0]["coin"] == "BTC"
    assert payload["asset_stats"][0]["volume_usd"] == "320"
    assert payload["recent_trades"][0]["coin"] == "ETH"
    assert payload["open_positions"][0]["leverage"] == "cross:2"
    assert payload["charts"]["trade_pnl"][-1]["pnl_usd"] == "21.5"
    assert payload["charts"]["portfolio_pnl"][-1]["pnl_usd"] == "21.5"


def test_daily_trade_points_cover_no_trade_days():
    trades = compact_fills(
        [
            {
                "time": 1000,
                "coin": "BTC",
                "px": "100",
                "sz": "1",
                "side": "B",
                "dir": "Close Short",
                "closedPnl": "12",
                "fee": "1",
                "oid": 1,
                "hash": "0xaaa",
            },
            {
                "time": 2 * 86_400_000 + 1000,
                "coin": "ETH",
                "px": "10",
                "sz": "2",
                "side": "A",
                "dir": "Close Long",
                "closedPnl": "-4",
                "fee": "0.5",
                "oid": 2,
                "hash": "0xbbb",
            },
        ]
    )

    points = daily_trade_points(trades, start_ms=0, end_ms=3 * 86_400_000)

    assert len(points) == 3
    assert [point["order_count"] for point in points] == [1, 0, 1]
    assert points[1]["no_trade"] is True
    assert points[-1]["pnl_usd"] == Decimal("6.5")
    assert points[-1]["daily_move_label"] == "largest daily loss"
    assert points[-1]["asset_drivers"][0]["coin"] == "ETH"
    assert points[-1]["top_loss_orders"][0]["coin"] == "ETH"


def test_analyze_address_payloads_daily_account_points_mark_cashflows():
    def fetch(_base_url: str, payload: dict[str, Any], _timeout_s: Decimal):
        request_type = payload["type"]
        if request_type == "userFillsByTime":
            return [
                {
                    "time": 1000,
                    "coin": "BTC",
                    "px": "100",
                    "sz": "1",
                    "side": "B",
                    "dir": "Close Short",
                    "closedPnl": "9",
                    "fee": "0",
                    "oid": 1,
                    "hash": "0xaaa",
                },
                {
                    "time": 2 * 86_400_000 + 1000,
                    "coin": "ETH",
                    "px": "10",
                    "sz": "1",
                    "side": "A",
                    "dir": "Close Long",
                    "closedPnl": "-3",
                    "fee": "0",
                    "oid": 2,
                    "hash": "0xbbb",
                },
            ]
        if request_type == "portfolio":
            return [
                [
                    "week",
                    {
                        "accountValueHistory": [
                            [0, "100"],
                            [86_400_000, "110"],
                            [2 * 86_400_000, "100"],
                            [3 * 86_400_000, "120"],
                        ],
                        "pnlHistory": [[0, "0"], [3 * 86_400_000, "6"]],
                        "vlm": "110",
                    },
                ]
            ]
        if request_type == "clearinghouseState":
            return {"marginSummary": {"accountValue": "120"}}
        raise AssertionError(f"unexpected payload {payload}")

    payload = analyze_address_payloads(
        address=ADDRESS,
        start_ms=0,
        end_ms=3 * 86_400_000,
        base_url="https://api.hyperliquid.xyz",
        timeout_s=Decimal("1"),
        max_pages=1,
        fetch_info_json=fetch,
    )

    account_points = payload["charts"]["account_value"]
    assert len(account_points) == 3
    assert [point["cashflow_type"] for point in account_points] == [
        "injection",
        "outflow",
        "injection",
    ]
    assert account_points[1]["no_trade"] is True
    assert account_points[1]["non_trade_delta_usd"] == "-10"


def test_address_analysis_service_uses_cache_and_returns_stale_on_refresh_failure():
    calls = {"count": 0}
    now = {"ms": 86_400_000}

    def fetch(_base_url: str, payload: dict[str, Any], _timeout_s: Decimal):
        if payload["type"] == "userFillsByTime":
            calls["count"] += 1
            if calls["count"] > 1:
                raise RuntimeError("upstream down")
            return _fills()
        if payload["type"] == "portfolio":
            return []
        if payload["type"] == "clearinghouseState":
            return {}
        raise AssertionError(f"unexpected payload {payload}")

    service = AddressAnalysisService(
        AddressAnalyticsConfig(cache_ttl_ms=10, timeout_s=Decimal("1")),
        fetch_info_json=fetch,
        clock_ms=lambda: now["ms"],
    )

    fresh = service.analyze(ADDRESS)
    cached = service.analyze(ADDRESS)
    now["ms"] += 100
    stale = service.analyze(ADDRESS)

    assert fresh["status"] == "fresh"
    assert cached["status"] == "cached"
    assert stale["status"] == "stale"
    assert stale["summary"]["net_pnl_usd"] == "21.5"
    assert "refresh failed: upstream down" in stale["warnings"][-1]


def test_address_analysis_service_rejects_invalid_address_without_fetching():
    def fetch(*_args, **_kwargs):
        raise AssertionError("invalid address should not fetch")

    service = AddressAnalysisService(AddressAnalyticsConfig(), fetch_info_json=fetch)

    payload = service.analyze("not-an-address")

    assert payload["status"] == "error"
    assert payload["summary"] == {}
    assert "address must be a 42-character hex value" in payload["warnings"]
