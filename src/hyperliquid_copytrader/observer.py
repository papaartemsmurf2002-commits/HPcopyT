from __future__ import annotations

import asyncio
import json
import urllib.request
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Protocol

from .cloid import deterministic_cloid
from .models import (
    OpenOrder,
    Position,
    SourceEvent,
    SourceEventType,
    now_ms,
    parse_decimal,
)
from .persistence import SQLiteStore
from .safety import ConsistencyShield


class InfoClient(Protocol):
    def info(self, payload: dict[str, Any]) -> Any:
        ...


class HyperliquidInfoClient:
    def __init__(self, base_url: str, timeout_s: float = 10.0):
        self.base_url = base_url.rstrip("/")
        self.timeout_s = timeout_s

    def info(self, payload: dict[str, Any]) -> Any:
        body = json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(
            self.base_url + "/info",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=self.timeout_s) as response:  # nosec B310
            return json.loads(response.read().decode("utf-8"))


@dataclass(frozen=True)
class SourceSnapshot:
    positions: dict[str, Position]
    open_orders: list[OpenOrder]
    mids: dict[str, Decimal]
    observed_ms: int
    state_key: str
    planning_key: str
    raw_state: dict[str, Any]


class SourceWebsocketMessageError(ValueError):
    pass


USER_ADDRESS_KEYS = {"user", "useraddress", "account", "accountaddress"}


def parse_clearinghouse_positions(payload: dict[str, Any], observed_ms: int | None = None) -> dict[str, Position]:
    positions: dict[str, Position] = {}
    for item in payload.get("assetPositions", []) or []:
        position = item.get("position", item)
        coin = str(position.get("coin", "")).upper()
        if not coin:
            continue
        leverage_raw = position.get("leverage")
        leverage: int | None = None
        if isinstance(leverage_raw, dict):
            value = leverage_raw.get("value")
            leverage = int(value) if value is not None else None
        elif leverage_raw is not None:
            leverage = int(leverage_raw)
        size = parse_decimal(position.get("szi", "0"))
        if size == 0:
            continue
        positions[coin] = Position(
            coin=coin,
            size=size,
            entry_px=parse_decimal(position.get("entryPx")) if position.get("entryPx") else None,
            leverage=leverage,
            updated_ms=observed_ms or now_ms(),
        )
    return positions


def parse_open_orders(payload: list[dict[str, Any]] | dict[str, Any], observed_ms: int | None = None) -> list[OpenOrder]:
    raw_orders = payload.get("orders", []) if isinstance(payload, dict) else payload
    orders: list[OpenOrder] = []
    for order in raw_orders or []:
        coin = str(order.get("coin", "")).upper()
        if not coin:
            continue
        is_buy = order.get("isBuy")
        side = _normalize_order_side(order.get("side") or order.get("dir"), is_buy)
        orders.append(
            OpenOrder(
                coin=coin,
                side=side,
                size=parse_decimal(order.get("sz", order.get("origSz", "0"))),
                price=parse_decimal(order.get("limitPx", order.get("px"))) if order.get("limitPx", order.get("px")) else None,
                oid=int(order["oid"]) if order.get("oid") is not None else None,
                cloid=str(order.get("cloid")).lower() if order.get("cloid") else None,
                reduce_only=bool(order.get("reduceOnly", False)),
                updated_ms=observed_ms or now_ms(),
            )
        )
    return orders


def source_state_key(
    source_wallet: str,
    positions: dict[str, Position],
    open_orders: list[OpenOrder],
) -> str:
    return deterministic_cloid(
        "source-state",
        source_wallet.lower(),
        _stable_positions(positions),
        _stable_open_orders(open_orders),
    )


def source_planning_exposure_key(source_wallet: str, positions: dict[str, Position]) -> str:
    return deterministic_cloid(
        "source-planning-exposure",
        source_wallet.lower(),
        _stable_positions(positions),
    )


def source_planning_key(
    source_wallet: str,
    *,
    planning_exposure_key: str,
    event_key: str,
    previous: tuple[str, str] | None = None,
) -> str:
    if previous is not None:
        previous_exposure_key, previous_planning_key = previous
        if previous_exposure_key == planning_exposure_key:
            return previous_planning_key
    return deterministic_cloid(
        "source-planning-epoch",
        source_wallet.lower(),
        planning_exposure_key,
        event_key,
    )


def _stable_positions(positions: dict[str, Position]) -> dict[str, dict[str, Any]]:
    return {
        coin.upper(): {
            "coin": position.coin.upper(),
            "size": position.size,
            "entry_px": position.entry_px,
            "leverage": position.leverage,
        }
        for coin, position in sorted(positions.items())
    }


def _stable_open_orders(open_orders: list[OpenOrder]) -> list[dict[str, Any]]:
    orders = [
        {
            "coin": order.coin.upper(),
            "side": order.side.lower(),
            "size": order.size,
            "price": order.price,
            "oid": order.oid,
            "cloid": order.cloid.lower() if order.cloid else None,
            "reduce_only": order.reduce_only,
        }
        for order in open_orders
    ]
    return sorted(
        orders,
        key=lambda order: (
            order["coin"],
            order["side"],
            str(order["size"]),
            str(order["price"]),
            order["oid"] if order["oid"] is not None else -1,
            order["cloid"] or "",
            order["reduce_only"],
        ),
    )


def _normalize_order_side(side_raw: Any, is_buy: Any = None) -> str:
    if is_buy is True:
        return "buy"
    if is_buy is False:
        return "sell"
    side = str(side_raw or "").strip().lower()
    if side in {"b", "bid", "buy"} or "long" in side:
        return "buy"
    if side in {"a", "ask", "sell"} or "short" in side:
        return "sell"
    return side


def normalize_ws_message(source_wallet: str, message: dict[str, Any]) -> SourceEvent:
    if not isinstance(message, dict):
        raise SourceWebsocketMessageError("websocket message is not an object")
    source_wallet = source_wallet.lower()
    channel = str(message.get("channel", "unknown"))
    data = message.get("data", {})
    observed = now_ms()
    event_type_by_channel = {
        "userEvents": SourceEventType.FILL,
        "userFills": SourceEventType.FILL,
        "orderUpdates": SourceEventType.OPEN_ORDER,
        "clearinghouseState": SourceEventType.POSITION,
        "openOrders": SourceEventType.OPEN_ORDER,
    }
    event_type = event_type_by_channel.get(channel)
    if event_type is None:
        raise SourceWebsocketMessageError(f"unsupported source websocket channel: {channel}")
    if data is None or data == "":
        raise SourceWebsocketMessageError(f"{channel} websocket message has empty data")
    explicit_users = _explicit_user_addresses(data) | _explicit_user_addresses(
        {key: message.get(key) for key in ("user", "userAddress", "account", "accountAddress")}
    )
    mismatched_users = sorted(user for user in explicit_users if user != source_wallet)
    if mismatched_users:
        raise SourceWebsocketMessageError(
            f"{channel} websocket user mismatch: expected {source_wallet}, got {mismatched_users}"
        )

    exchange_ts = 0
    if isinstance(data, dict):
        exchange_ts = int(data.get("time") or data.get("T") or data.get("timestamp") or 0)
    elif isinstance(data, list) and data and isinstance(data[0], dict):
        exchange_ts = int(data[0].get("time") or data[0].get("T") or 0)
    else:
        raise SourceWebsocketMessageError(f"{channel} websocket data shape is unsupported")
    if exchange_ts <= 0:
        raise SourceWebsocketMessageError(f"{channel} websocket message is missing timestamp")
    key = deterministic_cloid("source-ws", source_wallet.lower(), channel, data)
    return SourceEvent(
        idempotency_key=key,
        event_type=event_type,
        source_wallet=source_wallet.lower(),
        exchange_ts_ms=exchange_ts,
        observed_ts_ms=observed,
        payload=message,
    )


def _explicit_user_addresses(value: Any) -> set[str]:
    if isinstance(value, dict):
        found: set[str] = set()
        for key, item in value.items():
            if key.replace("_", "").replace("-", "").lower() in USER_ADDRESS_KEYS:
                if isinstance(item, str) and _looks_like_address(item):
                    found.add(item.lower())
                continue
            found.update(_explicit_user_addresses(item))
        return found
    if isinstance(value, list):
        found: set[str] = set()
        for item in value:
            found.update(_explicit_user_addresses(item))
        return found
    return set()


def _looks_like_address(value: str) -> bool:
    lowered = value.lower()
    return (
        len(lowered) == 42
        and lowered.startswith("0x")
        and all(char in "0123456789abcdef" for char in lowered[2:])
    )


class SourceObserver:
    def __init__(
        self,
        *,
        source_wallet: str,
        info_client: InfoClient,
        store: SQLiteStore,
        ws_url: str | None = None,
        shield: ConsistencyShield | None = None,
    ):
        self.source_wallet = source_wallet.lower()
        self.info_client = info_client
        self.store = store
        self.ws_url = ws_url
        self.shield = shield

    def reconcile_once(self) -> SourceSnapshot:
        observed = now_ms()
        state = self.info_client.info({"type": "clearinghouseState", "user": self.source_wallet})
        open_orders = self.info_client.info({"type": "openOrders", "user": self.source_wallet})
        mids_raw = self.info_client.info({"type": "allMids"})
        mids = {str(k).upper(): Decimal(str(v)) for k, v in dict(mids_raw).items()}
        positions = parse_clearinghouse_positions(state, observed)
        orders = parse_open_orders(open_orders, observed)
        state_key = source_state_key(self.source_wallet, positions, orders)
        planning_exposure_key = source_planning_exposure_key(self.source_wallet, positions)
        event_key = deterministic_cloid("source-reconcile", self.source_wallet, observed, positions, orders)
        planning_key = source_planning_key(
            self.source_wallet,
            planning_exposure_key=planning_exposure_key,
            event_key=event_key,
            previous=self._previous_planning_identity(),
        )
        event = SourceEvent(
            idempotency_key=event_key,
            event_type=SourceEventType.RECONCILE,
            source_wallet=self.source_wallet,
            exchange_ts_ms=observed,
            observed_ts_ms=observed,
            payload={
                "positions": positions,
                "open_orders": orders,
                "mids": mids_raw,
                "state_key": state_key,
                "planning_exposure_key": planning_exposure_key,
                "planning_key": planning_key,
            },
        )
        self.store.append_source_event(event)
        return SourceSnapshot(
            positions=positions,
            open_orders=orders,
            mids=mids,
            observed_ms=observed,
            state_key=state_key,
            planning_key=planning_key,
            raw_state={"clearinghouseState": state, "openOrders": open_orders, "allMids": mids_raw},
        )

    def _previous_planning_identity(self) -> tuple[str, str] | None:
        rows = self.store.recent("source_events", 1)
        if not rows:
            return None
        try:
            event_payload = json.loads(rows[0]["payload_json"])
        except (TypeError, json.JSONDecodeError):
            return None
        payload = event_payload.get("payload") if isinstance(event_payload, dict) else None
        if not isinstance(payload, dict):
            return None
        exposure_key = payload.get("planning_exposure_key")
        planning_key = payload.get("planning_key")
        if not isinstance(exposure_key, str) or not isinstance(planning_key, str):
            return None
        return exposure_key, planning_key

    def record_source_event(self, event: SourceEvent) -> bool:
        already_seen = self.store.has_source_event(event.idempotency_key)
        if self.shield is not None:
            self.shield.observe_source_event(event, already_seen=already_seen)
        if already_seen:
            return False
        return self.store.append_source_event(event)

    def record_ws_message(self, message: dict[str, Any]) -> bool:
        try:
            event = normalize_ws_message(self.source_wallet, message)
        except SourceWebsocketMessageError as exc:
            if self.shield is not None:
                self.shield.missed_event_gap(f"unsupported source websocket message: {exc}")
            raise
        return self.record_source_event(event)

    async def observe_websocket(self, stop_after_messages: int | None = None) -> None:
        if not self.ws_url:
            raise RuntimeError("ws_url is required for websocket observation")

        subscriptions = [
            {"type": "orderUpdates", "user": self.source_wallet},
            {"type": "userEvents", "user": self.source_wallet},
            {"type": "userFills", "user": self.source_wallet, "aggregateByTime": False},
            {"type": "openOrders", "user": self.source_wallet},
            {"type": "clearinghouseState", "user": self.source_wallet},
        ]
        seen = 0
        try:
            import websockets

            async with websockets.connect(self.ws_url, ping_interval=None) as ws:
                for subscription in subscriptions:
                    await ws.send(json.dumps({"method": "subscribe", "subscription": subscription}))
                while stop_after_messages is None or seen < stop_after_messages:
                    try:
                        raw = await asyncio.wait_for(ws.recv(), timeout=55)
                    except TimeoutError:
                        await ws.send(json.dumps({"method": "ping"}))
                        continue
                    message = json.loads(raw)
                    if message.get("channel") in {"subscriptionResponse", "pong"}:
                        continue
                    self.record_ws_message(message)
                    seen += 1
        except SourceWebsocketMessageError:
            raise
        except Exception as exc:
            if self.shield is not None:
                self.shield.websocket_disconnect(f"source websocket disconnected: {exc}")
            raise
