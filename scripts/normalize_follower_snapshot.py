from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Iterator
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


INFO_URL = "https://api.hyperliquid.xyz/info"
SNAPSHOT_NORMALIZER_VERSION = 1
USER_AGENT = "hl-copytrader-follower-snapshot-normalizer/0.1"


class SnapshotInputError(RuntimeError):
    """Raised when a follower snapshot cannot be normalized."""


def normalize_follower_snapshot(
    raw: dict[str, Any],
    *,
    slot: str,
    follower_subaccount: str,
    captured_ms: int | None = None,
    source_backfill_complete: bool = False,
    reconcile_complete: bool = False,
    notes: str = "",
    source: str = "local",
    info_touched: bool = False,
) -> dict[str, Any]:
    bundle = snapshot_bundle(raw)
    clearinghouse_result = request_result(bundle, "clearinghouseState")
    open_orders_result = request_result(bundle, "openOrders")
    warnings: list[str] = []

    clearinghouse_ok = result_ok(clearinghouse_result)
    open_orders_ok = result_ok(open_orders_result)
    clearinghouse_payload = result_payload(clearinghouse_result)
    open_orders_payload = result_payload(open_orders_result)
    if not isinstance(clearinghouse_payload, dict):
        clearinghouse_payload = {}
        clearinghouse_ok = False
        warnings.append("clearinghouseState payload is not an object")
    raw_orders = open_orders_list(open_orders_payload)
    if raw_orders is None:
        raw_orders = []
        open_orders_ok = False
        warnings.append("openOrders payload is not a list or orders object")

    observed_ms = captured_ms or int(raw.get("received_ms") or raw.get("captured_ms") or now_ms())
    positions = normalize_positions(clearinghouse_payload)
    orders = normalize_open_orders(raw_orders)
    account_value = account_value_usd(clearinghouse_payload)
    follower_refresh_complete = clearinghouse_ok and open_orders_ok
    if account_value is None:
        warnings.append("clearinghouseState did not include marginSummary.accountValue")
    if not follower_refresh_complete:
        warnings.append("follower refresh incomplete because one or more REST payloads failed")

    return {
        "snapshot_normalizer_version": SNAPSHOT_NORMALIZER_VERSION,
        "read_only": True,
        "exchange_touched": False,
        "info_touched": info_touched,
        "source": source,
        "slot": slot,
        "follower_subaccount": follower_subaccount.lower(),
        "captured_ms": observed_ms,
        "account_value_usd": decimal_str(account_value),
        "positions": positions,
        "open_orders": orders,
        "recovery": {
            "source_backfill_complete": source_backfill_complete,
            "follower_refresh_complete": follower_refresh_complete,
            "reconcile_complete": reconcile_complete,
            "notes": notes or "normalized read-only follower REST snapshot",
        },
        "counts": {
            "positions": len(positions),
            "open_orders": len(orders),
            "position_sides": counter_dict(Counter(item["side"] for item in positions)),
            "open_order_sides": counter_dict(Counter(item["side"] for item in orders)),
        },
        "request_status": {
            "clearinghouseState_ok": clearinghouse_ok,
            "openOrders_ok": open_orders_ok,
        },
        "warnings": warnings,
    }


def snapshot_bundle(raw: dict[str, Any]) -> dict[str, Any]:
    results = raw.get("results")
    if isinstance(results, dict):
        return results
    if "clearinghouseState" in raw or "openOrders" in raw:
        return raw
    return {"clearinghouseState": raw, "openOrders": []}


def request_result(bundle: dict[str, Any], key: str) -> Any:
    return bundle.get(key, {} if key == "clearinghouseState" else [])


def result_ok(value: Any) -> bool:
    if isinstance(value, dict) and "ok" in value:
        return value.get("ok") is True
    return True


def result_payload(value: Any) -> Any:
    if isinstance(value, dict) and "payload" in value:
        return value.get("payload")
    return value


def open_orders_list(value: Any) -> list[dict[str, Any]] | None:
    if isinstance(value, list):
        return [item for item in value if isinstance(item, dict)]
    if isinstance(value, dict) and isinstance(value.get("orders"), list):
        return [item for item in value["orders"] if isinstance(item, dict)]
    return None


def normalize_positions(clearinghouse: dict[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    raw_positions = clearinghouse.get("assetPositions")
    if not isinstance(raw_positions, list):
        return rows
    for item in raw_positions:
        if not isinstance(item, dict):
            continue
        position = item.get("position") if isinstance(item.get("position"), dict) else item
        coin = clean(position.get("coin")).upper()
        size = decimal_optional(position.get("szi"))
        if coin == "UNKNOWN" or size in (None, Decimal("0")):
            continue
        entry_px = decimal_optional(position.get("entryPx"))
        position_value = decimal_optional(position.get("positionValue"))
        notional = abs(position_value) if position_value is not None else None
        if notional is None and entry_px is not None and size is not None:
            notional = abs(size * entry_px)
        signed_notional = signed_from_size(notional or Decimal("0"), size)
        rows.append(
            {
                "coin": coin,
                "side": "long" if size > 0 else "short",
                "size": decimal_str(size),
                "entry_px": decimal_str(entry_px),
                "notional_usd": decimal_str(abs(signed_notional)),
                "signed_notional_usd": decimal_str(signed_notional),
                "leverage": leverage_value(position.get("leverage")),
                "unrealized_pnl_usd": decimal_str(decimal_optional(position.get("unrealizedPnl"))),
                "margin_used_usd": decimal_str(decimal_optional(position.get("marginUsed"))),
                "source": "clearinghouseState.assetPositions",
            }
        )
    rows.sort(key=lambda item: item["coin"])
    return rows


def normalize_open_orders(open_orders: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for order in open_orders:
        coin = clean(order.get("coin")).upper()
        if coin == "UNKNOWN":
            continue
        side = order_side(order)
        size = decimal_optional(order.get("sz") or order.get("origSz"))
        price = decimal_optional(order.get("limitPx") or order.get("px"))
        notional = abs(size * price) if size is not None and price is not None else Decimal("0")
        rows.append(
            {
                "coin": coin,
                "side": side,
                "size": decimal_str(size),
                "price": decimal_str(price),
                "notional_usd": decimal_str(notional),
                "signed_notional_usd": decimal_str(signed_amount(notional, side)),
                "oid": clean(order.get("oid")),
                "cloid": clean(order.get("cloid")),
                "reduce_only": order.get("reduceOnly") is True,
                "source": "openOrders",
            }
        )
    rows.sort(key=lambda item: (item["coin"], item["side"], item["oid"], item["cloid"]))
    return rows


def account_value_usd(clearinghouse: dict[str, Any]) -> Decimal | None:
    for key in ("marginSummary", "crossMarginSummary"):
        summary = clearinghouse.get(key)
        if isinstance(summary, dict):
            value = decimal_optional(summary.get("accountValue"))
            if value is not None:
                return value
    return None


def order_side(order: dict[str, Any]) -> str:
    side = clean(order.get("side") or order.get("dir")).lower()
    if side in {"b", "buy", "bid", "long"}:
        return "buy"
    if side in {"a", "sell", "ask", "short"}:
        return "sell"
    is_buy = order.get("isBuy")
    if isinstance(is_buy, bool):
        return "buy" if is_buy else "sell"
    return "unknown"


def signed_amount(notional: Decimal, side: str) -> Decimal:
    if side in {"sell", "short", "a", "ask"}:
        return -abs(notional)
    return abs(notional)


def signed_from_size(notional: Decimal, size: Decimal) -> Decimal:
    return abs(notional) if size > 0 else -abs(notional)


def leverage_value(value: Any) -> int | None:
    if isinstance(value, dict):
        value = value.get("value")
    if value in (None, "", "unknown"):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def read_input_snapshot(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise SnapshotInputError(f"input file does not exist: {path}")
    if path.suffix.lower() == ".jsonl":
        last: dict[str, Any] | None = None
        for _line_no, row in iter_jsonl(path):
            last = row
        if last is None:
            raise SnapshotInputError(f"input JSONL has no rows: {path}")
        return last
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SnapshotInputError(f"{path} invalid JSON: {exc.msg}") from exc
    if not isinstance(payload, dict):
        raise SnapshotInputError(f"{path} input snapshot must be an object")
    return payload


def iter_jsonl(path: Path) -> Iterator[tuple[int, dict[str, Any]]]:
    with path.open("r", encoding="utf-8") as handle:
        for line_no, line in enumerate(handle, start=1):
            text = line.strip()
            if not text:
                continue
            try:
                row = json.loads(text)
            except json.JSONDecodeError as exc:
                raise SnapshotInputError(f"{path}:{line_no} invalid JSON: {exc.msg}") from exc
            if not isinstance(row, dict):
                raise SnapshotInputError(f"{path}:{line_no} JSONL row must be an object")
            yield line_no, row


def fetch_info_snapshot(address: str, *, base_url: str, timeout_s: float) -> dict[str, Any]:
    if not valid_address(address):
        raise SnapshotInputError("fetch address must be a 42-character hex address")
    return {
        "address": address.lower(),
        "kind": "read_only_info_snapshot",
        "received_ms": now_ms(),
        "results": {
            "clearinghouseState": {
                "ok": True,
                "payload": post_info(
                    {"type": "clearinghouseState", "user": address.lower()},
                    base_url=base_url,
                    timeout_s=timeout_s,
                ),
            },
            "openOrders": {
                "ok": True,
                "payload": post_info(
                    {"type": "openOrders", "user": address.lower()},
                    base_url=base_url,
                    timeout_s=timeout_s,
                ),
            },
        },
    }


def post_info(payload: dict[str, Any], *, base_url: str, timeout_s: float) -> Any:
    request = Request(
        base_url.rstrip("/") + "/info",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
        },
        method="POST",
    )
    try:
        with urlopen(request, timeout=timeout_s) as response:  # nosec B310
            return json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        raise SnapshotInputError(f"read-only info request failed with HTTP {exc.code}") from exc
    except URLError as exc:
        raise SnapshotInputError(f"read-only info request failed: {exc.reason}") from exc


def valid_address(value: str) -> bool:
    text = value.lower()
    return (
        len(text) == 42
        and text.startswith("0x")
        and all(char in "0123456789abcdef" for char in text[2:])
    )


def now_ms() -> int:
    return int(time.time() * 1000)


def decimal_optional(value: Any) -> Decimal | None:
    if value in (None, "", "unknown"):
        return None
    try:
        return Decimal(str(value).replace(",", "."))
    except (InvalidOperation, ValueError):
        return None


def decimal_str(value: Decimal | None) -> str | None:
    if value is None:
        return None
    return format(value.quantize(Decimal("0.00000001")), "f")


def clean(value: Any) -> str:
    if value in (None, ""):
        return "unknown"
    return str(value)


def counter_dict(counter: Counter[str]) -> dict[str, int]:
    return {key: counter[key] for key in sorted(counter)}


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_suffix(path.suffix + ".tmp")
    temp_path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    temp_path.replace(path)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Normalize read-only Hyperliquid follower REST snapshots into the local drift-scorer "
            "snapshot schema."
        )
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--input", type=Path, help="Local JSON or JSONL snapshot/bundle.")
    source.add_argument("--fetch-address", help="Read-only /info address to fetch and normalize.")
    parser.add_argument("--out", type=Path, required=True, help="Write normalized follower snapshot.")
    parser.add_argument("--slot", required=True)
    parser.add_argument("--follower-subaccount", required=True)
    parser.add_argument("--source-backfill-complete", action="store_true")
    parser.add_argument("--reconcile-complete", action="store_true")
    parser.add_argument("--notes", default="")
    parser.add_argument("--base-url", default="https://api.hyperliquid.xyz")
    parser.add_argument("--timeout-s", type=float, default=15.0)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        if args.fetch_address:
            raw = fetch_info_snapshot(args.fetch_address, base_url=args.base_url, timeout_s=args.timeout_s)
            source = f"info:{args.fetch_address.lower()}"
            info_touched = True
        else:
            raw = read_input_snapshot(args.input)
            source = str(args.input)
            info_touched = False
        normalized = normalize_follower_snapshot(
            raw,
            slot=args.slot,
            follower_subaccount=args.follower_subaccount,
            source_backfill_complete=args.source_backfill_complete,
            reconcile_complete=args.reconcile_complete,
            notes=args.notes,
            source=source,
            info_touched=info_touched,
        )
    except SnapshotInputError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    write_json(args.out, normalized)
    print(
        json.dumps(
            {
                "out": str(args.out),
                "positions": normalized["counts"]["positions"],
                "open_orders": normalized["counts"]["open_orders"],
                "follower_refresh_complete": normalized["recovery"]["follower_refresh_complete"],
                "info_touched": normalized["info_touched"],
                "exchange_touched": normalized["exchange_touched"],
                "warnings": normalized["warnings"],
            },
            indent=2,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
