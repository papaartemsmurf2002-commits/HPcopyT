from __future__ import annotations

from dataclasses import replace
from decimal import Decimal

from hyperliquid_copytrader.config import (
    AddressAnalyticsConfig,
    ExchangeConfig,
    LeaderboardConfig,
    OpsConfig,
    SubaccountAssignment,
    load_config,
)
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


def test_testnet_does_not_require_enable_flag(base_config):
    config = replace(base_config, mode=Mode.TESTNET)
    report = build_preflight_report(config)
    assert not report.passed
    assert not any("HLCT_TESTNET_ENABLE" in blocker for blocker in report.blockers)
    assert any("follower account address" in blocker for blocker in report.blockers)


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


def test_dashboard_security_audit_ttl_must_be_positive(base_config):
    config = replace(base_config, ops=OpsConfig(dashboard_security_audit_ttl_ms=0))
    report = build_preflight_report(config)
    assert not report.passed
    assert any("dashboard security audit TTL" in blocker for blocker in report.blockers)


def test_source_fill_backfill_config_must_be_valid(base_config):
    config = replace(
        base_config,
        ops=OpsConfig(
            source_websocket_idle_timeout_ms=0,
            source_websocket_heartbeat_timeout_ms=0,
            source_websocket_reconnect_attempts=-1,
            source_websocket_reconnect_backoff_ms=-1,
            source_fill_backfill_lookback_ms=-1,
            source_fill_backfill_overlap_ms=-1,
            source_fill_backfill_max_pages=0,
        ),
    )
    report = build_preflight_report(config)
    assert not report.passed
    assert any("websocket idle timeout" in blocker for blocker in report.blockers)
    assert any("websocket heartbeat timeout" in blocker for blocker in report.blockers)
    assert any("websocket reconnect attempts" in blocker for blocker in report.blockers)
    assert any("websocket reconnect backoff" in blocker for blocker in report.blockers)
    assert any("backfill lookback" in blocker for blocker in report.blockers)
    assert any("backfill overlap" in blocker for blocker in report.blockers)
    assert any("backfill max pages" in blocker for blocker in report.blockers)


def test_source_websocket_idle_timeout_must_be_inside_hyperliquid_window(base_config):
    config = replace(base_config, ops=OpsConfig(source_websocket_idle_timeout_ms=60_000))
    report = build_preflight_report(config)
    assert not report.passed
    assert any("60s heartbeat window" in blocker for blocker in report.blockers)


def test_leaderboard_config_must_be_valid(base_config):
    config = replace(
        base_config,
        leaderboard=LeaderboardConfig(
            url="file:///tmp/leaderboard.json",
            cache_ttl_ms=0,
            timeout_s=Decimal("0"),
            min_volume_usd=Decimal("-1"),
            limit=0,
        ),
    )
    report = build_preflight_report(config)
    assert not report.passed
    assert any("leaderboard URL" in blocker for blocker in report.blockers)
    assert any("leaderboard cache TTL" in blocker for blocker in report.blockers)
    assert any("leaderboard timeout" in blocker for blocker in report.blockers)
    assert any("leaderboard minimum volume" in blocker for blocker in report.blockers)
    assert any("leaderboard limit" in blocker for blocker in report.blockers)

    too_many = replace(base_config, leaderboard=LeaderboardConfig(limit=21))
    report = build_preflight_report(too_many)
    assert not report.passed
    assert "leaderboard limit cannot exceed 20" in report.blockers


def test_address_analytics_config_must_be_valid(base_config):
    config = replace(
        base_config,
        address_analytics=AddressAnalyticsConfig(
            url="file:///tmp/info.json",
            cache_ttl_ms=0,
            timeout_s=Decimal("0"),
            window_days=0,
            max_pages=0,
        ),
    )
    report = build_preflight_report(config)
    assert not report.passed
    assert any("address analytics URL" in blocker for blocker in report.blockers)
    assert any("address analytics cache TTL" in blocker for blocker in report.blockers)
    assert any("address analytics timeout" in blocker for blocker in report.blockers)
    assert any("address analytics window days" in blocker for blocker in report.blockers)
    assert any("address analytics max pages" in blocker for blocker in report.blockers)

    too_many = replace(base_config, address_analytics=AddressAnalyticsConfig(max_pages=31))
    report = build_preflight_report(too_many)
    assert not report.passed
    assert "address analytics max pages cannot exceed 30" in report.blockers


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


def test_exchange_modes_accept_expected_api_wallet_address(base_config):
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_wallet_address=PRIVATE_KEY_1_ADDRESS,
            api_private_key=PRIVATE_KEY_1,
            testnet_enable=True,
        ),
    )
    report = build_preflight_report(config)
    assert report.passed


def test_exchange_modes_reject_api_private_key_that_does_not_match_expected_wallet(base_config):
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_wallet_address="0xf111111111111111111111111111111111111111",
            api_private_key=PRIVATE_KEY_1,
            testnet_enable=True,
        ),
    )
    report = build_preflight_report(config)
    assert not report.passed
    assert "api private key does not match HLCT_API_WALLET_ADDRESS" in report.blockers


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

    high_close = replace(base_config, risk=replace(base_config.risk, close_slippage_bps=Decimal("10000")))
    report = build_preflight_report(high_close)
    assert not report.passed
    assert any("close slippage" in blocker for blocker in report.blockers)

    negative_close = replace(base_config, risk=replace(base_config.risk, close_slippage_bps=Decimal("-1")))
    report = build_preflight_report(negative_close)
    assert not report.passed
    assert any("close slippage" in blocker for blocker in report.blockers)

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


def test_subaccount_assignments_require_valid_addresses(base_config):
    config = replace(
        base_config,
        subaccount_assignments=(
            SubaccountAssignment(
                slot="btc-copy",
                subaccount="not-address",
                source_wallet="0x1111111111111111111111111111111111111111",
            ),
        ),
    )

    report = build_preflight_report(config)

    assert not report.passed
    assert any("btc-copy subaccount" in blocker for blocker in report.blockers)


def test_equity_ratio_is_warning_only_for_shadow_and_paper(base_config):
    config = replace(base_config, risk=replace(base_config.risk, equity_ratio=Decimal("0.5")))
    report = build_preflight_report(config)
    assert report.passed
    assert any("explicit scale override" in warning for warning in report.warnings)

    paper = replace(config, mode=Mode.PAPER)
    report = build_preflight_report(paper)
    assert report.passed
    assert any("explicit scale override" in warning for warning in report.warnings)


def test_exchange_modes_allow_equity_ratio_as_explicit_balance_sizing_override(base_config):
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
    assert report.passed
    assert any("accountValue balance sizing" in warning for warning in report.warnings)


def test_load_config_records_malformed_env_values_as_preflight_blockers(monkeypatch):
    monkeypatch.setenv("HLCT_MODE", "not-a-mode")
    monkeypatch.setenv("HLCT_MAX_NOTIONAL_USD", "not-a-decimal")
    monkeypatch.setenv("HLCT_PORT", "not-an-int")
    monkeypatch.setenv("HLCT_TESTNET_ENABLE", "definitely")
    monkeypatch.setenv("HLCT_DASHBOARD_SECURITY_AUDIT_TTL_MS", "not-an-int")
    monkeypatch.setenv("HLCT_SOURCE_REACTION_QUEUE_SIZE", "not-an-int")
    monkeypatch.setenv("HLCT_SOURCE_WEBSOCKET_IDLE_TIMEOUT_MS", "not-an-int")
    monkeypatch.setenv("HLCT_SOURCE_WEBSOCKET_HEARTBEAT_TIMEOUT_MS", "not-an-int")
    monkeypatch.setenv("HLCT_SOURCE_WEBSOCKET_RECONNECT_ATTEMPTS", "not-an-int")
    monkeypatch.setenv("HLCT_SOURCE_WEBSOCKET_RECONNECT_BACKOFF_MS", "not-an-int")
    monkeypatch.setenv("HLCT_SOURCE_FILL_BACKFILL_LOOKBACK_MS", "not-an-int")
    monkeypatch.setenv("HLCT_SOURCE_FILL_BACKFILL_OVERLAP_MS", "not-an-int")
    monkeypatch.setenv("HLCT_SOURCE_FILL_BACKFILL_MAX_PAGES", "not-an-int")
    config = load_config()
    assert config.mode == Mode.SHADOW
    report = build_preflight_report(config)
    assert not report.passed
    assert "HLCT_MODE must be one of: shadow, paper, testnet, live" in report.blockers
    assert "HLCT_MAX_NOTIONAL_USD must be a decimal value" in report.blockers
    assert "HLCT_PORT must be an integer value" in report.blockers
    assert "HLCT_DASHBOARD_SECURITY_AUDIT_TTL_MS must be an integer value" in report.blockers
    assert "HLCT_SOURCE_REACTION_QUEUE_SIZE must be an integer value" in report.blockers
    assert "HLCT_SOURCE_WEBSOCKET_IDLE_TIMEOUT_MS must be an integer value" in report.blockers
    assert "HLCT_SOURCE_WEBSOCKET_HEARTBEAT_TIMEOUT_MS must be an integer value" in report.blockers
    assert "HLCT_SOURCE_WEBSOCKET_RECONNECT_ATTEMPTS must be an integer value" in report.blockers
    assert "HLCT_SOURCE_WEBSOCKET_RECONNECT_BACKOFF_MS must be an integer value" in report.blockers
    assert "HLCT_SOURCE_FILL_BACKFILL_LOOKBACK_MS must be an integer value" in report.blockers
    assert "HLCT_SOURCE_FILL_BACKFILL_OVERLAP_MS must be an integer value" in report.blockers
    assert "HLCT_SOURCE_FILL_BACKFILL_MAX_PAGES must be an integer value" in report.blockers
    assert not any("HLCT_TESTNET_ENABLE" in blocker for blocker in report.blockers)


def test_load_config_parses_subaccount_assignment_json(monkeypatch):
    monkeypatch.setenv(
        "HLCT_SUBACCOUNT_ASSIGNMENTS_JSON",
        (
            '[{"slot":"btc-copy","subaccount":"0xf000000000000000000000000000000000000000",'
            '"source_wallet":"0x1111111111111111111111111111111111111111",'
            '"mode":"testnet","enabled":true,"note":"manual BTC source"}]'
        ),
    )

    config = load_config()

    assert config.subaccount_assignments[0].slot == "btc-copy"
    assert config.subaccount_assignments[0].subaccount == "0xf000000000000000000000000000000000000000"
    assert config.subaccount_assignments[0].source_wallet == "0x1111111111111111111111111111111111111111"
    assert config.subaccount_assignments[0].enabled is True
    assert build_preflight_report(config).passed


def test_malformed_subaccount_assignment_json_is_preflight_blocker(monkeypatch):
    monkeypatch.setenv("HLCT_SUBACCOUNT_ASSIGNMENTS_JSON", "{not json")

    config = load_config()
    report = build_preflight_report(config)

    assert not report.passed
    assert any("HLCT_SUBACCOUNT_ASSIGNMENTS_JSON must be valid JSON" in blocker for blocker in report.blockers)


def test_load_config_reads_api_private_key_from_file(monkeypatch, tmp_path):
    key_file = tmp_path / "api-key.txt"
    key_file.write_text(PRIVATE_KEY_1 + "\n", encoding="utf-8")
    monkeypatch.delenv("HLCT_API_PRIVATE_KEY", raising=False)
    monkeypatch.setenv("HLCT_API_PRIVATE_KEY_FILE", str(key_file))

    config = load_config()

    assert config.exchange.api_private_key == PRIVATE_KEY_1
    assert config.exchange.api_private_key_file == str(key_file)
    assert config.config_errors == ()


def test_direct_api_private_key_takes_precedence_over_file(monkeypatch, tmp_path):
    key_file = tmp_path / "api-key.txt"
    key_file.write_text("not-a-key", encoding="utf-8")
    monkeypatch.setenv("HLCT_API_PRIVATE_KEY", PRIVATE_KEY_1)
    monkeypatch.setenv("HLCT_API_PRIVATE_KEY_FILE", str(key_file))

    config = load_config()

    assert config.exchange.api_private_key == PRIVATE_KEY_1
    assert config.exchange.api_private_key_file == str(key_file)
    assert config.config_errors == ()


def test_missing_api_private_key_file_is_preflight_blocker(monkeypatch, tmp_path):
    monkeypatch.delenv("HLCT_API_PRIVATE_KEY", raising=False)
    monkeypatch.setenv("HLCT_API_PRIVATE_KEY_FILE", str(tmp_path / "missing.txt"))

    config = load_config()
    report = build_preflight_report(config)

    assert not report.passed
    assert any("HLCT_API_PRIVATE_KEY_FILE could not be read" in blocker for blocker in report.blockers)
