from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from .config import OpsConfig, RiskConfig
from .copy_engine import AssetMeta, MIN_PERP_NOTIONAL_USD
from .models import FollowerIntent, IntentAction, IntentStatus, Mode, Position, SafeModeReason
from .persistence import SQLiteStore


@dataclass(frozen=True)
class GuardDecision:
    ok: bool
    reason: SafeModeReason
    detail: str
    terminal_skip: bool = False


class ExecutionGuard:
    """Final local risk checks that must pass before any non-shadow execution."""

    def __init__(
        self,
        *,
        risk: RiskConfig,
        ops: OpsConfig,
        store: SQLiteStore,
        asset_meta: dict[str, AssetMeta],
        mids: dict[str, Decimal],
        mode: Mode | None = None,
    ):
        self.risk = risk
        self.ops = ops
        self.store = store
        self.asset_meta = asset_meta
        self.mids = mids
        self.mode = mode
        self.allowlist = {symbol.upper() for symbol in risk.allowed_symbols}

    def check_cycle(self, intents: list[FollowerIntent]) -> GuardDecision:
        kill = self.kill_switch_path()
        if kill.exists():
            return GuardDecision(
                ok=False,
                reason=SafeModeReason.OPERATOR_KILL_SWITCH,
                detail=f"kill switch file exists: {kill}",
            )
        risk_intents = [
            intent for intent in intents if intent.action != IntentAction.NOOP and intent.size > 0
        ]
        if len(risk_intents) > self.ops.max_new_intents_per_cycle:
            return GuardDecision(
                ok=False,
                reason=SafeModeReason.RISK_LIMIT,
                detail=(
                    f"{len(risk_intents)} new risk intents exceeds "
                    f"HLCT_MAX_NEW_INTENTS_PER_CYCLE={self.ops.max_new_intents_per_cycle}"
                ),
            )
        pending_count = self.store.pending_intent_count(self.mode)
        if pending_count > self.ops.max_open_intents:
            return GuardDecision(
                ok=False,
                reason=SafeModeReason.RESTART_MID_FILL,
                detail=f"{pending_count} pending intents exceeds HLCT_MAX_OPEN_INTENTS={self.ops.max_open_intents}",
            )
        return GuardDecision(True, SafeModeReason.NONE, "")

    def check_intent(
        self,
        intent: FollowerIntent,
        *,
        projected_positions: dict[str, Position],
    ) -> GuardDecision:
        if intent.action == IntentAction.NOOP:
            if intent.status == IntentStatus.SKIPPED:
                reason = intent.reason.lower()
                if "metadata" in reason:
                    return GuardDecision(
                        False,
                        SafeModeReason.UNSUPPORTED_SYMBOL,
                        f"{intent.coin.upper()} metadata missing for skipped intent",
                    )
                if "mid" in reason or "price" in reason:
                    return GuardDecision(
                        False,
                        SafeModeReason.STALE_SOURCE,
                        f"{intent.coin.upper()} mid price missing for skipped intent",
                    )
            return GuardDecision(True, SafeModeReason.NONE, "")

        if self.store.has_execution_report_for_cloid(intent.cloid):
            return GuardDecision(
                ok=False,
                reason=SafeModeReason.DUPLICATE_INTENT,
                detail=f"{intent.cloid} already has execution evidence",
                terminal_skip=True,
            )

        existing = self.store.intent_by_cloid(intent.cloid)
        if existing is not None and existing["intent_id"] != intent.intent_id:
            return GuardDecision(
                ok=False,
                reason=SafeModeReason.DUPLICATE_INTENT,
                detail=f"{intent.cloid} already belongs to {existing['intent_id']}",
            )

        coin = intent.coin.upper()
        if coin not in self.allowlist:
            return GuardDecision(False, SafeModeReason.UNSUPPORTED_SYMBOL, f"{coin} is not allowed")
        meta = self.asset_meta.get(coin)
        if meta is None:
            return GuardDecision(False, SafeModeReason.UNSUPPORTED_SYMBOL, f"{coin} metadata missing")
        mid = self.mids.get(coin)
        if mid is None or mid <= 0:
            return GuardDecision(False, SafeModeReason.STALE_SOURCE, f"{coin} mid price missing")
        if intent.side not in {"buy", "sell"}:
            return GuardDecision(False, SafeModeReason.CONFIG_INVALID, f"invalid side {intent.side}")
        if intent.size <= 0:
            return GuardDecision(False, SafeModeReason.CONFIG_INVALID, "intent size must be positive")
        if intent.price is None or intent.price <= 0:
            return GuardDecision(False, SafeModeReason.CONFIG_INVALID, "intent price must be positive")

        notional = intent.size * mid
        if notional < MIN_PERP_NOTIONAL_USD:
            return GuardDecision(
                False,
                SafeModeReason.RISK_LIMIT,
                f"{coin} notional {notional} below exchange minimum {MIN_PERP_NOTIONAL_USD}",
                terminal_skip=True,
            )
        if notional > self.risk.max_notional_usd:
            return GuardDecision(
                False,
                SafeModeReason.RISK_LIMIT,
                f"{coin} notional {notional} exceeds cap {self.risk.max_notional_usd}",
            )

        current = projected_positions.get(coin, Position(coin=coin, size=Decimal("0")))
        signed_delta = intent.size if intent.side == "buy" else -intent.size
        next_size = current.size + signed_delta
        if intent.reduce_only and abs(next_size) > abs(current.size):
            return GuardDecision(
                False,
                SafeModeReason.RISK_LIMIT,
                f"{coin} reduce-only intent would increase exposure from {current.size} to {next_size}",
            )
        if not intent.reduce_only and intent.action == IntentAction.OPEN:
            max_buy = mid * (Decimal("1") + self.risk.slippage_bps / Decimal("10000"))
            min_sell = mid * (Decimal("1") - self.risk.slippage_bps / Decimal("10000"))
            if intent.side == "buy" and intent.price > max_buy:
                return GuardDecision(
                    False,
                    SafeModeReason.RISK_LIMIT,
                    f"{coin} buy price {intent.price} exceeds slippage bound {max_buy}",
                )
            if intent.side == "sell" and intent.price < min_sell:
                return GuardDecision(
                    False,
                    SafeModeReason.RISK_LIMIT,
                    f"{coin} sell price {intent.price} below slippage bound {min_sell}",
                )
        projected_notional = abs(next_size) * mid
        if projected_notional > self.risk.max_notional_usd:
            return GuardDecision(
                False,
                SafeModeReason.RISK_LIMIT,
                f"{coin} projected notional {projected_notional} exceeds cap {self.risk.max_notional_usd}",
            )
        gross_decision = self._projected_gross_decision(
            coin=coin,
            next_size=next_size,
            projected_positions=projected_positions,
        )
        if gross_decision is not None:
            return gross_decision
        return GuardDecision(True, SafeModeReason.NONE, "")

    def apply_projection(
        self, intent: FollowerIntent, projected_positions: dict[str, Position]
    ) -> None:
        if intent.action == IntentAction.NOOP or intent.size <= 0:
            return
        current = projected_positions.get(intent.coin, Position(coin=intent.coin, size=Decimal("0")))
        signed_delta = intent.size if intent.side == "buy" else -intent.size
        next_size = current.size + signed_delta
        if next_size == 0:
            projected_positions.pop(intent.coin, None)
            return
        projected_positions[intent.coin] = Position(
            coin=intent.coin,
            size=next_size,
            entry_px=intent.price or current.entry_px,
            leverage=current.leverage,
        )

    def kill_switch_path(self) -> Path:
        path = self.ops.kill_switch_path
        if path.is_absolute():
            return path
        return self.store.path.parent / path.name if str(path.parent) == "data" else Path.cwd() / path

    def _projected_gross_decision(
        self,
        *,
        coin: str,
        next_size: Decimal,
        projected_positions: dict[str, Position],
    ) -> GuardDecision | None:
        sizes: dict[str, Decimal] = {}
        for key, position in projected_positions.items():
            symbol = str(position.coin or key).upper()
            sizes[symbol] = sizes.get(symbol, Decimal("0")) + position.size
        if next_size == 0:
            sizes.pop(coin, None)
        else:
            sizes[coin] = next_size

        gross = Decimal("0")
        for symbol, size in sizes.items():
            if size == 0:
                continue
            if symbol not in self.allowlist:
                return GuardDecision(
                    False,
                    SafeModeReason.UNSUPPORTED_SYMBOL,
                    f"{symbol} existing projected exposure is not allowed",
                )
            mid = self.mids.get(symbol)
            if mid is None or mid <= 0:
                return GuardDecision(
                    False,
                    SafeModeReason.STALE_SOURCE,
                    f"{symbol} mid price missing for gross exposure check",
                )
            gross += abs(size) * mid

        if gross > self.risk.max_gross_exposure_usd:
            return GuardDecision(
                False,
                SafeModeReason.RISK_LIMIT,
                f"projected gross exposure {gross} exceeds cap {self.risk.max_gross_exposure_usd}",
            )
        return None
