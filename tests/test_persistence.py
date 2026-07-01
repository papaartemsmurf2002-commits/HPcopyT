from __future__ import annotations

from decimal import Decimal

import pytest

from hyperliquid_copytrader.models import (
    DesiredState,
    ExecutionReport,
    FollowerIntent,
    IntentAction,
    IntentStatus,
    Mode,
    Position,
    SourceEvent,
    SourceEventType,
    now_ms,
)
from hyperliquid_copytrader.persistence import JournalIntegrityError
from hyperliquid_copytrader.safety import SafeModeController


def test_sqlite_store_is_append_only_and_dedupes_source_events(store):
    event = SourceEvent(
        idempotency_key="event-1",
        event_type=SourceEventType.FILL,
        exchange_ts_ms=now_ms(),
        observed_ts_ms=now_ms(),
        payload={"fill": 1},
    )
    assert store.append_source_event(event) is True
    assert store.append_source_event(event) is False
    assert store.count("source_events") == 1
    state = store.rebuild_runtime_state()
    assert state["source_event_count"] == 1


def test_runtime_lease_blocks_other_owner_until_expiry(store):
    assert store.acquire_runtime_lease(name="run", owner="a", ttl_ms=1000, observed_ms=1000)
    assert not store.acquire_runtime_lease(name="run", owner="b", ttl_ms=1000, observed_ms=1200)
    assert store.runtime_lease("run")["owner"] == "a"
    assert store.acquire_runtime_lease(name="run", owner="b", ttl_ms=1000, observed_ms=2101)
    assert store.runtime_lease("run")["owner"] == "b"
    assert not store.release_runtime_lease(name="run", owner="a")
    assert store.release_runtime_lease(name="run", owner="b")
    assert store.runtime_lease("run") is None


def test_recent_counted_exchange_action_stats_excludes_local_blockers_and_reads(store):
    created = now_ms()
    reports = [
        ExecutionReport(
            report_id="actual-place",
            intent_id="intent-1",
            cloid="0x11111111111111111111111111111111",
            status=IntentStatus.ACKED,
            exchange_status="acked",
            exchange_ts_ms=created,
        ),
        ExecutionReport(
            report_id="blocked-local",
            intent_id="intent-2",
            cloid="0x22222222222222222222222222222222",
            status=IntentStatus.SKIPPED,
            exchange_status="blocked:rate_limit",
            exchange_ts_ms=created,
        ),
        ExecutionReport(
            report_id="settled-read",
            intent_id="intent-3",
            cloid="0x33333333333333333333333333333333",
            status=IntentStatus.FILLED,
            exchange_status="settled:filled",
            exchange_ts_ms=created,
        ),
        ExecutionReport(
            report_id="cancel-action",
            intent_id="cancel:0x44444444444444444444444444444444",
            cloid="0x44444444444444444444444444444444",
            status=IntentStatus.CANCELED,
            exchange_status="canceled",
            exchange_ts_ms=created,
        ),
        ExecutionReport(
            report_id="auth-probe-action",
            intent_id="auth-probe:testnet:0xf000000000000000000000000000000000000000",
            cloid="0x55555555555555555555555555555555",
            status=IntentStatus.ACKED,
            exchange_status="auth_probe_ok",
            exchange_ts_ms=created,
        ),
    ]
    for report in reports:
        store.append_execution_report(report)
    stats = store.recent_counted_exchange_action_stats(created - 1)
    assert stats["count"] == 1
    assert stats["oldest_ms"] >= created


def test_latest_successful_auth_probe_is_scoped_by_mode_account_and_time(store):
    created = now_ms()
    matching = ExecutionReport(
        report_id="auth-probe-match",
        intent_id="auth-probe:testnet:0xf000000000000000000000000000000000000000",
        cloid="0x11111111111111111111111111111111",
        status=IntentStatus.ACKED,
        exchange_status="auth_probe_ok",
        exchange_ts_ms=created,
    )
    wrong_status = ExecutionReport(
        report_id="auth-probe-rejected",
        intent_id="auth-probe:testnet:0xf000000000000000000000000000000000000000",
        cloid="0x22222222222222222222222222222222",
        status=IntentStatus.REJECTED,
        exchange_status="rejected",
        exchange_ts_ms=created,
    )
    wrong_account = ExecutionReport(
        report_id="auth-probe-other-account",
        intent_id="auth-probe:testnet:0xeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee",
        cloid="0x33333333333333333333333333333333",
        status=IntentStatus.ACKED,
        exchange_status="auth_probe_ok",
        exchange_ts_ms=created,
    )
    for report in (wrong_status, wrong_account, matching):
        store.append_execution_report(report)

    row = store.latest_successful_auth_probe(
        mode=Mode.TESTNET,
        account="0xF000000000000000000000000000000000000000",
        since_ms=created - 1,
    )
    assert row is not None
    assert row["report_id"] == "auth-probe-match"
    assert store.latest_successful_auth_probe(
        mode=Mode.LIVE,
        account="0xf000000000000000000000000000000000000000",
        since_ms=created - 1,
    ) is None
    assert store.latest_successful_auth_probe(
        mode=Mode.TESTNET,
        account="0xf000000000000000000000000000000000000000",
        since_ms=now_ms() + 1,
    ) is None


def test_consecutive_exchange_failure_stats_resets_on_success_and_excludes_local_rows(store):
    created = now_ms()
    rows = [
        ExecutionReport(
            report_id="old-failure",
            intent_id="intent-old",
            cloid="0xaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            status=IntentStatus.REJECTED,
            exchange_status="rejected",
            exchange_ts_ms=created,
        ),
        ExecutionReport(
            report_id="success",
            intent_id="intent-success",
            cloid="0xbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
            status=IntentStatus.FILLED,
            exchange_status="filled",
            exchange_ts_ms=created,
        ),
        ExecutionReport(
            report_id="local-block",
            intent_id="intent-blocked",
            cloid="0xcccccccccccccccccccccccccccccccc",
            status=IntentStatus.SKIPPED,
            exchange_status="blocked:rate_limit",
            exchange_ts_ms=created,
        ),
        ExecutionReport(
            report_id="auth-probe-success",
            intent_id="auth-probe:testnet:0xf000000000000000000000000000000000000000",
            cloid="0xcacacacacacacacacacacacacacacaca",
            status=IntentStatus.ACKED,
            exchange_status="auth_probe_ok",
            exchange_ts_ms=created,
        ),
        ExecutionReport(
            report_id="new-failure-1",
            intent_id="intent-new-1",
            cloid="0xdddddddddddddddddddddddddddddddd",
            status=IntentStatus.REJECTED,
            exchange_status="exception",
            exchange_ts_ms=created,
        ),
        ExecutionReport(
            report_id="new-failure-2",
            intent_id="intent-new-2",
            cloid="0xeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee",
            status=IntentStatus.REJECTED,
            exchange_status="rejected",
            exchange_ts_ms=created,
        ),
    ]
    for report in rows:
        store.append_execution_report(report)
    stats = store.consecutive_exchange_failure_stats()
    assert stats["consecutive_failures"] == 2
    assert stats["latest_failure_ms"] >= created


def test_pending_intents_can_be_scoped_by_mode(store):
    shadow = FollowerIntent(
        intent_id="shadow-intent",
        cloid="0x11111111111111111111111111111111",
        action=IntentAction.OPEN,
        coin="BTC",
        side="buy",
        size=Decimal("0.01"),
        price=Decimal("50000"),
        reduce_only=False,
        mode=Mode.SHADOW,
        source_event_key="source-shadow",
        reason="shadow",
        created_ms=now_ms(),
    )
    testnet = FollowerIntent(
        intent_id="testnet-intent",
        cloid="0x22222222222222222222222222222222",
        action=IntentAction.OPEN,
        coin="BTC",
        side="buy",
        size=Decimal("0.01"),
        price=Decimal("50000"),
        reduce_only=False,
        mode=Mode.TESTNET,
        source_event_key="source-testnet",
        reason="testnet",
        created_ms=now_ms(),
    )
    store.append_intent(shadow)
    store.append_intent(testnet)

    assert store.pending_intent_count() == 2
    assert store.pending_intent_count(Mode.SHADOW) == 1
    assert store.pending_intent_count(Mode.TESTNET) == 1
    assert store.pending_intent_count(Mode.PAPER) == 0
    assert [row["intent_id"] for row in store.pending_intents(Mode.TESTNET)] == ["testnet-intent"]


def test_runtime_state_and_recent_intents_can_be_scoped_by_mode(store):
    shadow = FollowerIntent(
        intent_id="shadow-intent",
        cloid="0x33333333333333333333333333333333",
        action=IntentAction.OPEN,
        coin="BTC",
        side="buy",
        size=Decimal("0.01"),
        price=Decimal("50000"),
        reduce_only=False,
        mode=Mode.SHADOW,
        source_event_key="source-shadow",
        reason="shadow",
        created_ms=now_ms(),
    )
    testnet = FollowerIntent(
        intent_id="testnet-intent",
        cloid="0x44444444444444444444444444444444",
        action=IntentAction.OPEN,
        coin="BTC",
        side="buy",
        size=Decimal("0.01"),
        price=Decimal("50000"),
        reduce_only=False,
        mode=Mode.TESTNET,
        source_event_key="source-testnet",
        reason="testnet",
        created_ms=now_ms(),
    )
    store.append_intent(shadow)
    store.append_intent(testnet)
    store.append_desired_state(
        DesiredState(
            state_id="shadow-desired",
            source_event_key="source-shadow",
            mode=Mode.SHADOW,
            positions={"BTC": Position("BTC", Decimal("0.01"))},
            reason="shadow desired",
            created_ms=now_ms(),
        )
    )
    store.append_desired_state(
        DesiredState(
            state_id="testnet-desired",
            source_event_key="source-testnet",
            mode=Mode.TESTNET,
            positions={"BTC": Position("BTC", Decimal("0.01"))},
            reason="testnet desired",
            created_ms=now_ms(),
        )
    )

    runtime = store.rebuild_runtime_state(Mode.TESTNET)
    assert runtime["desired_state_count"] == 1
    assert [row["intent_id"] for row in runtime["pending_intents"]] == ["testnet-intent"]
    assert [row["intent_id"] for row in store.recent_intents(Mode.TESTNET)] == ["testnet-intent"]
    assert store.rebuild_runtime_state()["desired_state_count"] == 2
    assert {row["intent_id"] for row in store.recent_intents()} == {"shadow-intent", "testnet-intent"}


def test_latest_desired_positions_rebuilds_expected_exchange_baseline(store):
    desired = DesiredState(
        state_id="desired-1",
        source_event_key="source-1",
        mode=Mode.TESTNET,
        positions={"BTC": Position("BTC", Decimal("0.005"), entry_px=Decimal("50000"), leverage=2)},
        reason="test",
        created_ms=now_ms(),
    )
    assert store.latest_desired_positions(Mode.TESTNET) is None
    store.append_desired_state(desired)
    positions = store.latest_desired_positions(Mode.TESTNET)
    assert positions == {"BTC": Position("BTC", Decimal("0.005"), Decimal("50000"), 2, positions["BTC"].updated_ms)}
    assert store.latest_desired_positions(Mode.PAPER) is None


def test_latest_desired_positions_rejects_malformed_journal_payload(store):
    with store.lock:
        with store.conn:
            store.conn.execute(
                """
                INSERT INTO desired_states(state_id, source_event_key, mode, payload_json, created_ms)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    "bad-desired",
                    "source-1",
                    Mode.TESTNET.value,
                    '{"positions":{"BTC":{"coin":"BTC","size":"not-a-number"}}}',
                    now_ms(),
                ),
            )
    with pytest.raises(JournalIntegrityError, match="cannot be rebuilt"):
        store.latest_desired_positions(Mode.TESTNET)


def test_safe_mode_controller_trips_when_latest_reason_is_invalid(store):
    with store.lock:
        with store.conn:
            store.conn.execute(
                """
                INSERT INTO safe_mode_transitions(
                  transition_id, enabled, reason, detail, payload_json, created_ms
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                ("bad-safe", 1, "not_a_reason", "bad row", "{}", now_ms()),
            )
    controller = SafeModeController(store)
    assert controller.enabled
    assert controller.reason.value == "config_invalid"
    assert "safe-mode journal reason is invalid" in controller.detail
