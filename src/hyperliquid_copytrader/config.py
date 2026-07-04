from __future__ import annotations

import json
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
MAX_LEADERBOARD_ROWS = 20
MAX_ADDRESS_ANALYSIS_PAGES = 30


CONFIG_SCHEMA: dict[str, Any] = {
    "mode": [m.value for m in Mode],
    "source_wallet": "42-character hex account address to observe",
    "allowed_symbols": "comma-separated symbols that may be copied",
    "fixed_multiplier": "Decimal multiplier applied after automatic follower/source balance scaling",
    "equity_ratio": "explicit scale override; disables automatic balance scaling when set",
    "balance_sizing_enabled": "scale copied size by fresh follower/source accountValue snapshots",
    "max_balance_scale": "upper bound for follower/source accountValue scale before fixed multiplier",
    "max_notional_usd": "nonzero Decimal cap required for testnet/live",
    "max_gross_exposure_usd": "nonzero Decimal cap across all projected follower positions",
    "max_leverage": "integer leverage cap required for testnet/live",
    "min_order_size": "Decimal size threshold below which intents are skipped",
    "slippage_bps": "entry IOC price padding in basis points",
    "close_slippage_bps": "reduce-only close IOC price padding in basis points",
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
    "api_wallet_address": "optional expected API wallet signer address",
    "api_private_key_file": "local file containing the API wallet private key",
    "gui_token": "optional operator token required for GUI control POSTs",
    "runtime_lease_ttl_ms": "SQLite lease TTL used to block concurrent exchange actors",
    "dashboard_security_audit_ttl_ms": "milliseconds to cache expensive dashboard security scans",
    "source_reaction_queue_size": "bounded websocket event reaction queue before fail-closed overflow",
    "source_websocket_idle_timeout_ms": "milliseconds without server messages before sending a websocket heartbeat",
    "source_websocket_heartbeat_timeout_ms": "milliseconds to wait for any server message after heartbeat ping",
    "source_websocket_reconnect_attempts": "bounded reconnect attempts after a source websocket gap",
    "source_websocket_reconnect_backoff_ms": "base reconnect backoff after a source websocket gap",
    "source_fill_backfill_lookback_ms": "initial source fill/TWAP-slice backfill window when no prior event exists",
    "source_fill_backfill_overlap_ms": "overlap with latest fill or TWAP-slice timestamp for gap recovery",
    "source_fill_backfill_max_pages": "maximum userFillsByTime/userTwapSliceFillsByTime pages before fail-closed gap",
    "connection_siren_after_ms": "source event age that raises the dashboard connection-integrity siren",
    "leaderboard_enabled": "enable non-blocking public Hyperliquid leaderboard panel",
    "leaderboard_url": "public leaderboard source URL",
    "leaderboard_cache_ttl_ms": "milliseconds to cache leaderboard responses",
    "leaderboard_timeout_s": "HTTP timeout for public leaderboard fetches",
    "leaderboard_min_volume_usd": "minimum 7D volume required for leaderboard rows",
    "leaderboard_limit": "maximum leaderboard rows to expose, capped at 20",
    "address_analytics_enabled": "enable read-only address analysis panel",
    "address_analytics_url": "public Hyperliquid info base URL used for address analysis",
    "address_analytics_cache_ttl_ms": "milliseconds to cache address analysis responses",
    "address_analytics_timeout_s": "HTTP timeout for address analysis info calls",
    "address_analytics_window_days": "default lookback window for address analysis",
    "address_analytics_max_pages": "maximum userFillsByTime pages fetched per analysis, capped at 30",
    "subaccount_assignments_json": "JSON array of planned manual source-to-subaccount assignments",
}


@dataclass(frozen=True)
class RiskConfig:
    allowed_symbols: tuple[str, ...] = ("BTC", "ETH", "SOL")
    fixed_multiplier: Decimal = Decimal("0.10")
    equity_ratio: Decimal | None = None
    balance_sizing_enabled: bool = True
    max_balance_scale: Decimal = Decimal("1")
    max_notional_usd: Decimal = Decimal("250")
    max_gross_exposure_usd: Decimal = Decimal("1000")
    max_leverage: int = 3
    min_order_size: Decimal = Decimal("0.0001")
    slippage_bps: Decimal = Decimal("20")
    close_slippage_bps: Decimal = Decimal("9500")
    stale_source_ms: int = 10_000
    stale_follower_ms: int = 10_000
    rapid_flip_ms: int = 1_500


@dataclass(frozen=True)
class ExchangeConfig:
    follower_account_address: str = ""
    api_wallet_address: str = ""
    api_private_key: str = ""
    api_private_key_file: str = ""
    vault_address: str = ""
    testnet_enable: bool = True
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
    dashboard_security_audit_ttl_ms: int = 15_000
    source_reaction_queue_size: int = 100
    source_websocket_idle_timeout_ms: int = 55_000
    source_websocket_heartbeat_timeout_ms: int = 5_000
    source_websocket_reconnect_attempts: int = 3
    source_websocket_reconnect_backoff_ms: int = 1_000
    source_fill_backfill_lookback_ms: int = 300_000
    source_fill_backfill_overlap_ms: int = 5_000
    source_fill_backfill_max_pages: int = 5
    connection_siren_after_ms: int = 30_000


@dataclass(frozen=True)
class LeaderboardConfig:
    enabled: bool = True
    url: str = "https://stats-data.hyperliquid.xyz/Mainnet/leaderboard"
    cache_ttl_ms: int = 300_000
    timeout_s: Decimal = Decimal("8")
    min_volume_usd: Decimal = Decimal("1")
    limit: int = 20


@dataclass(frozen=True)
class AddressAnalyticsConfig:
    enabled: bool = True
    url: str = MAINNET_REST
    cache_ttl_ms: int = 120_000
    timeout_s: Decimal = Decimal("6")
    window_days: int = 7
    max_pages: int = 12


@dataclass(frozen=True)
class SubaccountAssignment:
    slot: str
    subaccount: str
    source_wallet: str
    mode: str = "planned"
    note: str = "manual assignment"
    enabled: bool = False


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
    leaderboard: LeaderboardConfig = field(default_factory=LeaderboardConfig)
    address_analytics: AddressAnalyticsConfig = field(default_factory=AddressAnalyticsConfig)
    subaccount_assignments: tuple[SubaccountAssignment, ...] = ()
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


def _api_private_key_env(errors: list[str]) -> tuple[str, str]:
    direct = os.getenv("HLCT_API_PRIVATE_KEY", "").strip()
    file_path = os.getenv("HLCT_API_PRIVATE_KEY_FILE", "").strip()
    if direct:
        return direct, file_path
    if not file_path:
        return "", ""
    path = Path(file_path)
    try:
        value = path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        errors.append(f"HLCT_API_PRIVATE_KEY_FILE could not be read: {exc}")
        return "", file_path
    if not value:
        errors.append("HLCT_API_PRIVATE_KEY_FILE must not be empty")
    return value, file_path


def _subaccount_assignments_env(errors: list[str]) -> tuple[SubaccountAssignment, ...]:
    raw = os.getenv("HLCT_SUBACCOUNT_ASSIGNMENTS_JSON", "").strip()
    if not raw:
        return ()
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        errors.append(f"HLCT_SUBACCOUNT_ASSIGNMENTS_JSON must be valid JSON: {exc.msg}")
        return ()
    if not isinstance(payload, list):
        errors.append("HLCT_SUBACCOUNT_ASSIGNMENTS_JSON must be a JSON array")
        return ()
    rows: list[SubaccountAssignment] = []
    for index, item in enumerate(payload):
        if not isinstance(item, dict):
            errors.append(f"HLCT_SUBACCOUNT_ASSIGNMENTS_JSON[{index}] must be an object")
            continue
        slot = str(item.get("slot") or f"slot-{index + 1}").strip()
        subaccount = str(item.get("subaccount") or item.get("follower_account") or "").strip().lower()
        source_wallet = str(item.get("source_wallet") or item.get("source") or "").strip().lower()
        mode = str(item.get("mode") or "planned").strip()
        note = str(item.get("note") or "manual assignment").strip()
        enabled = bool(item.get("enabled", False))
        rows.append(
            SubaccountAssignment(
                slot=slot,
                subaccount=subaccount,
                source_wallet=source_wallet,
                mode=mode,
                note=note,
                enabled=enabled,
            )
        )
    return tuple(rows)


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
        balance_sizing_enabled=_bool_env("HLCT_BALANCE_SIZING_ENABLE", True, errors),
        max_balance_scale=_decimal_env("HLCT_MAX_BALANCE_SCALE", Decimal("1"), errors)
        or Decimal("0"),
        max_notional_usd=_decimal_env("HLCT_MAX_NOTIONAL_USD", Decimal("250"), errors) or Decimal("0"),
        max_gross_exposure_usd=_decimal_env("HLCT_MAX_GROSS_EXPOSURE_USD", Decimal("1000"), errors)
        or Decimal("0"),
        max_leverage=_int_env("HLCT_MAX_LEVERAGE", 3, errors),
        min_order_size=_decimal_env("HLCT_MIN_ORDER_SIZE", Decimal("0.0001"), errors) or Decimal("0"),
        slippage_bps=_decimal_env("HLCT_SLIPPAGE_BPS", Decimal("20"), errors) or Decimal("0"),
        close_slippage_bps=_decimal_env("HLCT_CLOSE_SLIPPAGE_BPS", Decimal("9500"), errors)
        or Decimal("0"),
        stale_source_ms=_int_env("HLCT_STALE_SOURCE_MS", 10_000, errors),
        stale_follower_ms=_int_env("HLCT_STALE_FOLLOWER_MS", 10_000, errors),
        rapid_flip_ms=_int_env("HLCT_RAPID_FLIP_MS", 1_500, errors),
    )
    api_private_key, api_private_key_file = _api_private_key_env(errors)
    exchange = ExchangeConfig(
        follower_account_address=os.getenv("HLCT_FOLLOWER_ACCOUNT_ADDRESS", "").strip().lower(),
        api_wallet_address=os.getenv("HLCT_API_WALLET_ADDRESS", "").strip().lower(),
        api_private_key=api_private_key,
        api_private_key_file=api_private_key_file,
        vault_address=os.getenv("HLCT_VAULT_ADDRESS", "").strip().lower(),
        testnet_enable=_bool_env("HLCT_TESTNET_ENABLE", True),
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
        dashboard_security_audit_ttl_ms=_int_env(
            "HLCT_DASHBOARD_SECURITY_AUDIT_TTL_MS",
            15_000,
            errors,
        ),
        source_reaction_queue_size=_int_env("HLCT_SOURCE_REACTION_QUEUE_SIZE", 100, errors),
        source_websocket_idle_timeout_ms=_int_env(
            "HLCT_SOURCE_WEBSOCKET_IDLE_TIMEOUT_MS",
            55_000,
            errors,
        ),
        source_websocket_heartbeat_timeout_ms=_int_env(
            "HLCT_SOURCE_WEBSOCKET_HEARTBEAT_TIMEOUT_MS",
            5_000,
            errors,
        ),
        source_websocket_reconnect_attempts=_int_env(
            "HLCT_SOURCE_WEBSOCKET_RECONNECT_ATTEMPTS",
            3,
            errors,
        ),
        source_websocket_reconnect_backoff_ms=_int_env(
            "HLCT_SOURCE_WEBSOCKET_RECONNECT_BACKOFF_MS",
            1_000,
            errors,
        ),
        source_fill_backfill_lookback_ms=_int_env(
            "HLCT_SOURCE_FILL_BACKFILL_LOOKBACK_MS",
            300_000,
            errors,
        ),
        source_fill_backfill_overlap_ms=_int_env(
            "HLCT_SOURCE_FILL_BACKFILL_OVERLAP_MS",
            5_000,
            errors,
        ),
        source_fill_backfill_max_pages=_int_env(
            "HLCT_SOURCE_FILL_BACKFILL_MAX_PAGES",
            5,
            errors,
        ),
        connection_siren_after_ms=_int_env("HLCT_CONNECTION_SIREN_AFTER_MS", 30_000, errors),
    )
    leaderboard = LeaderboardConfig(
        enabled=_bool_env("HLCT_LEADERBOARD_ENABLE", True, errors),
        url=os.getenv(
            "HLCT_LEADERBOARD_URL",
            "https://stats-data.hyperliquid.xyz/Mainnet/leaderboard",
        ).strip(),
        cache_ttl_ms=_int_env("HLCT_LEADERBOARD_CACHE_TTL_MS", 300_000, errors),
        timeout_s=_decimal_env("HLCT_LEADERBOARD_TIMEOUT_S", Decimal("8"), errors)
        or Decimal("0"),
        min_volume_usd=_decimal_env("HLCT_LEADERBOARD_MIN_VOLUME_USD", Decimal("1"), errors)
        or Decimal("0"),
        limit=_int_env("HLCT_LEADERBOARD_LIMIT", 20, errors),
    )
    address_analytics = AddressAnalyticsConfig(
        enabled=_bool_env("HLCT_ADDRESS_ANALYTICS_ENABLE", True, errors),
        url=os.getenv("HLCT_ADDRESS_ANALYTICS_URL", MAINNET_REST).strip(),
        cache_ttl_ms=_int_env("HLCT_ADDRESS_ANALYTICS_CACHE_TTL_MS", 120_000, errors),
        timeout_s=_decimal_env("HLCT_ADDRESS_ANALYTICS_TIMEOUT_S", Decimal("6"), errors)
        or Decimal("0"),
        window_days=_int_env("HLCT_ADDRESS_ANALYTICS_WINDOW_DAYS", 7, errors),
        max_pages=_int_env("HLCT_ADDRESS_ANALYTICS_MAX_PAGES", 12, errors),
    )
    subaccount_assignments = _subaccount_assignments_env(errors)
    return AppConfig(
        mode=mode,
        source_wallet=os.getenv("HLCT_SOURCE_WALLET", SOURCE_WALLET).strip().lower(),
        db_path=Path(os.getenv("HLCT_DB_PATH", "data/copytrader.sqlite3")),
        host=os.getenv("HLCT_HOST", "127.0.0.1"),
        port=_int_env("HLCT_PORT", 8080, errors),
        risk=risk,
        exchange=exchange,
        ops=ops,
        leaderboard=leaderboard,
        address_analytics=address_analytics,
        subaccount_assignments=subaccount_assignments,
        config_errors=tuple(errors),
    )
