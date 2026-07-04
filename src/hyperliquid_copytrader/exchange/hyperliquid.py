from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from decimal import Decimal
from time import sleep
from typing import Any, Iterator, Protocol

from ..cloid import deterministic_cloid, validate_cloid
from ..config import AppConfig, MAINNET_REST
from ..models import (
    ExecutionReport,
    FollowerIntent,
    IntentAction,
    IntentStatus,
    OpenOrder,
    Position,
    ReconcileSnapshot,
    now_ms,
    parse_decimal,
)
from ..observer import parse_clearinghouse_positions, parse_open_orders


class ExecutionAdapter(Protocol):
    def account_preflight(self) -> list[str]:
        ...

    def auth_probe(self, *, intent_id: str, cloid: str) -> ExecutionReport:
        ...

    def place_intent(self, intent: FollowerIntent) -> ExecutionReport:
        ...

    def place_limit_order(
        self,
        *,
        coin: str,
        side: str,
        size: Decimal,
        price: Decimal,
        cloid: str,
        reduce_only: bool = False,
        tif: str = "Gtc",
    ) -> ExecutionReport:
        ...

    def cancel_by_cloid(self, coin: str, cloid: str) -> ExecutionReport:
        ...

    def schedule_cancel(
        self, *, scheduled_time_ms: int | None, intent_id: str, cloid: str
    ) -> ExecutionReport:
        ...

    def order_status(self, cloid_or_oid: str | int) -> dict[str, Any]:
        ...

    def update_leverage(self, coin: str, leverage: int, is_cross: bool = True) -> ExecutionReport:
        ...

    def reconcile(self) -> ReconcileSnapshot:
        ...


class HyperliquidExecutionAdapter:
    def __init__(self, config: AppConfig):
        self.config = config
        self.account = config.exchange.follower_account_address.lower()
        self.base_url = config.rest_url
        self._info = None
        self._exchange = None

    def _load_sdk(self) -> tuple[Any, Any, Any, Any]:
        try:
            from eth_account import Account
            from hyperliquid.exchange import Exchange
            from hyperliquid.info import Info
            from hyperliquid.utils.types import Cloid
        except Exception as exc:  # pragma: no cover - environment path
            raise RuntimeError(f"official Hyperliquid SDK is not importable: {exc}") from exc
        return Account, Exchange, Info, Cloid

    @property
    def info(self) -> Any:
        if self._info is None:
            _, _, Info, _ = self._load_sdk()
            self._info = Info(
                self.base_url,
                skip_ws=True,
                timeout=float(self.config.ops.info_timeout_s),
            )
        return self._info

    @property
    def exchange(self) -> Any:
        if self._exchange is None:
            Account, Exchange, _, _ = self._load_sdk()
            wallet = Account.from_key(self.config.exchange.api_private_key)
            self._exchange = Exchange(
                wallet,
                base_url=self.base_url,
                account_address=self.account,
                vault_address=self.config.exchange.vault_address or None,
                timeout=float(self.config.ops.exchange_action_timeout_s),
            )
        return self._exchange

    def account_preflight(self) -> list[str]:
        blockers: list[str] = []
        if not self.account:
            blockers.append("follower account address missing")
            return blockers
        if not self.config.exchange.api_private_key:
            blockers.append("api private key missing")
            return blockers
        try:
            state = self.info.user_state(self.account)
            open_orders = self.info.open_orders(self.account)
            spot_state = self._spot_user_state()
            rate_limit = self._user_rate_limit()
            role = self._user_role()
            abstraction = self._user_abstraction()
            dex_abstraction = self._user_dex_abstraction()
        except Exception as exc:
            blockers.append(f"Hyperliquid account query failed: {exc}")
            return blockers
        blockers.extend(_validate_account_state(state, spot_state=spot_state))
        if not isinstance(open_orders, list):
            blockers.append("Hyperliquid open-orders query returned non-list response")
        blockers.extend(_validate_user_rate_limit(rate_limit))
        blockers.extend(_validate_account_role(role, self.config.exchange.vault_address))
        blockers.extend(_validate_user_abstraction(abstraction))
        blockers.extend(_validate_user_dex_abstraction(dex_abstraction))
        if self.config.mode.value == "live" and self.base_url != MAINNET_REST:
            blockers.append("live mode must use mainnet REST URL")
        return blockers

    def _user_role(self) -> Any:
        user_role = getattr(self.info, "user_role", None)
        if callable(user_role):
            return user_role(self.account)
        post = getattr(self.info, "post", None)
        if callable(post):
            return post("/info", {"type": "userRole", "user": self.account})
        raise RuntimeError("Hyperliquid SDK Info client does not expose userRole")

    def _spot_user_state(self) -> Any:
        spot_user_state = getattr(self.info, "spot_user_state", None)
        if callable(spot_user_state):
            return spot_user_state(self.account)
        post = getattr(self.info, "post", None)
        if callable(post):
            return post("/info", {"type": "spotClearinghouseState", "user": self.account})
        return None

    def _user_rate_limit(self) -> Any:
        user_rate_limit = getattr(self.info, "user_rate_limit", None)
        if callable(user_rate_limit):
            return user_rate_limit(self.account)
        post = getattr(self.info, "post", None)
        if callable(post):
            return post("/info", {"type": "userRateLimit", "user": self.account})
        raise RuntimeError("Hyperliquid SDK Info client does not expose userRateLimit")

    def _user_abstraction(self) -> Any:
        user_abstraction = getattr(self.info, "query_user_abstraction_state", None)
        if callable(user_abstraction):
            return user_abstraction(self.account)
        post = getattr(self.info, "post", None)
        if callable(post):
            return post("/info", {"type": "userAbstraction", "user": self.account})
        raise RuntimeError("Hyperliquid SDK Info client does not expose userAbstraction")

    def _user_dex_abstraction(self) -> Any:
        user_dex_abstraction = getattr(self.info, "query_user_dex_abstraction_state", None)
        if callable(user_dex_abstraction):
            return user_dex_abstraction(self.account)
        post = getattr(self.info, "post", None)
        if callable(post):
            return post("/info", {"type": "userDexAbstraction", "user": self.account})
        raise RuntimeError("Hyperliquid SDK Info client does not expose userDexAbstraction")

    @contextmanager
    def _signed_action_deadline(self) -> Iterator[int]:
        exchange = self.exchange
        expires_after_ms = now_ms() + self.config.ops.exchange_expires_after_ms
        previous = getattr(exchange, "expires_after", None)
        exchange.expires_after = expires_after_ms
        try:
            yield expires_after_ms
        finally:
            exchange.expires_after = previous

    def _expires_after_payload(self, expires_after_ms: int) -> dict[str, int]:
        return {
            "expires_after_ms": expires_after_ms,
            "expires_after_window_ms": self.config.ops.exchange_expires_after_ms,
        }

    def auth_probe(self, *, intent_id: str, cloid: str) -> ExecutionReport:
        observed = now_ms()
        expires_after_ms: int | None = None
        try:
            with self._signed_action_deadline() as expires_after_ms:
                response = self.exchange.noop(observed)
        except Exception as exc:
            payload: dict[str, Any] = {"error": str(exc)}
            if expires_after_ms is not None:
                payload.update(self._expires_after_payload(expires_after_ms))
            return ExecutionReport(
                report_id=deterministic_cloid(
                    "auth-probe-report", intent_id, cloid, "exception", str(exc), observed
                ),
                intent_id=intent_id,
                cloid=cloid,
                status=IntentStatus.REJECTED,
                exchange_status="exception",
                exchange_ts_ms=observed,
                payload=payload,
            )
        status, exchange_status = classify_auth_probe_response(response)
        return ExecutionReport(
            report_id=deterministic_cloid("auth-probe-report", intent_id, cloid, response, observed),
            intent_id=intent_id,
            cloid=cloid,
            status=status,
            exchange_status=exchange_status,
            exchange_ts_ms=observed,
            payload={"response": response, **self._expires_after_payload(expires_after_ms)},
        )

    def place_intent(self, intent: FollowerIntent) -> ExecutionReport:
        if intent.action == IntentAction.NOOP or intent.status == IntentStatus.SKIPPED:
            return ExecutionReport(
                report_id=deterministic_cloid("report", intent.intent_id, "skipped"),
                intent_id=intent.intent_id,
                cloid=intent.cloid,
                status=IntentStatus.SKIPPED,
                exchange_status="skipped",
                exchange_ts_ms=now_ms(),
                payload={"reason": intent.reason},
            )
        validate_cloid(intent.cloid)
        _, _, _, Cloid = self._load_sdk()
        expires_after_ms: int | None = None
        try:
            with self._signed_action_deadline() as expires_after_ms:
                response = self.exchange.order(
                    intent.coin,
                    is_buy=intent.side == "buy",
                    sz=float(intent.size),
                    limit_px=float(intent.price or Decimal("0")),
                    order_type={"limit": {"tif": "Ioc"}},
                    reduce_only=intent.reduce_only,
                    cloid=Cloid.from_str(intent.cloid),
                )
        except Exception as exc:
            payload: dict[str, Any] = {"error": str(exc)}
            if expires_after_ms is not None:
                payload.update(self._expires_after_payload(expires_after_ms))
            return ExecutionReport(
                report_id=deterministic_cloid("report", intent.intent_id, "exception", str(exc)),
                intent_id=intent.intent_id,
                cloid=intent.cloid,
                status=IntentStatus.REJECTED,
                exchange_status="exception",
                exchange_ts_ms=now_ms(),
                payload=payload,
            )
        status, exchange_status, filled_size = classify_action_response(
            response,
            expected_size=intent.size,
            action_type="order",
        )
        payload = {
            "response": response,
            "expected_size": intent.size,
            **self._expires_after_payload(expires_after_ms),
        }
        if filled_size is not None:
            payload["filled_size"] = filled_size
        return ExecutionReport(
            report_id=deterministic_cloid("report", intent.intent_id, response),
            intent_id=intent.intent_id,
            cloid=intent.cloid,
            status=status,
            exchange_status=exchange_status,
            exchange_ts_ms=now_ms(),
            payload=payload,
        )

    def place_limit_order(
        self,
        *,
        coin: str,
        side: str,
        size: Decimal,
        price: Decimal,
        cloid: str,
        reduce_only: bool = False,
        tif: str = "Gtc",
    ) -> ExecutionReport:
        validate_cloid(cloid)
        _, _, _, Cloid = self._load_sdk()
        expires_after_ms: int | None = None
        try:
            with self._signed_action_deadline() as expires_after_ms:
                response = self.exchange.order(
                    coin,
                    is_buy=side == "buy",
                    sz=float(size),
                    limit_px=float(price),
                    order_type={"limit": {"tif": tif}},
                    reduce_only=reduce_only,
                    cloid=Cloid.from_str(cloid),
                )
        except Exception as exc:
            payload: dict[str, Any] = {"error": str(exc)}
            if expires_after_ms is not None:
                payload.update(self._expires_after_payload(expires_after_ms))
            return ExecutionReport(
                report_id=deterministic_cloid("limit-report", cloid, "exception", str(exc)),
                intent_id="limit:" + cloid,
                cloid=cloid,
                status=IntentStatus.REJECTED,
                exchange_status="exception",
                exchange_ts_ms=now_ms(),
                payload=payload,
            )
        status, exchange_status, filled_size = classify_action_response(
            response,
            expected_size=size,
            action_type="order",
        )
        payload = {
            "response": response,
            "tif": tif,
            "expected_size": size,
            **self._expires_after_payload(expires_after_ms),
        }
        if filled_size is not None:
            payload["filled_size"] = filled_size
        return ExecutionReport(
            report_id=deterministic_cloid("limit-report", cloid, response),
            intent_id="limit:" + cloid,
            cloid=cloid,
            status=status,
            exchange_status=exchange_status,
            exchange_ts_ms=now_ms(),
            payload=payload,
        )

    def cancel_by_cloid(self, coin: str, cloid: str) -> ExecutionReport:
        validate_cloid(cloid)
        _, _, _, Cloid = self._load_sdk()
        expires_after_ms: int | None = None
        try:
            with self._signed_action_deadline() as expires_after_ms:
                response = self.exchange.cancel_by_cloid(coin, Cloid.from_str(cloid))
        except Exception as exc:
            payload: dict[str, Any] = {"error": str(exc)}
            if expires_after_ms is not None:
                payload.update(self._expires_after_payload(expires_after_ms))
            return ExecutionReport(
                report_id=deterministic_cloid("cancel-report", cloid, "exception", str(exc)),
                intent_id="cancel:" + cloid,
                cloid=cloid,
                status=IntentStatus.REJECTED,
                exchange_status="exception",
                exchange_ts_ms=now_ms(),
                payload=payload,
            )
        status, exchange_status, _ = classify_action_response(response, action_type="cancel")
        return ExecutionReport(
            report_id=deterministic_cloid("cancel-report", cloid, response),
            intent_id="cancel:" + cloid,
            cloid=cloid,
            status=status,
            exchange_status=exchange_status,
            exchange_ts_ms=now_ms(),
            payload={"response": response, **self._expires_after_payload(expires_after_ms)},
        )

    def schedule_cancel(
        self, *, scheduled_time_ms: int | None, intent_id: str, cloid: str
    ) -> ExecutionReport:
        validate_cloid(cloid)
        observed = now_ms()
        expires_after_ms: int | None = None
        try:
            with self._signed_action_deadline() as expires_after_ms:
                response = self.exchange.schedule_cancel(scheduled_time_ms)
        except Exception as exc:
            payload: dict[str, Any] = {
                "scheduled_time_ms": scheduled_time_ms,
                "error": str(exc),
            }
            if expires_after_ms is not None:
                payload.update(self._expires_after_payload(expires_after_ms))
            return ExecutionReport(
                report_id=deterministic_cloid(
                    "dead-man-report", intent_id, cloid, "exception", str(exc), observed
                ),
                intent_id=intent_id,
                cloid=cloid,
                status=IntentStatus.REJECTED,
                exchange_status="exception",
                exchange_ts_ms=observed,
                payload=payload,
            )
        status, exchange_status = classify_schedule_cancel_response(response, scheduled_time_ms)
        return ExecutionReport(
            report_id=deterministic_cloid("dead-man-report", intent_id, cloid, response, observed),
            intent_id=intent_id,
            cloid=cloid,
            status=status,
            exchange_status=exchange_status,
            exchange_ts_ms=observed,
            payload={
                "scheduled_time_ms": scheduled_time_ms,
                "response": response,
                **self._expires_after_payload(expires_after_ms),
            },
        )

    def order_status(self, cloid_or_oid: str | int) -> dict[str, Any]:
        if isinstance(cloid_or_oid, int):
            return self.info.query_order_by_oid(self.account, cloid_or_oid)
        value = str(cloid_or_oid)
        if value.isdecimal():
            return self.info.query_order_by_oid(self.account, int(value))
        validate_cloid(value)
        _, _, _, Cloid = self._load_sdk()
        query_by_cloid = getattr(self.info, "query_order_by_cloid", None)
        if callable(query_by_cloid):
            return query_by_cloid(self.account, Cloid.from_str(value))
        return self.info.query_order_by_oid(self.account, value)

    def update_leverage(self, coin: str, leverage: int, is_cross: bool = True) -> ExecutionReport:
        observed = now_ms()
        cloid = deterministic_cloid("leverage", self.account, coin, leverage, is_cross)
        expires_after_ms: int | None = None
        try:
            with self._signed_action_deadline() as expires_after_ms:
                response = self.exchange.update_leverage(int(leverage), coin, is_cross=is_cross)
        except Exception as exc:
            payload: dict[str, Any] = {
                "coin": coin,
                "leverage": leverage,
                "is_cross": is_cross,
                "error": str(exc),
            }
            if expires_after_ms is not None:
                payload.update(self._expires_after_payload(expires_after_ms))
            return ExecutionReport(
                report_id=deterministic_cloid("leverage-report", cloid, "exception", str(exc), observed),
                intent_id=f"leverage:{coin}:{leverage}",
                cloid=cloid,
                status=IntentStatus.REJECTED,
                exchange_status="exception",
                exchange_ts_ms=observed,
                payload=payload,
            )
        status, exchange_status = classify_leverage_response(response)
        return ExecutionReport(
            report_id=deterministic_cloid("leverage-report", cloid, response, observed),
            intent_id=f"leverage:{coin}:{leverage}",
            cloid=cloid,
            status=status,
            exchange_status=exchange_status,
            exchange_ts_ms=observed,
            payload={
                "coin": coin,
                "leverage": leverage,
                "is_cross": is_cross,
                "response": response,
                **self._expires_after_payload(expires_after_ms),
            },
        )

    def reconcile(self) -> ReconcileSnapshot:
        observed = now_ms()
        state = self.info.user_state(self.account)
        orders = self.info.open_orders(self.account)
        return ReconcileSnapshot(
            snapshot_id=deterministic_cloid("follower-reconcile", self.account, observed, state, orders),
            account=self.account,
            positions=parse_clearinghouse_positions(state, observed),
            open_orders=parse_open_orders(orders, observed),
            observed_ms=observed,
            source="hyperliquid-info",
            payload={"clearinghouseState": state, "openOrders": orders},
        )


def classify_action_response(
    response: Any,
    *,
    expected_size: Decimal | None = None,
    action_type: str | None = None,
) -> tuple[IntentStatus, str, Decimal | None]:
    response_type = _action_response_type(response)
    effective_type = (action_type or response_type or "").lower()
    statuses = _action_statuses(response)

    if _top_level_status_is_error(response):
        return IntentStatus.REJECTED, "rejected", _total_filled_size(statuses)

    if statuses:
        if _statuses_have_error(statuses):
            return IntentStatus.REJECTED, "rejected", _total_filled_size(statuses)
        if effective_type in {"cancel", "cancelbycloid", "cancel_by_cloid"}:
            if _statuses_have_success(statuses):
                return IntentStatus.CANCELED, "canceled", None
            return IntentStatus.ACKED, "ambiguous_cancel_response", None

        filled_size = _total_filled_size(statuses)
        if filled_size is not None:
            if expected_size is not None:
                if filled_size <= 0:
                    return IntentStatus.ACKED, "no_fill", filled_size
                if filled_size < expected_size:
                    return IntentStatus.ACKED, "partial_fill", filled_size
                if filled_size > expected_size:
                    return IntentStatus.ACKED, "overfill", filled_size
            return IntentStatus.FILLED, "filled", filled_size
        if _statuses_have_key(statuses, "resting"):
            return IntentStatus.ACKED, "resting", None
        if _statuses_have_success(statuses):
            return IntentStatus.ACKED, "acked", None
        if effective_type == "order":
            return IntentStatus.ACKED, "ambiguous_order_response", None

    filled_size = _total_filled_size(response)
    if (
        expected_size is not None
        and filled_size is not None
    ):
        if filled_size <= 0:
            return IntentStatus.ACKED, "no_fill", filled_size
        if filled_size < expected_size:
            return IntentStatus.ACKED, "partial_fill", filled_size
        if filled_size > expected_size:
            return IntentStatus.ACKED, "overfill", filled_size
    text = str(response).lower()
    if "error" in text or "rejected" in text:
        return IntentStatus.REJECTED, "rejected", filled_size
    if effective_type in {"order", "cancel", "cancelbycloid", "cancel_by_cloid"}:
        return IntentStatus.ACKED, f"ambiguous_{effective_type}_response", filled_size
    return IntentStatus.ACKED, "acked", filled_size


def classify_auth_probe_response(response: Any) -> tuple[IntentStatus, str]:
    if _top_level_status_is_error(response):
        return IntentStatus.REJECTED, "rejected"
    if _status_has_key_or_value(response, "error", "rejected"):
        return IntentStatus.REJECTED, "rejected"
    if isinstance(response, dict) and str(response.get("status", "")).lower() == "ok":
        return IntentStatus.ACKED, "auth_probe_ok"
    text = str(response).lower()
    if text.strip() == "ok" or "'status': 'ok'" in text or '"status": "ok"' in text:
        return IntentStatus.ACKED, "auth_probe_ok"
    return IntentStatus.REJECTED, "ambiguous_auth_probe_response"


def classify_schedule_cancel_response(
    response: Any, scheduled_time_ms: int | None
) -> tuple[IntentStatus, str]:
    if _top_level_status_is_error(response):
        return IntentStatus.REJECTED, "rejected"
    if _status_has_key_or_value(response, "error", "rejected"):
        return IntentStatus.REJECTED, "rejected"
    exchange_status = "dead_man_cleared" if scheduled_time_ms is None else "dead_man_scheduled"
    if isinstance(response, dict) and str(response.get("status", "")).lower() == "ok":
        return IntentStatus.ACKED, exchange_status
    text = str(response).lower()
    if text.strip() == "ok" or "'status': 'ok'" in text or '"status": "ok"' in text:
        return IntentStatus.ACKED, exchange_status
    return IntentStatus.REJECTED, "ambiguous_dead_man_response"


def _validate_account_state(state: Any, *, spot_state: Any = None) -> list[str]:
    blockers: list[str] = []
    if not isinstance(state, dict):
        return ["Hyperliquid account query returned non-object state"]
    if not state:
        return [
            "Hyperliquid account state is empty; verify HLCT_FOLLOWER_ACCOUNT_ADDRESS is the "
            "master/subaccount/vault address, not an API wallet"
        ]
    asset_positions = state.get("assetPositions")
    if not isinstance(asset_positions, list):
        blockers.append("Hyperliquid account state missing assetPositions list")

    margin_summary = _margin_summary(state)
    if margin_summary is None:
        blockers.append("Hyperliquid account state missing marginSummary accountValue")
        return blockers

    try:
        account_value = parse_decimal(margin_summary["accountValue"])
    except Exception as exc:
        blockers.append(f"Hyperliquid accountValue is not parseable: {exc}")
        return blockers
    if account_value <= 0:
        detail = "Hyperliquid follower accountValue must be positive before exchange mode"
        spot_usdc = _spot_usdc_balance(spot_state)
        if spot_usdc > 0:
            detail += (
                f"; spot USDC balance is {spot_usdc}, but perp margin accountValue is zero. "
                "Transfer USDC from spot/unified balance to the perp/cross margin account."
            )
        blockers.append(detail)
    return blockers


def _spot_usdc_balance(spot_state: Any) -> Decimal:
    if not isinstance(spot_state, dict):
        return Decimal("0")
    balances = spot_state.get("balances")
    if not isinstance(balances, list):
        return Decimal("0")
    total = Decimal("0")
    for balance in balances:
        if not isinstance(balance, dict):
            continue
        if str(balance.get("coin", "")).upper() != "USDC":
            continue
        total += parse_decimal(balance.get("total"))
    return total


def _margin_summary(state: dict[str, Any]) -> dict[str, Any] | None:
    for key in ("marginSummary", "crossMarginSummary"):
        summary = state.get(key)
        if isinstance(summary, dict) and summary.get("accountValue") is not None:
            return summary
    return None


def _validate_user_rate_limit(rate_limit: Any) -> list[str]:
    if isinstance(rate_limit, dict):
        if _status_has_key_or_value(rate_limit, "error", "rate limit"):
            return [f"Hyperliquid userRateLimit diagnostic returned error: {rate_limit}"]
        return []
    if rate_limit is None:
        return ["Hyperliquid userRateLimit diagnostic returned empty response"]
    return ["Hyperliquid userRateLimit diagnostic returned non-object response"]


def _validate_account_role(role_payload: Any, vault_address: str) -> list[str]:
    role = _account_role(role_payload)
    if role is None:
        return [f"Hyperliquid userRole diagnostic returned unrecognized response: {role_payload}"]
    if role == "missing":
        return ["Hyperliquid userRole is missing; verify follower account address"]
    if role == "agent":
        return [
            "Hyperliquid userRole is agent/API wallet; configure the master/subaccount/vault "
            "trading account as HLCT_FOLLOWER_ACCOUNT_ADDRESS"
        ]
    if role in {"vault", "subaccount"}:
        if not vault_address:
            return [
                f"Hyperliquid userRole is {role}; set HLCT_VAULT_ADDRESS to the same address "
                "as HLCT_FOLLOWER_ACCOUNT_ADDRESS for signed actions"
            ]
        return []
    if role == "user":
        if vault_address:
            return [
                "HLCT_VAULT_ADDRESS is set but Hyperliquid userRole is user; remove the vault "
                "address or configure the actual vault/subaccount account"
            ]
        return []
    return [f"Hyperliquid userRole {role!r} is unsupported by this copytrader"]


def _account_role(value: Any) -> str | None:
    if isinstance(value, str):
        raw_role = value
    elif isinstance(value, dict) and value.get("role") is not None:
        raw_role = str(value["role"])
    else:
        return None
    return raw_role.strip().replace("_", "").replace("-", "").lower()


def _validate_user_abstraction(value: Any) -> list[str]:
    mode = _account_abstraction_mode(value)
    if mode is None:
        return [f"Hyperliquid userAbstraction returned unrecognized response: {value}"]
    if mode in {"disabled", "default"}:
        return []
    if mode in {"unifiedaccount", "portfoliomargin", "dexabstraction"}:
        return [
            "Hyperliquid account abstraction mode "
            f"{mode} is unsupported; use a standard account with separate perp balance"
        ]
    return [f"Hyperliquid account abstraction mode {mode!r} is unsupported by this copytrader"]


def _validate_user_dex_abstraction(value: Any) -> list[str]:
    mode = _account_abstraction_mode(value)
    if mode is None:
        return [f"Hyperliquid userDexAbstraction returned unrecognized response: {value}"]
    if mode in {"false", "disabled", "default"}:
        return []
    if mode in {"true", "enabled", "dexabstraction"}:
        return [
            "Hyperliquid DEX abstraction is enabled; this copytrader requires standard "
            "perp account semantics"
        ]
    return [f"Hyperliquid DEX abstraction state {mode!r} is unsupported by this copytrader"]


def _account_abstraction_mode(value: Any) -> str | None:
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, str):
        raw_mode = value
    elif isinstance(value, dict):
        raw_mode = None
        keys = (
            "userAbstraction",
            "userDexAbstraction",
            "accountAbstraction",
            "abstraction",
            "mode",
            "state",
            "type",
            "enabled",
            "isEnabled",
            "value",
        )
        for key in keys:
            if value.get(key) is not None:
                raw_mode = str(value[key])
                break
        if raw_mode is None:
            return None
    else:
        return None
    return raw_mode.strip().replace("_", "").replace("-", "").lower()


def classify_leverage_response(response: Any) -> tuple[IntentStatus, str]:
    if _top_level_status_is_error(response):
        return IntentStatus.REJECTED, "rejected"
    text = str(response).lower()
    if "error" in text or "rejected" in text:
        return IntentStatus.REJECTED, "rejected"
    if isinstance(response, dict):
        status = str(response.get("status", "")).lower()
        body = response.get("response")
        if status == "ok" and isinstance(body, dict):
            response_type = str(body.get("type", "")).lower()
            data = body.get("data")
            data_status = str(data.get("status", "")).lower() if isinstance(data, dict) else ""
            if response_type == "updateleverage" and data_status in {"success", "ok"}:
                return IntentStatus.ACKED, "leverage_updated"
    return IntentStatus.REJECTED, "ambiguous_leverage_response"


def _action_response_type(value: Any) -> str | None:
    if not isinstance(value, dict):
        return None
    response = value.get("response")
    if isinstance(response, dict) and response.get("type") is not None:
        return str(response["type"])
    return None


def _action_statuses(value: Any) -> list[Any]:
    if not isinstance(value, dict):
        return []
    response = value.get("response")
    if not isinstance(response, dict):
        return []
    data = response.get("data")
    if isinstance(data, dict):
        statuses = data.get("statuses")
        if isinstance(statuses, list):
            return statuses
        status = data.get("status")
        if status is not None:
            return [status]
    return []


def _statuses_have_error(statuses: list[Any]) -> bool:
    return any(_status_has_key_or_value(status, "error", "rejected") for status in statuses)


def _statuses_have_success(statuses: list[Any]) -> bool:
    return any(_status_has_key_or_value(status, "success") for status in statuses)


def _statuses_have_key(statuses: list[Any], key: str) -> bool:
    lowered_key = key.lower()
    return any(isinstance(status, dict) and lowered_key in {str(k).lower() for k in status} for status in statuses)


def _status_has_key_or_value(value: Any, *needles: str) -> bool:
    lowered_needles = tuple(needle.lower() for needle in needles)
    if isinstance(value, dict):
        for key, item in value.items():
            if any(needle in str(key).lower() for needle in lowered_needles):
                return True
            if _status_has_key_or_value(item, *lowered_needles):
                return True
        return False
    if isinstance(value, list):
        return any(_status_has_key_or_value(item, *lowered_needles) for item in value)
    return any(needle in str(value).lower() for needle in lowered_needles)


def _top_level_status_is_error(value: Any) -> bool:
    if not isinstance(value, dict):
        return False
    status = value.get("status")
    if not isinstance(status, str):
        return False
    return status.strip().lower() in {"err", "error", "failed", "rejected"}


def _total_filled_size(value: Any) -> Decimal | None:
    sizes = _filled_sizes(value)
    if not sizes:
        return None
    return sum(sizes, Decimal("0"))


def _filled_sizes(value: Any) -> list[Decimal]:
    if isinstance(value, dict):
        sizes: list[Decimal] = []
        if "filled" in value:
            filled = value["filled"]
            if isinstance(filled, dict):
                for key in ("totalSz", "sz", "size"):
                    if filled.get(key) is not None:
                        return [parse_decimal(filled[key])]
            return []
        for item in value.values():
            sizes.extend(_filled_sizes(item))
        return sizes
    if isinstance(value, list):
        sizes = []
        for item in value:
            sizes.extend(_filled_sizes(item))
        return sizes
    return []


def classify_order_status(payload: Any) -> tuple[IntentStatus | None, str]:
    """Classify Hyperliquid orderStatus-like payloads without assuming one schema shape."""

    statuses = [value.lower() for value in _status_strings(payload)]
    if not statuses:
        return None, "unknown"
    if any("rejected" in status for status in statuses):
        return IntentStatus.REJECTED, _first_matching(statuses, "rejected")
    if any(_is_canceled_order_status(status) for status in statuses):
        return IntentStatus.CANCELED, _first_canceled_order_status(statuses)
    if any("filled" in status for status in statuses):
        return IntentStatus.FILLED, _first_matching(statuses, "filled")
    if any(status in {"open", "resting", "triggered", "active"} for status in statuses):
        return IntentStatus.ACKED, _first_matching(statuses, "open", "resting", "triggered", "active")
    if any(status in {"unknown", "missing", "notfound", "not_found"} for status in statuses):
        return None, _first_matching(statuses, "unknown", "missing", "not")
    return None, statuses[0]


def _is_canceled_order_status(status: str) -> bool:
    return "canceled" in status or "cancelled" in status or status == "scheduledcancel"


def _first_canceled_order_status(statuses: list[str]) -> str:
    for status in statuses:
        if _is_canceled_order_status(status):
            return status
    return statuses[0] if statuses else ""


def _status_strings(value: Any) -> list[str]:
    if isinstance(value, dict):
        found: list[str] = []
        for key, item in value.items():
            if str(key).lower() in {"status", "orderstatus", "state"} and isinstance(item, str):
                found.append(item)
            found.extend(_status_strings(item))
        return found
    if isinstance(value, list):
        found = []
        for item in value:
            found.extend(_status_strings(item))
        return found
    if isinstance(value, str):
        return [value]
    return []


def _first_matching(statuses: list[str], *needles: str) -> str:
    for status in statuses:
        if any(needle in status for needle in needles):
            return status
    return statuses[0] if statuses else "unknown"


@dataclass
class FakeExecutionAdapter:
    account: str = "0xf000000000000000000000000000000000000000"
    preflight_blockers: list[str] = field(default_factory=list)
    positions: dict[str, Position] = field(default_factory=dict)
    open_orders: list[OpenOrder] = field(default_factory=list)
    reports: list[ExecutionReport] = field(default_factory=list)
    status_by_cloid: dict[str, dict[str, Any]] = field(default_factory=dict)
    leverage_updates: list[tuple[str, int, bool]] = field(default_factory=list)
    forced_status: IntentStatus | None = None
    auth_probe_status: IntentStatus | None = None
    auth_probe_reports: list[ExecutionReport] = field(default_factory=list)
    schedule_cancel_status: IntentStatus | None = None
    schedule_cancel_reports: list[ExecutionReport] = field(default_factory=list)
    scheduled_cancel_times: list[int | None] = field(default_factory=list)
    delay_s: float = 0.0
    auth_probe_delay_s: float = 0.0
    account_value: Decimal = Decimal("1000")

    def account_preflight(self) -> list[str]:
        return list(self.preflight_blockers)

    def auth_probe(self, *, intent_id: str, cloid: str) -> ExecutionReport:
        if self.auth_probe_delay_s:
            sleep(self.auth_probe_delay_s)
        status = self.auth_probe_status or IntentStatus.ACKED
        exchange_status = "auth_probe_ok" if status == IntentStatus.ACKED else status.value
        payload: dict[str, Any] = {"account": self.account}
        if status == IntentStatus.REJECTED:
            payload["error"] = "auth probe rejected"
        report = ExecutionReport(
            report_id=deterministic_cloid("fake-auth-probe", intent_id, cloid, len(self.reports)),
            intent_id=intent_id,
            cloid=cloid,
            status=status,
            exchange_status=exchange_status,
            exchange_ts_ms=now_ms(),
            payload=payload,
        )
        self.auth_probe_reports.append(report)
        return report

    def place_intent(self, intent: FollowerIntent) -> ExecutionReport:
        if self.delay_s:
            sleep(self.delay_s)
        status = self.forced_status
        if status is None:
            status = IntentStatus.ACKED if intent.status != IntentStatus.SKIPPED else IntentStatus.SKIPPED
        report = ExecutionReport(
            report_id=deterministic_cloid("fake-report", intent.intent_id, len(self.reports)),
            intent_id=intent.intent_id,
            cloid=intent.cloid,
            status=status,
            exchange_status=status.value,
            exchange_ts_ms=now_ms(),
            payload={"intent": intent},
        )
        self.reports.append(report)
        if intent.status != IntentStatus.SKIPPED and status != IntentStatus.REJECTED:
            self.status_by_cloid[intent.cloid] = {"status": "open", "order": {"cloid": intent.cloid}}
        return report

    def schedule_cancel(
        self, *, scheduled_time_ms: int | None, intent_id: str, cloid: str
    ) -> ExecutionReport:
        status = self.schedule_cancel_status or IntentStatus.ACKED
        exchange_status = (
            "dead_man_cleared"
            if status == IntentStatus.ACKED and scheduled_time_ms is None
            else "dead_man_scheduled"
            if status == IntentStatus.ACKED
            else status.value
        )
        payload: dict[str, Any] = {"scheduled_time_ms": scheduled_time_ms}
        if status == IntentStatus.REJECTED:
            payload["error"] = "dead-man schedule rejected"
        report = ExecutionReport(
            report_id=deterministic_cloid("fake-dead-man", intent_id, cloid, len(self.schedule_cancel_reports)),
            intent_id=intent_id,
            cloid=cloid,
            status=status,
            exchange_status=exchange_status,
            exchange_ts_ms=now_ms(),
            payload=payload,
        )
        self.scheduled_cancel_times.append(scheduled_time_ms)
        self.schedule_cancel_reports.append(report)
        return report

    def place_limit_order(
        self,
        *,
        coin: str,
        side: str,
        size: Decimal,
        price: Decimal,
        cloid: str,
        reduce_only: bool = False,
        tif: str = "Gtc",
    ) -> ExecutionReport:
        if self.delay_s:
            sleep(self.delay_s)
        status = self.forced_status or IntentStatus.ACKED
        report = ExecutionReport(
            report_id=deterministic_cloid("fake-limit", cloid, len(self.reports)),
            intent_id="limit:" + cloid,
            cloid=cloid,
            status=status,
            exchange_status=status.value,
            exchange_ts_ms=now_ms(),
            payload={"coin": coin, "side": side, "size": size, "price": price, "tif": tif},
        )
        if status != IntentStatus.REJECTED:
            self.open_orders.append(
                OpenOrder(
                    coin=coin,
                    side=side,
                    size=size,
                    price=price,
                    cloid=cloid,
                    reduce_only=reduce_only,
                    updated_ms=now_ms(),
                )
            )
            self.status_by_cloid[cloid] = {"status": "open"}
        self.reports.append(report)
        return report

    def cancel_by_cloid(self, coin: str, cloid: str) -> ExecutionReport:
        self.status_by_cloid[cloid] = {"status": "canceled"}
        self.open_orders = [order for order in self.open_orders if order.cloid != cloid]
        report = ExecutionReport(
            report_id=deterministic_cloid("fake-cancel", cloid, len(self.reports)),
            intent_id="cancel:" + cloid,
            cloid=cloid,
            status=IntentStatus.CANCELED,
            exchange_status="canceled",
            exchange_ts_ms=now_ms(),
            payload={"coin": coin, "cloid": cloid},
        )
        self.reports.append(report)
        return report

    def order_status(self, cloid_or_oid: str | int) -> dict[str, Any]:
        return self.status_by_cloid.get(str(cloid_or_oid), {"status": "unknown"})

    def update_leverage(self, coin: str, leverage: int, is_cross: bool = True) -> ExecutionReport:
        if self.delay_s:
            sleep(self.delay_s)
        status = self.forced_status or IntentStatus.ACKED
        cloid = deterministic_cloid("fake-leverage", self.account, coin, leverage, is_cross)
        exchange_status = "leverage_updated" if status == IntentStatus.ACKED else status.value
        payload: dict[str, Any] = {"coin": coin, "leverage": leverage, "is_cross": is_cross}
        if status == IntentStatus.REJECTED:
            payload["error"] = "leverage update rejected"
        report = ExecutionReport(
            report_id=deterministic_cloid("fake-leverage-report", cloid, len(self.reports)),
            intent_id=f"leverage:{coin}:{leverage}",
            cloid=cloid,
            status=status,
            exchange_status=exchange_status,
            exchange_ts_ms=now_ms(),
            payload=payload,
        )
        self.reports.append(report)
        if status == IntentStatus.ACKED:
            self.leverage_updates.append((coin, leverage, is_cross))
            if coin in self.positions:
                self.positions[coin] = replace(
                    self.positions[coin],
                    leverage=leverage,
                    updated_ms=now_ms(),
                )
        return report

    def reconcile(self) -> ReconcileSnapshot:
        observed = now_ms()
        return ReconcileSnapshot(
            snapshot_id=deterministic_cloid("fake-reconcile", observed, self.positions, self.open_orders),
            account=self.account,
            positions=dict(self.positions),
            open_orders=list(self.open_orders),
            observed_ms=observed,
            source="fake",
            payload={
                "clearinghouseState": {
                    "marginSummary": {"accountValue": self.account_value},
                    "crossMarginSummary": {"accountValue": self.account_value},
                }
            },
        )
