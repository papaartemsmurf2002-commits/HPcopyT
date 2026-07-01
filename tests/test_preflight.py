from __future__ import annotations

from dataclasses import replace
from decimal import Decimal

from hyperliquid_copytrader.config import ExchangeConfig, OpsConfig, load_config
from hyperliquid_copytrader.models import Mode
from hyperliquid_copytrader.preflight import build_preflight_report


PRIVATE_KEY_1 = "0x" + "1" * 64
PRIVATE_KEY_1_ADDRESS = "0x19e7e376e7c213b7e7e7e46cc70a5dd086daff2a"


def test_live_is_blocked_by_default(base_config):
    config = replace(base_config, mode=Mode.LIVE)
    report = build_preflight_report(config)
    assert not report.passed
    assert any("HLCT_LIVE_ENABLE" in blocker for blocker in report.blockers)
    assert any("HLCT_CONFIRM_MAINNET_LIVE" in blocker for blocker in report.blockers)


def test_live_requires_credentials_and_nonzero_caps(base_config):
    risk = replace(
        base_config.risk,
        max_notional_usd=Decimal("0"),
        max_gross_exposure_usd=Decimal("0"),
    )
    config = replace(
        base_config,
        mode=Mode.LIVE,
        risk=risk,
        exchange=ExchangeConfig(live_enable=True, confirm_mainnet_live=True),
    )
    report = build_preflight_report(config)
    assert not report.passed
    assert any("follower account address" in blocker for blocker in report.blockers)
    assert any("max notional" in blocker for blocker in report.blockers)
    assert any("gross exposure" in blocker for blocker in report.blockers)


def test_testnet_requires_gate(base_config):
    config = replace(base_config, mode=Mode.TESTNET)
    report = build_preflight_report(config)
    assert not report.passed
    assert any("HLCT_TESTNET_ENABLE" in blocker for blocker in report.blockers)


def test_non_loopback_gui_host_requires_token(base_config):
    config = replace(base_config, host="0.0.0.0")
    report = build_preflight_report(config)
    assert not report.passed
    assert any("HLCT_GUI_TOKEN" in blocker for blocker in report.blockers)


def test_short_gui_token_is_rejected(base_config):
    config = replace(base_config, ops=OpsConfig(gui_token="short"))
    report = build_preflight_report(config)
    assert not report.passed
    assert any("GUI token" in blocker for blocker in report.blockers)


def test_non_loopback_gui_host_allowed_with_token(base_config):
    config = replace(base_config, host="0.0.0.0", ops=OpsConfig(gui_token="long-enough-token"))
    report = build_preflight_report(config)
    assert report.passed


def test_runtime_lease_ttl_must_be_positive(base_config):
    config = replace(base_config, ops=OpsConfig(runtime_lease_ttl_ms=0))
    report = build_preflight_report(config)
    assert not report.passed
    assert any("runtime lease TTL" in blocker for blocker in report.blockers)


def test_auth_probe_interval_must_be_positive(base_config):
    config = replace(base_config, ops=OpsConfig(auth_probe_interval_ms=0))
    report = build_preflight_report(config)
    assert not report.passed
    assert any("auth probe interval" in blocker for blocker in report.blockers)


def test_exchange_expires_after_window_must_be_positive_and_within_action_timeout(base_config):
    config = replace(base_config, ops=OpsConfig(exchange_expires_after_ms=0))
    report = build_preflight_report(config)
    assert not report.passed
    assert any("expires-after window" in blocker for blocker in report.blockers)

    config = replace(
        base_config,
        ops=OpsConfig(
            exchange_action_timeout_s=Decimal("1"),
            exchange_expires_after_ms=2_000,
        ),
    )
    report = build_preflight_report(config)
    assert not report.passed
    assert any("expires-after window cannot exceed" in blocker for blocker in report.blockers)


def test_dead_man_cancel_window_must_be_valid_for_exchange_modes(base_config):
    config = replace(base_config, ops=OpsConfig(dead_man_cancel_ms=-1))
    report = build_preflight_report(config)
    assert not report.passed
    assert any("dead-man cancel window cannot be negative" in blocker for blocker in report.blockers)

    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key=PRIVATE_KEY_1,
            testnet_enable=True,
        ),
        ops=OpsConfig(dead_man_cancel_ms=5_000),
    )
    report = build_preflight_report(config)
    assert not report.passed
    assert any("dead-man cancel window must be at least 6000ms" in blocker for blocker in report.blockers)


def test_exchange_credentials_must_be_well_formed(base_config):
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="not-a-key",
            vault_address="0x123",
            testnet_enable=True,
        ),
    )
    report = build_preflight_report(config)
    assert not report.passed
    assert any("api private key" in blocker and "32-byte" in blocker for blocker in report.blockers)
    assert any("vault address" in blocker for blocker in report.blockers)


def test_exchange_modes_reject_follower_equal_to_source(base_config):
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address=base_config.source_wallet,
            api_private_key=PRIVATE_KEY_1,
            testnet_enable=True,
        ),
    )
    report = build_preflight_report(config)
    assert not report.passed
    assert "follower account must not be the source wallet" in report.blockers


def test_exchange_modes_reject_api_signer_equal_to_source_wallet(base_config):
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        source_wallet=PRIVATE_KEY_1_ADDRESS,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key=PRIVATE_KEY_1,
            testnet_enable=True,
        ),
    )
    report = build_preflight_report(config)
    assert not report.passed
    assert "api signer wallet must not be the source wallet" in report.blockers


def test_exchange_modes_warn_when_signer_is_follower_main_wallet(base_config):
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address=PRIVATE_KEY_1_ADDRESS,
            api_private_key=PRIVATE_KEY_1,
            testnet_enable=True,
        ),
    )
    report = build_preflight_report(config)
    assert report.passed
    assert any("prefer an approved API wallet" in warning for warning in report.warnings)


def test_exchange_modes_reject_vault_target_mismatch(base_config):
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key=PRIVATE_KEY_1,
            vault_address="0xf111111111111111111111111111111111111111",
            testnet_enable=True,
        ),
    )
    report = build_preflight_report(config)
    assert not report.passed
    assert any(
        "vault address must match follower account address" in blocker
        for blocker in report.blockers
    )


def test_exchange_modes_reject_api_signer_equal_to_vault_target(base_config):
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address=PRIVATE_KEY_1_ADDRESS,
            api_private_key=PRIVATE_KEY_1,
            vault_address=PRIVATE_KEY_1_ADDRESS,
            testnet_enable=True,
        ),
    )
    report = build_preflight_report(config)
    assert not report.passed
    assert any(
        "api signer wallet must not be the configured vault" in blocker
        for blocker in report.blockers
    )


def test_exchange_modes_reject_all_zero_private_key_placeholder(base_config):
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "0" * 64,
            testnet_enable=True,
        ),
    )
    report = build_preflight_report(config)
    assert not report.passed
    assert "api private key cannot be all zeroes" in report.blockers


def test_exchange_modes_reject_unloadable_private_key_scalar(base_config):
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "f" * 64,
            testnet_enable=True,
        ),
    )
    report = build_preflight_report(config)
    assert not report.passed
    assert any("api private key could not be loaded" in blocker for blocker in report.blockers)


def test_gui_port_must_be_valid(base_config):
    config = replace(base_config, port=70000)
    report = build_preflight_report(config)
    assert not report.passed
    assert any("GUI port" in blocker for blocker in report.blockers)


def test_slippage_bps_must_be_in_safe_range(base_config):
    high = replace(base_config, risk=replace(base_config.risk, slippage_bps=Decimal("10000")))
    report = build_preflight_report(high)
    assert not report.passed
    assert any("slippage" in blocker for blocker in report.blockers)

    negative = replace(base_config, risk=replace(base_config.risk, slippage_bps=Decimal("-1")))
    report = build_preflight_report(negative)
    assert not report.passed
    assert any("slippage" in blocker for blocker in report.blockers)


def test_stale_thresholds_must_be_positive(base_config):
    risk = replace(base_config.risk, stale_source_ms=0, stale_follower_ms=0)
    config = replace(base_config, risk=risk)
    report = build_preflight_report(config)
    assert not report.passed
    assert any("stale source" in blocker for blocker in report.blockers)
    assert any("stale follower" in blocker for blocker in report.blockers)


def test_preflight_warns_when_gross_cap_is_below_symbol_cap(base_config):
    risk = replace(
        base_config.risk,
        max_notional_usd=Decimal("250"),
        max_gross_exposure_usd=Decimal("100"),
    )
    config = replace(base_config, risk=risk)
    report = build_preflight_report(config)
    assert report.passed
    assert any("gross exposure" in warning for warning in report.warnings)


def test_equity_ratio_is_warning_only_for_shadow_and_paper(base_config):
    config = replace(base_config, risk=replace(base_config.risk, equity_ratio=Decimal("0.5")))
    report = build_preflight_report(config)
    assert report.passed
    assert any("offline scale override" in warning for warning in report.warnings)

    paper = replace(config, mode=Mode.PAPER)
    report = build_preflight_report(paper)
    assert report.passed
    assert any("offline scale override" in warning for warning in report.warnings)


def test_exchange_modes_block_equity_ratio_until_dynamic_equity_snapshots_exist(base_config):
    risk = replace(base_config.risk, equity_ratio=Decimal("0.5"))
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        risk=risk,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            testnet_enable=True,
        ),
    )
    report = build_preflight_report(config)
    assert not report.passed
    assert any("HLCT_EQUITY_RATIO is disabled" in blocker for blocker in report.blockers)


def test_load_config_records_malformed_env_values_as_preflight_blockers(monkeypatch):
    monkeypatch.setenv("HLCT_MODE", "not-a-mode")
    monkeypatch.setenv("HLCT_MAX_NOTIONAL_USD", "not-a-decimal")
    monkeypatch.setenv("HLCT_PORT", "not-an-int")
    monkeypatch.setenv("HLCT_TESTNET_ENABLE", "definitely")
    config = load_config()
    assert config.mode == Mode.SHADOW
    report = build_preflight_report(config)
    assert not report.passed
    assert "HLCT_MODE must be one of: shadow, paper, testnet, live" in report.blockers
    assert "HLCT_MAX_NOTIONAL_USD must be a decimal value" in report.blockers
    assert "HLCT_PORT must be an integer value" in report.blockers
    assert "HLCT_TESTNET_ENABLE must be a boolean value" in report.blockers
