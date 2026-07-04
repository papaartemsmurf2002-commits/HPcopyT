from __future__ import annotations

from dataclasses import replace
from decimal import Decimal

from hyperliquid_copytrader.copy_engine import AssetMeta, CopyEngine
from hyperliquid_copytrader.models import IntentAction, Mode, Position


def test_copy_engine_caps_and_generates_deterministic_intent(base_config):
    engine = CopyEngine(base_config.risk, Mode.SHADOW, follower_account="0xf0")
    result = engine.plan(
        source_event_key="source-1",
        source_positions={"BTC": Position("BTC", Decimal("1"), leverage=2)},
        follower_positions={},
        asset_meta={"BTC": AssetMeta("BTC", 5)},
        mids={"BTC": Decimal("50000")},
    )
    assert result.blockers == []
    assert result.desired_state.positions["BTC"].size == Decimal("0.005")
    assert len(result.intents) == 1
    assert result.intents[0].action == IntentAction.OPEN
    again = engine.plan(
        source_event_key="source-1",
        source_positions={"BTC": Position("BTC", Decimal("1"), leverage=2)},
        follower_positions={},
        asset_meta={"BTC": AssetMeta("BTC", 5)},
        mids={"BTC": Decimal("50000")},
    )
    assert result.intents[0].cloid == again.intents[0].cloid


def test_copy_engine_does_not_invent_leverage_when_source_omits_it(base_config):
    engine = CopyEngine(base_config.risk, Mode.SHADOW, follower_account="0xf0")
    result = engine.plan(
        source_event_key="source-no-lev",
        source_positions={"BTC": Position("BTC", Decimal("1"), leverage=None)},
        follower_positions={},
        asset_meta={"BTC": AssetMeta("BTC", 5)},
        mids={"BTC": Decimal("50000")},
    )
    assert result.blockers == []
    assert result.desired_state.positions["BTC"].leverage is None


def test_copy_engine_automatically_scales_to_follower_account_value(base_config):
    engine = CopyEngine(base_config.risk, Mode.TESTNET, follower_account="0xf0")
    result = engine.plan(
        source_event_key="source-balanced",
        source_positions={"BTC": Position("BTC", Decimal("1"), leverage=2)},
        follower_positions={},
        asset_meta={"BTC": AssetMeta("BTC", 5)},
        mids={"BTC": Decimal("50000")},
        source_account_value=Decimal("100000"),
        follower_account_value=Decimal("1000"),
    )

    assert result.blockers == []
    assert result.sizing["mode"] == "balance_scaled"
    assert result.sizing["effective_scale"] == Decimal("0.0010")
    assert result.desired_state.positions["BTC"].size == Decimal("0.00100")


def test_copy_engine_blocks_source_leverage_above_exchange_max(base_config):
    engine = CopyEngine(base_config.risk, Mode.SHADOW, follower_account="0xf0")
    result = engine.plan(
        source_event_key="source-high-lev",
        source_positions={"SOL": Position("SOL", Decimal("10"), leverage=3)},
        follower_positions={},
        asset_meta={"SOL": AssetMeta("SOL", 2, max_leverage=2)},
        mids={"SOL": Decimal("150")},
    )
    assert result.intents == []
    assert result.blockers == ["SOL source leverage 3 exceeds exchange max 2"]


def test_copy_engine_closes_before_opening_opposite_side(base_config):
    engine = CopyEngine(base_config.risk, Mode.PAPER, follower_account="0xf0")
    result = engine.plan(
        source_event_key="source-flip",
        source_positions={"BTC": Position("BTC", Decimal("-1"), leverage=2)},
        follower_positions={"BTC": Position("BTC", Decimal("0.005"))},
        asset_meta={"BTC": AssetMeta("BTC", 5)},
        mids={"BTC": Decimal("50000")},
    )
    assert [intent.action for intent in result.intents] == [IntentAction.CLOSE, IntentAction.OPEN]
    assert result.intents[0].reduce_only is True
    assert result.intents[0].price == Decimal("2500")
    assert result.intents[1].price == Decimal("49875")


def test_copy_engine_does_not_close_when_follower_was_never_open(base_config):
    engine = CopyEngine(base_config.risk, Mode.TESTNET, follower_account="0xf0")

    result = engine.plan(
        source_event_key="source-flat",
        source_positions={},
        follower_positions={},
        asset_meta={"BTC": AssetMeta("BTC", 5)},
        mids={"BTC": Decimal("50000")},
    )

    assert result.blockers == []
    assert result.intents == []
    assert result.desired_state.positions == {}


def test_copy_engine_blocks_unsupported_symbol(base_config):
    engine = CopyEngine(base_config.risk, Mode.SHADOW)
    result = engine.plan(
        source_event_key="source-doge",
        source_positions={"DOGE": Position("DOGE", Decimal("1000"), leverage=1)},
        follower_positions={},
        asset_meta={},
        mids={"DOGE": Decimal("0.1")},
    )
    assert result.blockers == ["DOGE not in allowlist"]


def test_copy_engine_marks_missing_mid_for_follower_delta_as_skipped(base_config):
    engine = CopyEngine(base_config.risk, Mode.TESTNET)
    result = engine.plan(
        source_event_key="source-flat",
        source_positions={},
        follower_positions={"BTC": Position("BTC", Decimal("0.005"))},
        asset_meta={"BTC": AssetMeta("BTC", 5)},
        mids={},
    )
    assert len(result.intents) == 1
    assert result.intents[0].action == IntentAction.NOOP
    assert result.intents[0].reason == "missing mid price"
    assert result.blockers == ["BTC missing positive mid price for follower delta"]


def test_copy_engine_flags_projected_gross_exposure_cap(base_config):
    risk = replace(base_config.risk, max_gross_exposure_usd=Decimal("300"))
    engine = CopyEngine(risk, Mode.SHADOW)
    result = engine.plan(
        source_event_key="source-wide",
        source_positions={
            "BTC": Position("BTC", Decimal("1"), leverage=2),
            "ETH": Position("ETH", Decimal("2"), leverage=2),
        },
        follower_positions={},
        asset_meta={"BTC": AssetMeta("BTC", 5), "ETH": AssetMeta("ETH", 4)},
        mids={"BTC": Decimal("50000"), "ETH": Decimal("3000")},
    )
    assert any("gross exposure" in blocker for blocker in result.blockers)
