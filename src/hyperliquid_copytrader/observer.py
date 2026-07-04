from __future__ import annotations

import asyncio
import inspect
import json
import urllib.request
from collections.abc import Awaitable, Callable, Iterable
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


@dataclass(frozen=True)
class FillBackfillReport:
    start_time_ms: int
    end_time_ms: int
    pages: int
    fetched: int
    inserted: int
    duplicates: int
    warnings: list[str]


@dataclass(frozen=True)
class SourceGapBackfillReport:
    start_time_ms: int
    end_time_ms: int
    pages: int
    fetched: int
    inserted: int
    duplicates: int
    warnings: list[str]
    fills: FillBackfillReport
    twap_slice_fills: FillBackfillReport


class SourceWebsocketMessageError(ValueError):
    pass


SourceEventCallback = Callable[[SourceEvent, bool], Awaitable[None] | None]


@dataclass(frozen=True)
class WsEventClassification:
    event_type: SourceEventType
    subtype: str
    timestamp_required: bool
    summary: dict[str, Any]


USER_ADDRESS_KEYS = {"user", "useraddress", "account", "accountaddress"}
TIMESTAMP_KEYS = {"time", "T", "timestamp", "statusTimestamp"}
EXCHANGE_TIMESTAMP_CHANNELS = {
    "orderUpdates",
    "userEvents",
    "userFills",
    "userFundings",
    "userNonFundingLedgerUpdates",
    "userTwapHistory",
    "userTwapSliceFills",
}
WEBSOCKET_CONNECTION_BANNER = "Websocket connection established."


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
    classification = classify_ws_source_event(channel, data)
    if data is None or data == "":
        raise SourceWebsocketMessageError(f"{channel} websocket message has empty data")
    explicit_users = _explicit_user_addresses(
        {key: message.get(key) for key in ("user", "userAddress", "account", "accountAddress")}
    )
    if channel == "userNonFundingLedgerUpdates":
        explicit_users.update(_top_level_user_addresses(data))
    else:
        explicit_users.update(_explicit_user_addresses(data))
    if channel == "userEvents":
        explicit_users.update(_user_event_owner_addresses(data))
    mismatched_users = sorted(user for user in explicit_users if user != source_wallet)
    if mismatched_users:
        raise SourceWebsocketMessageError(
            f"{channel} websocket user mismatch: expected {source_wallet}, got {mismatched_users}"
        )

    if not isinstance(data, dict | list) and channel != "notification":
        raise SourceWebsocketMessageError(f"{channel} websocket data shape is unsupported")
    exchange_ts = _extract_channel_exchange_timestamp(channel, data)
    timestamp_source = "exchange"
    if exchange_ts <= 0 and not classification.timestamp_required:
        exchange_ts = observed
        timestamp_source = "observed"
    if exchange_ts <= 0:
        raise SourceWebsocketMessageError(f"{channel} websocket message is missing timestamp")
    key = deterministic_cloid("source-ws", source_wallet.lower(), channel, classification.subtype, data)
    return SourceEvent(
        idempotency_key=key,
        event_type=classification.event_type,
        source_wallet=source_wallet.lower(),
        exchange_ts_ms=exchange_ts,
        observed_ts_ms=observed,
        payload={
            "channel": channel,
            "data": data,
            "event_subtype": classification.subtype,
            "timestamp_source": timestamp_source,
            **classification.summary,
            "raw_message": message,
        },
    )


def classify_ws_source_event(channel: str, data: Any) -> WsEventClassification:
    if channel == "userFills":
        subtype = "fill_snapshot" if _is_snapshot(data) else "fill"
        return _classified(
            SourceEventType.FILL,
            subtype,
            data,
            timestamp_required=_collection_has_items(data, "fills"),
        )
    if channel == "userTwapSliceFills":
        subtype = "twap_slice_fill_snapshot" if _is_snapshot(data) else "twap_slice_fill"
        return _classified(
            SourceEventType.FILL,
            subtype,
            data,
            timestamp_required=_collection_has_items(data, "twapSliceFills"),
        )
    if channel == "userFundings":
        subtype = "funding_snapshot" if _is_snapshot(data) else "funding"
        return _classified(
            SourceEventType.SNAPSHOT,
            subtype,
            data,
            timestamp_required=_collection_has_items(data, "fundings"),
        )
    if channel == "userNonFundingLedgerUpdates":
        ledger_types = _ledger_update_types(data)
        subtype = "ledger_update" + (":" + ",".join(ledger_types) if ledger_types else "")
        event_type = SourceEventType.POSITION if "liquidation" in ledger_types else SourceEventType.SNAPSHOT
        return _classified(
            event_type,
            subtype,
            data,
            timestamp_required=_collection_has_items(
                data,
                "nonFundingLedgerUpdates",
                "updates",
            ),
        )
    if channel == "userTwapHistory":
        statuses = _unique_strings(_collect_values(data, {"status"}), lowercase=True)
        subtype = "twap_history" + (":" + ",".join(statuses) if statuses else "")
        return _classified(
            SourceEventType.SNAPSHOT,
            subtype,
            data,
            timestamp_required=_collection_has_items(data, "history"),
        )
    if channel == "twapStates":
        return _classified(SourceEventType.SNAPSHOT, "twap_state_snapshot", data, timestamp_required=False)
    if channel == "activeAssetData":
        return _classified(SourceEventType.LEVERAGE, "active_asset_data", data, timestamp_required=False)
    if channel == "notification":
        return _classified(SourceEventType.SNAPSHOT, "account_notification", data, timestamp_required=False)
    if channel in {"webData", "webData2", "webData3"}:
        return _classified(SourceEventType.SNAPSHOT, "web_data_snapshot", data, timestamp_required=False)
    if channel == "spotState":
        return _classified(SourceEventType.SNAPSHOT, "spot_state_snapshot", data, timestamp_required=False)
    if channel == "allDexsClearinghouseState":
        return _classified(
            SourceEventType.SNAPSHOT,
            "all_dexs_position_snapshot",
            data,
            timestamp_required=False,
        )
    if channel == "userEvents":
        if not isinstance(data, dict):
            raise SourceWebsocketMessageError("userEvents websocket data shape is unsupported")
        if "fills" in data:
            subtype = "fill_snapshot" if _is_snapshot(data) else "fill"
            return _classified(
                SourceEventType.FILL,
                subtype,
                data,
                timestamp_required=_collection_has_items(data, "fills"),
            )
        if "funding" in data:
            return _classified(SourceEventType.SNAPSHOT, "funding", data, timestamp_required=True)
        if "liquidation" in data:
            return _classified(SourceEventType.POSITION, "liquidation", data, timestamp_required=False)
        if "nonUserCancel" in data:
            return _classified(SourceEventType.CANCEL, "non_user_cancel", data, timestamp_required=False)
        raise SourceWebsocketMessageError("unsupported userEvents websocket event")
    if channel == "orderUpdates":
        statuses = _unique_strings(_collect_values(data, {"status"}), lowercase=True)
        subtype = "order_update" + (":" + ",".join(statuses) if statuses else "")
        return _classified(
            _order_update_event_type(statuses),
            subtype,
            data,
            timestamp_required=_collection_has_items(data),
        )
    if channel == "clearinghouseState":
        return _classified(SourceEventType.POSITION, "position_snapshot", data, timestamp_required=False)
    if channel == "openOrders":
        return _classified(SourceEventType.OPEN_ORDER, "open_order_snapshot", data, timestamp_required=False)
    raise SourceWebsocketMessageError(f"unsupported source websocket channel: {channel}")


def _classified(
    event_type: SourceEventType,
    subtype: str,
    data: Any,
    *,
    timestamp_required: bool,
) -> WsEventClassification:
    return WsEventClassification(
        event_type=event_type,
        subtype=subtype,
        timestamp_required=timestamp_required,
        summary=_ws_event_summary(data, subtype),
    )


def _ws_event_summary(data: Any, subtype: str) -> dict[str, Any]:
    return {
        "event_count": _event_count(data, subtype),
        "coins": _unique_strings(_collect_values(data, {"coin"}), uppercase=True),
        "oids": _unique_strings(_collect_values(data, {"oid"})),
        "cloids": _unique_strings(_collect_values(data, {"cloid"}), lowercase=True),
        "statuses": _unique_strings(_collect_values(data, {"status"}), lowercase=True),
        "sides": _unique_strings(_collect_values(data, {"side", "dir"})),
        "hashes": _unique_strings(_collect_values(data, {"hash"}), lowercase=True),
        "twap_ids": _unique_strings(_collect_values(data, {"twapId"})),
        "ledger_types": _ledger_update_types(data),
        "dexs": _dex_names(data),
        "leverage": _leverage_summary(data),
        "available_to_trade": _numeric_pair_summary(data, "availableToTrade"),
        "max_trade_sizes": _numeric_pair_summary(data, "maxTradeSzs"),
        "is_snapshot": _is_snapshot(data),
    }


def _event_count(data: Any, subtype: str) -> int:
    if isinstance(data, list):
        return len(data)
    if not isinstance(data, dict):
        return 1
    if subtype in {"fill", "fill_snapshot"}:
        fills = data.get("fills", data)
        return len(fills) if isinstance(fills, list) else 1
    if subtype == "non_user_cancel":
        cancels = data.get("nonUserCancel", [])
        return len(cancels) if isinstance(cancels, list) else 1
    if subtype == "position_snapshot":
        positions = data.get("assetPositions", [])
        return len(positions) if isinstance(positions, list) else 1
    if subtype == "open_order_snapshot":
        orders = data.get("orders", [])
        return len(orders) if isinstance(orders, list) else 1
    if subtype.startswith("funding"):
        fundings = data.get("fundings", data)
        return len(fundings) if isinstance(fundings, list) else 1
    if subtype.startswith("ledger_update"):
        updates = data.get("nonFundingLedgerUpdates", data.get("updates", data))
        return len(updates) if isinstance(updates, list) else 1
    if subtype.startswith("twap_slice_fill"):
        fills = data.get("twapSliceFills", data)
        return len(fills) if isinstance(fills, list) else 1
    if subtype.startswith("twap_history"):
        history = data.get("history", data)
        return len(history) if isinstance(history, list) else 1
    if subtype == "twap_state_snapshot":
        states = data.get("states", data)
        return len(states) if isinstance(states, list) else 1
    if subtype == "spot_state_snapshot":
        spot_state = data.get("spotState", data)
        balances = spot_state.get("balances", []) if isinstance(spot_state, dict) else []
        return len(balances) if isinstance(balances, list) else 1
    if subtype == "all_dexs_position_snapshot":
        return _all_dex_position_count(data)
    if subtype == "web_data_snapshot":
        dex_states = data.get("perpDexStates", []) if isinstance(data, dict) else []
        return len(dex_states) if isinstance(dex_states, list) else 1
    if subtype == "active_asset_data":
        return 1
    return 1


def _leverage_summary(data: Any) -> str:
    if not isinstance(data, dict):
        return ""
    leverage = data.get("leverage")
    if isinstance(leverage, dict):
        leverage_type = str(leverage.get("type") or "").strip()
        value = leverage.get("value")
        if leverage_type and value not in (None, ""):
            return f"{leverage_type}:{value}"
        if leverage_type:
            return leverage_type
        if value not in (None, ""):
            return str(value)
        return ""
    if leverage not in (None, ""):
        return str(leverage)
    return ""


def _numeric_pair_summary(data: Any, key: str) -> str:
    if not isinstance(data, dict):
        return ""
    value = data.get(key)
    if not isinstance(value, list | tuple):
        return ""
    return "/".join(str(item) for item in value)


def _all_dex_position_count(data: Any) -> int:
    if not isinstance(data, dict):
        return 1
    states = data.get("clearinghouseStates", {})
    if not isinstance(states, dict):
        return 1
    count = 0
    for state in states.values():
        if isinstance(state, dict):
            positions = state.get("assetPositions", [])
            if isinstance(positions, list):
                count += len(positions)
    return count


def _dex_names(data: Any) -> list[str]:
    names = set(_unique_strings(_collect_values(data, {"dex"}), lowercase=True))
    if isinstance(data, dict) and isinstance(data.get("clearinghouseStates"), dict):
        names.update(str(key).lower() for key in data["clearinghouseStates"] if str(key).strip())
    return sorted(names)


def _ledger_update_types(data: Any) -> list[str]:
    updates: list[Any]
    if isinstance(data, dict):
        raw_updates = (
            data["nonFundingLedgerUpdates"]
            if "nonFundingLedgerUpdates" in data
            else data.get("updates")
        )
        updates = raw_updates if isinstance(raw_updates, list) else [data]
    elif isinstance(data, list):
        updates = data
    else:
        updates = [data]
    types: list[Any] = []
    for update in updates:
        if isinstance(update, dict):
            delta = update.get("delta", update)
            if isinstance(delta, dict):
                types.append(delta.get("type"))
    return _unique_strings(types, lowercase=True)


def _order_update_event_type(statuses: list[str]) -> SourceEventType:
    if any(
        status in {"canceled", "scheduledcancel"} or status.endswith("canceled")
        for status in statuses
    ):
        return SourceEventType.CANCEL
    return SourceEventType.OPEN_ORDER


def _channel_uses_exchange_timestamps(channel: str) -> bool:
    return channel in EXCHANGE_TIMESTAMP_CHANNELS


def _extract_channel_exchange_timestamp(channel: str, data: Any) -> int:
    if not _channel_uses_exchange_timestamps(channel):
        return 0
    if channel == "orderUpdates":
        return _extract_record_timestamp(data, "statusTimestamp")
    if channel == "userTwapHistory":
        return _extract_record_timestamp(_twap_history_records(data), "time")
    return _extract_exchange_timestamp(data)


def _twap_history_records(value: Any) -> list[Any]:
    if isinstance(value, dict):
        history = value.get("history")
        if isinstance(history, list):
            return history
        return [value]
    if isinstance(value, list):
        return value
    return []


def _extract_record_timestamp(value: Any, key: str) -> int:
    records = value if isinstance(value, list) else [value]
    timestamps = [
        timestamp
        for record in records
        if isinstance(record, dict)
        for timestamp in [_as_positive_int(record.get(key))]
        if timestamp
    ]
    return max(timestamps, default=0)


def _extract_exchange_timestamp(value: Any) -> int:
    timestamps: list[int] = []
    _collect_timestamps(value, timestamps)
    return max(timestamps, default=0)


def _collect_timestamps(value: Any, timestamps: list[int]) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            if key in TIMESTAMP_KEYS:
                timestamp = _as_positive_int(item)
                if timestamp:
                    timestamps.append(timestamp)
            _collect_timestamps(item, timestamps)
        return
    if isinstance(value, list):
        for item in value:
            _collect_timestamps(item, timestamps)


def _collect_values(value: Any, keys: set[str]) -> list[Any]:
    found: list[Any] = []
    normalized_keys = {key.lower() for key in keys}
    if isinstance(value, dict):
        for key, item in value.items():
            if key.lower() in normalized_keys and item is not None and item != "":
                found.append(item)
            found.extend(_collect_values(item, keys))
    elif isinstance(value, list):
        for item in value:
            found.extend(_collect_values(item, keys))
    return found


def _unique_strings(
    values: list[Any],
    *,
    uppercase: bool = False,
    lowercase: bool = False,
) -> list[str]:
    result: set[str] = set()
    for value in values:
        if isinstance(value, dict | list):
            continue
        text = str(value).strip()
        if not text:
            continue
        if uppercase:
            text = text.upper()
        elif lowercase:
            text = text.lower()
        result.add(text)
    return sorted(result)


def _is_snapshot(data: Any) -> bool:
    return isinstance(data, dict) and data.get("isSnapshot") is True


def _collection_has_items(data: Any, *keys: str) -> bool:
    if isinstance(data, list):
        return len(data) > 0
    if not isinstance(data, dict):
        return True
    for key in keys:
        value = data.get(key)
        if isinstance(value, list):
            return len(value) > 0
    return True


def _as_positive_int(value: Any) -> int:
    try:
        timestamp = int(value)
    except (TypeError, ValueError):
        return 0
    return timestamp if timestamp > 0 else 0


def normalize_fill_backfill(source_wallet: str, fill: dict[str, Any]) -> SourceEvent:
    if not isinstance(fill, dict):
        raise SourceWebsocketMessageError("backfilled fill is not an object")
    source_wallet = source_wallet.lower()
    exchange_ts = _as_positive_int(fill.get("time") or fill.get("T") or fill.get("timestamp"))
    if exchange_ts <= 0:
        raise SourceWebsocketMessageError("backfilled fill is missing timestamp")
    explicit_users = _explicit_user_addresses(fill)
    mismatched_users = sorted(user for user in explicit_users if user != source_wallet)
    if mismatched_users:
        raise SourceWebsocketMessageError(
            f"backfilled fill user mismatch: expected {source_wallet}, got {mismatched_users}"
        )
    key = deterministic_cloid(
        "source-fill-backfill",
        source_wallet,
        fill.get("hash"),
        fill.get("tid"),
        fill.get("oid"),
        exchange_ts,
        fill,
    )
    summary = _ws_event_summary(fill, "fill_backfill")
    return SourceEvent(
        idempotency_key=key,
        event_type=SourceEventType.FILL,
        source_wallet=source_wallet,
        exchange_ts_ms=exchange_ts,
        observed_ts_ms=now_ms(),
        payload={
            "channel": "userFillsByTime",
            "data": fill,
            "event_subtype": "fill_backfill",
            "timestamp_source": "exchange",
            **summary,
            "raw_fill": fill,
        },
    )


def normalize_twap_slice_fill_backfill(source_wallet: str, slice_fill: dict[str, Any]) -> SourceEvent:
    if not isinstance(slice_fill, dict):
        raise SourceWebsocketMessageError("backfilled TWAP slice fill is not an object")
    source_wallet = source_wallet.lower()
    exchange_ts = _extract_exchange_timestamp(slice_fill)
    if exchange_ts <= 0:
        raise SourceWebsocketMessageError("backfilled TWAP slice fill is missing timestamp")
    explicit_users = _explicit_user_addresses(slice_fill)
    mismatched_users = sorted(user for user in explicit_users if user != source_wallet)
    if mismatched_users:
        raise SourceWebsocketMessageError(
            f"backfilled TWAP slice fill user mismatch: expected {source_wallet}, got {mismatched_users}"
        )
    fill = slice_fill.get("fill", {}) if isinstance(slice_fill.get("fill"), dict) else {}
    key = deterministic_cloid(
        "source-twap-slice-backfill",
        source_wallet,
        slice_fill.get("twapId"),
        fill.get("hash"),
        fill.get("tid"),
        fill.get("oid"),
        exchange_ts,
        slice_fill,
    )
    summary = _ws_event_summary({"twapSliceFills": [slice_fill]}, "twap_slice_fill_backfill")
    return SourceEvent(
        idempotency_key=key,
        event_type=SourceEventType.FILL,
        source_wallet=source_wallet,
        exchange_ts_ms=exchange_ts,
        observed_ts_ms=now_ms(),
        payload={
            "channel": "userTwapSliceFillsByTime",
            "data": slice_fill,
            "event_subtype": "twap_slice_fill_backfill",
            "timestamp_source": "exchange",
            **summary,
            "raw_twap_slice_fill": slice_fill,
        },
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


def _top_level_user_addresses(value: Any) -> set[str]:
    if not isinstance(value, dict):
        return set()
    return _explicit_user_addresses(
        {key: value.get(key) for key in ("user", "userAddress", "account", "accountAddress")}
    )


def _user_event_owner_addresses(value: Any) -> set[str]:
    if not isinstance(value, dict):
        return set()
    liquidation = value.get("liquidation")
    if not isinstance(liquidation, dict):
        return set()
    found: set[str] = set()
    for key in ("liquidated_user", "liquidatedUser"):
        user = liquidation.get(key)
        if isinstance(user, str) and _looks_like_address(user):
            found.add(user.lower())
    return found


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
        active_asset_symbols: Iterable[str] = (),
        websocket_idle_timeout_ms: int = 55_000,
        websocket_heartbeat_timeout_ms: int = 5_000,
    ):
        self.source_wallet = source_wallet.lower()
        self.info_client = info_client
        self.store = store
        self.ws_url = ws_url
        self.shield = shield
        self.active_asset_symbols = _normalized_symbols(active_asset_symbols)
        self.websocket_idle_timeout_ms = websocket_idle_timeout_ms
        self.websocket_heartbeat_timeout_ms = websocket_heartbeat_timeout_ms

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
        if self.shield is not None and not _is_recovered_backfill_event(event):
            result = self.shield.observe_source_event(event, already_seen=already_seen)
            if not result.ok:
                raise SourceWebsocketMessageError(
                    f"source event rejected by consistency shield: {result.detail}"
                )
        if already_seen:
            return False
        return self.store.append_source_event(event)

    def record_ws_message(self, message: dict[str, Any]) -> bool:
        _, inserted = self.record_ws_message_event(message)
        return inserted

    def record_ws_message_event(self, message: dict[str, Any]) -> tuple[SourceEvent, bool]:
        try:
            event = normalize_ws_message(self.source_wallet, message)
        except SourceWebsocketMessageError as exc:
            if self.shield is not None:
                self.shield.missed_event_gap(f"unsupported source websocket message: {exc}")
            raise
        return event, self.record_source_event(event)

    def backfill_fills_by_time(
        self,
        *,
        start_time_ms: int,
        end_time_ms: int | None = None,
        max_pages: int = 5,
    ) -> FillBackfillReport:
        if start_time_ms < 0:
            raise ValueError("start_time_ms cannot be negative")
        if max_pages <= 0:
            raise ValueError("max_pages must be positive")
        end = end_time_ms if end_time_ms is not None else now_ms()
        if end < start_time_ms:
            raise ValueError("end_time_ms cannot be before start_time_ms")
        page_start = start_time_ms
        pages = 0
        fetched = 0
        inserted = 0
        duplicates = 0
        warnings: list[str] = []
        completed = False
        while page_start <= end and pages < max_pages:
            payload = {
                "type": "userFillsByTime",
                "user": self.source_wallet,
                "startTime": page_start,
                "endTime": end,
                "aggregateByTime": False,
            }
            fills = self.info_client.info(payload)
            if not isinstance(fills, list):
                detail = "userFillsByTime response is not a list"
                if self.shield is not None:
                    self.shield.missed_event_gap(detail)
                raise SourceWebsocketMessageError(detail)
            pages += 1
            if not fills:
                completed = True
                break
            fetched += len(fills)
            max_seen_ts = page_start
            for fill in sorted(fills, key=lambda item: _extract_exchange_timestamp(item)):
                try:
                    event = normalize_fill_backfill(self.source_wallet, fill)
                except SourceWebsocketMessageError as exc:
                    detail = f"userFillsByTime returned malformed fill: {exc}"
                    if self.shield is not None:
                        self.shield.missed_event_gap(detail)
                    raise SourceWebsocketMessageError(detail) from exc
                max_seen_ts = max(max_seen_ts, event.exchange_ts_ms)
                if self.record_source_event(event):
                    inserted += 1
                else:
                    duplicates += 1
            if len(fills) < 2000:
                completed = True
                break
            if max_seen_ts <= page_start:
                warnings.append(
                    "userFillsByTime page was full but timestamps did not advance; "
                    "fill backfill may be incomplete"
                )
                break
            page_start = max_seen_ts + 1
        if not completed and page_start <= end and pages >= max_pages:
            warnings.append("source fill backfill hit max page limit before reaching end time")
        if warnings and self.shield is not None:
            self.shield.missed_event_gap("; ".join(warnings))
        return FillBackfillReport(
            start_time_ms=start_time_ms,
            end_time_ms=end,
            pages=pages,
            fetched=fetched,
            inserted=inserted,
            duplicates=duplicates,
            warnings=warnings,
        )

    def backfill_twap_slice_fills_by_time(
        self,
        *,
        start_time_ms: int,
        end_time_ms: int | None = None,
        max_pages: int = 5,
    ) -> FillBackfillReport:
        if start_time_ms < 0:
            raise ValueError("start_time_ms cannot be negative")
        if max_pages <= 0:
            raise ValueError("max_pages must be positive")
        end = end_time_ms if end_time_ms is not None else now_ms()
        if end < start_time_ms:
            raise ValueError("end_time_ms cannot be before start_time_ms")
        page_start = start_time_ms
        pages = 0
        fetched = 0
        inserted = 0
        duplicates = 0
        warnings: list[str] = []
        completed = False
        while page_start <= end and pages < max_pages:
            payload = {
                "type": "userTwapSliceFillsByTime",
                "user": self.source_wallet,
                "startTime": page_start,
                "endTime": end,
            }
            fills = self.info_client.info(payload)
            if not isinstance(fills, list):
                detail = "userTwapSliceFillsByTime response is not a list"
                if self.shield is not None:
                    self.shield.missed_event_gap(detail)
                raise SourceWebsocketMessageError(detail)
            pages += 1
            if not fills:
                completed = True
                break
            fetched += len(fills)
            max_seen_ts = page_start
            for fill in sorted(fills, key=lambda item: _extract_exchange_timestamp(item)):
                try:
                    event = normalize_twap_slice_fill_backfill(self.source_wallet, fill)
                except SourceWebsocketMessageError as exc:
                    detail = f"userTwapSliceFillsByTime returned malformed fill: {exc}"
                    if self.shield is not None:
                        self.shield.missed_event_gap(detail)
                    raise SourceWebsocketMessageError(detail) from exc
                max_seen_ts = max(max_seen_ts, event.exchange_ts_ms)
                if self.record_source_event(event):
                    inserted += 1
                else:
                    duplicates += 1
            if len(fills) < 2000:
                completed = True
                break
            if max_seen_ts <= page_start:
                warnings.append(
                    "userTwapSliceFillsByTime page was full but timestamps did not advance; "
                    "TWAP slice fill backfill may be incomplete"
                )
                break
            page_start = max_seen_ts + 1
        if not completed and page_start <= end and pages >= max_pages:
            warnings.append("source TWAP slice fill backfill hit max page limit before reaching end time")
        if warnings and self.shield is not None:
            self.shield.missed_event_gap("; ".join(warnings))
        return FillBackfillReport(
            start_time_ms=start_time_ms,
            end_time_ms=end,
            pages=pages,
            fetched=fetched,
            inserted=inserted,
            duplicates=duplicates,
            warnings=warnings,
        )

    async def observe_websocket(
        self,
        stop_after_messages: int | None = None,
        on_event: SourceEventCallback | None = None,
    ) -> None:
        if not self.ws_url:
            raise RuntimeError("ws_url is required for websocket observation")

        subscriptions = source_websocket_subscriptions(
            self.source_wallet,
            active_asset_symbols=self.active_asset_symbols,
        )
        subscription_keys = {_subscription_key(subscription) for subscription in subscriptions}
        seen = 0
        try:
            import websockets

            async with websockets.connect(self.ws_url, ping_interval=None) as ws:
                for subscription in subscriptions:
                    await ws.send(json.dumps({"method": "subscribe", "subscription": subscription}))
                while stop_after_messages is None or seen < stop_after_messages:
                    try:
                        raw = await asyncio.wait_for(
                            ws.recv(),
                            timeout=self.websocket_idle_timeout_ms / 1000,
                        )
                    except TimeoutError:
                        await ws.send(json.dumps({"method": "ping"}))
                        try:
                            raw = await asyncio.wait_for(
                                ws.recv(),
                                timeout=self.websocket_heartbeat_timeout_ms / 1000,
                            )
                        except TimeoutError as heartbeat_exc:
                            raise TimeoutError(
                                "source websocket heartbeat response not received within "
                                f"{self.websocket_heartbeat_timeout_ms}ms"
                            ) from heartbeat_exc
                    if raw == WEBSOCKET_CONNECTION_BANNER:
                        continue
                    try:
                        message = json.loads(raw)
                    except json.JSONDecodeError as exc:
                        detail = f"source websocket sent malformed JSON: {exc}"
                        if self.shield is not None:
                            self.shield.missed_event_gap(detail)
                        raise SourceWebsocketMessageError(detail) from exc
                    if not isinstance(message, dict):
                        detail = "source websocket message is not an object"
                        if self.shield is not None:
                            self.shield.missed_event_gap(detail)
                        raise SourceWebsocketMessageError(detail)
                    channel = message.get("channel")
                    if channel == "subscriptionResponse":
                        detail = _subscription_response_error(message, subscription_keys)
                        if detail is not None:
                            if self.shield is not None:
                                self.shield.missed_event_gap(detail)
                            raise SourceWebsocketMessageError(detail)
                        continue
                    if channel == "pong":
                        continue
                    event, inserted = self.record_ws_message_event(message)
                    if on_event is not None:
                        result = on_event(event, inserted)
                        if inspect.isawaitable(result):
                            await result
                    seen += 1
        except SourceWebsocketMessageError:
            raise
        except Exception as exc:
            if self.shield is not None:
                self.shield.websocket_disconnect(f"source websocket disconnected: {exc}")
            raise


def source_websocket_subscriptions(
    source_wallet: str,
    *,
    active_asset_symbols: Iterable[str] = (),
) -> list[dict[str, Any]]:
    source_wallet = source_wallet.lower()
    subscriptions = [
        {"type": "orderUpdates", "user": source_wallet},
        {"type": "userEvents", "user": source_wallet},
        {"type": "userFills", "user": source_wallet, "aggregateByTime": False},
        {"type": "userFundings", "user": source_wallet},
        {"type": "userNonFundingLedgerUpdates", "user": source_wallet},
        {"type": "userTwapSliceFills", "user": source_wallet},
        {"type": "userTwapHistory", "user": source_wallet},
        {"type": "twapStates", "user": source_wallet},
        {"type": "notification", "user": source_wallet},
        {"type": "webData3", "user": source_wallet},
        {"type": "spotState", "user": source_wallet},
        {"type": "allDexsClearinghouseState", "user": source_wallet},
        {"type": "openOrders", "user": source_wallet},
        {"type": "clearinghouseState", "user": source_wallet},
    ]
    subscriptions.extend(
        {"type": "activeAssetData", "user": source_wallet, "coin": coin}
        for coin in _normalized_symbols(active_asset_symbols)
    )
    return subscriptions


def _is_recovered_backfill_event(event: SourceEvent) -> bool:
    return str(event.payload.get("channel") or "") in {
        "userFillsByTime",
        "userTwapSliceFillsByTime",
    }


def _subscription_response_error(
    message: dict[str, Any],
    expected_subscription_keys: set[str],
) -> str | None:
    data = message.get("data")
    subscription = data.get("subscription") if isinstance(data, dict) else None
    if not isinstance(subscription, dict) and isinstance(data, dict):
        subscription = data
    if not isinstance(subscription, dict):
        return "source websocket subscription response is missing subscription data"
    key = _subscription_key(subscription)
    if key not in expected_subscription_keys:
        return f"source websocket subscription response for unexpected subscription: {subscription}"
    return None


def _subscription_key(subscription: dict[str, Any]) -> str:
    return json.dumps(
        _normalized_subscription(subscription),
        sort_keys=True,
        separators=(",", ":"),
    )


def _normalized_subscription(value: Any, key: str = "") -> Any:
    if isinstance(value, dict):
        return {
            str(item_key): _normalized_subscription(item, str(item_key))
            for item_key, item in value.items()
        }
    if isinstance(value, list):
        return [_normalized_subscription(item, key) for item in value]
    if isinstance(value, str) and key.lower() in USER_ADDRESS_KEYS | {"useraddress", "accountaddress"}:
        return value.lower()
    if isinstance(value, str) and key.lower() == "coin":
        return value.upper()
    return value


def _normalized_symbols(symbols: Iterable[str]) -> tuple[str, ...]:
    normalized: set[str] = set()
    for symbol in symbols:
        coin = str(symbol).strip().upper()
        if coin:
            normalized.add(coin)
    return tuple(sorted(normalized))
