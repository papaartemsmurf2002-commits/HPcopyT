from __future__ import annotations

import asyncio
from dataclasses import replace

from hyperliquid_copytrader.config import OpsConfig
from hyperliquid_copytrader.models import SafeModeReason, SourceEvent, SourceEventType
from hyperliquid_copytrader.observer import SourceWebsocketMessageError
from hyperliquid_copytrader.preflight import build_preflight_report
from hyperliquid_copytrader.service import CopyTraderService

from .fixtures.fake_hyperliquid import FakeInfoClient


def _event(key: str, event_type: SourceEventType, subtype: str) -> SourceEvent:
    return SourceEvent(
        idempotency_key=key,
        event_type=event_type,
        exchange_ts_ms=1000,
        observed_ts_ms=1001,
        payload={"event_subtype": subtype},
    )


def test_source_reaction_queue_size_must_be_positive(base_config):
    config = replace(base_config, ops=OpsConfig(source_reaction_queue_size=0))
    report = build_preflight_report(config)
    assert not report.passed
    assert any("source reaction queue size" in blocker for blocker in report.blockers)


def test_react_to_source_event_runs_validated_cycle_for_actionable_event(base_config, store):
    service = CopyTraderService(base_config, store=store, info_client=FakeInfoClient())
    calls: list[str] = []

    def run_once() -> dict:
        calls.append("run")
        return {"preflight": {"passed": True}, "intents": []}

    service.run_once = run_once

    reaction = service.react_to_source_event(_event("fill", SourceEventType.FILL, "fill"))

    assert calls == ["run"]
    assert reaction["action"] == "run_once"
    assert reaction["source_event_key"] == "fill"


def test_react_to_source_event_ignores_non_exposure_event(base_config, store):
    service = CopyTraderService(base_config, store=store, info_client=FakeInfoClient())
    calls: list[str] = []
    service.run_once = lambda: calls.append("run") or {}

    reaction = service.react_to_source_event(
        _event("open-order", SourceEventType.OPEN_ORDER, "open_order_snapshot")
    )

    assert calls == []
    assert reaction["action"] == "ignored"


def test_react_to_source_event_runs_for_filled_order_update(base_config, store):
    service = CopyTraderService(base_config, store=store, info_client=FakeInfoClient())
    calls: list[str] = []
    service.run_once = lambda: calls.append("run") or {"intents": []}

    reaction = service.react_to_source_event(
        SourceEvent(
            "filled-order-update",
            SourceEventType.OPEN_ORDER,
            exchange_ts_ms=1000,
            observed_ts_ms=1001,
            payload={
                "event_subtype": "order_update:filled",
                "statuses": ["filled"],
                "event_count": 1,
            },
        )
    )

    assert calls == ["run"]
    assert reaction["action"] == "run_once"
    assert reaction["event_subtype"] == "order_update:filled"


def test_react_to_source_event_runs_for_mixed_order_update_with_fill(base_config, store):
    service = CopyTraderService(base_config, store=store, info_client=FakeInfoClient())
    calls: list[str] = []
    service.run_once = lambda: calls.append("run") or {"intents": []}

    reaction = service.react_to_source_event(
        SourceEvent(
            "mixed-order-update",
            SourceEventType.OPEN_ORDER,
            exchange_ts_ms=1000,
            observed_ts_ms=1001,
            payload={
                "event_subtype": "order_update:filled,open",
                "statuses": ["filled", "open"],
                "event_count": 2,
            },
        )
    )

    assert calls == ["run"]
    assert reaction["action"] == "run_once"
    assert reaction["event_subtype"] == "order_update:filled,open"


def test_react_to_source_event_runs_for_rejected_order_update(base_config, store):
    service = CopyTraderService(base_config, store=store, info_client=FakeInfoClient())
    calls: list[str] = []
    service.run_once = lambda: calls.append("run") or {"intents": []}

    reaction = service.react_to_source_event(
        SourceEvent(
            "rejected-order-update",
            SourceEventType.OPEN_ORDER,
            exchange_ts_ms=1000,
            observed_ts_ms=1001,
            payload={
                "event_subtype": "order_update:perpmarginrejected",
                "event_count": 1,
            },
        )
    )

    assert calls == ["run"]
    assert reaction["action"] == "run_once"
    assert reaction["event_subtype"] == "order_update:perpmarginrejected"


def test_react_to_source_event_runs_for_triggered_order_update(base_config, store):
    service = CopyTraderService(base_config, store=store, info_client=FakeInfoClient())
    calls: list[str] = []
    service.run_once = lambda: calls.append("run") or {"intents": []}

    reaction = service.react_to_source_event(
        SourceEvent(
            "triggered-order-update",
            SourceEventType.OPEN_ORDER,
            exchange_ts_ms=1000,
            observed_ts_ms=1001,
            payload={
                "event_subtype": "order_update:triggered",
                "statuses": ["triggered"],
                "event_count": 1,
            },
        )
    )

    assert calls == ["run"]
    assert reaction["action"] == "run_once"
    assert reaction["event_subtype"] == "order_update:triggered"


def test_react_to_source_event_runs_for_triggered_order_update_from_subtype(base_config, store):
    service = CopyTraderService(base_config, store=store, info_client=FakeInfoClient())
    calls: list[str] = []
    service.run_once = lambda: calls.append("run") or {"intents": []}

    reaction = service.react_to_source_event(
        SourceEvent(
            "triggered-order-update-subtype",
            SourceEventType.OPEN_ORDER,
            exchange_ts_ms=1000,
            observed_ts_ms=1001,
            payload={
                "event_subtype": "order_update:triggered",
                "event_count": 1,
            },
        )
    )

    assert calls == ["run"]
    assert reaction["action"] == "run_once"
    assert reaction["event_subtype"] == "order_update:triggered"


def test_react_to_source_event_ignores_account_state_snapshots(base_config, store):
    service = CopyTraderService(base_config, store=store, info_client=FakeInfoClient())
    calls: list[str] = []
    service.run_once = lambda: calls.append("run") or {}

    for subtype in (
        "account_notification",
        "web_data_snapshot",
        "spot_state_snapshot",
        "all_dexs_position_snapshot",
    ):
        reaction = service.react_to_source_event(_event(subtype, SourceEventType.SNAPSHOT, subtype))
        assert reaction["action"] == "ignored"

    assert calls == []


def test_react_to_source_event_ignores_empty_snapshots(base_config, store):
    service = CopyTraderService(base_config, store=store, info_client=FakeInfoClient())
    calls: list[str] = []
    service.run_once = lambda: calls.append("run") or {}

    reaction = service.react_to_source_event(
        SourceEvent(
            "empty-fill-snapshot",
            SourceEventType.FILL,
            exchange_ts_ms=1000,
            observed_ts_ms=1001,
            payload={
                "event_subtype": "fill_snapshot",
                "is_snapshot": True,
                "event_count": 0,
            },
        )
    )

    assert calls == []
    assert reaction["action"] == "ignored"


def test_react_to_source_event_ignores_zero_count_fill_event(base_config, store):
    service = CopyTraderService(base_config, store=store, info_client=FakeInfoClient())
    calls: list[str] = []
    service.run_once = lambda: calls.append("run") or {}

    reaction = service.react_to_source_event(
        SourceEvent(
            "empty-user-event-fills",
            SourceEventType.FILL,
            exchange_ts_ms=1000,
            observed_ts_ms=1001,
            payload={"event_subtype": "fill", "event_count": 0},
        )
    )

    assert calls == []
    assert reaction["action"] == "ignored"


def test_react_to_source_event_runs_for_twap_fill_and_ledger_liquidation(base_config, store):
    service = CopyTraderService(base_config, store=store, info_client=FakeInfoClient())
    calls: list[str] = []
    service.run_once = lambda: calls.append("run") or {"intents": []}

    twap_fill = service.react_to_source_event(
        _event("twap-fill", SourceEventType.FILL, "twap_slice_fill")
    )
    ledger_liquidation = service.react_to_source_event(
        _event("ledger-liquidation", SourceEventType.POSITION, "ledger_update:liquidation")
    )

    assert calls == ["run", "run"]
    assert twap_fill["action"] == "run_once"
    assert ledger_liquidation["action"] == "run_once"


def test_react_to_source_event_runs_for_terminal_twap_history(base_config, store):
    service = CopyTraderService(base_config, store=store, info_client=FakeInfoClient())
    calls: list[str] = []
    service.run_once = lambda: calls.append("run") or {"intents": []}

    for status in ("finished", "terminated", "error"):
        reaction = service.react_to_source_event(
            SourceEvent(
                f"twap-{status}",
                SourceEventType.SNAPSHOT,
                exchange_ts_ms=1000,
                observed_ts_ms=1001,
                payload={
                    "event_subtype": f"twap_history:{status}",
                    "statuses": [status],
                    "event_count": 1,
                },
            )
        )
        assert reaction["action"] == "run_once"
        assert reaction["event_subtype"] == f"twap_history:{status}"

    assert calls == ["run", "run", "run"]


def test_react_to_source_event_runs_for_account_class_transfer_ledger_update(base_config, store):
    service = CopyTraderService(base_config, store=store, info_client=FakeInfoClient())
    calls: list[str] = []
    service.run_once = lambda: calls.append("run") or {"intents": []}

    reaction = service.react_to_source_event(
        SourceEvent(
            "account-class-transfer",
            SourceEventType.SNAPSHOT,
            exchange_ts_ms=1000,
            observed_ts_ms=1001,
            payload={
                "event_subtype": "ledger_update:accountclasstransfer",
                "ledger_types": ["accountclasstransfer"],
                "event_count": 1,
            },
        )
    )

    assert calls == ["run"]
    assert reaction["action"] == "run_once"
    assert reaction["event_subtype"] == "ledger_update:accountclasstransfer"


def test_react_to_source_event_ignores_activated_twap_history(base_config, store):
    service = CopyTraderService(base_config, store=store, info_client=FakeInfoClient())
    calls: list[str] = []
    service.run_once = lambda: calls.append("run") or {"intents": []}

    reaction = service.react_to_source_event(
        SourceEvent(
            "twap-activated",
            SourceEventType.SNAPSHOT,
            exchange_ts_ms=1000,
            observed_ts_ms=1001,
            payload={
                "event_subtype": "twap_history:activated",
                "statuses": ["activated"],
                "event_count": 1,
            },
        )
    )

    assert calls == []
    assert reaction["action"] == "ignored"


def test_react_to_source_event_runs_for_active_asset_data(base_config, store):
    service = CopyTraderService(base_config, store=store, info_client=FakeInfoClient())
    calls: list[str] = []
    service.run_once = lambda: calls.append("run") or {"intents": []}

    reaction = service.react_to_source_event(
        _event("active-asset-data", SourceEventType.LEVERAGE, "active_asset_data")
    )

    assert calls == ["run"]
    assert reaction["action"] == "run_once"


def test_react_to_source_event_skips_when_safe_mode_is_active(base_config, store):
    service = CopyTraderService(base_config, store=store, info_client=FakeInfoClient())
    calls: list[str] = []
    service.run_once = lambda: calls.append("run") or {"intents": []}
    service.safe_mode.trip(SafeModeReason.MISSED_EVENT_GAP, "operator reconcile required")

    reaction = service.react_to_source_event(_event("fill", SourceEventType.FILL, "fill"))

    assert calls == []
    assert reaction["action"] == "skipped"
    assert reaction["safe_mode"]["reason"] == SafeModeReason.MISSED_EVENT_GAP.value
    assert "requires reconcile" in reaction["detail"]


def test_follow_source_websocket_queues_inserted_actionable_events(base_config, store, monkeypatch):
    service = CopyTraderService(base_config, store=store, info_client=FakeInfoClient())
    actionable = _event("fill", SourceEventType.FILL, "fill")
    ignored = _event("open-order", SourceEventType.OPEN_ORDER, "open_order_snapshot")
    duplicate = _event("dup", SourceEventType.FILL, "fill")
    calls: list[str] = []

    def run_once() -> dict:
        calls.append("run")
        return {"safe_mode": {"enabled": False}, "intents": []}

    async def fake_observe(stop_after_messages=None, on_event=None):
        assert stop_after_messages == 3
        await on_event(ignored, True)
        await on_event(actionable, True)
        await on_event(duplicate, False)

    monkeypatch.setattr(service.observer, "observe_websocket", fake_observe)
    service.run_once = run_once

    result = asyncio.run(service.follow_source_websocket(stop_after_messages=3))

    assert calls == ["run"]
    assert result["stats"] == {
        "observed_events": 3,
        "duplicate_events": 1,
        "ignored_events": 1,
        "scheduled_reactions": 1,
        "completed_reactions": 1,
        "failed_reactions": 0,
        "skipped_reactions": 0,
        "validation_runs": 1,
        "coalesced_reactions": 0,
        "queue_overflows": 0,
        "websocket_attempts": 1,
        "websocket_errors": 0,
        "websocket_reconnects": 0,
    }
    assert result["startup_backfill"]["fetched"] == 0
    assert result["disconnect_backfill"] is None
    assert result["disconnect_recoveries"] == []
    assert result["backfill_reactions"] == []
    assert result["reactions"][0]["source_event_key"] == "fill"
    assert result["reactions"][0]["action"] == "run_once"
    assert result["reactions"][0]["batched_event_count"] == 1


def test_follow_source_websocket_coalesces_actionable_burst(base_config, store, monkeypatch):
    service = CopyTraderService(base_config, store=store, info_client=FakeInfoClient())
    events = [
        _event("fill", SourceEventType.FILL, "fill"),
        _event("cancel", SourceEventType.CANCEL, "non_user_cancel"),
        _event("leverage", SourceEventType.LEVERAGE, "active_asset_data"),
    ]
    calls: list[str] = []

    def run_once() -> dict:
        calls.append("run")
        return {"safe_mode": {"enabled": False}, "intents": []}

    async def fake_observe(stop_after_messages=None, on_event=None):
        assert stop_after_messages == 3
        for event in events:
            await on_event(event, True)

    monkeypatch.setattr(service.observer, "observe_websocket", fake_observe)
    service.run_once = run_once

    result = asyncio.run(service.follow_source_websocket(stop_after_messages=3))

    assert calls == ["run"]
    assert result["stats"]["scheduled_reactions"] == 3
    assert result["stats"]["completed_reactions"] == 3
    assert result["stats"]["validation_runs"] == 1
    assert result["stats"]["coalesced_reactions"] == 2
    assert len(result["reactions"]) == 1
    assert result["reactions"][0]["source_event_keys"] == ["fill", "cancel", "leverage"]
    assert result["reactions"][0]["event_subtypes"] == ["fill", "non_user_cancel", "active_asset_data"]
    assert result["reactions"][0]["batched_event_count"] == 3


def test_follow_source_websocket_queue_overflow_trips_safe_mode(base_config, store, monkeypatch):
    config = replace(base_config, ops=OpsConfig(source_reaction_queue_size=1))
    service = CopyTraderService(config, store=store, info_client=FakeInfoClient())
    first = _event("fill-1", SourceEventType.FILL, "fill")
    second = _event("fill-2", SourceEventType.FILL, "fill")
    calls: list[str] = []

    async def fake_observe(stop_after_messages=None, on_event=None):
        await on_event(first, True)
        await on_event(second, True)

    monkeypatch.setattr(service.observer, "observe_websocket", fake_observe)

    def run_once():
        calls.append("run")
        return {}

    service.run_once = run_once

    result = asyncio.run(service.follow_source_websocket(stop_after_messages=2))

    assert calls == []
    assert result["stats"]["queue_overflows"] == 1
    assert result["stats"]["scheduled_reactions"] == 1
    assert result["stats"]["failed_reactions"] == 1
    assert result["stats"]["skipped_reactions"] == 1
    assert result["stats"]["validation_runs"] == 0
    dropped = next(
        reaction for reaction in result["reactions"] if reaction["source_event_key"] == "fill-2"
    )
    skipped = next(
        reaction for reaction in result["reactions"] if reaction["source_event_key"] == "fill-1"
    )
    assert dropped["action"] == "failed"
    assert dropped["failure_reason"] == "queue_overflow"
    assert dropped["safe_mode"]["reason"] == SafeModeReason.MISSED_EVENT_GAP.value
    assert skipped["action"] == "skipped"
    assert result["safe_mode"]["reason"] == SafeModeReason.MISSED_EVENT_GAP.value


def test_follow_source_websocket_records_failed_reaction_with_safe_mode(base_config, store, monkeypatch):
    service = CopyTraderService(base_config, store=store, info_client=FakeInfoClient())
    first = _event("fill-1", SourceEventType.FILL, "fill")
    second = _event("cancel-1", SourceEventType.CANCEL, "non_user_cancel")

    async def fake_observe(stop_after_messages=None, on_event=None):
        assert stop_after_messages == 2
        await on_event(first, True)
        await on_event(second, True)

    def fail_reaction(events):
        raise RuntimeError(f"boom {len(events)}")

    monkeypatch.setattr(service.observer, "observe_websocket", fake_observe)
    service.react_to_source_events = fail_reaction

    result = asyncio.run(service.follow_source_websocket(stop_after_messages=2))

    assert result["stats"]["scheduled_reactions"] == 2
    assert result["stats"]["failed_reactions"] == 2
    assert result["stats"]["validation_runs"] == 0
    assert result["stats"]["coalesced_reactions"] == 1
    reaction = result["reactions"][0]
    assert reaction["action"] == "failed"
    assert reaction["failure_reason"] == "reaction_exception"
    assert reaction["source_event_keys"] == ["fill-1", "cancel-1"]
    assert reaction["event_subtypes"] == ["fill", "non_user_cancel"]
    assert reaction["batched_event_count"] == 2
    assert reaction["error"] == "boom 2"
    assert reaction["safe_mode"]["reason"] == SafeModeReason.AMBIGUOUS_EXCHANGE_RESPONSE.value
    assert result["safe_mode"]["reason"] == SafeModeReason.AMBIGUOUS_EXCHANGE_RESPONSE.value


def test_backfill_source_fills_uses_latest_fill_with_overlap(base_config, store):
    config = replace(
        base_config,
        ops=OpsConfig(
            source_fill_backfill_lookback_ms=10_000,
            source_fill_backfill_overlap_ms=250,
        ),
    )
    fake = FakeInfoClient()
    fake.fills = [{"time": 1000, "coin": "BTC", "oid": 1, "hash": "0xaaa", "tid": 1}]
    service = CopyTraderService(config, store=store, info_client=fake)

    first = service.backfill_source_fills(start_time_ms=900, end_time_ms=1100)
    fake.fills.append({"time": 1500, "coin": "ETH", "oid": 2, "hash": "0xbbb", "tid": 2})
    second = service.backfill_source_fills(end_time_ms=1600)

    assert first["inserted"] == 1
    assert second["inserted"] == 1
    fill_calls = [call for call in fake.calls if call["type"] == "userFillsByTime"]
    assert fill_calls[-1]["startTime"] == 750
    assert fill_calls[-1]["endTime"] == 1600
    assert second["fills"]["inserted"] == 1
    assert second["twap_slice_fills"]["inserted"] == 0


def test_backfill_source_fills_recovers_late_overlap_fill_without_safe_mode(base_config, store):
    config = replace(
        base_config,
        ops=OpsConfig(
            source_fill_backfill_lookback_ms=10_000,
            source_fill_backfill_overlap_ms=500,
        ),
    )
    fake = FakeInfoClient()
    fake.fills = [{"time": 2000, "coin": "BTC", "oid": 1, "hash": "0xaaa", "tid": 1}]
    service = CopyTraderService(config, store=store, info_client=fake)

    first = service.backfill_source_fills(start_time_ms=1750, end_time_ms=2100)
    fake.fills.append({"time": 1800, "coin": "ETH", "oid": 2, "hash": "0xbbb", "tid": 2})
    second = service.backfill_source_fills(end_time_ms=2200)

    assert first["inserted"] == 1
    assert second["fills"]["inserted"] == 1
    assert second["fills"]["duplicates"] == 1
    assert second["inserted"] == 1
    assert second["warnings"] == []
    assert service.safe_mode.reason == SafeModeReason.NONE


def test_backfill_source_fills_uses_independent_twap_slice_overlap(base_config, store):
    config = replace(
        base_config,
        ops=OpsConfig(
            source_fill_backfill_lookback_ms=10_000,
            source_fill_backfill_overlap_ms=250,
        ),
    )
    fake = FakeInfoClient()
    fake.fills = [{"time": 2000, "coin": "BTC", "oid": 1, "hash": "0xaaa", "tid": 1}]
    fake.twap_slice_fills = [
        {
            "twapId": 42,
            "fill": {"time": 1000, "coin": "ETH", "oid": 2, "hash": "0xbbb", "tid": 2},
        }
    ]
    service = CopyTraderService(config, store=store, info_client=fake)

    first = service.backfill_source_fills(start_time_ms=900, end_time_ms=2100)
    fake.twap_slice_fills.append(
        {
            "twapId": 43,
            "fill": {"time": 1500, "coin": "SOL", "oid": 3, "hash": "0xccc", "tid": 3},
        }
    )
    second = service.backfill_source_fills(end_time_ms=3000)

    twap_calls = [call for call in fake.calls if call["type"] == "userTwapSliceFillsByTime"]
    fill_calls = [call for call in fake.calls if call["type"] == "userFillsByTime"]
    assert first["inserted"] == 2
    assert second["inserted"] == 1
    assert fill_calls[-1]["startTime"] == 1750
    assert twap_calls[-1]["startTime"] == 750
    assert second["fills"]["inserted"] == 0
    assert second["twap_slice_fills"]["inserted"] == 1


def test_follow_source_websocket_backfills_after_disconnect(base_config, store, monkeypatch):
    config = replace(
        base_config,
        ops=OpsConfig(source_websocket_reconnect_attempts=0),
    )
    fill_time = 10_000
    monkeypatch.setattr("hyperliquid_copytrader.service.now_ms", lambda: fill_time + 100)
    fake = FakeInfoClient()
    fake.fills = [{"time": fill_time, "coin": "BTC", "oid": 1, "hash": "0xaaa", "tid": 1}]
    service = CopyTraderService(config, store=store, info_client=fake)

    async def disconnected(stop_after_messages=None, on_event=None):
        raise RuntimeError("socket closed")

    monkeypatch.setattr(service.observer, "observe_websocket", disconnected)

    result = asyncio.run(service.follow_source_websocket(stop_after_messages=1))

    assert result["stats"]["websocket_errors"] == 1
    assert result["stats"]["websocket_reconnects"] == 0
    assert result["websocket_error"] == "socket closed"
    assert result["startup_backfill"]["inserted"] == 1
    assert result["disconnect_backfill"]["duplicates"] == 1
    assert result["disconnect_recoveries"][0]["auto_resume_skipped"] == "no reconnect attempt remains"
    assert result["safe_mode"]["reason"] == SafeModeReason.WEBSOCKET_DISCONNECT.value


def test_follow_source_websocket_validates_recovered_startup_backfill(base_config, store, monkeypatch):
    fill_time = 10_000
    monkeypatch.setattr("hyperliquid_copytrader.service.now_ms", lambda: fill_time + 100)
    fake = FakeInfoClient()
    fake.fills = [{"time": fill_time, "coin": "BTC", "oid": 1, "hash": "0xaaa", "tid": 1}]
    service = CopyTraderService(base_config, store=store, info_client=fake)
    calls: list[str] = []

    async def quiet_observe(stop_after_messages=None, on_event=None):
        return None

    service.run_once = lambda: calls.append("run") or {"safe_mode": {"enabled": False}, "intents": []}
    monkeypatch.setattr(service.observer, "observe_websocket", quiet_observe)

    result = asyncio.run(service.follow_source_websocket(stop_after_messages=0))

    assert calls == ["run"]
    assert result["startup_backfill"]["inserted"] == 1
    assert result["backfill_reactions"][0]["stage"] == "startup_backfill"
    assert result["backfill_reactions"][0]["action"] == "run_once"
    assert result["backfill_reactions"][0]["inserted"] == 1


def test_follow_source_websocket_recovers_and_reconnects_after_gap(base_config, store, monkeypatch):
    fill_time = 10_000
    monkeypatch.setattr("hyperliquid_copytrader.service.now_ms", lambda: fill_time + 100)
    config = replace(
        base_config,
        ops=OpsConfig(
            source_websocket_reconnect_attempts=1,
            source_websocket_reconnect_backoff_ms=0,
        ),
    )
    fake = FakeInfoClient()
    fake.fills = [{"time": fill_time, "coin": "BTC", "oid": 1, "hash": "0xaaa", "tid": 1}]
    service = CopyTraderService(config, store=store, info_client=fake)
    actionable = _event("fill-reconnected", SourceEventType.FILL, "fill")
    calls: list[str] = []
    attempts: list[int | None] = []

    async def flaky_observe(stop_after_messages=None, on_event=None):
        attempts.append(stop_after_messages)
        if len(attempts) == 1:
            raise RuntimeError("socket closed")
        await on_event(actionable, True)

    def run_once() -> dict:
        calls.append("run")
        return {"safe_mode": {"enabled": False}, "intents": []}

    monkeypatch.setattr(service.observer, "observe_websocket", flaky_observe)
    service.run_once = run_once

    result = asyncio.run(service.follow_source_websocket(stop_after_messages=1))

    assert attempts == [1, 1]
    assert calls == ["run", "run"]
    assert result["stats"]["websocket_attempts"] == 2
    assert result["stats"]["websocket_errors"] == 1
    assert result["stats"]["websocket_reconnects"] == 1
    assert result["stats"]["completed_reactions"] == 1
    assert result["backfill_reactions"][0]["stage"] == "startup_backfill"
    assert result["backfill_reactions"][0]["action"] == "run_once"
    assert result["disconnect_recoveries"][0]["auto_resume"]["cleared"] is True
    assert result["safe_mode"]["reason"] == SafeModeReason.NONE.value


def test_follow_source_websocket_validates_recovered_disconnect_backfill(base_config, store, monkeypatch):
    fill_time = 10_000
    monkeypatch.setattr("hyperliquid_copytrader.service.now_ms", lambda: fill_time + 100)
    config = replace(
        base_config,
        ops=OpsConfig(
            source_websocket_reconnect_attempts=1,
            source_websocket_reconnect_backoff_ms=0,
        ),
    )
    fake = FakeInfoClient()
    service = CopyTraderService(config, store=store, info_client=fake)
    calls: list[str] = []
    attempts: list[int | None] = []

    async def disconnected_then_clean(stop_after_messages=None, on_event=None):
        attempts.append(stop_after_messages)
        if len(attempts) == 1:
            fake.fills = [{"time": fill_time, "coin": "BTC", "oid": 1, "hash": "0xaaa", "tid": 1}]
            raise RuntimeError("socket closed")
        return None

    service.run_once = lambda: calls.append("run") or {"safe_mode": {"enabled": False}, "intents": []}
    monkeypatch.setattr(service.observer, "observe_websocket", disconnected_then_clean)

    result = asyncio.run(service.follow_source_websocket(stop_after_messages=1))

    assert attempts == [1, 1]
    assert calls == ["run"]
    recovery = result["disconnect_recoveries"][0]
    assert recovery["backfill"]["inserted"] == 1
    assert recovery["auto_resume"]["cleared"] is True
    assert recovery["backfill_validation"]["stage"] == "disconnect_backfill"
    assert recovery["backfill_validation"]["action"] == "run_once"
    assert recovery["backfill_validation"]["inserted"] == 1


def test_follow_source_websocket_does_not_reconnect_after_untrusted_payload(
    base_config,
    store,
    monkeypatch,
):
    config = replace(
        base_config,
        ops=OpsConfig(
            source_websocket_reconnect_attempts=3,
            source_websocket_reconnect_backoff_ms=0,
        ),
    )
    service = CopyTraderService(config, store=store, info_client=FakeInfoClient())
    attempts = 0

    async def bad_payload(stop_after_messages=None, on_event=None):
        nonlocal attempts
        attempts += 1
        raise SourceWebsocketMessageError("user mismatch")

    monkeypatch.setattr(service.observer, "observe_websocket", bad_payload)

    result = asyncio.run(service.follow_source_websocket(stop_after_messages=1))

    assert attempts == 1
    assert result["stats"]["websocket_attempts"] == 1
    assert result["stats"]["websocket_errors"] == 1
    assert result["stats"]["websocket_reconnects"] == 0
    assert result["safe_mode"]["reason"] == SafeModeReason.MISSED_EVENT_GAP.value


def test_follow_source_websocket_returns_safe_payload_when_startup_backfill_fails(
    base_config,
    store,
    monkeypatch,
):
    fake = FakeInfoClient()

    def malformed_info(payload):
        if payload["type"] == "userFillsByTime":
            return {"unexpected": "shape"}
        return FakeInfoClient.info(fake, payload)

    fake.info = malformed_info
    service = CopyTraderService(base_config, store=store, info_client=fake)

    async def unexpected_observe(*_args, **_kwargs):
        raise AssertionError("websocket should not start after failed startup backfill")

    monkeypatch.setattr(service.observer, "observe_websocket", unexpected_observe)

    result = asyncio.run(service.follow_source_websocket(stop_after_messages=1))

    assert result["startup_backfill"]["error"] == "userFillsByTime response is not a list"
    assert result["stats"]["websocket_attempts"] == 0
    assert result["reactions"] == []
    assert result["backfill_reactions"] == []
    assert result["safe_mode"]["reason"] == SafeModeReason.MISSED_EVENT_GAP.value
    assert "userFillsByTime response is not a list" in result["safe_mode"]["detail"]
