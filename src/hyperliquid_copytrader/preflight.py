from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal
from ipaddress import ip_address
from typing import Protocol

from .config import MAX_ADDRESS_ANALYSIS_PAGES, MAX_LEADERBOARD_ROWS, AppConfig
from .models import Mode


ADDRESS_RE = re.compile(r"^0x[0-9a-fA-F]{40}$")
PRIVATE_KEY_RE = re.compile(r"^0x[0-9a-fA-F]{64}$")


class AccountPreflightClient(Protocol):
    def account_preflight(self) -> list[str]:
        ...


@dataclass(frozen=True)
class PreflightReport:
    mode: Mode
    passed: bool
    blockers: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def assert_passed(self) -> None:
        if not self.passed:
            raise PreflightError("; ".join(self.blockers))


class PreflightError(RuntimeError):
    pass


def _valid_address(value: str) -> bool:
    return bool(ADDRESS_RE.fullmatch(value or ""))


def _valid_private_key(value: str) -> bool:
    return bool(PRIVATE_KEY_RE.fullmatch(value or ""))


def _zero_private_key(value: str) -> bool:
    return bool(value and value.lower() == "0x" + "0" * 64)


def _same_address(left: str, right: str) -> bool:
    return bool(left and right and left.strip().lower() == right.strip().lower())


def _derive_private_key_address(private_key: str) -> tuple[str | None, str | None]:
    try:
        from eth_account import Account
    except Exception as exc:  # pragma: no cover - dependency/environment path
        return None, f"eth_account is not importable: {exc}"
    try:
        return Account.from_key(private_key).address.lower(), None
    except Exception as exc:
        return None, str(exc)


def _is_loopback_host(host: str) -> bool:
    lowered = (host or "").strip().lower()
    if lowered in {"localhost", "127.0.0.1", "::1"}:
        return True
    try:
        return ip_address(lowered).is_loopback
    except ValueError:
        return False


def build_preflight_report(
    config: AppConfig, client: AccountPreflightClient | None = None
) -> PreflightReport:
    blockers: list[str] = []
    warnings: list[str] = []

    blockers.extend(config.config_errors)

    if not _valid_address(config.source_wallet):
        blockers.append("source wallet must be a 42-character hex address")

    if not config.risk.allowed_symbols:
        blockers.append("at least one allowed symbol is required")

    for index, assignment in enumerate(config.subaccount_assignments):
        label = assignment.slot or f"assignment-{index + 1}"
        if not assignment.slot:
            blockers.append(f"subaccount assignment {index + 1} slot is required")
        if not _valid_address(assignment.subaccount):
            blockers.append(f"subaccount assignment {label} subaccount must be a 42-character hex address")
        if not _valid_address(assignment.source_wallet):
            blockers.append(f"subaccount assignment {label} source wallet must be a 42-character hex address")

    if config.risk.fixed_multiplier <= 0 and (
        config.risk.equity_ratio is None or config.risk.equity_ratio <= 0
    ):
        blockers.append("fixed multiplier or equity ratio must be positive")

    if config.risk.max_balance_scale <= Decimal("0"):
        blockers.append("max balance scale must be positive")

    if config.risk.max_notional_usd <= Decimal("0"):
        blockers.append("max notional cap must be nonzero")

    if config.risk.max_gross_exposure_usd <= Decimal("0"):
        blockers.append("max gross exposure cap must be nonzero")

    if (
        config.risk.max_gross_exposure_usd > Decimal("0")
        and config.risk.max_gross_exposure_usd < config.risk.max_notional_usd
    ):
        warnings.append("max gross exposure cap is below per-symbol max notional cap")

    if config.risk.max_leverage <= 0:
        blockers.append("max leverage must be positive")

    if config.risk.min_order_size < 0:
        blockers.append("min order size cannot be negative")

    if config.risk.slippage_bps < Decimal("0"):
        blockers.append("slippage bps cannot be negative")

    if config.risk.slippage_bps >= Decimal("10000"):
        blockers.append("slippage bps must be below 10000")

    if config.risk.close_slippage_bps < Decimal("0"):
        blockers.append("close slippage bps cannot be negative")

    if config.risk.close_slippage_bps >= Decimal("10000"):
        blockers.append("close slippage bps must be below 10000")

    if config.risk.stale_source_ms <= 0:
        blockers.append("stale source threshold must be positive")

    if config.risk.stale_follower_ms <= 0:
        blockers.append("stale follower threshold must be positive")

    if config.ops.max_new_intents_per_cycle <= 0:
        blockers.append("max new intents per cycle must be positive")

    if config.ops.max_open_intents < 0:
        blockers.append("max open intents cannot be negative")

    if config.ops.max_exchange_actions_per_minute <= 0:
        blockers.append("max exchange actions per minute must be positive")

    if config.ops.circuit_breaker_failure_threshold <= 0:
        blockers.append("circuit breaker failure threshold must be positive")

    if config.ops.circuit_breaker_cooldown_ms < 0:
        blockers.append("circuit breaker cooldown cannot be negative")

    if config.ops.exchange_action_timeout_s <= 0:
        blockers.append("exchange action timeout must be positive")

    if config.ops.exchange_expires_after_ms <= 0:
        blockers.append("exchange expires-after window must be positive")

    exchange_action_timeout_ms = config.ops.exchange_action_timeout_s * Decimal("1000")
    if (
        config.ops.exchange_expires_after_ms > 0
        and config.ops.exchange_action_timeout_s > 0
        and Decimal(config.ops.exchange_expires_after_ms) > exchange_action_timeout_ms
    ):
        blockers.append("exchange expires-after window cannot exceed exchange action timeout")

    if config.ops.dead_man_cancel_ms < 0:
        blockers.append("dead-man cancel window cannot be negative")

    if config.mode in {Mode.TESTNET, Mode.LIVE} and config.ops.dead_man_cancel_ms < 6_000:
        blockers.append("dead-man cancel window must be at least 6000ms in exchange modes")

    if config.ops.auth_probe_interval_ms <= 0:
        blockers.append("auth probe interval must be positive")

    if config.ops.info_timeout_s <= 0:
        blockers.append("info timeout must be positive")

    if config.ops.runtime_lease_ttl_ms <= 0:
        blockers.append("runtime lease TTL must be positive")

    if config.ops.dashboard_security_audit_ttl_ms <= 0:
        blockers.append("dashboard security audit TTL must be positive")

    if config.ops.source_reaction_queue_size <= 0:
        blockers.append("source reaction queue size must be positive")

    if config.ops.source_websocket_idle_timeout_ms <= 0:
        blockers.append("source websocket idle timeout must be positive")

    if config.ops.source_websocket_idle_timeout_ms >= 60_000:
        blockers.append("source websocket idle timeout must be below Hyperliquid's 60s heartbeat window")

    if config.ops.source_websocket_heartbeat_timeout_ms <= 0:
        blockers.append("source websocket heartbeat timeout must be positive")

    if config.ops.connection_siren_after_ms <= 0:
        blockers.append("connection siren threshold must be positive")

    if config.ops.source_websocket_reconnect_attempts < 0:
        blockers.append("source websocket reconnect attempts cannot be negative")

    if config.ops.source_websocket_reconnect_backoff_ms < 0:
        blockers.append("source websocket reconnect backoff cannot be negative")

    if config.ops.source_fill_backfill_lookback_ms < 0:
        blockers.append("source fill backfill lookback cannot be negative")

    if config.ops.source_fill_backfill_overlap_ms < 0:
        blockers.append("source fill backfill overlap cannot be negative")

    if config.ops.source_fill_backfill_max_pages <= 0:
        blockers.append("source fill backfill max pages must be positive")

    if config.leaderboard.enabled:
        if not config.leaderboard.url.startswith(("https://", "http://")):
            blockers.append("leaderboard URL must be an HTTP(S) URL")
        if config.leaderboard.cache_ttl_ms <= 0:
            blockers.append("leaderboard cache TTL must be positive")
        if config.leaderboard.timeout_s <= 0:
            blockers.append("leaderboard timeout must be positive")
        if config.leaderboard.min_volume_usd < Decimal("0"):
            blockers.append("leaderboard minimum volume cannot be negative")
        if config.leaderboard.limit <= 0:
            blockers.append("leaderboard limit must be positive")
        if config.leaderboard.limit > MAX_LEADERBOARD_ROWS:
            blockers.append(f"leaderboard limit cannot exceed {MAX_LEADERBOARD_ROWS}")

    if config.address_analytics.enabled:
        if not config.address_analytics.url.startswith(("https://", "http://")):
            blockers.append("address analytics URL must be an HTTP(S) URL")
        if config.address_analytics.cache_ttl_ms <= 0:
            blockers.append("address analytics cache TTL must be positive")
        if config.address_analytics.timeout_s <= 0:
            blockers.append("address analytics timeout must be positive")
        if config.address_analytics.window_days <= 0:
            blockers.append("address analytics window days must be positive")
        if config.address_analytics.max_pages <= 0:
            blockers.append("address analytics max pages must be positive")
        if config.address_analytics.max_pages > MAX_ADDRESS_ANALYSIS_PAGES:
            blockers.append(
                f"address analytics max pages cannot exceed {MAX_ADDRESS_ANALYSIS_PAGES}"
            )

    if config.port <= 0 or config.port > 65535:
        blockers.append("GUI port must be between 1 and 65535")

    if config.ops.gui_token and len(config.ops.gui_token) < 16:
        blockers.append("GUI token must be at least 16 characters when configured")

    if not _is_loopback_host(config.host) and not config.ops.gui_token:
        blockers.append("non-loopback GUI host requires HLCT_GUI_TOKEN")

    if config.mode in {Mode.TESTNET, Mode.LIVE}:
        follower_address_valid = _valid_address(config.exchange.follower_account_address)
        api_wallet_address_valid = _valid_address(config.exchange.api_wallet_address)
        source_address_valid = _valid_address(config.source_wallet)
        vault_address_valid = _valid_address(config.exchange.vault_address)
        if not _valid_address(config.exchange.follower_account_address):
            blockers.append("follower account address is required for exchange modes")
        elif _same_address(config.exchange.follower_account_address, config.source_wallet):
            blockers.append("follower account must not be the source wallet")
        if config.exchange.api_wallet_address:
            if not api_wallet_address_valid:
                blockers.append("api wallet address must be a 42-character hex address when configured")
            elif source_address_valid and _same_address(
                config.exchange.api_wallet_address, config.source_wallet
            ):
                blockers.append("api wallet address must not be the source wallet")
        if not config.exchange.api_private_key:
            blockers.append("api private key is required for exchange modes")
        elif not _valid_private_key(config.exchange.api_private_key):
            blockers.append("api private key must be a 0x-prefixed 32-byte hex value")
        elif _zero_private_key(config.exchange.api_private_key):
            blockers.append("api private key cannot be all zeroes")
        else:
            signer_address, signer_error = _derive_private_key_address(
                config.exchange.api_private_key
            )
            if signer_error:
                blockers.append(f"api private key could not be loaded: {signer_error}")
            elif api_wallet_address_valid and not _same_address(
                signer_address or "", config.exchange.api_wallet_address
            ):
                blockers.append("api private key does not match HLCT_API_WALLET_ADDRESS")
            elif source_address_valid and _same_address(signer_address or "", config.source_wallet):
                blockers.append("api signer wallet must not be the source wallet")
            elif vault_address_valid and _same_address(
                signer_address or "", config.exchange.vault_address
            ):
                blockers.append(
                    "api signer wallet must not be the configured vault/subaccount address"
                )
            elif follower_address_valid and _same_address(
                signer_address or "", config.exchange.follower_account_address
            ):
                warnings.append(
                    "api signer address equals follower account; prefer an approved API wallet "
                    "over the main wallet private key"
                )
        if config.exchange.api_private_key and config.exchange.api_private_key == "changeme":
            blockers.append("api private key cannot be the example value")
        if config.exchange.vault_address:
            if not vault_address_valid:
                blockers.append("vault address must be a 42-character hex address when configured")
            elif source_address_valid and _same_address(
                config.exchange.vault_address, config.source_wallet
            ):
                blockers.append("vault address must not be the source wallet")
            elif follower_address_valid and not _same_address(
                config.exchange.vault_address,
                config.exchange.follower_account_address,
            ):
                blockers.append(
                    "vault address must match follower account address so signed actions and "
                    "reconcile query the same account"
                )
        if config.risk.max_notional_usd < Decimal("10"):
            blockers.append("exchange modes require max notional cap of at least $10")
        if config.risk.max_gross_exposure_usd < Decimal("10"):
            blockers.append("exchange modes require max gross exposure cap of at least $10")

    if config.mode == Mode.LIVE:
        if not config.exchange.live_enable:
            blockers.append("live mode requires HLCT_LIVE_ENABLE=true")
        if not config.exchange.confirm_mainnet_live:
            blockers.append("live mode requires HLCT_CONFIRM_MAINNET_LIVE=true")
        if config.risk.max_notional_usd <= Decimal("0"):
            blockers.append("live mode requires nonzero max notional cap")

    if config.mode in {Mode.SHADOW, Mode.PAPER} and config.exchange.api_private_key:
        warnings.append("api key is configured but this mode will not send exchange actions")

    if config.risk.equity_ratio is not None:
        warnings.append(
            "HLCT_EQUITY_RATIO is an explicit scale override and disables automatic "
            "source/follower accountValue balance sizing"
        )

    if client is not None and config.mode in {Mode.TESTNET, Mode.LIVE}:
        try:
            client_blockers = client.account_preflight()
        except Exception as exc:  # pragma: no cover - defensive runtime path
            blockers.append(f"exchange account preflight failed: {exc}")
        else:
            blockers.extend(client_blockers)

    return PreflightReport(
        mode=config.mode,
        passed=not blockers,
        blockers=blockers,
        warnings=warnings,
    )
