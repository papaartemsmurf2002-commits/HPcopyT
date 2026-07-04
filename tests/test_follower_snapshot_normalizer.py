from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path


SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "normalize_follower_snapshot.py"
SPEC = importlib.util.spec_from_file_location("normalize_follower_snapshot", SCRIPT_PATH)
assert SPEC is not None
normalize_follower_snapshot = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
sys.modules[SPEC.name] = normalize_follower_snapshot
SPEC.loader.exec_module(normalize_follower_snapshot)


def raw_bundle() -> dict:
    return {
        "received_ms": 123456,
        "results": {
            "clearinghouseState": {
                "ok": True,
                "payload": {
                    "marginSummary": {"accountValue": "50"},
                    "assetPositions": [
                        {
                            "position": {
                                "coin": "BTC",
                                "entryPx": "50000",
                                "leverage": {"type": "cross", "value": 20},
                                "marginUsed": "250",
                                "positionValue": "5000",
                                "szi": "0.1",
                                "unrealizedPnl": "3",
                            }
                        },
                        {
                            "position": {
                                "coin": "ETH",
                                "entryPx": "2500",
                                "positionValue": "500",
                                "szi": "-0.2",
                            }
                        },
                    ],
                },
            },
            "openOrders": {
                "ok": True,
                "payload": [
                    {"coin": "BTC", "limitPx": "51000", "oid": 1, "side": "B", "sz": "0.01"},
                    {"coin": "ETH", "limitPx": "2400", "oid": 2, "side": "A", "sz": "0.1"},
                ],
            },
        },
    }


def test_normalizer_converts_rest_bundle_to_drift_snapshot():
    normalized = normalize_follower_snapshot.normalize_follower_snapshot(
        raw_bundle(),
        slot="slot-1",
        follower_subaccount="0xABCDEFabcdefABCDEFabcdefABCDEFabcdefABCD",
        source_backfill_complete=True,
        reconcile_complete=True,
        notes="fixture",
    )

    assert normalized["read_only"] is True
    assert normalized["exchange_touched"] is False
    assert normalized["info_touched"] is False
    assert normalized["follower_subaccount"] == "0xabcdefabcdefabcdefabcdefabcdefabcdefabcd"
    assert normalized["account_value_usd"] == "50.00000000"
    assert normalized["recovery"] == {
        "follower_refresh_complete": True,
        "notes": "fixture",
        "reconcile_complete": True,
        "source_backfill_complete": True,
    }
    assert normalized["counts"]["position_sides"] == {"long": 1, "short": 1}
    assert normalized["counts"]["open_order_sides"] == {"buy": 1, "sell": 1}
    positions = {position["coin"]: position for position in normalized["positions"]}
    assert positions["BTC"]["signed_notional_usd"] == "5000.00000000"
    assert positions["BTC"]["leverage"] == 20
    assert positions["ETH"]["signed_notional_usd"] == "-500.00000000"
    orders = {order["oid"]: order for order in normalized["open_orders"]}
    assert orders["1"]["signed_notional_usd"] == "510.00000000"
    assert orders["2"]["signed_notional_usd"] == "-240.00000000"


def test_normalizer_reads_latest_jsonl_row(tmp_path):
    path = tmp_path / "snapshots.jsonl"
    first = raw_bundle()
    first["received_ms"] = 1
    second = raw_bundle()
    second["received_ms"] = 2
    second["results"]["openOrders"]["payload"] = []
    path.write_text(
        "\n".join(json.dumps(item, separators=(",", ":")) for item in [first, second]) + "\n",
        encoding="utf-8",
    )

    raw = normalize_follower_snapshot.read_input_snapshot(path)
    normalized = normalize_follower_snapshot.normalize_follower_snapshot(
        raw,
        slot="slot-1",
        follower_subaccount="shadow-sub",
    )

    assert normalized["captured_ms"] == 2
    assert normalized["counts"]["positions"] == 2
    assert normalized["counts"]["open_orders"] == 0
    assert normalized["recovery"]["source_backfill_complete"] is False
    assert normalized["recovery"]["reconcile_complete"] is False
    assert normalized["recovery"]["follower_refresh_complete"] is True


def test_normalizer_marks_follower_refresh_incomplete_for_bad_payload():
    raw = raw_bundle()
    raw["results"]["openOrders"] = {"ok": False, "payload": {"error": "unavailable"}}

    normalized = normalize_follower_snapshot.normalize_follower_snapshot(
        raw,
        slot="slot-1",
        follower_subaccount="shadow-sub",
        source_backfill_complete=True,
        reconcile_complete=True,
    )

    assert normalized["recovery"]["follower_refresh_complete"] is False
    assert normalized["request_status"]["openOrders_ok"] is False
    assert "openOrders payload is not a list or orders object" in normalized["warnings"]
    assert "follower refresh incomplete" in " ".join(normalized["warnings"])


def test_fetch_snapshot_rejects_malformed_address():
    try:
        normalize_follower_snapshot.fetch_info_snapshot(
            "0xnot-an-address",
            base_url="https://api.hyperliquid.xyz",
            timeout_s=0.01,
        )
    except normalize_follower_snapshot.SnapshotInputError as exc:
        assert "42-character hex address" in str(exc)
    else:
        raise AssertionError("expected malformed address to fail before network fetch")
