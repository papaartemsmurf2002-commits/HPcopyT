from __future__ import annotations

import os
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from .models import Mode, SOURCE_WALLET


MAINNET_REST = "https://api.hyperliquid.xyz"
TESTNET_REST = "https://api.hyperliquid-testnet.xyz"
MAINNET_WS = "wss://api.hyperliquid.xyz/ws"
TESTNET_WS = "wss://api.hyperliquid-testnet.xyz/ws"


CONFIG_SCHEMA: dict[str, Any] = {
    "mode": [m.value for m in Mode],
    "source_wallet": "42-character hex account address to observe",
    "allowed_symbols": "comma-separated symbols that may be copied",
    "fixed_multiplier": "Decimal multiplier applied to source exposure",
    "equity_ratio": "offline/paper explicit scale override; blocked in exchange modes",
    "max_notional_usd": "nonzero Decimal cap required for testnet/live",
    "max_gross_exposure_usd": "nonzero Decimal cap across all projected follower positions",
    "max_leverage": "integer leverage cap required for testnet/live",
    "min_order_size": "Decimal size threshold below which intents are skipped",
    "slippage_bps": "aggressive IOC price padding in basis points",
    "stale_source_ms": "source data age after which new risk is paused",
    "stale_follower_ms": "follower data age after which new risk is paused",
    "rapid_flip_ms": "window used to pause on rapid source long/short flips",
    "kill_switch_path": "local file path that blocks all risk when present",
    "max_new_intents_per_cycle": "maximum non-NOOP intents allowed per run loop",
    "max_open_intents": "maximum persisted pending/sent/acked intents before restart guard pauses",
    "max_exchange_actions_per_minute": "local exchange action burst limiter",
    "circuit_breaker_failure_threshold": "consecutive exchange failures before pause",
    "circuit_breaker_cooldown_ms": "minimum pause window after circuit breaker opens",
    "exchange_action_timeout_s": "maximum acceptable exchange action latency",
    "exchange_expires_after_ms": "signed exchange-action deadline window in milliseconds",
    "dead_man_cancel_ms": "future scheduleCancel deadline before exchange order placement",
    "auth_probe_interval_ms": "minimum interval between signed exchange no-op auth probes",
    "info_timeout_s": "HTTP timeout for info endpoint calls",
    "gui_token": "optional operator token required for GUI control POSTs",
    "runtime_lease_ttl_ms": "SQLite lease TTL used to block concurrent exchange actors",
}


@dataclass(frozen=True)
class RiskConfig:
    allowed_symbols: tuple[str, ...] = ("BTC", "ETH", "SOL")
    fixed_multiplier: Decimal = Decimal("0.10")
    equity_ratio: Decimal | None = None
    max_notional_usd: Decimal = Decimal("250")
    max_gross_exposure_usd: Decimal = Decimal("1000")
    max_leverage: int = 3
    min_order_size: Decimal = Decimal("0.0001")
    slippage_bps: Decimal = Decimal("25")
    stale_source_ms: int = 10_000
    stale_follower_ms: int = 10_000
    rapid_flip_ms: int = 1_500


@dataclass(frozen=True)
class ExchangeConfig:
    follower_account_address: str = ""
    api_private_key: str = ""
    vault_address: str = ""
    testnet_enable: bool = False
    live_enable: bool = False
    confirm_mainnet_live: bool = False


@dataclass(frozen=True)
class OpsConfig:
    kill_switch_path: Path = Path("data/KILL_SWITCH")
    max_new_intents_per_cycle: int = 10
    max_open_intents: int = 20
    max_exchange_actions_per_minute: int = 30
    circuit_breaker_failure_threshold: int = 3
    circuit_breaker_cooldown_ms: int = 60_000
    exchange_action_timeout_s: Decimal = Decimal("15")
    exchange_expires_after_ms: int = 10_000
    dead_man_cancel_ms: int = 30_000
    auth_probe_interval_ms: int = 600_000
    info_timeout_s: Decimal = Decimal("10")
    gui_token: str = ""
    runtime_lease_ttl_ms: int = 30_000


@dataclass(frozen=True)
class AppConfig:
    mode: Mode = Mode.SHADOW
    source_wallet: str = SOURCE_WALLET
    db_path: Path = Path("data/copytrader.sqlite3")
    host: str = "127.0.0.1"
    port: int = 8080
    risk: RiskConfig = field(default_factory=RiskConfig)
    exchange: ExchangeConfig = field(default_factory=ExchangeConfig)
    ops: OpsConfig = field(default_factory=OpsConfig)
    config_errors: tuple[str, ...] = ()

    @property
    def rest_url(self) -> str:
        return TESTNET_REST if self.mode == Mode.TESTNET else MAINNET_REST

    @property
    def ws_url(self) -> str:
        return TESTNET_WS if self.mode == Mode.TESTNET else MAINNET_WS


def _bool_env(name: str, default: bool = False, errors: list[str] | None = None) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    normalized = raw.strip().lower()
    if normalized in {"1", "true", "yes", "y", "on"}:
        return True
    if normalized in {"0", "false", "no", "n", "off"}:
        return False
    if errors is not None:
        errors.append(f"{name} must be a boolean value")
    return default


def _decimal_env(
    name: str,
    default: Decimal | None = None,
    errors: list[str] | None = None,
) -> Decimal | None:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return Decimal(raw.strip())
    except (InvalidOperation, ValueError):
        if errors is not None:
            errors.append(f"{name} must be a decimal value")
        return default


def _int_env(name: str, default: int, errors: list[str] | None = None) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw.strip())
    except ValueError:
        if errors is not None:
            errors.append(f"{name} must be an integer value")
        return default


def _symbols_env(name: str, default: tuple[str, ...]) -> tuple[str, ...]:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return tuple(part.strip().upper() for part in raw.split(",") if part.strip())


def load_config(mode_override: str | None = None) -> AppConfig:
    errors: list[str] = []
    mode_raw = mode_override or os.getenv("HLCT_MODE", Mode.SHADOW.value)
    try:
        mode = Mode(mode_raw.lower())
    except ValueError:
        errors.append(f"HLCT_MODE must be one of: {', '.join(m.value for m in Mode)}")
        mode = Mode.SHADOW
    risk = RiskConfig(
        allowed_symbols=_symbols_env("HLCT_ALLOWED_SYMBOLS", ("BTC", "ETH", "SOL")),
        fixed_multiplier=_decimal_env("HLCT_FIXED_MULTIPLIER", Decimal("0.10"), errors) or Decimal("0"),
        equity_ratio=_decimal_env("HLCT_EQUITY_RATIO", None, errors),
        max_notional_usd=_decimal_env("HLCT_MAX_NOTIONAL_USD", Decimal("250"), errors) or Decimal("0"),
        max_gross_exposure_usd=_decimal_env("HLCT_MAX_GROSS_EXPOSURE_USD", Decimal("1000"), errors)
        or Decimal("0"),
        max_leverage=_int_env("HLCT_MAX_LEVERAGE", 3, errors),
        min_order_size=_decimal_env("HLCT_MIN_ORDER_SIZE", Decimal("0.0001"), errors) or Decimal("0"),
        slippage_bps=_decimal_env("HLCT_SLIPPAGE_BPS", Decimal("25"), errors) or Decimal("0"),
        stale_source_ms=_int_env("HLCT_STALE_SOURCE_MS", 10_000, errors),
        stale_follower_ms=_int_env("HLCT_STALE_FOLLOWER_MS", 10_000, errors),
        rapid_flip_ms=_int_env("HLCT_RAPID_FLIP_MS", 1_500, errors),
    )
    exchange = ExchangeConfig(
        follower_account_address=os.getenv("HLCT_FOLLOWER_ACCOUNT_ADDRESS", "").strip().lower(),
        api_private_key=os.getenv("HLCT_API_PRIVATE_KEY", "").strip(),
        vault_address=os.getenv("HLCT_VAULT_ADDRESS", "").strip().lower(),
        testnet_enable=_bool_env("HLCT_TESTNET_ENABLE", False, errors),
        live_enable=_bool_env("HLCT_LIVE_ENABLE", False, errors),
        confirm_mainnet_live=_bool_env("HLCT_CONFIRM_MAINNET_LIVE", False, errors),
    )
    ops = OpsConfig(
        kill_switch_path=Path(os.getenv("HLCT_KILL_SWITCH_PATH", "data/KILL_SWITCH")),
        max_new_intents_per_cycle=_int_env("HLCT_MAX_NEW_INTENTS_PER_CYCLE", 10, errors),
        max_open_intents=_int_env("HLCT_MAX_OPEN_INTENTS", 20, errors),
        max_exchange_actions_per_minute=_int_env("HLCT_MAX_EXCHANGE_ACTIONS_PER_MINUTE", 30, errors),
        circuit_breaker_failure_threshold=_int_env("HLCT_CIRCUIT_BREAKER_FAILURE_THRESHOLD", 3, errors),
        circuit_breaker_cooldown_ms=_int_env("HLCT_CIRCUIT_BREAKER_COOLDOWN_MS", 60_000, errors),
        exchange_action_timeout_s=_decimal_env("HLCT_EXCHANGE_ACTION_TIMEOUT_S", Decimal("15"), errors) or Decimal("0"),
        exchange_expires_after_ms=_int_env("HLCT_EXCHANGE_EXPIRES_AFTER_MS", 10_000, errors),
        dead_man_cancel_ms=_int_env("HLCT_DEAD_MAN_CANCEL_MS", 30_000, errors),
        auth_probe_interval_ms=_int_env("HLCT_AUTH_PROBE_INTERVAL_MS", 600_000, errors),
        info_timeout_s=_decimal_env("HLCT_INFO_TIMEOUT_S", Decimal("10"), errors) or Decimal("0"),
        gui_token=os.getenv("HLCT_GUI_TOKEN", "").strip(),
        runtime_lease_ttl_ms=_int_env("HLCT_RUNTIME_LEASE_TTL_MS", 30_000, errors),
    )
    return AppConfig(
        mode=mode,
        source_wallet=os.getenv("HLCT_SOURCE_WALLET", SOURCE_WALLET).strip().lower(),
        db_path=Path(os.getenv("HLCT_DB_PATH", "data/copytrader.sqlite3")),
        host=os.getenv("HLCT_HOST", "127.0.0.1"),
        port=_int_env("HLCT_PORT", 8080, errors),
        risk=risk,
        exchange=exchange,
        ops=ops,
        config_errors=tuple(errors),
    )
