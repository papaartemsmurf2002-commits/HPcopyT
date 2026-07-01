from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal
from ipaddress import ip_address
from typing import Protocol

from .config import AppConfig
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

    if config.risk.fixed_multiplier <= 0 and (
        config.risk.equity_ratio is None or config.risk.equity_ratio <= 0
    ):
        blockers.append("fixed multiplier or equity ratio must be positive")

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

    if config.ops.info_timeout_s <= 0:
        blockers.append("info timeout must be positive")

    if config.ops.runtime_lease_ttl_ms <= 0:
        blockers.append("runtime lease TTL must be positive")

    if config.port <= 0 or config.port > 65535:
        blockers.append("GUI port must be between 1 and 65535")

    if config.ops.gui_token and len(config.ops.gui_token) < 16:
        blockers.append("GUI token must be at least 16 characters when configured")

    if not _is_loopback_host(config.host) and not config.ops.gui_token:
        blockers.append("non-loopback GUI host requires HLCT_GUI_TOKEN")

    if config.mode in {Mode.TESTNET, Mode.LIVE}:
        if not _valid_address(config.exchange.follower_account_address):
            blockers.append("follower account address is required for exchange modes")
        elif config.exchange.follower_account_address == config.source_wallet:
            blockers.append("follower account must not be the source wallet")
        if not config.exchange.api_private_key:
            blockers.append("api private key is required for exchange modes")
        elif not _valid_private_key(config.exchange.api_private_key):
            blockers.append("api private key must be a 0x-prefixed 32-byte hex value")
        if config.exchange.api_private_key and config.exchange.api_private_key == "changeme":
            blockers.append("api private key cannot be the example value")
        if config.exchange.vault_address and not _valid_address(config.exchange.vault_address):
            blockers.append("vault address must be a 42-character hex address when configured")
        if config.risk.max_notional_usd < Decimal("10"):
            blockers.append("exchange modes require max notional cap of at least $10")
        if config.risk.max_gross_exposure_usd < Decimal("10"):
            blockers.append("exchange modes require max gross exposure cap of at least $10")

    if config.mode == Mode.TESTNET and not config.exchange.testnet_enable:
        blockers.append("testnet mode requires HLCT_TESTNET_ENABLE=true")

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
        if config.mode in {Mode.TESTNET, Mode.LIVE}:
            blockers.append(
                "HLCT_EQUITY_RATIO is disabled for exchange modes until fresh source/follower "
                "equity snapshot sizing is implemented; use HLCT_FIXED_MULTIPLIER"
            )
        else:
            warnings.append(
                "HLCT_EQUITY_RATIO is treated as an explicit offline scale override; "
                "dynamic source/follower equity sizing is not implemented"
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
