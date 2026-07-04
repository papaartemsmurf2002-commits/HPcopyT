from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path


SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "track_replay_state.py"
SPEC = importlib.util.spec_from_file_location("track_replay_state", SCRIPT_PATH)
assert SPEC is not None
track_replay_state = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
sys.modules[SPEC.name] = track_replay_state
SPEC.loader.exec_module(track_replay_state)


ADDRESS = "0x1111111111111111111111111111111111111111"


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join(json.dumps(row, separators=(",", ":"), sort_keys=True) + "\n" for row in rows),
        encoding="utf-8",
    )


def scorecard_row(
    *,
    row_id: str,
    sort_ts_ms: int,
    category: str,
    source_action: str,
    classifier_decision: str,
    event_type: str = "fill",
    subtype: str = "user:fills",
    confidence: str = "medium",
    metadata: dict | None = None,
) -> dict:
    return {
        "address": ADDRESS,
        "category": category,
        "classifier_decision": classifier_decision,
        "confidence": confidence,
        "event_id": f"event-{row_id}",
        "event_type": event_type,
        "intended_followup": "fixture followup",
        "metadata": metadata or {},
        "reason": "fixture reason",
        "row_id": row_id,
        "sort_ts_ms": sort_ts_ms,
        "source_action": source_action,
        "subtype": subtype,
    }


def test_state_tracker_tracks_order_lifecycle_and_fills(tmp_path):
    rows_path = tmp_path / "rows.jsonl"
    facts_out = tmp_path / "facts.jsonl"
    write_jsonl(
        rows_path,
        [
            scorecard_row(
                row_id="open",
                sort_ts_ms=1_000,
                category="source_action",
                source_action="source_order_open",
                classifier_decision="would_map_or_refresh_target_order",
                event_type="order_update",
                subtype="order_update:open",
                metadata={"coin": "BTC", "side": "B", "oid": "42", "status": "open"},
            ),
            scorecard_row(
                row_id="fill",
                sort_ts_ms=1_100,
                category="source_action",
                source_action="source_fill",
                classifier_decision="would_validate_position_and_drift",
                metadata={
                    "coin": "BTC",
                    "dir": "Open Long",
                    "hash": "0xfill",
                    "notional_usd": 10.0,
                    "oid": "42",
                    "px": "100",
                    "side": "B",
                    "sz": "0.1",
                    "tid": "7",
                },
            ),
            scorecard_row(
                row_id="filled",
                sort_ts_ms=1_200,
                category="source_action",
                source_action="source_order_filled",
                classifier_decision="would_validate_position_and_drift",
                event_type="order_update",
                subtype="order_update:filled",
                metadata={"coin": "BTC", "side": "B", "oid": "42", "status": "filled"},
            ),
        ],
    )

    report = track_replay_state.track_replay_state(rows_path, facts_out=facts_out, slot="slot-1")

    assert report["read_only"] is True
    assert report["exchange_touched"] is False
    assert report["rows_processed"] == 3
    assert report["orders"]["seen"] == 1
    assert report["orders"]["open"] == 0
    assert report["orders"]["by_status"] == {"filled": 1}
    assert report["orders"]["unmatched_terminal_updates"] == 0
    assert report["fills"]["source_fills"] == 1
    assert report["fills"]["source_fills_by_coin"] == {"BTC": 1}
    assert report["fills"]["source_fill_notional_usd"] == 10.0
    assert report["fills"]["source_fill_notional_observations"] == 1
    assert report["policy_neutral_shadow"]["fill_price_size_available"] is True
    assert report["counts"]["by_fact_type"] == {
        "order_open_seen": 1,
        "order_terminal_seen": 1,
        "source_fill_seen": 1,
    }
    facts = [json.loads(line) for line in facts_out.read_text(encoding="utf-8").splitlines()]
    assert [fact["fact_type"] for fact in facts] == [
        "order_open_seen",
        "source_fill_seen",
        "order_terminal_seen",
    ]
    assert facts[0]["slot"] == "slot-1"


def test_state_tracker_keeps_passive_snapshots_out_of_source_actions(tmp_path):
    rows_path = tmp_path / "rows.jsonl"
    write_jsonl(
        rows_path,
        [
            scorecard_row(
                row_id="seed",
                sort_ts_ms=1_000,
                category="passive_snapshot",
                source_action="snapshot_seed_or_refresh",
                classifier_decision="snapshot_seed_or_refresh",
                confidence="high",
                metadata={"is_snapshot": True, "coin": "ETH", "oid": "1"},
            ),
            scorecard_row(
                row_id="duplicate",
                sort_ts_ms=1_000,
                category="passive_snapshot",
                source_action="snapshot_duplicate",
                classifier_decision="duplicate_snapshot_skipped",
                confidence="high",
                metadata={"is_snapshot": True, "coin": "ETH", "oid": "1"},
            ),
        ],
    )

    report = track_replay_state.track_replay_state(rows_path)

    assert report["orders"]["seen"] == 0
    assert report["fills"]["source_fills"] == 0
    assert report["passive_snapshots"] == {
        "duplicate_snapshot_skipped": 1,
        "snapshot_seed_or_refresh": 1,
    }
    assert report["counts"]["by_fact_type"] == {
        "duplicate_snapshot_skipped": 1,
        "snapshot_seed_or_refresh_seen": 1,
    }


def test_state_tracker_tracks_twap_lifecycle(tmp_path):
    rows_path = tmp_path / "rows.jsonl"
    write_jsonl(
        rows_path,
        [
            scorecard_row(
                row_id="activated",
                sort_ts_ms=1_000,
                category="source_action",
                source_action="source_twap_activated",
                classifier_decision="would_map_target_twap_when_supported",
                event_type="twap_history",
                subtype="twap_history:activated",
                metadata={"coin": "SOL", "reduce_only": False, "side": "A", "twap_id": "77"},
            ),
            scorecard_row(
                row_id="refresh",
                sort_ts_ms=1_050,
                category="state_refresh",
                source_action="twap_state_refresh",
                classifier_decision="state_refresh_only",
                event_type="twap_state",
                subtype="twap_state",
                metadata={"coin": "SOL", "side": "A", "twap_id": "77"},
            ),
            scorecard_row(
                row_id="slice",
                sort_ts_ms=1_100,
                category="source_action",
                source_action="source_twap_slice_fill",
                classifier_decision="would_validate_twap_progress",
                event_type="twap_slice_fill",
                subtype="user:twapSliceFills",
                metadata={
                    "coin": "SOL",
                    "dir": "Open Short",
                    "notional_usd": 20.0,
                    "px": "10",
                    "side": "A",
                    "sz": "2",
                    "twap_id": "77",
                },
            ),
            scorecard_row(
                row_id="finished",
                sort_ts_ms=1_200,
                category="source_action",
                source_action="source_twap_finished",
                classifier_decision="would_reconcile_twap_terminal_state",
                event_type="twap_history",
                subtype="twap_history:finished",
                metadata={"coin": "SOL", "side": "A", "status": "finished", "twap_id": "77"},
            ),
        ],
    )

    report = track_replay_state.track_replay_state(rows_path)

    assert report["twaps"]["seen"] == 1
    assert report["twaps"]["active"] == 0
    assert report["twaps"]["terminal"] == 1
    assert report["twaps"]["by_status"] == {"finished": 1}
    assert report["twaps"]["slice_fills"] == 1
    assert report["twaps"]["unmatched_terminal_updates"] == 0
    assert report["fills"]["twap_slice_notional_usd"] == 20.0
    assert report["fills"]["twap_slice_notional_observations"] == 1
    assert report["account_context"]["twap_state_refreshes"] == 1
    assert report["counts"]["by_fact_type"] == {
        "twap_activated_seen": 1,
        "twap_slice_fill_seen": 1,
        "twap_state_refresh_seen": 1,
        "twap_terminal_seen": 1,
    }


def test_state_tracker_reports_recovery_and_equity_confidence(tmp_path):
    rows_path = tmp_path / "rows.jsonl"
    write_jsonl(
        rows_path,
        [
            scorecard_row(
                row_id="snapshot-1",
                sort_ts_ms=1_000,
                category="state_refresh",
                source_action="rest_snapshot",
                classifier_decision="state_refresh_only",
                event_type="snapshot",
                subtype="rest_snapshot",
                confidence="high",
                metadata={"account_value_usd": 100.5, "error_count": 0, "ok_count": 6},
            ),
            scorecard_row(
                row_id="funding",
                sort_ts_ms=1_100,
                category="account_state",
                source_action="funding_update",
                classifier_decision="equity_context_update",
                event_type="funding",
                subtype="user:funding",
                metadata={"coin": "BTC", "usdc": "0.01"},
            ),
            scorecard_row(
                row_id="degraded",
                sort_ts_ms=1_200,
                category="recovery",
                source_action="stream_degraded",
                classifier_decision="pause_live_stream_hints",
                event_type="recovery",
                subtype="stream_degraded",
                confidence="high",
                metadata={"reason": "websocket_error"},
            ),
            scorecard_row(
                row_id="recovered",
                sort_ts_ms=1_300,
                category="recovery",
                source_action="reconnect_recovered",
                classifier_decision="requires_rest_backfill_and_reconcile",
                event_type="recovery",
                subtype="reconnect_recovered",
                confidence="high",
                metadata={"gap_ms": 500},
            ),
            scorecard_row(
                row_id="snapshot-2",
                sort_ts_ms=1_400,
                category="state_refresh",
                source_action="rest_snapshot",
                classifier_decision="state_refresh_only",
                event_type="snapshot",
                subtype="rest_snapshot",
                confidence="high",
                metadata={"account_value_usd": 101.25, "error_count": 0, "ok_count": 6},
            ),
        ],
    )

    report = track_replay_state.track_replay_state(rows_path)

    assert report["account_context"]["latest_account_value_usd"] == 101.25
    assert report["account_context"]["equity_confidence"] == "high"
    assert report["account_context"]["funding_updates_by_coin"] == {"BTC": 1}
    assert report["recovery"]["stream_state"] == "recovery_required"
    assert report["recovery"]["live_stream_hints_allowed"] is False
    assert report["recovery"]["pending_rest_backfill"] is True
    assert report["recovery"]["pending_reconcile"] is True
    assert report["recovery"]["state_refreshes_after_reconnect"] == 1
    assert report["account_context"]["confidence_downgrade_reasons"] == {
        "funding_update_requires_fresh_snapshot": 1,
        "reconnect_requires_rest_backfill": 1,
        "stream_degraded": 1,
    }
