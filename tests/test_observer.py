from __future__ import annotations

import asyncio
from decimal import Decimal

import pytest

from hyperliquid_copytrader.models import SafeModeReason, SourceEvent, SourceEventType
from hyperliquid_copytrader.observer import (
    SourceObserver,
    SourceWebsocketMessageError,
    normalize_ws_message,
    parse_open_orders,
)
from hyperliquid_copytrader.safety import ConsistencyShield, SafeModeController

from .fixtures.fake_hyperliquid import FakeInfoClient


def make_observer(store, *, ws_url: str | None = "wss://example.invalid/ws"):
    safe = SafeModeController(store)
    shield = ConsistencyShield(safe)
    observer = SourceObserver(
        source_wallet="0xcf7c4feb434751146a48b895e96caeb15838f92c",
        info_client=FakeInfoClient(),
        store=store,
        ws_url=ws_url,
        shield=shield,
    )
    return observer, safe


def test_record_source_event_dedupes_before_journal(store):
    observer, safe = make_observer(store)
    event = SourceEvent(
        "event-1",
        SourceEventType.FILL,
        exchange_ts_ms=1000,
        observed_ts_ms=1001,
    )
    assert observer.record_source_event(event) is True
    assert observer.record_source_event(event) is False
    assert store.count("source_events") == 1
    assert not safe.enabled


def test_record_source_event_pauses_on_out_of_order_stream(store):
    observer, safe = make_observer(store)
    assert observer.record_source_event(SourceEvent("new", SourceEventType.FILL, exchange_ts_ms=2000))
    assert observer.record_source_event(SourceEvent("old", SourceEventType.FILL, exchange_ts_ms=1000))
    assert store.count("source_events") == 2
    assert safe.reason == SafeModeReason.OUT_OF_ORDER_EVENT


def test_normalize_ws_message_uses_channel_and_timestamp():
    event = normalize_ws_message(
        "0xcf7c4feb434751146a48b895e96caeb15838f92c",
        {"channel": "userFills", "data": [{"time": 1234, "coin": "BTC"}]},
    )
    assert event.event_type == SourceEventType.FILL
    assert event.exchange_ts_ms == 1234
    assert event.idempotency_key.startswith("0x")


def test_parse_open_orders_normalizes_hyperliquid_side_literals():
    orders = parse_open_orders(
        [
            {"coin": "BTC", "side": "B", "sz": "0.01", "limitPx": "50000", "cloid": "0xabc"},
            {"coin": "ETH", "side": "A", "sz": "0.2", "limitPx": "3000", "cloid": "0xdef"},
            {"coin": "SOL", "isBuy": True, "sz": "1", "px": "150", "reduceOnly": True},
        ],
        observed_ms=1234,
    )
    assert [(order.coin, order.side, order.size, order.price) for order in orders] == [
        ("BTC", "buy", Decimal("0.01"), Decimal("50000")),
        ("ETH", "sell", Decimal("0.2"), Decimal("3000")),
        ("SOL", "buy", Decimal("1"), Decimal("150")),
    ]
    assert orders[2].reduce_only is True


def test_normalize_ws_message_accepts_matching_explicit_user():
    source = "0xcf7c4feb434751146a48b895e96caeb15838f92c"
    event = normalize_ws_message(
        source,
        {"channel": "userFills", "data": [{"time": 1234, "coin": "BTC", "user": source.upper()}]},
    )
    assert event.source_wallet == source
    assert event.exchange_ts_ms == 1234


def test_normalize_ws_message_rejects_explicit_user_mismatch():
    with pytest.raises(SourceWebsocketMessageError, match="user mismatch"):
        normalize_ws_message(
            "0xcf7c4feb434751146a48b895e96caeb15838f92c",
            {
                "channel": "userFills",
                "data": [
                    {
                        "time": 1234,
                        "coin": "BTC",
                        "account": "0x1111111111111111111111111111111111111111",
                    }
                ],
            },
        )


def test_normalize_ws_message_rejects_unknown_or_timestampless_payloads():
    with pytest.raises(SourceWebsocketMessageError, match="unsupported"):
        normalize_ws_message(
            "0xcf7c4feb434751146a48b895e96caeb15838f92c",
            {"channel": "mystery", "data": {"time": 1234}},
        )
    with pytest.raises(SourceWebsocketMessageError, match="missing timestamp"):
        normalize_ws_message(
            "0xcf7c4feb434751146a48b895e96caeb15838f92c",
            {"channel": "userFills", "data": [{"coin": "BTC"}]},
        )


def test_record_ws_message_trips_gap_without_journaling_unknown_message(store):
    observer, safe = make_observer(store)
    with pytest.raises(SourceWebsocketMessageError):
        observer.record_ws_message({"channel": "mystery", "data": {"time": 1234}})
    assert safe.reason == SafeModeReason.MISSED_EVENT_GAP
    assert store.count("source_events") == 0


def test_record_ws_message_trips_gap_without_journaling_user_mismatch(store):
    observer, safe = make_observer(store)
    with pytest.raises(SourceWebsocketMessageError):
        observer.record_ws_message(
            {
                "channel": "userFills",
                "data": {
                    "time": 1234,
                    "userAddress": "0x1111111111111111111111111111111111111111",
                },
            }
        )
    assert safe.reason == SafeModeReason.MISSED_EVENT_GAP
    assert "user mismatch" in safe.detail
    assert store.count("source_events") == 0


def test_websocket_disconnect_trips_safe_mode(store):
    observer, safe = make_observer(store, ws_url="wss://127.0.0.1:1/ws")
    try:
        asyncio.run(observer.observe_websocket(stop_after_messages=1))
    except Exception:
        pass
    assert safe.reason == SafeModeReason.WEBSOCKET_DISCONNECT
