from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from .cloid import deterministic_cloid
from .config import RiskConfig
from .models import (
    DesiredState,
    FollowerIntent,
    IntentAction,
    IntentStatus,
    Mode,
    Position,
    now_ms,
)
from .precision import aggressive_ioc_price, quantize_size


MIN_PERP_NOTIONAL_USD = Decimal("10")


@dataclass(frozen=True)
class AssetMeta:
    coin: str
    sz_decimals: int
    max_leverage: int | None = None


@dataclass(frozen=True)
class CopyResult:
    desired_state: DesiredState
    intents: list[FollowerIntent]
    blockers: list[str]
    sizing: dict[str, object]


class CopyEngine:
    def __init__(
        self,
        risk: RiskConfig,
        mode: Mode,
        follower_account: str = "",
        strategy_version: str = "copy-v1",
    ):
        self.risk = risk
        self.mode = mode
        self.follower_account = follower_account.lower()
        self.strategy_version = strategy_version

    def build_target_state(
        self,
        source_positions: dict[str, Position],
        *,
        asset_meta: dict[str, AssetMeta],
        mids: dict[str, Decimal],
        source_account_value: Decimal | None = None,
        follower_account_value: Decimal | None = None,
    ) -> tuple[dict[str, Position], list[str], dict[str, object]]:
        targets: dict[str, Position] = {}
        blockers: list[str] = []
        allowlist = {symbol.upper() for symbol in self.risk.allowed_symbols}
        scale, sizing = self._effective_scale(
            source_account_value=source_account_value,
            follower_account_value=follower_account_value,
        )

        for coin, source_position in source_positions.items():
            coin_upper = coin.upper()
            if coin_upper not in allowlist:
                blockers.append(f"{coin_upper} not in allowlist")
                continue
            meta = asset_meta.get(coin_upper)
            mid = mids.get(coin_upper)
            if meta is None:
                blockers.append(f"{coin_upper} missing exchange metadata")
                continue
            if mid is None or mid <= 0:
                blockers.append(f"{coin_upper} missing positive mid price")
                continue
            desired_leverage = source_position.leverage
            if desired_leverage is not None and desired_leverage <= 0:
                blockers.append(f"{coin_upper} source leverage {desired_leverage} is invalid")
                continue
            if desired_leverage is not None and desired_leverage > self.risk.max_leverage:
                blockers.append(
                    f"{coin_upper} source leverage {desired_leverage} exceeds cap "
                    f"{self.risk.max_leverage}"
                )
                continue
            if (
                desired_leverage is not None
                and meta.max_leverage is not None
                and desired_leverage > meta.max_leverage
            ):
                blockers.append(
                    f"{coin_upper} source leverage {desired_leverage} exceeds exchange max "
                    f"{meta.max_leverage}"
                )
                continue

            raw_target = source_position.size * scale
            target_size = quantize_size(raw_target, meta.sz_decimals)
            notional = abs(target_size) * mid
            if notional > self.risk.max_notional_usd:
                capped_size = self.risk.max_notional_usd / mid
                target_size = quantize_size(
                    capped_size.copy_sign(target_size), meta.sz_decimals
                )
                notional = abs(target_size) * mid
            if abs(target_size) < self.risk.min_order_size or notional < MIN_PERP_NOTIONAL_USD:
                target_size = Decimal("0")

            targets[coin_upper] = Position(
                coin=coin_upper,
                size=target_size,
                entry_px=source_position.entry_px,
                leverage=desired_leverage,
                updated_ms=now_ms(),
            )

        gross = self._gross_notional(targets, mids)
        if gross > self.risk.max_gross_exposure_usd:
            blockers.append(
                f"target gross exposure {gross} exceeds cap {self.risk.max_gross_exposure_usd}"
            )

        return targets, blockers, sizing

    def _effective_scale(
        self,
        *,
        source_account_value: Decimal | None,
        follower_account_value: Decimal | None,
    ) -> tuple[Decimal, dict[str, object]]:
        base = self.risk.fixed_multiplier
        sizing: dict[str, object] = {
            "mode": "fixed_multiplier",
            "fixed_multiplier": base,
            "equity_ratio": self.risk.equity_ratio,
            "balance_sizing_enabled": self.risk.balance_sizing_enabled,
            "source_account_value": source_account_value,
            "follower_account_value": follower_account_value,
            "raw_balance_scale": None,
            "balance_scale": None,
            "max_balance_scale": self.risk.max_balance_scale,
            "effective_scale": base,
            "detail": "fixed multiplier without account-value scaling",
        }
        if self.risk.equity_ratio is not None:
            sizing.update(
                {
                    "mode": "explicit_equity_ratio",
                    "effective_scale": self.risk.equity_ratio,
                    "detail": "HLCT_EQUITY_RATIO overrides automatic account-value sizing",
                }
            )
            return self.risk.equity_ratio, sizing
        if not self.risk.balance_sizing_enabled:
            sizing["detail"] = "automatic account-value sizing disabled"
            return base, sizing
        if (
            source_account_value is None
            or follower_account_value is None
            or source_account_value <= 0
            or follower_account_value <= 0
        ):
            sizing.update(
                {
                    "mode": "fixed_multiplier_waiting_for_balances",
                    "detail": "fresh source and follower accountValue snapshots are not both available",
                }
            )
            return base, sizing
        raw_balance_scale = follower_account_value / source_account_value
        balance_scale = min(raw_balance_scale, self.risk.max_balance_scale)
        effective_scale = base * balance_scale
        sizing.update(
            {
                "mode": "balance_scaled",
                "raw_balance_scale": raw_balance_scale,
                "balance_scale": balance_scale,
                "effective_scale": effective_scale,
                "detail": "fixed multiplier scaled by follower/source accountValue",
            }
        )
        return effective_scale, sizing

    @staticmethod
    def _gross_notional(
        positions: dict[str, Position], mids: dict[str, Decimal]
    ) -> Decimal:
        gross = Decimal("0")
        for coin, position in positions.items():
            if position.size == 0:
                continue
            mid = mids.get(coin.upper())
            if mid is None or mid <= 0:
                continue
            gross += abs(position.size) * mid
        return gross

    def plan(
        self,
        *,
        source_event_key: str,
        source_positions: dict[str, Position],
        follower_positions: dict[str, Position],
        asset_meta: dict[str, AssetMeta],
        mids: dict[str, Decimal],
        source_account_value: Decimal | None = None,
        follower_account_value: Decimal | None = None,
    ) -> CopyResult:
        target_positions, blockers, sizing = self.build_target_state(
            source_positions,
            asset_meta=asset_meta,
            mids=mids,
            source_account_value=source_account_value,
            follower_account_value=follower_account_value,
        )
        state_id = deterministic_cloid(
            "desired",
            source_event_key,
            self.mode.value,
            self.follower_account,
            self._stable_target_positions(target_positions),
        )
        desired = DesiredState(
            state_id=state_id,
            source_event_key=source_event_key,
            mode=self.mode,
            positions=target_positions,
            reason=f"scaled source exposure via {sizing['mode']}",
            created_ms=now_ms(),
        )
        intents: list[FollowerIntent] = []
        all_coins = set(target_positions) | set(follower_positions)
        for coin in sorted(all_coins):
            target = target_positions.get(coin, Position(coin=coin, size=Decimal("0")))
            current = follower_positions.get(coin, Position(coin=coin, size=Decimal("0")))
            coin_intents = self._plan_coin(
                coin=coin,
                target_size=target.size,
                current_size=current.size,
                source_event_key=source_event_key,
                asset_meta=asset_meta,
                mids=mids,
            )
            for intent in coin_intents:
                if intent.status != IntentStatus.SKIPPED:
                    continue
                if intent.reason == "missing metadata":
                    blockers.append(f"{coin} missing exchange metadata for follower delta")
                elif intent.reason == "missing mid price":
                    blockers.append(f"{coin} missing positive mid price for follower delta")
            intents.extend(coin_intents)
        return CopyResult(
            desired_state=desired,
            intents=intents,
            blockers=blockers,
            sizing=sizing,
        )

    @staticmethod
    def _stable_target_positions(positions: dict[str, Position]) -> dict[str, dict[str, object]]:
        return {
            coin.upper(): {
                "coin": position.coin.upper(),
                "size": position.size,
                "entry_px": position.entry_px,
                "leverage": position.leverage,
            }
            for coin, position in sorted(positions.items())
        }

    def _plan_coin(
        self,
        *,
        coin: str,
        target_size: Decimal,
        current_size: Decimal,
        source_event_key: str,
        asset_meta: dict[str, AssetMeta],
        mids: dict[str, Decimal],
    ) -> list[FollowerIntent]:
        if target_size == current_size:
            return []
        meta = asset_meta.get(coin)
        mid = mids.get(coin)
        if meta is None:
            return [
                self._intent(
                    action=IntentAction.NOOP,
                    coin=coin,
                    side="none",
                    size=Decimal("0"),
                    price=None,
                    reduce_only=False,
                    source_event_key=source_event_key,
                    reason="missing metadata",
                    status=IntentStatus.SKIPPED,
                )
            ]
        if mid is None or mid <= 0:
            return [
                self._intent(
                    action=IntentAction.NOOP,
                    coin=coin,
                    side="none",
                    size=Decimal("0"),
                    price=None,
                    reduce_only=False,
                    source_event_key=source_event_key,
                    reason="missing mid price",
                    status=IntentStatus.SKIPPED,
                )
            ]

        intents: list[FollowerIntent] = []
        if current_size != 0 and target_size != 0 and (current_size > 0) != (target_size > 0):
            close_side = "sell" if current_size > 0 else "buy"
            close_price = aggressive_ioc_price(
                mid,
                is_buy=close_side == "buy",
                slippage_bps=self.risk.close_slippage_bps,
                sz_decimals=meta.sz_decimals,
            )
            intents.append(
                self._intent(
                    action=IntentAction.CLOSE,
                    coin=coin,
                    side=close_side,
                    size=abs(current_size),
                    price=close_price,
                    reduce_only=True,
                    source_event_key=source_event_key,
                    reason="close before source-side flip",
                )
            )
            open_side = "buy" if target_size > 0 else "sell"
            open_price = aggressive_ioc_price(
                mid,
                is_buy=open_side == "buy",
                slippage_bps=self.risk.slippage_bps,
                sz_decimals=meta.sz_decimals,
            )
            intents.append(
                self._intent(
                    action=IntentAction.OPEN,
                    coin=coin,
                    side=open_side,
                    size=abs(target_size),
                    price=open_price,
                    reduce_only=False,
                    source_event_key=source_event_key,
                    reason="open after source-side flip",
                )
            )
            return intents

        delta = quantize_size(target_size - current_size, meta.sz_decimals)
        if delta == 0:
            return []
        notional = abs(delta) * mid
        if abs(delta) < self.risk.min_order_size or notional < MIN_PERP_NOTIONAL_USD:
            return [
                self._intent(
                    action=IntentAction.NOOP,
                    coin=coin,
                    side="none",
                    size=Decimal("0"),
                    price=None,
                    reduce_only=False,
                    source_event_key=source_event_key,
                    reason=f"delta below min size/notional: size={abs(delta)} notional={notional}",
                    status=IntentStatus.SKIPPED,
                )
            ]
        side = "buy" if delta > 0 else "sell"
        reducing = current_size != 0 and abs(target_size) < abs(current_size)
        slippage_bps = self.risk.close_slippage_bps if reducing else self.risk.slippage_bps
        price = aggressive_ioc_price(
            mid,
            is_buy=side == "buy",
            slippage_bps=slippage_bps,
            sz_decimals=meta.sz_decimals,
        )
        action = IntentAction.REDUCE if reducing else IntentAction.OPEN
        return [
            self._intent(
                action=action,
                coin=coin,
                side=side,
                size=abs(delta),
                price=price,
                reduce_only=reducing,
                source_event_key=source_event_key,
                reason="move follower toward desired target",
            )
        ]

    def _intent(
        self,
        *,
        action: IntentAction,
        coin: str,
        side: str,
        size: Decimal,
        price: Decimal | None,
        reduce_only: bool,
        source_event_key: str,
        reason: str,
        status: IntentStatus = IntentStatus.PENDING,
    ) -> FollowerIntent:
        cloid = deterministic_cloid(
            source_event_key,
            self.mode.value,
            self.follower_account,
            coin,
            action.value,
            side,
            size,
            price,
            reduce_only,
            self.strategy_version,
        )
        return FollowerIntent(
            intent_id=deterministic_cloid("intent", cloid),
            cloid=cloid,
            action=action,
            coin=coin,
            side=side,
            size=size,
            price=price,
            reduce_only=reduce_only,
            mode=self.mode,
            source_event_key=source_event_key,
            reason=reason,
            created_ms=now_ms(),
            status=status,
        )
