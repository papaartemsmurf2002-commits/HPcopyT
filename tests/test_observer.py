from __future__ import annotations

import asyncio
import json
import sys
import types
from decimal import Decimal

import pytest

from hyperliquid_copytrader.models import SafeModeReason, SourceEvent, SourceEventType
from hyperliquid_copytrader.observer import (
    SourceObserver,
    SourceWebsocketMessageError,
    normalize_fill_backfill,
    normalize_twap_slice_fill_backfill,
    normalize_ws_message,
    parse_open_orders,
    source_websocket_subscriptions,
)
from hyperliquid_copytrader.safety import ConsistencyShield, SafeModeController

from .fixtures.fake_hyperliquid import FakeInfoClient


def make_observer(store, *, ws_url: str | None = "wss://example.invalid/ws", **kwargs):
    safe = SafeModeController(store)
    shield = ConsistencyShield(safe)
    observer = SourceObserver(
        source_wallet="0xcf7c4feb434751146a48b895e96caeb15838f92c",
        info_client=FakeInfoClient(),
        store=store,
        ws_url=ws_url,
        shield=shield,
        **kwargs,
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
    with pytest.raises(SourceWebsocketMessageError, match="rejected by consistency shield"):
        observer.record_source_event(SourceEvent("old", SourceEventType.FILL, exchange_ts_ms=1000))
    assert store.count("source_events") == 1
    assert safe.reason == SafeModeReason.OUT_OF_ORDER_EVENT


def test_normalize_ws_message_uses_channel_and_timestamp():
    event = normalize_ws_message(
        "0xcf7c4feb434751146a48b895e96caeb15838f92c",
        {"channel": "userFills", "data": [{"time": 1234, "coin": "BTC"}]},
    )
    assert event.event_type == SourceEventType.FILL
    assert event.exchange_ts_ms == 1234
    assert event.idempotency_key.startswith("0x")
    assert event.payload["event_subtype"] == "fill"
    assert event.payload["coins"] == ["BTC"]
    assert event.payload["event_count"] == 1


def test_normalize_user_events_fill_extracts_classification():
    event = normalize_ws_message(
        "0xcf7c4feb434751146a48b895e96caeb15838f92c",
        {
            "channel": "userEvents",
            "data": {
                "fills": [
                    {
                        "coin": "BTC",
                        "side": "B",
                        "dir": "Open Long",
                        "time": 1234,
                        "oid": 55,
                        "cloid": "0xABC",
                        "hash": "0xFILL",
                    }
                ]
            },
        },
    )
    assert event.event_type == SourceEventType.FILL
    assert event.exchange_ts_ms == 1234
    assert event.payload["event_subtype"] == "fill"
    assert event.payload["timestamp_source"] == "exchange"
    assert event.payload["coins"] == ["BTC"]
    assert event.payload["oids"] == ["55"]
    assert event.payload["cloids"] == ["0xabc"]
    assert event.payload["hashes"] == ["0xfill"]


def test_normalize_fill_backfill_extracts_classification():
    source = "0xcf7c4feb434751146a48b895e96caeb15838f92c"
    event = normalize_fill_backfill(
        source,
        {
            "coin": "BTC",
            "side": "B",
            "dir": "Open Long",
            "time": 1234,
            "oid": 55,
            "hash": "0xFILL",
            "tid": 99,
            "user": source.upper(),
        },
    )
    assert event.event_type == SourceEventType.FILL
    assert event.exchange_ts_ms == 1234
    assert event.payload["event_subtype"] == "fill_backfill"
    assert event.payload["timestamp_source"] == "exchange"
    assert event.payload["coins"] == ["BTC"]
    assert event.payload["oids"] == ["55"]
    assert event.payload["hashes"] == ["0xfill"]


def test_normalize_twap_slice_fill_backfill_extracts_classification():
    source = "0xcf7c4feb434751146a48b895e96caeb15838f92c"
    event = normalize_twap_slice_fill_backfill(
        source,
        {
            "twapId": 42,
            "fill": {
                "coin": "BTC",
                "side": "B",
                "dir": "Open Long",
                "time": 1234,
                "oid": 55,
                "hash": "0xFILL",
                "tid": 99,
            },
        },
    )
    assert event.event_type == SourceEventType.FILL
    assert event.exchange_ts_ms == 1234
    assert event.payload["event_subtype"] == "twap_slice_fill_backfill"
    assert event.payload["timestamp_source"] == "exchange"
    assert event.payload["coins"] == ["BTC"]
    assert event.payload["oids"] == ["55"]
    assert event.payload["hashes"] == ["0xfill"]
    assert event.payload["twap_ids"] == ["42"]


def test_normalize_order_updates_cancel_distinguishes_cancel_status():
    event = normalize_ws_message(
        "0xcf7c4feb434751146a48b895e96caeb15838f92c",
        {
            "channel": "orderUpdates",
            "data": [
                {
                    "order": {
                        "coin": "ETH",
                        "side": "A",
                        "limitPx": "3000",
                        "sz": "0.2",
                        "oid": 66,
                        "timestamp": 1900,
                        "cloid": "0xDEF",
                    },
                    "status": "canceled",
                    "statusTimestamp": 2000,
                }
            ],
        },
    )
    assert event.event_type == SourceEventType.CANCEL
    assert event.exchange_ts_ms == 2000
    assert event.payload["event_subtype"] == "order_update:canceled"
    assert event.payload["statuses"] == ["canceled"]
    assert event.payload["coins"] == ["ETH"]
    assert event.payload["oids"] == ["66"]
    assert event.payload["cloids"] == ["0xdef"]


def test_normalize_order_updates_scheduled_cancel_is_cancel_event():
    event = normalize_ws_message(
        "0xcf7c4feb434751146a48b895e96caeb15838f92c",
        {
            "channel": "orderUpdates",
            "data": [
                {
                    "order": {
                        "coin": "BTC",
                        "side": "B",
                        "sz": "0.01",
                        "oid": 77,
                        "timestamp": 1900,
                    },
                    "status": "scheduledCancel",
                    "statusTimestamp": 2000,
                }
            ],
        },
    )
    assert event.event_type == SourceEventType.CANCEL
    assert event.payload["event_subtype"] == "order_update:scheduledcancel"


def test_normalize_order_updates_rejected_status_is_order_lifecycle_event():
    event = normalize_ws_message(
        "0xcf7c4feb434751146a48b895e96caeb15838f92c",
        {
            "channel": "orderUpdates",
            "data": [
                {
                    "order": {
                        "coin": "SOL",
                        "side": "B",
                        "sz": "1",
                        "oid": 99,
                        "timestamp": 1900,
                    },
                    "status": "perpMarginRejected",
                    "statusTimestamp": 2000,
                }
            ],
        },
    )

    assert event.event_type == SourceEventType.OPEN_ORDER
    assert event.exchange_ts_ms == 2000
    assert event.payload["event_subtype"] == "order_update:perpmarginrejected"
    assert event.payload["statuses"] == ["perpmarginrejected"]
    assert event.payload["coins"] == ["SOL"]


def test_normalize_order_updates_triggered_status_is_order_lifecycle_event():
    event = normalize_ws_message(
        "0xcf7c4feb434751146a48b895e96caeb15838f92c",
        {
            "channel": "orderUpdates",
            "data": [
                {
                    "order": {
                        "coin": "ETH",
                        "side": "A",
                        "sz": "0.2",
                        "oid": 100,
                        "timestamp": 1900,
                    },
                    "status": "triggered",
                    "statusTimestamp": 2000,
                }
            ],
        },
    )

    assert event.event_type == SourceEventType.OPEN_ORDER
    assert event.exchange_ts_ms == 2000
    assert event.payload["event_subtype"] == "order_update:triggered"
    assert event.payload["statuses"] == ["triggered"]
    assert event.payload["coins"] == ["ETH"]


def test_normalize_order_updates_filled_stays_order_lifecycle_event():
    event = normalize_ws_message(
        "0xcf7c4feb434751146a48b895e96caeb15838f92c",
        {
            "channel": "orderUpdates",
            "data": [
                {
                    "order": {
                        "coin": "BTC",
                        "side": "B",
                        "limitPx": "50000",
                        "sz": "0",
                        "origSz": "0.01",
                        "oid": 88,
                        "timestamp": 1900,
                    },
                    "status": "filled",
                    "statusTimestamp": 2000,
                }
            ],
        },
    )

    assert event.event_type == SourceEventType.OPEN_ORDER
    assert event.exchange_ts_ms == 2000
    assert event.payload["event_subtype"] == "order_update:filled"
    assert event.payload["statuses"] == ["filled"]
    assert event.payload["coins"] == ["BTC"]


def test_normalize_order_updates_uses_status_timestamp_not_order_creation_timestamp():
    event = normalize_ws_message(
        "0xcf7c4feb434751146a48b895e96caeb15838f92c",
        {
            "channel": "orderUpdates",
            "data": [
                {
                    "order": {
                        "coin": "BTC",
                        "side": "B",
                        "sz": "0.01",
                        "oid": 101,
                        "timestamp": 5000,
                    },
                    "status": "filled",
                    "statusTimestamp": 2000,
                }
            ],
        },
    )

    assert event.exchange_ts_ms == 2000


def test_normalize_order_updates_requires_status_timestamp():
    with pytest.raises(SourceWebsocketMessageError, match="missing timestamp"):
        normalize_ws_message(
            "0xcf7c4feb434751146a48b895e96caeb15838f92c",
            {
                "channel": "orderUpdates",
                "data": [
                    {
                        "order": {
                            "coin": "BTC",
                            "side": "B",
                            "sz": "0.01",
                            "oid": 102,
                            "timestamp": 5000,
                        },
                        "status": "filled",
                    }
                ],
            },
        )


def test_empty_order_updates_use_observed_time_without_reaction_payload(monkeypatch):
    monkeypatch.setattr("hyperliquid_copytrader.observer.now_ms", lambda: 3333)

    event = normalize_ws_message(
        "0xcf7c4feb434751146a48b895e96caeb15838f92c",
        {"channel": "orderUpdates", "data": []},
    )

    assert event.event_type == SourceEventType.OPEN_ORDER
    assert event.exchange_ts_ms == 3333
    assert event.observed_ts_ms == 3333
    assert event.payload["event_subtype"] == "order_update"
    assert event.payload["event_count"] == 0
    assert event.payload["timestamp_source"] == "observed"


def test_empty_user_events_fills_use_observed_time(monkeypatch):
    monkeypatch.setattr("hyperliquid_copytrader.observer.now_ms", lambda: 4444)

    event = normalize_ws_message(
        "0xcf7c4feb434751146a48b895e96caeb15838f92c",
        {"channel": "userEvents", "data": {"fills": []}},
    )

    assert event.event_type == SourceEventType.FILL
    assert event.exchange_ts_ms == 4444
    assert event.observed_ts_ms == 4444
    assert event.payload["event_subtype"] == "fill"
    assert event.payload["event_count"] == 0
    assert event.payload["timestamp_source"] == "observed"


def test_normalize_active_asset_data_is_leverage_event(monkeypatch):
    source = "0xcf7c4feb434751146a48b895e96caeb15838f92c"
    monkeypatch.setattr("hyperliquid_copytrader.observer.now_ms", lambda: 7777)

    event = normalize_ws_message(
        source,
        {
            "channel": "activeAssetData",
            "data": {
                "user": source,
                "coin": "BTC",
                "leverage": {"type": "cross", "value": 3},
                "maxTradeSzs": ["1.25", "1.50"],
                "availableToTrade": ["0.5", "0.75"],
            },
        },
    )

    assert event.event_type == SourceEventType.LEVERAGE
    assert event.exchange_ts_ms == 7777
    assert event.payload["event_subtype"] == "active_asset_data"
    assert event.payload["timestamp_source"] == "observed"
    assert event.payload["coins"] == ["BTC"]
    assert event.payload["leverage"] == "cross:3"
    assert event.payload["max_trade_sizes"] == "1.25/1.50"
    assert event.payload["available_to_trade"] == "0.5/0.75"


def test_source_websocket_subscriptions_cover_official_user_streams():
    source = "0xcf7c4feb434751146a48b895e96caeb15838f92c"
    subscriptions = source_websocket_subscriptions(
        source.upper(),
        active_asset_symbols=("btc", "ETH", "BTC", ""),
    )
    types = {subscription["type"] for subscription in subscriptions}

    assert {
        "orderUpdates",
        "userEvents",
        "userFills",
        "userFundings",
        "userNonFundingLedgerUpdates",
        "userTwapSliceFills",
        "userTwapHistory",
        "twapStates",
        "notification",
        "webData3",
        "spotState",
        "allDexsClearinghouseState",
        "openOrders",
        "clearinghouseState",
        "activeAssetData",
    } <= types
    assert all(subscription["user"] == source for subscription in subscriptions)
    active_asset_subscriptions = [
        subscription
        for subscription in subscriptions
        if subscription["type"] == "activeAssetData"
    ]
    assert active_asset_subscriptions == [
        {"type": "activeAssetData", "user": source, "coin": "BTC"},
        {"type": "activeAssetData", "user": source, "coin": "ETH"},
    ]


@pytest.mark.parametrize(
    ("channel", "data", "subtype"),
    [
        ("userFills", {"isSnapshot": True, "user": "SOURCE", "fills": []}, "fill_snapshot"),
        (
            "userTwapSliceFills",
            {"isSnapshot": True, "user": "SOURCE", "twapSliceFills": []},
            "twap_slice_fill_snapshot",
        ),
        (
            "userFundings",
            {"isSnapshot": True, "user": "SOURCE", "fundings": []},
            "funding_snapshot",
        ),
        (
            "userNonFundingLedgerUpdates",
            {"isSnapshot": True, "user": "SOURCE", "nonFundingLedgerUpdates": []},
            "ledger_update",
        ),
        (
            "userTwapHistory",
            {"isSnapshot": True, "user": "SOURCE", "history": []},
            "twap_history",
        ),
    ],
)
def test_empty_official_user_snapshots_use_observed_time(monkeypatch, channel, data, subtype):
    source = "0xcf7c4feb434751146a48b895e96caeb15838f92c"
    data["user"] = source
    monkeypatch.setattr("hyperliquid_copytrader.observer.now_ms", lambda: 7777)

    event = normalize_ws_message(source, {"channel": channel, "data": data})

    assert event.exchange_ts_ms == 7777
    assert event.observed_ts_ms == 7777
    assert event.payload["event_subtype"] == subtype
    assert event.payload["event_count"] == 0
    assert event.payload["timestamp_source"] == "observed"


def test_normalize_user_twap_slice_fills_trigger_fill_validation():
    source = "0xcf7c4feb434751146a48b895e96caeb15838f92c"
    event = normalize_ws_message(
        source,
        {
            "channel": "userTwapSliceFills",
            "data": {
                "isSnapshot": False,
                "user": source,
                "twapSliceFills": [
                    {
                        "twapId": 42,
                        "fill": {
                            "coin": "BTC",
                            "side": "B",
                            "dir": "Open Long",
                            "time": 1234,
                            "oid": 55,
                            "hash": "0xFILL",
                            "tid": 99,
                        },
                    }
                ],
            },
        },
    )

    assert event.event_type == SourceEventType.FILL
    assert event.exchange_ts_ms == 1234
    assert event.payload["event_subtype"] == "twap_slice_fill"
    assert event.payload["coins"] == ["BTC"]
    assert event.payload["oids"] == ["55"]
    assert event.payload["hashes"] == ["0xfill"]
    assert event.payload["twap_ids"] == ["42"]


def test_normalize_user_fundings_channel_is_snapshot_event():
    source = "0xcf7c4feb434751146a48b895e96caeb15838f92c"
    event = normalize_ws_message(
        source,
        {
            "channel": "userFundings",
            "data": {
                "isSnapshot": True,
                "user": source,
                "fundings": [
                    {
                        "time": 1234,
                        "coin": "ETH",
                        "usdc": "-1.25",
                        "szi": "0.2",
                        "fundingRate": "0.0001",
                    }
                ],
            },
        },
    )

    assert event.event_type == SourceEventType.SNAPSHOT
    assert event.exchange_ts_ms == 1234
    assert event.payload["event_subtype"] == "funding_snapshot"
    assert event.payload["coins"] == ["ETH"]
    assert event.payload["event_count"] == 1


def test_normalize_non_funding_ledger_liquidation_is_position_event():
    source = "0xcf7c4feb434751146a48b895e96caeb15838f92c"
    event = normalize_ws_message(
        source,
        {
            "channel": "userNonFundingLedgerUpdates",
            "data": {
                "isSnapshot": False,
                "user": source,
                "nonFundingLedgerUpdates": [
                    {
                        "time": 1234,
                        "hash": "0xLEDGER",
                        "delta": {
                            "type": "liquidation",
                            "accountValue": "10",
                            "liquidatedPositions": [{"coin": "SOL", "szi": "-2"}],
                        },
                    }
                ],
            },
        },
    )

    assert event.event_type == SourceEventType.POSITION
    assert event.exchange_ts_ms == 1234
    assert event.payload["event_subtype"] == "ledger_update:liquidation"
    assert event.payload["coins"] == ["SOL"]
    assert event.payload["hashes"] == ["0xledger"]
    assert event.payload["ledger_types"] == ["liquidation"]


def test_normalize_non_funding_ledger_deposit_is_snapshot_event():
    source = "0xcf7c4feb434751146a48b895e96caeb15838f92c"
    event = normalize_ws_message(
        source,
        {
            "channel": "userNonFundingLedgerUpdates",
            "data": {
                "user": source,
                "nonFundingLedgerUpdates": [
                    {
                        "time": 1234,
                        "hash": "0xLEDGER",
                        "delta": {"type": "deposit", "usdc": "50"},
                    }
                ],
            },
        },
    )

    assert event.event_type == SourceEventType.SNAPSHOT
    assert event.payload["event_subtype"] == "ledger_update:deposit"
    assert event.payload["ledger_types"] == ["deposit"]


def test_non_funding_ledger_allows_nested_counterparty_user():
    source = "0xcf7c4feb434751146a48b895e96caeb15838f92c"
    counterparty = "0x1111111111111111111111111111111111111111"
    event = normalize_ws_message(
        source,
        {
            "channel": "userNonFundingLedgerUpdates",
            "data": {
                "user": source,
                "nonFundingLedgerUpdates": [
                    {
                        "time": 1234,
                        "hash": "0xLEDGER",
                        "delta": {
                            "type": "internalTransfer",
                            "usdc": "50",
                            "user": counterparty,
                            "destination": source,
                        },
                    }
                ],
            },
        },
    )

    assert event.event_type == SourceEventType.SNAPSHOT
    assert event.payload["event_subtype"] == "ledger_update:internaltransfer"


def test_normalize_user_twap_history_is_snapshot_event():
    source = "0xcf7c4feb434751146a48b895e96caeb15838f92c"
    event = normalize_ws_message(
        source,
        {
            "channel": "userTwapHistory",
            "data": {
                "isSnapshot": False,
                "user": source,
                "history": [
                    {
                        "time": 1234,
                        "state": {
                            "coin": "BTC",
                            "user": source,
                            "side": "B",
                            "sz": "0.1",
                            "executedSz": "0",
                            "timestamp": 9999,
                        },
                        "status": {"status": "activated", "description": "started"},
                    }
                ],
            },
        },
    )

    assert event.event_type == SourceEventType.SNAPSHOT
    assert event.exchange_ts_ms == 1234
    assert event.payload["event_subtype"] == "twap_history:activated"
    assert event.payload["coins"] == ["BTC"]
    assert event.payload["statuses"] == ["activated"]


def test_normalize_user_twap_history_requires_history_time_not_state_timestamp():
    source = "0xcf7c4feb434751146a48b895e96caeb15838f92c"

    with pytest.raises(SourceWebsocketMessageError, match="missing timestamp"):
        normalize_ws_message(
            source,
            {
                "channel": "userTwapHistory",
                "data": {
                    "user": source,
                    "history": [
                        {
                            "state": {
                                "coin": "BTC",
                                "user": source,
                                "side": "B",
                                "sz": "0.1",
                                "executedSz": "0",
                                "timestamp": 9999,
                            },
                            "status": {"status": "finished", "description": "done"},
                        }
                    ],
                },
            },
        )


def test_normalize_user_twap_history_finished_status_is_extracted():
    source = "0xcf7c4feb434751146a48b895e96caeb15838f92c"
    event = normalize_ws_message(
        source,
        {
            "channel": "userTwapHistory",
            "data": {
                "user": source,
                "history": [
                    {
                        "time": 1234,
                        "state": {
                            "coin": "ETH",
                            "user": source,
                            "side": "A",
                            "sz": "0.2",
                            "executedSz": "0.2",
                            "timestamp": 1200,
                        },
                        "status": {"status": "finished", "description": "done"},
                    }
                ],
            },
        },
    )

    assert event.event_type == SourceEventType.SNAPSHOT
    assert event.exchange_ts_ms == 1234
    assert event.payload["event_subtype"] == "twap_history:finished"
    assert event.payload["statuses"] == ["finished"]
    assert event.payload["coins"] == ["ETH"]


def test_normalize_account_notification_accepts_string_payload(monkeypatch):
    source = "0xcf7c4feb434751146a48b895e96caeb15838f92c"
    monkeypatch.setattr("hyperliquid_copytrader.observer.now_ms", lambda: 8888)

    event = normalize_ws_message(
        source,
        {"channel": "notification", "data": "risk update"},
    )

    assert event.event_type == SourceEventType.SNAPSHOT
    assert event.exchange_ts_ms == 8888
    assert event.payload["event_subtype"] == "account_notification"
    assert event.payload["event_count"] == 1
    assert event.payload["timestamp_source"] == "observed"


def test_normalize_web_data3_treats_server_time_as_observed_snapshot_time(monkeypatch):
    source = "0xcf7c4feb434751146a48b895e96caeb15838f92c"
    monkeypatch.setattr("hyperliquid_copytrader.observer.now_ms", lambda: 8765)

    event = normalize_ws_message(
        source,
        {
            "channel": "webData3",
            "data": {
                "userState": {
                    "user": source,
                    "serverTime": 4321,
                    "agentAddress": "0x1111111111111111111111111111111111111111",
                },
                "perpDexStates": [{"totalVaultEquity": 0}, {"totalVaultEquity": 1}],
            },
        },
    )

    assert event.event_type == SourceEventType.SNAPSHOT
    assert event.exchange_ts_ms == 8765
    assert event.payload["event_subtype"] == "web_data_snapshot"
    assert event.payload["event_count"] == 2
    assert event.payload["timestamp_source"] == "observed"


def test_normalize_open_orders_snapshot_ignores_nested_order_timestamp(monkeypatch):
    source = "0xcf7c4feb434751146a48b895e96caeb15838f92c"
    monkeypatch.setattr("hyperliquid_copytrader.observer.now_ms", lambda: 9876)

    event = normalize_ws_message(
        source,
        {
            "channel": "openOrders",
            "data": {
                "user": source,
                "orders": [
                    {
                        "coin": "BTC",
                        "side": "B",
                        "limitPx": "50000",
                        "sz": "0.1",
                        "oid": 123,
                        "timestamp": 1111,
                    }
                ],
            },
        },
    )

    assert event.event_type == SourceEventType.OPEN_ORDER
    assert event.exchange_ts_ms == 9876
    assert event.payload["event_subtype"] == "open_order_snapshot"
    assert event.payload["timestamp_source"] == "observed"


def test_normalize_spot_state_is_non_exposure_snapshot(monkeypatch):
    source = "0xcf7c4feb434751146a48b895e96caeb15838f92c"
    monkeypatch.setattr("hyperliquid_copytrader.observer.now_ms", lambda: 6789)

    event = normalize_ws_message(
        source,
        {
            "channel": "spotState",
            "data": {
                "user": source,
                "spotState": {
                    "balances": [
                        {"coin": "USDC", "total": "100", "hold": "0"},
                        {"coin": "HYPE", "total": "2", "hold": "0"},
                    ]
                },
            },
        },
    )

    assert event.event_type == SourceEventType.SNAPSHOT
    assert event.exchange_ts_ms == 6789
    assert event.payload["event_subtype"] == "spot_state_snapshot"
    assert event.payload["event_count"] == 2
    assert event.payload["coins"] == ["HYPE", "USDC"]


def test_normalize_all_dexs_state_journals_dex_and_position_count(monkeypatch):
    source = "0xcf7c4feb434751146a48b895e96caeb15838f92c"
    monkeypatch.setattr("hyperliquid_copytrader.observer.now_ms", lambda: 2468)

    event = normalize_ws_message(
        source,
        {
            "channel": "allDexsClearinghouseState",
            "data": {
                "user": source,
                "clearinghouseStates": {
                    "": {
                        "assetPositions": [
                            {"position": {"coin": "BTC", "szi": "0.1", "entryPx": "50000"}}
                        ]
                    },
                    "testdex": {
                        "assetPositions": [
                            {"position": {"coin": "ETH", "szi": "-0.2", "entryPx": "3000"}}
                        ]
                    },
                },
            },
        },
    )

    assert event.event_type == SourceEventType.SNAPSHOT
    assert event.exchange_ts_ms == 2468
    assert event.payload["event_subtype"] == "all_dexs_position_snapshot"
    assert event.payload["event_count"] == 2
    assert event.payload["coins"] == ["BTC", "ETH"]
    assert event.payload["dexs"] == ["testdex"]


def test_normalize_snapshots_without_exchange_time_use_observed_time(monkeypatch):
    monkeypatch.setattr("hyperliquid_copytrader.observer.now_ms", lambda: 9999)
    event = normalize_ws_message(
        "0xcf7c4feb434751146a48b895e96caeb15838f92c",
        {
            "channel": "clearinghouseState",
            "data": {
                "assetPositions": [
                    {"position": {"coin": "BTC", "szi": "0.1", "entryPx": "50000"}}
                ]
            },
        },
    )
    assert event.event_type == SourceEventType.POSITION
    assert event.exchange_ts_ms == 9999
    assert event.observed_ts_ms == 9999
    assert event.payload["event_subtype"] == "position_snapshot"
    assert event.payload["timestamp_source"] == "observed"
    assert event.payload["coins"] == ["BTC"]


def test_normalize_liquidation_event_is_position_event_with_observed_time(monkeypatch):
    monkeypatch.setattr("hyperliquid_copytrader.observer.now_ms", lambda: 5555)
    event = normalize_ws_message(
        "0xcf7c4feb434751146a48b895e96caeb15838f92c",
        {
            "channel": "userEvents",
            "data": {
                "liquidation": {
                    "lid": 1,
                    "liquidator": "0x1111111111111111111111111111111111111111",
                    "liquidated_user": "0xcf7c4feb434751146a48b895e96caeb15838f92c",
                    "liquidated_ntl_pos": "100",
                    "liquidated_account_value": "10",
                }
            },
        },
    )
    assert event.event_type == SourceEventType.POSITION
    assert event.exchange_ts_ms == 5555
    assert event.payload["event_subtype"] == "liquidation"
    assert event.payload["timestamp_source"] == "observed"


def test_normalize_liquidation_event_rejects_liquidated_user_mismatch():
    with pytest.raises(SourceWebsocketMessageError, match="user mismatch"):
        normalize_ws_message(
            "0xcf7c4feb434751146a48b895e96caeb15838f92c",
            {
                "channel": "userEvents",
                "data": {
                    "liquidation": {
                        "lid": 1,
                        "liquidator": "0x2222222222222222222222222222222222222222",
                        "liquidated_user": "0x1111111111111111111111111111111111111111",
                        "liquidated_ntl_pos": "100",
                        "liquidated_account_value": "10",
                    }
                },
            },
        )


def test_normalize_account_class_transfer_ledger_extracts_type():
    source = "0xcf7c4feb434751146a48b895e96caeb15838f92c"
    event = normalize_ws_message(
        source,
        {
            "channel": "userNonFundingLedgerUpdates",
            "data": {
                "user": source,
                "nonFundingLedgerUpdates": [
                    {
                        "time": 1234,
                        "hash": "0xLEDGER",
                        "delta": {
                            "type": "accountClassTransfer",
                            "usdc": "50",
                            "toPerp": True,
                        },
                    }
                ],
            },
        },
    )

    assert event.event_type == SourceEventType.SNAPSHOT
    assert event.exchange_ts_ms == 1234
    assert event.payload["event_subtype"] == "ledger_update:accountclasstransfer"
    assert event.payload["ledger_types"] == ["accountclasstransfer"]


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


def test_reconcile_records_stable_state_keys_for_identical_source_state(store, monkeypatch):
    observed_ticks = iter([1_000_000, 1_000_250])
    monkeypatch.setattr("hyperliquid_copytrader.observer.now_ms", lambda: next(observed_ticks))
    observer, _ = make_observer(store)

    first = observer.reconcile_once()
    second = observer.reconcile_once()

    assert first.state_key == second.state_key
    assert first.planning_key == second.planning_key
    assert store.count("source_events") == 2
    rows = store.recent("source_events", 2)
    assert rows[0]["idempotency_key"] != rows[1]["idempotency_key"]
    payloads = [json.loads(row["payload_json"])["payload"] for row in rows]
    assert {payload["state_key"] for payload in payloads} == {first.state_key}
    assert len({payload["planning_exposure_key"] for payload in payloads}) == 1
    assert {payload["planning_key"] for payload in payloads} == {first.planning_key}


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


def test_record_ws_message_rejects_out_of_order_without_journaling(store):
    observer, safe = make_observer(store)

    first, inserted = observer.record_ws_message_event(
        {"channel": "userFills", "data": [{"time": 2000, "coin": "BTC", "oid": 1}]}
    )

    assert inserted is True
    assert first.exchange_ts_ms == 2000
    with pytest.raises(SourceWebsocketMessageError, match="rejected by consistency shield"):
        observer.record_ws_message_event(
            {"channel": "userFills", "data": [{"time": 1000, "coin": "BTC", "oid": 2}]}
        )
    assert safe.reason == SafeModeReason.OUT_OF_ORDER_EVENT
    assert store.count("source_events") == 1


def test_observe_websocket_does_not_callback_out_of_order_event(monkeypatch, store):
    observer, safe = make_observer(store)
    callbacks: list[tuple[str, bool]] = []

    class FakeWebsocket:
        def __init__(self):
            self.recv_calls = 0

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def send(self, _payload):
            return None

        async def recv(self):
            self.recv_calls += 1
            timestamp = 2000 if self.recv_calls == 1 else 1000
            return json.dumps(
                {
                    "channel": "userFills",
                    "data": [{"time": timestamp, "coin": "BTC", "oid": self.recv_calls}],
                }
            )

    def on_event(event, inserted):
        callbacks.append((event.idempotency_key, inserted))

    monkeypatch.setitem(
        sys.modules,
        "websockets",
        types.SimpleNamespace(connect=lambda *_args, **_kwargs: FakeWebsocket()),
    )

    with pytest.raises(SourceWebsocketMessageError, match="rejected by consistency shield"):
        asyncio.run(observer.observe_websocket(stop_after_messages=2, on_event=on_event))

    assert safe.reason == SafeModeReason.OUT_OF_ORDER_EVENT
    assert store.count("source_events") == 1
    assert len(callbacks) == 1


def test_record_ws_message_event_returns_normalized_event_and_inserted_flag(store):
    observer, safe = make_observer(store)

    event, inserted = observer.record_ws_message_event(
        {"channel": "userFills", "data": [{"time": 1234, "coin": "BTC"}]}
    )
    duplicate, inserted_again = observer.record_ws_message_event(
        {"channel": "userFills", "data": [{"time": 1234, "coin": "BTC"}]}
    )

    assert inserted is True
    assert inserted_again is False
    assert duplicate.idempotency_key == event.idempotency_key
    assert event.payload["event_subtype"] == "fill"
    assert store.count("source_events") == 1
    assert not safe.enabled


def test_backfill_fills_by_time_journals_missing_fills_and_dedupes(store):
    observer, safe = make_observer(store)
    fake = observer.info_client
    fake.fills = [
        {"time": 1000, "coin": "BTC", "oid": 1, "hash": "0xaaa", "tid": 10},
        {"time": 1001, "coin": "ETH", "oid": 2, "hash": "0xbbb", "tid": 11},
    ]

    first = observer.backfill_fills_by_time(start_time_ms=900, end_time_ms=2000)
    second = observer.backfill_fills_by_time(start_time_ms=900, end_time_ms=2000)

    assert first.inserted == 2
    assert first.duplicates == 0
    assert second.inserted == 0
    assert second.duplicates == 2
    assert store.count("source_events") == 2
    assert not safe.enabled
    assert fake.calls[-1]["type"] == "userFillsByTime"
    assert fake.calls[-1]["aggregateByTime"] is False


def test_backfill_fills_by_time_allows_late_missing_overlap_fill(store):
    observer, safe = make_observer(store)
    fake = observer.info_client
    fake.fills = [{"time": 2000, "coin": "BTC", "oid": 1, "hash": "0xaaa", "tid": 10}]
    first = observer.backfill_fills_by_time(start_time_ms=1750, end_time_ms=2100)

    fake.fills.append({"time": 1800, "coin": "ETH", "oid": 2, "hash": "0xbbb", "tid": 11})
    second = observer.backfill_fills_by_time(start_time_ms=1750, end_time_ms=2100)

    assert first.inserted == 1
    assert second.inserted == 1
    assert second.duplicates == 1
    assert store.count("source_events") == 2
    assert not safe.enabled


def test_backfill_twap_slice_fills_by_time_journals_missing_fills_and_dedupes(store):
    observer, safe = make_observer(store)
    fake = observer.info_client
    fake.twap_slice_fills = [
        {
            "twapId": 42,
            "fill": {"time": 1000, "coin": "BTC", "oid": 1, "hash": "0xaaa", "tid": 10},
        },
        {
            "twapId": 43,
            "fill": {"time": 1001, "coin": "ETH", "oid": 2, "hash": "0xbbb", "tid": 11},
        },
    ]

    first = observer.backfill_twap_slice_fills_by_time(start_time_ms=900, end_time_ms=2000)
    second = observer.backfill_twap_slice_fills_by_time(start_time_ms=900, end_time_ms=2000)

    assert first.inserted == 2
    assert first.duplicates == 0
    assert second.inserted == 0
    assert second.duplicates == 2
    assert store.count("source_events") == 2
    assert not safe.enabled
    assert fake.calls[-1]["type"] == "userTwapSliceFillsByTime"


def test_backfill_twap_slice_allows_late_missing_overlap_fill(store):
    observer, safe = make_observer(store)
    fake = observer.info_client
    fake.twap_slice_fills = [
        {
            "twapId": 42,
            "fill": {"time": 2000, "coin": "BTC", "oid": 1, "hash": "0xaaa", "tid": 10},
        }
    ]
    first = observer.backfill_twap_slice_fills_by_time(start_time_ms=1750, end_time_ms=2100)

    fake.twap_slice_fills.append(
        {
            "twapId": 43,
            "fill": {"time": 1800, "coin": "ETH", "oid": 2, "hash": "0xbbb", "tid": 11},
        }
    )
    second = observer.backfill_twap_slice_fills_by_time(start_time_ms=1750, end_time_ms=2100)

    assert first.inserted == 1
    assert second.inserted == 1
    assert second.duplicates == 1
    assert store.count("source_events") == 2
    assert not safe.enabled


def test_backfill_fills_by_time_short_page_at_max_pages_is_complete(store):
    observer, safe = make_observer(store)
    observer.info_client.fills = [
        {"time": 1000, "coin": "BTC", "oid": 1, "hash": "0xaaa", "tid": 10}
    ]

    report = observer.backfill_fills_by_time(
        start_time_ms=900,
        end_time_ms=2000,
        max_pages=1,
    )

    assert report.inserted == 1
    assert report.warnings == []
    assert not safe.enabled


def test_backfill_fills_by_time_empty_page_at_max_pages_is_complete(store):
    observer, safe = make_observer(store)

    report = observer.backfill_fills_by_time(
        start_time_ms=900,
        end_time_ms=2000,
        max_pages=1,
    )

    assert report.fetched == 0
    assert report.warnings == []
    assert not safe.enabled


def test_backfill_fills_by_time_full_non_advancing_page_trips_gap(store):
    observer, safe = make_observer(store)
    observer.info_client.fills = [
        {"time": 1000, "coin": "BTC", "oid": idx, "hash": f"0x{idx:064x}", "tid": idx}
        for idx in range(2000)
    ]

    report = observer.backfill_fills_by_time(
        start_time_ms=1000,
        end_time_ms=2000,
        max_pages=3,
    )

    assert report.fetched == 2000
    assert report.warnings
    assert "timestamps did not advance" in report.warnings[0]
    assert safe.reason == SafeModeReason.MISSED_EVENT_GAP


def test_backfill_fills_by_time_non_list_response_trips_gap(store):
    observer, safe = make_observer(store)

    def malformed_info(_payload):
        return {"unexpected": "shape"}

    observer.info_client.info = malformed_info

    with pytest.raises(SourceWebsocketMessageError, match="response is not a list"):
        observer.backfill_fills_by_time(start_time_ms=900, end_time_ms=2000)

    assert safe.reason == SafeModeReason.MISSED_EVENT_GAP
    assert "userFillsByTime response is not a list" in safe.detail
    assert store.count("source_events") == 0


def test_backfill_fills_by_time_malformed_fill_trips_gap(store):
    observer, safe = make_observer(store)
    observer.info_client.fills = [{"coin": "BTC", "oid": 1, "hash": "0xaaa"}]

    with pytest.raises(SourceWebsocketMessageError, match="malformed fill"):
        observer.backfill_fills_by_time(start_time_ms=0, end_time_ms=2000)

    assert safe.reason == SafeModeReason.MISSED_EVENT_GAP
    assert "missing timestamp" in safe.detail
    assert store.count("source_events") == 0


def test_backfill_twap_slice_non_list_response_trips_gap(store):
    observer, safe = make_observer(store)

    def malformed_info(_payload):
        return {"unexpected": "shape"}

    observer.info_client.info = malformed_info

    with pytest.raises(SourceWebsocketMessageError, match="response is not a list"):
        observer.backfill_twap_slice_fills_by_time(start_time_ms=900, end_time_ms=2000)

    assert safe.reason == SafeModeReason.MISSED_EVENT_GAP
    assert "userTwapSliceFillsByTime response is not a list" in safe.detail
    assert store.count("source_events") == 0


def test_websocket_disconnect_trips_safe_mode(store):
    observer, safe = make_observer(store, ws_url="wss://127.0.0.1:1/ws")
    try:
        asyncio.run(observer.observe_websocket(stop_after_messages=1))
    except Exception:
        pass
    assert safe.reason == SafeModeReason.WEBSOCKET_DISCONNECT


def test_websocket_malformed_json_trips_gap_without_reconnect(monkeypatch, store):
    observer, safe = make_observer(store)

    class FakeWebsocket:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def send(self, _payload):
            return None

        async def recv(self):
            return "{not-json"

    monkeypatch.setitem(
        sys.modules,
        "websockets",
        types.SimpleNamespace(connect=lambda *_args, **_kwargs: FakeWebsocket()),
    )

    with pytest.raises(SourceWebsocketMessageError, match="malformed JSON"):
        asyncio.run(observer.observe_websocket(stop_after_messages=1))

    assert safe.reason == SafeModeReason.MISSED_EVENT_GAP
    assert "malformed JSON" in safe.detail
    assert store.count("source_events") == 0


def test_websocket_non_object_json_trips_gap_without_reconnect(monkeypatch, store):
    observer, safe = make_observer(store)

    class FakeWebsocket:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def send(self, _payload):
            return None

        async def recv(self):
            return "[]"

    monkeypatch.setitem(
        sys.modules,
        "websockets",
        types.SimpleNamespace(connect=lambda *_args, **_kwargs: FakeWebsocket()),
    )

    with pytest.raises(SourceWebsocketMessageError, match="not an object"):
        asyncio.run(observer.observe_websocket(stop_after_messages=1))

    assert safe.reason == SafeModeReason.MISSED_EVENT_GAP
    assert "not an object" in safe.detail
    assert store.count("source_events") == 0


def test_websocket_connection_banner_is_ignored(monkeypatch, store):
    observer, safe = make_observer(store)

    class FakeWebsocket:
        def __init__(self):
            self.recv_calls = 0

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def send(self, _payload):
            return None

        async def recv(self):
            self.recv_calls += 1
            if self.recv_calls == 1:
                return "Websocket connection established."
            return json.dumps(
                {
                    "channel": "userFills",
                    "data": {
                        "user": observer.source_wallet,
                        "fills": [{"time": 1234, "coin": "BTC", "oid": 1, "hash": "0xaaa"}],
                    },
                }
            )

    monkeypatch.setitem(
        sys.modules,
        "websockets",
        types.SimpleNamespace(connect=lambda *_args, **_kwargs: FakeWebsocket()),
    )

    asyncio.run(observer.observe_websocket(stop_after_messages=1))

    assert safe.reason == SafeModeReason.NONE
    assert store.count("source_events") == 1


def test_websocket_subscription_response_is_validated_and_skipped(monkeypatch, store):
    observer, safe = make_observer(store)
    sent_payloads: list[dict] = []

    class FakeWebsocket:
        def __init__(self):
            self.recv_calls = 0

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def send(self, payload):
            sent_payloads.append(json.loads(payload))

        async def recv(self):
            self.recv_calls += 1
            if self.recv_calls == 1:
                subscription = dict(sent_payloads[0]["subscription"])
                subscription["user"] = subscription["user"].upper()
                return json.dumps({"channel": "subscriptionResponse", "data": subscription})
            return json.dumps(
                {
                    "channel": "userFills",
                    "data": {
                        "user": observer.source_wallet,
                        "fills": [{"time": 1234, "coin": "BTC", "oid": 1, "hash": "0xaaa"}],
                    },
                }
            )

    monkeypatch.setitem(
        sys.modules,
        "websockets",
        types.SimpleNamespace(connect=lambda *_args, **_kwargs: FakeWebsocket()),
    )

    asyncio.run(observer.observe_websocket(stop_after_messages=1))

    assert safe.reason == SafeModeReason.NONE
    assert store.count("source_events") == 1


def test_websocket_unexpected_subscription_response_trips_gap(monkeypatch, store):
    observer, safe = make_observer(store)

    class FakeWebsocket:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def send(self, _payload):
            return None

        async def recv(self):
            return json.dumps(
                {
                    "channel": "subscriptionResponse",
                    "data": {"type": "candle", "coin": "BTC", "interval": "1m"},
                }
            )

    monkeypatch.setitem(
        sys.modules,
        "websockets",
        types.SimpleNamespace(connect=lambda *_args, **_kwargs: FakeWebsocket()),
    )

    with pytest.raises(SourceWebsocketMessageError, match="unexpected subscription"):
        asyncio.run(observer.observe_websocket(stop_after_messages=1))

    assert safe.reason == SafeModeReason.MISSED_EVENT_GAP
    assert "unexpected subscription" in safe.detail
    assert store.count("source_events") == 0


def test_websocket_heartbeat_timeout_trips_disconnect(monkeypatch, store):
    observer, safe = make_observer(
        store,
        websocket_idle_timeout_ms=1,
        websocket_heartbeat_timeout_ms=1,
    )

    class FakeWebsocket:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def send(self, _payload):
            return None

        async def recv(self):
            await asyncio.sleep(0.05)
            return json.dumps({"channel": "pong"})

    monkeypatch.setitem(
        sys.modules,
        "websockets",
        types.SimpleNamespace(connect=lambda *_args, **_kwargs: FakeWebsocket()),
    )

    with pytest.raises(TimeoutError, match="heartbeat response"):
        asyncio.run(observer.observe_websocket(stop_after_messages=1))

    assert safe.reason == SafeModeReason.WEBSOCKET_DISCONNECT
    assert "heartbeat response not received" in safe.detail
    assert store.count("source_events") == 0


def test_websocket_heartbeat_pong_keeps_observing(monkeypatch, store):
    observer, safe = make_observer(
        store,
        websocket_idle_timeout_ms=1,
        websocket_heartbeat_timeout_ms=50,
    )
    sent_payloads: list[dict] = []

    class FakeWebsocket:
        def __init__(self):
            self.recv_calls = 0

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def send(self, payload):
            sent_payloads.append(json.loads(payload))

        async def recv(self):
            self.recv_calls += 1
            if self.recv_calls == 1:
                await asyncio.sleep(0.05)
                return json.dumps({"channel": "pong"})
            if self.recv_calls == 2:
                return json.dumps({"channel": "pong"})
            return json.dumps(
                {
                    "channel": "userFills",
                    "data": {
                        "user": observer.source_wallet,
                        "fills": [{"time": 1234, "coin": "BTC", "oid": 1, "hash": "0xaaa"}],
                    },
                }
            )

    monkeypatch.setitem(
        sys.modules,
        "websockets",
        types.SimpleNamespace(connect=lambda *_args, **_kwargs: FakeWebsocket()),
    )

    asyncio.run(observer.observe_websocket(stop_after_messages=1))

    assert any(payload == {"method": "ping"} for payload in sent_payloads)
    assert safe.reason == SafeModeReason.NONE
    assert store.count("source_events") == 1
