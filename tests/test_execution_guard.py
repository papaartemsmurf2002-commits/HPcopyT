from __future__ import annotations

from dataclasses import replace
from decimal import Decimal

from hyperliquid_copytrader.copy_engine import AssetMeta
from hyperliquid_copytrader.guard import ExecutionGuard
from hyperliquid_copytrader.models import (
    FollowerIntent,
    IntentAction,
    IntentStatus,
    Mode,
    Position,
    SafeModeReason,
    now_ms,
)


def make_intent(
    *,
    cloid: str = "0x11111111111111111111111111111111",
    coin: str = "BTC",
    side: str = "buy",
    size: Decimal = Decimal("0.01"),
    price: Decimal = Decimal("50125"),
    reduce_only: bool = False,
) -> FollowerIntent:
    return FollowerIntent(
        intent_id="intent-" + cloid[-4:],
        cloid=cloid,
        action=IntentAction.OPEN,
        coin=coin,
        side=side,
        size=size,
        price=price,
        reduce_only=reduce_only,
        mode=Mode.TESTNET,
        source_event_key="source",
        reason="test",
        created_ms=now_ms(),
    )


def make_guard(
    base_config,
    store,
    *,
    risk=None,
    asset_meta=None,
    mids=None,
    **ops_overrides,
) -> ExecutionGuard:
    ops = replace(base_config.ops, **ops_overrides)
    return ExecutionGuard(
        risk=risk or base_config.risk,
        ops=ops,
        store=store,
        asset_meta=asset_meta or {"BTC": AssetMeta("BTC", 5)},
        mids=mids or {"BTC": Decimal("50000")},
    )


def test_kill_switch_blocks_cycle(base_config, store, tmp_path):
    kill = tmp_path / "KILL_SWITCH"
    kill.write_text("stop", encoding="utf-8")
    guard = make_guard(base_config, store, kill_switch_path=kill)
    decision = guard.check_cycle([make_intent()])
    assert not decision.ok
    assert decision.reason == SafeModeReason.OPERATOR_KILL_SWITCH


def test_max_new_intents_blocks_cycle(base_config, store):
    guard = make_guard(base_config, store, max_new_intents_per_cycle=1)
    decision = guard.check_cycle(
        [
            make_intent(cloid="0x11111111111111111111111111111111"),
            make_intent(cloid="0x22222222222222222222222222222222"),
        ]
    )
    assert not decision.ok
    assert decision.reason == SafeModeReason.RISK_LIMIT


def test_guard_rejects_slippage_and_notional_violations(base_config, store):
    guard = make_guard(base_config, store)
    too_aggressive = make_intent(price=Decimal("51000"))
    decision = guard.check_intent(too_aggressive, projected_positions={})
    assert not decision.ok
    assert decision.reason == SafeModeReason.RISK_LIMIT

    too_large = make_intent(size=Decimal("1"), price=Decimal("50125"))
    decision = guard.check_intent(too_large, projected_positions={})
    assert not decision.ok
    assert decision.reason == SafeModeReason.RISK_LIMIT


def test_guard_uses_wider_slippage_for_reduce_only_closes(base_config, store):
    guard = make_guard(base_config, store)
    close_intent = replace(
        make_intent(
            side="buy",
            size=Decimal("0.005"),
            price=Decimal("90000"),
            reduce_only=True,
        ),
        action=IntentAction.REDUCE,
    )

    decision = guard.check_intent(
        close_intent,
        projected_positions={"BTC": Position("BTC", Decimal("-0.01"))},
    )

    assert decision.ok


def test_guard_rejects_reduce_only_that_increases_exposure(base_config, store):
    guard = make_guard(base_config, store)
    intent = make_intent(side="buy", reduce_only=True)
    decision = guard.check_intent(
        intent,
        projected_positions={"BTC": Position("BTC", Decimal("0.01"))},
    )
    assert not decision.ok
    assert decision.reason == SafeModeReason.RISK_LIMIT


def test_guard_rejects_projected_portfolio_gross_cap(base_config, store):
    risk = replace(base_config.risk, max_gross_exposure_usd=Decimal("300"))
    guard = make_guard(
        base_config,
        store,
        risk=risk,
        asset_meta={"BTC": AssetMeta("BTC", 5), "ETH": AssetMeta("ETH", 4)},
        mids={"BTC": Decimal("50000"), "ETH": Decimal("3000")},
    )
    intent = make_intent(
        cloid="0x33333333333333333333333333333333",
        coin="ETH",
        size=Decimal("0.03"),
        price=Decimal("3007.5"),
    )
    decision = guard.check_intent(
        intent,
        projected_positions={"BTC": Position("BTC", Decimal("0.005"))},
    )
    assert not decision.ok
    assert decision.reason == SafeModeReason.RISK_LIMIT
    assert "gross exposure" in decision.detail


def test_guard_rejects_skipped_noop_from_missing_market_data(base_config, store):
    guard = make_guard(base_config, store)
    missing_mid = replace(
        make_intent(),
        action=IntentAction.NOOP,
        side="none",
        size=Decimal("0"),
        price=None,
        status=IntentStatus.SKIPPED,
        reason="missing mid price",
    )
    decision = guard.check_intent(missing_mid, projected_positions={})
    assert not decision.ok
    assert decision.reason == SafeModeReason.STALE_SOURCE

    missing_metadata = replace(missing_mid, reason="missing metadata")
    decision = guard.check_intent(missing_metadata, projected_positions={})
    assert not decision.ok
    assert decision.reason == SafeModeReason.UNSUPPORTED_SYMBOL


def test_guard_skips_cloid_with_execution_evidence(base_config, store):
    guard = make_guard(base_config, store)
    intent = make_intent()
    store.append_intent(intent)
    from hyperliquid_copytrader.models import ExecutionReport, IntentStatus

    store.append_execution_report(
        ExecutionReport(
            report_id="report-1",
            intent_id=intent.intent_id,
            cloid=intent.cloid,
            status=IntentStatus.FILLED,
            exchange_status="filled",
            exchange_ts_ms=now_ms(),
        )
    )
    decision = guard.check_intent(intent, projected_positions={})
    assert not decision.ok
    assert decision.reason == SafeModeReason.DUPLICATE_INTENT
    assert decision.terminal_skip
