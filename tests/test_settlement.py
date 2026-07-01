from __future__ import annotations

from dataclasses import replace
from decimal import Decimal

from hyperliquid_copytrader.cloid import deterministic_cloid
from hyperliquid_copytrader.config import ExchangeConfig
from hyperliquid_copytrader.exchange.hyperliquid import (
    FakeExecutionAdapter,
    HyperliquidExecutionAdapter,
    classify_action_response,
    classify_leverage_response,
    classify_order_status,
)
from hyperliquid_copytrader.models import (
    DesiredState,
    FollowerIntent,
    IntentAction,
    IntentStatus,
    Mode,
    OpenOrder,
    Position,
    SafeModeReason,
    now_ms,
)
from hyperliquid_copytrader.service import CopyTraderService

from .fixtures.fake_hyperliquid import FakeInfoClient


class ReconcileFailingAdapter(FakeExecutionAdapter):
    def reconcile(self):
        raise RuntimeError("post-settlement reconcile down")


class RecordingInfo:
    def __init__(self):
        self.calls = []

    def query_order_by_oid(self, user, oid):
        self.calls.append(("oid", user, oid))
        return {"status": "oid", "oid": oid}

    def query_order_by_cloid(self, user, cloid):
        self.calls.append(("cloid", user, cloid))
        return {"status": "cloid", "cloid": cloid}


class FakeCloid:
    @classmethod
    def from_str(cls, value):
        return ("cloid-object", value)


def pending_intent(cloid: str = "0x11111111111111111111111111111111") -> FollowerIntent:
    return FollowerIntent(
        intent_id="intent-" + cloid[-4:],
        cloid=cloid,
        action=IntentAction.OPEN,
        coin="BTC",
        side="buy",
        size=Decimal("0.01"),
        price=Decimal("50000"),
        reduce_only=False,
        mode=Mode.TESTNET,
        source_event_key="source",
        reason="test pending",
        created_ms=now_ms(),
    )


def test_classify_order_status_handles_common_terminal_and_open_shapes():
    assert classify_order_status({"status": "filled"})[0] == IntentStatus.FILLED
    assert classify_order_status({"order": {"status": "canceled"}})[0] == IntentStatus.CANCELED
    assert classify_order_status({"response": {"data": {"statuses": [{"status": "rejected"}]}}})[0] == IntentStatus.REJECTED
    assert classify_order_status({"status": "open"})[0] == IntentStatus.ACKED
    assert classify_order_status({"status": "unknown"})[0] is None


def test_real_adapter_order_status_uses_cloid_specific_query(base_config):
    config = replace(
        base_config,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
        ),
    )
    adapter = HyperliquidExecutionAdapter(config)
    info = RecordingInfo()
    adapter._info = info
    adapter._load_sdk = lambda: (None, None, None, FakeCloid)

    cloid = "0x11111111111111111111111111111111"
    assert adapter.order_status(cloid) == {
        "status": "cloid",
        "cloid": ("cloid-object", cloid),
    }
    assert adapter.order_status(12345) == {"status": "oid", "oid": 12345}
    assert adapter.order_status("67890") == {"status": "oid", "oid": 67890}
    assert info.calls == [
        ("cloid", "0xf000000000000000000000000000000000000000", ("cloid-object", cloid)),
        ("oid", "0xf000000000000000000000000000000000000000", 12345),
        ("oid", "0xf000000000000000000000000000000000000000", 67890),
    ]


def test_classify_action_response_distinguishes_partial_and_full_fills():
    resting = {"status": "ok", "response": {"type": "order", "data": {"statuses": [{"resting": {"oid": 1}}]}}}
    assert classify_action_response(resting, expected_size=Decimal("0.01"), action_type="order") == (
        IntentStatus.ACKED,
        "resting",
        None,
    )

    partial = {"response": {"data": {"statuses": [{"filled": {"totalSz": "0.005"}}]}}}
    status, exchange_status, filled = classify_action_response(
        partial,
        expected_size=Decimal("0.01"),
    )
    assert status == IntentStatus.ACKED
    assert exchange_status == "partial_fill"
    assert filled == Decimal("0.005")

    full = {"response": {"data": {"statuses": [{"filled": {"totalSz": "0.01"}}]}}}
    assert classify_action_response(full, expected_size=Decimal("0.01"))[0] == IntentStatus.FILLED

    overfill = {"response": {"data": {"statuses": [{"filled": {"totalSz": "0.02"}}]}}}
    status, exchange_status, filled = classify_action_response(
        overfill,
        expected_size=Decimal("0.01"),
    )
    assert status == IntentStatus.ACKED
    assert exchange_status == "overfill"
    assert filled == Decimal("0.02")

    no_fill = {"response": {"data": {"statuses": [{"filled": {"totalSz": "0"}}]}}}
    status, exchange_status, filled = classify_action_response(
        no_fill,
        expected_size=Decimal("0.01"),
    )
    assert status == IntentStatus.ACKED
    assert exchange_status == "no_fill"
    assert filled == Decimal("0")

    order_error = {
        "status": "ok",
        "response": {
            "type": "order",
            "data": {"statuses": [{"error": "Order must have minimum value of $10."}]},
        },
    }
    assert classify_action_response(order_error, expected_size=Decimal("0.01"), action_type="order") == (
        IntentStatus.REJECTED,
        "rejected",
        None,
    )

    ambiguous = {"status": "ok", "response": {"type": "default"}}
    assert classify_action_response(ambiguous, expected_size=Decimal("0.01"), action_type="order") == (
        IntentStatus.ACKED,
        "ambiguous_order_response",
        None,
    )


def test_classify_action_response_handles_documented_cancel_shapes():
    cancel_success = {
        "status": "ok",
        "response": {"type": "cancel", "data": {"statuses": ["success"]}},
    }
    assert classify_action_response(cancel_success, action_type="cancel") == (
        IntentStatus.CANCELED,
        "canceled",
        None,
    )

    cancel_error = {
        "status": "ok",
        "response": {
            "type": "cancel",
            "data": {
                "statuses": [
                    {"error": "Order was never placed, already canceled, or filled."}
                ]
            },
        },
    }
    assert classify_action_response(cancel_error, action_type="cancel") == (
        IntentStatus.REJECTED,
        "rejected",
        None,
    )


def test_classify_leverage_response_requires_explicit_update_success():
    success = {
        "status": "ok",
        "response": {"type": "updateLeverage", "data": {"status": "success"}},
    }
    assert classify_leverage_response(success) == (IntentStatus.ACKED, "leverage_updated")
    assert classify_leverage_response({"status": "ok", "response": {"type": "default"}}) == (
        IntentStatus.REJECTED,
        "ambiguous_leverage_response",
    )
    assert classify_leverage_response({"status": "err", "error": "insufficient margin"}) == (
        IntentStatus.REJECTED,
        "rejected",
    )


def make_testnet_service(base_config, store, adapter):
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            testnet_enable=True,
        ),
    )
    return CopyTraderService(config, store=store, info_client=FakeInfoClient(), execution_adapter=adapter)


def test_settle_pending_terminal_status_appends_report_and_clears_pending(base_config, store):
    intent = pending_intent()
    store.append_intent(intent)
    adapter = FakeExecutionAdapter()
    adapter.status_by_cloid[intent.cloid] = {"status": "filled"}
    service = make_testnet_service(base_config, store, adapter)
    result = service.settle_pending_intents()
    assert result["pending_before"] == 1
    assert result["pending_after"] == 0
    assert result["settled"][0]["status"] == "filled"
    assert store.count("execution_reports") == 1
    assert store.count("reconcile_snapshots") == 1
    assert not service.safe_mode.enabled


def test_settle_pending_rejected_status_trips_exchange_error_after_terminal_cleanup(base_config, store):
    intent = pending_intent()
    store.append_intent(intent)
    adapter = FakeExecutionAdapter()
    adapter.status_by_cloid[intent.cloid] = {"status": "rejected", "error": "insufficient margin"}
    service = make_testnet_service(base_config, store, adapter)
    result = service.settle_pending_intents()
    assert result["pending_after"] == 0
    assert result["settled"][0]["status"] == "rejected"
    assert service.safe_mode.reason == SafeModeReason.MARGIN_ERROR
    assert "insufficient margin" in service.safe_mode.detail
    assert store.count("execution_reports") == 1
    assert store.count("reconcile_snapshots") == 1


def test_settle_pending_canceled_open_status_requires_reconcile_review(base_config, store):
    intent = pending_intent()
    store.append_intent(intent)
    adapter = FakeExecutionAdapter()
    adapter.status_by_cloid[intent.cloid] = {"status": "canceled"}
    service = make_testnet_service(base_config, store, adapter)
    result = service.settle_pending_intents()
    assert result["pending_after"] == 0
    assert result["settled"][0]["status"] == "canceled"
    assert service.safe_mode.reason == SafeModeReason.RESTART_MID_FILL
    assert "settled canceled" in service.safe_mode.detail
    assert store.count("execution_reports") == 1
    assert store.count("reconcile_snapshots") == 1


def test_settle_pending_terminal_status_trips_stale_follower_when_reconcile_fails(base_config, store):
    intent = pending_intent()
    store.append_intent(intent)
    adapter = ReconcileFailingAdapter()
    adapter.status_by_cloid[intent.cloid] = {"status": "filled"}
    service = make_testnet_service(base_config, store, adapter)
    result = service.settle_pending_intents()
    assert result["pending_before"] == 1
    assert result["pending_after"] == 0
    assert result["settled"][0]["status"] == "filled"
    assert result["errors"] == [{"operation": "reconcile", "error": "post-settlement reconcile down"}]
    assert service.safe_mode.reason.value == "stale_follower"
    assert "follower reconcile after settlement failed" in service.safe_mode.detail
    assert store.count("execution_reports") == 1
    assert store.count("reconcile_snapshots") == 0
    assert store.runtime_lease(service._runtime_lease_name("settle_pending")) is None


def test_settle_pending_open_status_stays_pending_and_safe(base_config, store):
    intent = pending_intent()
    store.append_intent(intent)
    adapter = FakeExecutionAdapter()
    adapter.status_by_cloid[intent.cloid] = {"status": "open"}
    service = make_testnet_service(base_config, store, adapter)
    result = service.settle_pending_intents()
    assert result["pending_after"] == 1
    assert result["still_open"] == [{"intent_id": intent.intent_id, "cloid": intent.cloid, "status": "open"}]
    assert service.safe_mode.reason.value == "restart_mid_fill"


def test_settle_pending_detects_known_cloid_open_order_detail_mismatch(base_config, store):
    store.append_desired_state(
        DesiredState(
            state_id=deterministic_cloid("desired-settlement-detail", now_ms()),
            source_event_key="source",
            mode=Mode.TESTNET,
            positions={"BTC": Position("BTC", Decimal("0.01"), Decimal("50000"), 2)},
            reason="test baseline",
            created_ms=now_ms(),
        )
    )
    filled = pending_intent("0x11111111111111111111111111111111")
    still_open = pending_intent("0x22222222222222222222222222222222")
    store.append_intent(filled)
    store.append_intent(still_open)
    adapter = FakeExecutionAdapter(
        open_orders=[
            OpenOrder(
                "BTC",
                "sell",
                Decimal("0.02"),
                Decimal("50100"),
                cloid=still_open.cloid,
                reduce_only=True,
            )
        ]
    )
    adapter.status_by_cloid[filled.cloid] = {"status": "filled"}
    adapter.status_by_cloid[still_open.cloid] = {"status": "open"}
    service = make_testnet_service(base_config, store, adapter)
    result = service.settle_pending_intents()
    assert result["pending_after"] == 1
    assert result["settled"][0]["status"] == "filled"
    assert result["still_open"] == [
        {"intent_id": still_open.intent_id, "cloid": still_open.cloid, "status": "open"}
    ]
    assert service.safe_mode.reason == SafeModeReason.MANUAL_INTERVENTION
    assert "open order mismatch" in service.safe_mode.detail
    assert "side expected buy actual sell" in service.safe_mode.detail
    assert "size expected 0.01 actual 0.02" in service.safe_mode.detail


def test_settle_pending_unknown_status_stays_pending_and_safe(base_config, store):
    intent = pending_intent()
    store.append_intent(intent)
    adapter = FakeExecutionAdapter()
    adapter.status_by_cloid[intent.cloid] = {"status": "unknown"}
    service = make_testnet_service(base_config, store, adapter)
    result = service.settle_pending_intents()
    assert result["pending_after"] == 1
    assert result["ambiguous"] == [{"intent_id": intent.intent_id, "cloid": intent.cloid, "status": "unknown"}]
    assert service.safe_mode.reason.value == "restart_mid_fill"
