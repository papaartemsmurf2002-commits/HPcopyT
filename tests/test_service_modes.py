from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from time import sleep

import pytest

from hyperliquid_copytrader.cloid import deterministic_cloid
from hyperliquid_copytrader.config import ExchangeConfig, OpsConfig, load_config
from hyperliquid_copytrader.exchange.hyperliquid import FakeExecutionAdapter
from hyperliquid_copytrader.models import (
    DesiredState,
    ExecutionReport,
    FollowerIntent,
    IntentAction,
    IntentStatus,
    Mode,
    OpenOrder,
    Position,
    ReconcileSnapshot,
    SafeModeReason,
    now_ms,
)
from hyperliquid_copytrader.service import CopyTraderService

from .fixtures.fake_hyperliquid import FakeInfoClient, add_eth_position


class SlowInfoClient(FakeInfoClient):
    def __init__(self, delay_s: float):
        super().__init__()
        self.delay_s = delay_s

    def info(self, payload):
        sleep(self.delay_s)
        return super().info(payload)


class FailingInfoClient(FakeInfoClient):
    def __init__(self, fail_on_type: str, message: str):
        super().__init__()
        self.fail_on_type = fail_on_type
        self.message = message

    def info(self, payload):
        if payload["type"] == self.fail_on_type:
            raise RuntimeError(self.message)
        return super().info(payload)


class MissingMidInfoClient(FakeInfoClient):
    def __init__(self, missing_coin: str = "BTC"):
        super().__init__()
        self.mids.pop(missing_coin, None)


class StaleReconcileAdapter(FakeExecutionAdapter):
    def reconcile(self):
        snapshot = super().reconcile()
        return replace(snapshot, observed_ms=now_ms() - 1000)


class FailingReconcileAdapter(FakeExecutionAdapter):
    def reconcile(self):
        raise RuntimeError("reconcile down")


class RaisingPlaceIntentAdapter(FakeExecutionAdapter):
    def place_intent(self, intent: FollowerIntent) -> ExecutionReport:
        raise RuntimeError("placement exploded")


class AmbiguousLeverageAdapter(FakeExecutionAdapter):
    def update_leverage(self, coin: str, leverage: int, is_cross: bool = True) -> ExecutionReport:
        report = ExecutionReport(
            report_id=deterministic_cloid("ambiguous-leverage", coin, leverage, len(self.reports)),
            intent_id=f"leverage:{coin}:{leverage}",
            cloid=deterministic_cloid("ambiguous-leverage-cloid", coin, leverage),
            status=IntentStatus.REJECTED,
            exchange_status="ambiguous_leverage_response",
            exchange_ts_ms=now_ms(),
            payload={"response": {"status": "ok", "response": {"type": "default"}}},
        )
        self.reports.append(report)
        return report


class RaisingLimitOrderAdapter(FakeExecutionAdapter):
    def place_limit_order(self, **kwargs) -> ExecutionReport:
        raise RuntimeError("limit placement exploded")


class RejectingCancelAdapter(FakeExecutionAdapter):
    def cancel_by_cloid(self, coin: str, cloid: str) -> ExecutionReport:
        report = ExecutionReport(
            report_id=deterministic_cloid("rejected-cancel", cloid, len(self.reports)),
            intent_id="cancel:" + cloid,
            cloid=cloid,
            status=IntentStatus.REJECTED,
            exchange_status="cancel_rejected",
            exchange_ts_ms=now_ms(),
            payload={"coin": coin, "cloid": cloid, "error": "cancel rejected"},
        )
        self.status_by_cloid[cloid] = {"status": "open", "order": {"cloid": cloid}}
        self.reports.append(report)
        return report


class FillingActiveSmokeAdapter(FakeExecutionAdapter):
    def __init__(self):
        super().__init__()
        self.balance = Decimal("516.401359")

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
        if side == "buy" and not reduce_only:
            self.positions[coin] = Position(coin=coin, size=size, entry_px=price, updated_ms=now_ms())
        elif side == "sell" and reduce_only:
            self.positions.pop(coin, None)
            self.balance -= Decimal("0.012345")
        report = ExecutionReport(
            report_id=deterministic_cloid("active-fill", cloid, len(self.reports)),
            intent_id="limit:" + cloid,
            cloid=cloid,
            status=IntentStatus.FILLED,
            exchange_status="filled",
            exchange_ts_ms=now_ms(),
            payload={
                "coin": coin,
                "side": side,
                "size": size,
                "price": price,
                "tif": tif,
                "reduce_only": reduce_only,
                "expected_size": size,
                "filled_size": size,
            },
        )
        self.status_by_cloid[cloid] = {"status": "filled"}
        self.reports.append(report)
        return report

    def reconcile(self) -> ReconcileSnapshot:
        observed = now_ms()
        return ReconcileSnapshot(
            snapshot_id=deterministic_cloid("active-reconcile", observed, self.balance, self.positions),
            account=self.account,
            positions=dict(self.positions),
            open_orders=[],
            observed_ms=observed,
            source="fake",
            payload={
                "clearinghouseState": {
                    "marginSummary": {
                        "accountValue": self.balance,
                        "totalNtlPos": "0.0" if not self.positions else "11",
                        "totalRawUsd": self.balance,
                    },
                    "crossMarginSummary": {
                        "accountValue": self.balance,
                        "totalNtlPos": "0.0" if not self.positions else "11",
                        "totalRawUsd": self.balance,
                    },
                    "assetPositions": [],
                    "withdrawable": self.balance,
                },
                "openOrders": [],
            },
        )


class PartialFillAdapter(FakeExecutionAdapter):
    def place_intent(self, intent: FollowerIntent) -> ExecutionReport:
        report = ExecutionReport(
            report_id=deterministic_cloid("partial-report", intent.intent_id, len(self.reports)),
            intent_id=intent.intent_id,
            cloid=intent.cloid,
            status=IntentStatus.ACKED,
            exchange_status="partial_fill",
            exchange_ts_ms=now_ms(),
            payload={
                "intent": intent,
                "expected_size": intent.size,
                "filled_size": intent.size / Decimal("2"),
            },
        )
        self.reports.append(report)
        self.status_by_cloid[intent.cloid] = {"status": "open", "order": {"cloid": intent.cloid}}
        return report


class OverfillAdapter(FakeExecutionAdapter):
    def place_intent(self, intent: FollowerIntent) -> ExecutionReport:
        report = ExecutionReport(
            report_id=deterministic_cloid("overfill-report", intent.intent_id, len(self.reports)),
            intent_id=intent.intent_id,
            cloid=intent.cloid,
            status=IntentStatus.ACKED,
            exchange_status="overfill",
            exchange_ts_ms=now_ms(),
            payload={
                "intent": intent,
                "expected_size": intent.size,
                "filled_size": intent.size + Decimal("0.001"),
            },
        )
        self.reports.append(report)
        self.status_by_cloid[intent.cloid] = {"status": "open", "order": {"cloid": intent.cloid}}
        return report


def append_desired(store, *, mode=Mode.TESTNET, btc_size=Decimal("0.005")):
    desired = DesiredState(
        state_id=deterministic_cloid("desired-test", mode.value, btc_size, now_ms()),
        source_event_key="source-before",
        mode=mode,
        positions={"BTC": Position("BTC", btc_size, entry_px=Decimal("50000"), leverage=2)}
        if btc_size
        else {},
        reason="test baseline",
        created_ms=now_ms(),
    )
    store.append_desired_state(desired)
    return desired


def append_corrupt_desired(store, *, mode=Mode.TESTNET):
    with store.lock:
        with store.conn:
            store.conn.execute(
                """
                INSERT INTO desired_states(state_id, source_event_key, mode, payload_json, created_ms)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    deterministic_cloid("bad-desired", mode.value, now_ms()),
                    "source-before",
                    mode.value,
                    '{"positions":{"BTC":{"coin":"BTC","size":"not-a-number"}}}',
                    now_ms(),
                ),
            )


def test_service_uses_configured_info_timeout_for_default_source_client(base_config, store):
    config = replace(base_config, ops=OpsConfig(info_timeout_s=Decimal("2.5")))

    service = CopyTraderService(config, store=store)

    assert service.info_client.timeout_s == 2.5


def test_shadow_mode_observes_and_emits_intents_without_execution(base_config, store):
    service = CopyTraderService(base_config, store=store, info_client=FakeInfoClient())
    result = service.run_once()
    assert result["intents"]
    assert store.count("source_events") == 1
    assert store.count("follower_intents") == 1
    assert store.count("execution_reports") == 0


def test_exchange_cycle_uses_source_and_follower_account_value_for_sizing(base_config, store):
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        risk=replace(
            base_config.risk,
            max_notional_usd=Decimal("100000"),
            max_gross_exposure_usd=Decimal("100000"),
        ),
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            testnet_enable=True,
        ),
    )
    adapter = FakeExecutionAdapter(account_value=Decimal("100"))
    service = CopyTraderService(
        config,
        store=store,
        info_client=FakeInfoClient(),
        execution_adapter=adapter,
    )

    result = service.run_once()
    dashboard = service.dashboard()

    assert result["desired_state"]["positions"]["BTC"]["size"] == "0.01"
    assert dashboard["sizing"]["mode"] == "balance_scaled"
    assert dashboard["sizing"]["source_account_value"] == "1000"
    assert dashboard["sizing"]["follower_account_value"] == "100"


def test_shadow_pending_intents_do_not_block_later_testnet_run(base_config, store):
    shadow = CopyTraderService(base_config, store=store, info_client=FakeInfoClient())
    shadow_result = shadow.run_once()
    assert shadow_result["intents"]
    assert store.pending_intent_count(Mode.SHADOW) == 1

    info = FakeInfoClient()
    info.state["assetPositions"][0]["position"].pop("leverage", None)
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            testnet_enable=True,
        ),
    )
    adapter = FakeExecutionAdapter(forced_status=IntentStatus.FILLED)
    service = CopyTraderService(config, store=store, info_client=info, execution_adapter=adapter)
    result = service.run_once()

    assert result["intents"]
    assert any(report["status"] == "filled" for report in result["reports"])
    assert adapter.reports
    assert store.pending_intent_count(Mode.TESTNET) == 0
    assert service.safe_mode.reason == SafeModeReason.NONE


def test_dashboard_runtime_view_is_scoped_to_active_mode(base_config, store):
    shadow = CopyTraderService(base_config, store=store, info_client=FakeInfoClient())
    assert shadow.run_once()["intents"]

    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            testnet_enable=True,
        ),
    )
    service = CopyTraderService(config, store=store, info_client=FakeInfoClient(), execution_adapter=FakeExecutionAdapter())
    dashboard = service.dashboard()

    assert dashboard["ops"]["pending_intent_count"] == 0
    assert dashboard["runtime_state"]["pending_intents"] == []
    assert dashboard["runtime_state"]["desired_state_count"] == 0
    assert dashboard["recent_intents"] == []
    assert store.count("follower_intents") == 1


def test_shadow_mode_reuses_planning_identity_for_identical_reconciles(base_config, store, monkeypatch):
    counter = {"ticks": 0}

    def increasing_now_ms():
        counter["ticks"] += 1
        return now_ms() + counter["ticks"]

    monkeypatch.setattr("hyperliquid_copytrader.observer.now_ms", increasing_now_ms)
    service = CopyTraderService(base_config, store=store, info_client=FakeInfoClient())

    first = service.run_once()
    second = service.run_once()

    assert store.count("source_events") == 2
    assert first["desired_state"]["state_id"] == second["desired_state"]["state_id"]
    assert first["intents"][0]["source_event_key"] == second["intents"][0]["source_event_key"]
    assert first["intents"][0]["cloid"] == second["intents"][0]["cloid"]
    assert store.count("desired_states") == 1
    assert store.count("follower_intents") == 1


def test_reentered_source_exposure_gets_fresh_planning_identity(base_config, store, monkeypatch):
    counter = {"ticks": 0}

    def increasing_now_ms():
        counter["ticks"] += 1
        return now_ms() + counter["ticks"]

    monkeypatch.setattr("hyperliquid_copytrader.observer.now_ms", increasing_now_ms)
    config = replace(base_config, mode=Mode.PAPER)
    info = FakeInfoClient()
    original_positions = list(info.state["assetPositions"])
    service = CopyTraderService(config, store=store, info_client=info)

    first = service.run_once()
    info.state["assetPositions"] = []
    flat = service.run_once()
    info.state["assetPositions"] = original_positions
    reentered = service.run_once()

    assert first["reports"][0]["status"] == "filled"
    assert flat["reports"][0]["status"] == "filled"
    assert reentered["reports"][0]["status"] == "filled"
    assert first["intents"][0]["source_event_key"] != reentered["intents"][0]["source_event_key"]
    assert first["intents"][0]["cloid"] != reentered["intents"][0]["cloid"]
    assert store.count("source_events") == 3
    assert store.count("desired_states") == 3
    assert store.count("follower_intents") == 3


def test_shadow_mode_preflight_blocker_stops_before_observation(base_config, store):
    config = replace(
        base_config,
        risk=replace(base_config.risk, slippage_bps=Decimal("10000")),
    )
    service = CopyTraderService(config, store=store, info_client=FakeInfoClient())
    result = service.run_once()
    assert result["intents"] == []
    assert result["reports"] == []
    assert result["safe_mode"]["reason"] == "preflight_failed"
    assert "slippage" in result["safe_mode"]["detail"]
    assert store.count("source_events") == 0
    assert store.count("desired_states") == 0
    assert store.count("follower_intents") == 0


def test_malformed_env_config_stops_before_observation(monkeypatch, tmp_path, store):
    monkeypatch.setenv("HLCT_DB_PATH", str(tmp_path / "bad-env.sqlite3"))
    monkeypatch.setenv("HLCT_FIXED_MULTIPLIER", "not-a-decimal")
    config = load_config()
    service = CopyTraderService(config, store=store, info_client=FakeInfoClient())
    result = service.run_once()
    assert result["intents"] == []
    assert result["reports"] == []
    assert result["safe_mode"]["reason"] == "preflight_failed"
    assert "HLCT_FIXED_MULTIPLIER must be a decimal value" in result["safe_mode"]["detail"]
    assert store.count("source_events") == 0
    assert store.count("desired_states") == 0
    assert store.count("follower_intents") == 0


def test_paper_mode_executes_intents_deterministically(base_config, store):
    config = replace(base_config, mode=Mode.PAPER)
    service = CopyTraderService(config, store=store, info_client=FakeInfoClient())
    result = service.run_once()
    assert result["reports"][0]["status"] == "filled"
    assert service.paper.positions["BTC"].size == Decimal("0.005")
    assert store.count("execution_reports") == 1


def test_paper_mode_preflight_blocker_does_not_execute_or_plan(base_config, store):
    config = replace(
        base_config,
        mode=Mode.PAPER,
        risk=replace(base_config.risk, slippage_bps=Decimal("-1")),
    )
    service = CopyTraderService(config, store=store, info_client=FakeInfoClient())
    result = service.run_once()
    assert result["intents"] == []
    assert result["reports"] == []
    assert result["safe_mode"]["reason"] == "preflight_failed"
    assert service.paper.positions == {}
    assert store.count("source_events") == 0
    assert store.count("follower_intents") == 0
    assert store.count("execution_reports") == 0


def test_paper_mode_blocks_when_portfolio_gross_cap_is_exceeded(base_config, store):
    risk = replace(base_config.risk, max_gross_exposure_usd=Decimal("300"))
    config = replace(base_config, mode=Mode.PAPER, risk=risk)
    service = CopyTraderService(
        config,
        store=store,
        info_client=add_eth_position(FakeInfoClient()),
    )
    result = service.run_once()
    assert service.safe_mode.reason.value == "risk_limit"
    assert "gross exposure" in service.safe_mode.detail
    assert {report["exchange_status"] for report in result["reports"]} == {"blocked:risk_limit"}
    assert service.paper.positions == {}
    assert store.count("desired_states") == 0


def test_cycle_guard_block_does_not_promote_desired_baseline(base_config, store):
    config = replace(
        base_config,
        mode=Mode.PAPER,
        ops=replace(base_config.ops, max_new_intents_per_cycle=1),
    )
    service = CopyTraderService(
        config,
        store=store,
        info_client=add_eth_position(FakeInfoClient()),
    )
    result = service.run_once()
    assert len(result["intents"]) == 2
    assert service.safe_mode.reason == SafeModeReason.RISK_LIMIT
    assert {report["exchange_status"] for report in result["reports"]} == {"blocked:risk_limit"}
    assert service.paper.positions == {}
    assert store.count("desired_states") == 0


def test_shadow_mode_trips_stale_source_when_reconcile_exceeds_threshold(base_config, store):
    risk = replace(base_config.risk, stale_source_ms=1)
    config = replace(base_config, risk=risk)
    service = CopyTraderService(
        config,
        store=store,
        info_client=SlowInfoClient(delay_s=0.01),
    )
    result = service.run_once()
    assert result["safe_mode"]["reason"] == "stale_source"
    assert "source data age" in result["safe_mode"]["detail"]
    assert result["intents"] == []
    assert result["reports"] == []
    assert store.count("source_events") == 1
    assert store.count("desired_states") == 0
    assert store.count("follower_intents") == 0


def test_shadow_mode_missing_mid_trips_stale_source_without_desired_baseline(base_config, store):
    service = CopyTraderService(
        base_config,
        store=store,
        info_client=MissingMidInfoClient("BTC"),
    )
    result = service.run_once()
    assert result["safe_mode"]["reason"] == "stale_source"
    assert "BTC missing positive mid price" in result["safe_mode"]["detail"]
    assert result["intents"] == []
    assert store.count("source_events") == 1
    assert store.count("desired_states") == 0
    assert store.count("follower_intents") == 0


def test_exchange_missing_mid_for_follower_delta_does_not_journal_flat_baseline(base_config, store):
    append_desired(store, btc_size=Decimal("0.005"))
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            testnet_enable=True,
        ),
    )
    info = MissingMidInfoClient("BTC")
    info.state["assetPositions"] = []
    service = CopyTraderService(
        config,
        store=store,
        info_client=info,
        execution_adapter=FakeExecutionAdapter(positions={"BTC": Position("BTC", Decimal("0.005"))}),
    )
    result = service.run_once()
    assert result["safe_mode"]["reason"] == "stale_source"
    assert "BTC" in result["safe_mode"]["detail"]
    assert "mid price" in result["safe_mode"]["detail"]
    assert store.count("desired_states") == 1
    assert store.latest_desired_positions(Mode.TESTNET)["BTC"].size == Decimal("0.005")
    assert len(result["intents"]) == 1
    assert result["reports"][0]["exchange_status"] == "blocked:stale_source"


def test_run_once_trips_rest_lag_when_source_reconcile_fails(base_config, store):
    service = CopyTraderService(
        base_config,
        store=store,
        info_client=FailingInfoClient("clearinghouseState", "source down"),
    )
    result = service.run_once()
    assert result["intents"] == []
    assert result["reports"] == []
    assert result["safe_mode"]["reason"] == "rest_lag"
    assert "source REST reconcile failed: source down" in result["safe_mode"]["detail"]
    assert store.count("source_events") == 0
    assert store.count("desired_states") == 0
    assert store.count("follower_intents") == 0


def test_run_once_trips_rest_lag_when_asset_metadata_fails(base_config, store):
    service = CopyTraderService(
        base_config,
        store=store,
        info_client=FailingInfoClient("meta", "metadata down"),
    )
    result = service.run_once()
    assert result["intents"] == []
    assert result["reports"] == []
    assert result["safe_mode"]["reason"] == "rest_lag"
    assert "asset metadata load failed: metadata down" in result["safe_mode"]["detail"]
    assert store.count("source_events") == 1
    assert store.count("desired_states") == 0
    assert store.count("follower_intents") == 0


def test_exchange_mode_blocks_stale_follower_reconcile(base_config, store):
    risk = replace(base_config.risk, stale_follower_ms=1)
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        risk=risk,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            testnet_enable=True,
        ),
    )
    adapter = StaleReconcileAdapter()
    service = CopyTraderService(
        config,
        store=store,
        info_client=FakeInfoClient(),
        execution_adapter=adapter,
    )
    result = service.run_once()
    assert service.safe_mode.reason == SafeModeReason.STALE_FOLLOWER
    assert result["intents"] == []
    assert result["reports"] == []
    assert store.count("source_events") == 1
    assert store.count("desired_states") == 0
    assert store.count("follower_intents") == 0
    assert store.count("execution_reports") == 1
    assert adapter.reports == []


def test_exchange_run_once_trips_stale_follower_when_reconcile_raises(base_config, store):
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            testnet_enable=True,
        ),
    )
    service = CopyTraderService(
        config,
        store=store,
        info_client=FakeInfoClient(),
        execution_adapter=FailingReconcileAdapter(),
    )
    result = service.run_once()
    assert result["intents"] == []
    assert result["reports"] == []
    assert result["safe_mode"]["reason"] == "stale_follower"
    assert "follower reconcile failed: reconcile down" in result["safe_mode"]["detail"]
    assert store.count("source_events") == 1
    assert store.count("desired_states") == 0
    assert store.runtime_lease(service._runtime_lease_name("run_once")) is None


def test_exchange_place_exception_records_terminal_report_and_safe_mode(base_config, store):
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            testnet_enable=True,
        ),
    )
    service = CopyTraderService(
        config,
        store=store,
        info_client=FakeInfoClient(),
        execution_adapter=RaisingPlaceIntentAdapter(),
    )
    result = service.run_once()
    assert result["reports"][0]["exchange_status"] == "leverage_updated"
    assert result["reports"][1]["exchange_status"] == "dead_man_scheduled"
    assert result["reports"][2]["status"] == "rejected"
    assert result["reports"][2]["exchange_status"] == "exception"
    assert "place_intent raised: placement exploded" in result["reports"][2]["payload"]["error"]
    assert service.safe_mode.reason == SafeModeReason.AMBIGUOUS_EXCHANGE_RESPONSE
    assert store.pending_intent_count() == 0
    assert store.count("execution_reports") == 4
    assert store.runtime_lease(service._runtime_lease_name("run_once")) is None


def test_exchange_updates_leverage_before_risk_increasing_open(base_config, store):
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            testnet_enable=True,
        ),
    )
    adapter = FakeExecutionAdapter()
    service = CopyTraderService(config, store=store, info_client=FakeInfoClient(), execution_adapter=adapter)
    result = service.run_once()
    assert adapter.leverage_updates == [("BTC", 2, True)]
    assert result["reports"][0]["exchange_status"] == "leverage_updated"
    assert result["reports"][1]["exchange_status"] == "dead_man_scheduled"
    assert result["reports"][2]["status"] == "acked"
    assert store.count("execution_reports") == 4


def test_exchange_blocks_order_when_leverage_update_rejects(base_config, store):
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            testnet_enable=True,
        ),
    )
    adapter = FakeExecutionAdapter(forced_status=IntentStatus.REJECTED)
    service = CopyTraderService(config, store=store, info_client=FakeInfoClient(), execution_adapter=adapter)
    result = service.run_once()
    assert adapter.leverage_updates == []
    assert len(adapter.reports) == 1
    assert result["reports"][0]["status"] == "rejected"
    assert result["reports"][0]["exchange_status"] == "rejected"
    assert result["reports"][1]["exchange_status"] == "blocked:ambiguous_exchange_response"
    assert service.safe_mode.reason == SafeModeReason.AMBIGUOUS_EXCHANGE_RESPONSE


def test_exchange_blocks_order_when_leverage_update_is_ambiguous(base_config, store):
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            testnet_enable=True,
        ),
    )
    adapter = AmbiguousLeverageAdapter()
    service = CopyTraderService(config, store=store, info_client=FakeInfoClient(), execution_adapter=adapter)
    result = service.run_once()
    assert len(adapter.reports) == 1
    assert result["reports"][0]["exchange_status"] == "ambiguous_leverage_response"
    assert result["reports"][1]["exchange_status"] == "blocked:ambiguous_exchange_response"
    assert service.safe_mode.reason == SafeModeReason.AMBIGUOUS_EXCHANGE_RESPONSE


def test_exchange_run_once_blocks_when_journal_baseline_is_malformed(base_config, store):
    append_corrupt_desired(store)
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            testnet_enable=True,
        ),
    )
    service = CopyTraderService(
        config,
        store=store,
        info_client=FakeInfoClient(),
        execution_adapter=FakeExecutionAdapter(),
    )
    result = service.run_once()
    assert result["intents"] == []
    assert result["reports"] == []
    assert result["safe_mode"]["reason"] == "startup_reconcile"
    assert "journal baseline rebuild failed" in result["safe_mode"]["detail"]
    assert store.count("source_events") == 1
    assert store.count("desired_states") == 1
    assert store.count("follower_intents") == 0
    assert store.runtime_lease(service._runtime_lease_name("run_once")) is None


def test_manual_reconcile_does_not_clear_safe_mode_with_stale_follower_snapshot(base_config, store):
    risk = replace(base_config.risk, stale_follower_ms=1)
    config = replace(base_config, mode=Mode.TESTNET, risk=risk)
    service = CopyTraderService(
        config,
        store=store,
        info_client=FakeInfoClient(),
        execution_adapter=StaleReconcileAdapter(),
    )
    service.safe_mode.trip(SafeModeReason.ORDER_TIMEOUT, "existing blocker")
    service.manual_reconcile()
    assert service.safe_mode.reason == SafeModeReason.STALE_FOLLOWER


def test_manual_reconcile_trips_stale_follower_when_reconcile_raises(base_config, store):
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            testnet_enable=True,
        ),
    )
    service = CopyTraderService(
        config,
        store=store,
        info_client=FakeInfoClient(),
        execution_adapter=FailingReconcileAdapter(),
    )
    result = service.manual_reconcile()
    assert result["cleared"] is False
    assert service.safe_mode.reason == SafeModeReason.STALE_FOLLOWER
    assert "manual follower reconcile failed: reconcile down" in service.safe_mode.detail
    assert store.runtime_lease(service._runtime_lease_name("manual_reconcile")) is None


def test_manual_reconcile_refuses_malformed_journal_baseline(base_config, store):
    append_corrupt_desired(store)
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            testnet_enable=True,
        ),
    )
    service = CopyTraderService(
        config,
        store=store,
        info_client=FakeInfoClient(),
        execution_adapter=FakeExecutionAdapter(),
    )
    service.safe_mode.trip(SafeModeReason.ORDER_TIMEOUT, "existing blocker")
    result = service.manual_reconcile()
    assert result["safe_mode"]["cleared"] is False
    assert service.safe_mode.reason == SafeModeReason.STARTUP_RECONCILE
    assert "journal baseline rebuild failed" in service.safe_mode.detail
    assert store.runtime_lease(service._runtime_lease_name("manual_reconcile")) is None


def test_exchange_mode_blocks_unknown_existing_follower_position(base_config, store):
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            testnet_enable=True,
        ),
    )
    adapter = FakeExecutionAdapter(positions={"BTC": Position("BTC", Decimal("0.001"))})
    service = CopyTraderService(
        config,
        store=store,
        info_client=FakeInfoClient(),
        execution_adapter=adapter,
    )
    result = service.run_once()
    assert service.safe_mode.reason == SafeModeReason.MANUAL_INTERVENTION
    assert "before any journaled desired state" in service.safe_mode.detail
    assert {report["exchange_status"] for report in result["reports"]} == {"blocked:manual_intervention"}
    assert adapter.reports == []


def test_exchange_mode_allows_follower_position_matching_latest_desired(base_config, store):
    append_desired(store, btc_size=Decimal("0.005"))
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            testnet_enable=True,
        ),
    )
    adapter = FakeExecutionAdapter(positions={"BTC": Position("BTC", Decimal("0.005"))})
    service = CopyTraderService(
        config,
        store=store,
        info_client=FakeInfoClient(),
        execution_adapter=adapter,
    )
    result = service.run_once()
    assert result["intents"] == []
    assert not service.safe_mode.enabled
    assert adapter.reports == []


def test_exchange_mode_blocks_matching_size_with_wrong_leverage(base_config, store):
    append_desired(store, btc_size=Decimal("0.005"))
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            testnet_enable=True,
        ),
    )
    adapter = FakeExecutionAdapter(positions={"BTC": Position("BTC", Decimal("0.005"), leverage=5)})
    service = CopyTraderService(
        config,
        store=store,
        info_client=FakeInfoClient(),
        execution_adapter=adapter,
    )
    result = service.run_once()
    assert service.safe_mode.reason == SafeModeReason.MANUAL_INTERVENTION
    assert "BTC expected leverage 2 actual 5" in service.safe_mode.detail
    assert result["intents"] == []
    assert result["reports"] == []
    assert adapter.reports == []


def test_exchange_mode_blocks_unknown_uncloided_open_order(base_config, store):
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            testnet_enable=True,
        ),
    )
    adapter = FakeExecutionAdapter(
        open_orders=[OpenOrder("BTC", "buy", Decimal("0.01"), Decimal("50000"))]
    )
    service = CopyTraderService(config, store=store, info_client=FakeInfoClient(), execution_adapter=adapter)
    result = service.run_once()
    assert service.safe_mode.reason == SafeModeReason.MANUAL_INTERVENTION
    assert {report["exchange_status"] for report in result["reports"]} == {"blocked:manual_intervention"}
    assert adapter.reports == []


def test_manual_reconcile_does_not_clear_safe_mode_with_position_mismatch(base_config, store):
    append_desired(store, btc_size=Decimal("0.005"))
    config = replace(base_config, mode=Mode.TESTNET)
    service = CopyTraderService(
        config,
        store=store,
        info_client=FakeInfoClient(),
        execution_adapter=FakeExecutionAdapter(positions={}),
    )
    service.safe_mode.trip(SafeModeReason.ORDER_TIMEOUT, "existing blocker")
    service.manual_reconcile()
    assert service.safe_mode.reason == SafeModeReason.MANUAL_INTERVENTION
    assert "BTC expected 0.005 actual 0" in service.safe_mode.detail


def test_exchange_resume_clears_only_after_fresh_matching_reconcile(base_config, store):
    append_desired(store, btc_size=Decimal("0.005"))
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            testnet_enable=True,
        ),
    )
    service = CopyTraderService(
        config,
        store=store,
        info_client=FakeInfoClient(),
        execution_adapter=FakeExecutionAdapter(positions={"BTC": Position("BTC", Decimal("0.005"))}),
    )
    service.safe_mode.trip(SafeModeReason.ORDER_TIMEOUT, "existing blocker")
    result = service.resume("operator reviewed exchange truth")
    assert result["cleared"] is True
    assert not service.safe_mode.enabled
    assert result["safe_mode"]["reason"] == "none"


def test_exchange_resume_refuses_unresolved_pending_intents(base_config, store):
    append_desired(store, btc_size=Decimal("0.005"))
    pending = FollowerIntent(
        intent_id="pending-resume",
        cloid="0x44444444444444444444444444444444",
        action=IntentAction.OPEN,
        coin="BTC",
        side="buy",
        size=Decimal("0.01"),
        price=Decimal("50000"),
        reduce_only=False,
        mode=Mode.TESTNET,
        source_event_key="old",
        reason="old unresolved intent",
        created_ms=now_ms(),
    )
    store.append_intent(pending)
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            testnet_enable=True,
        ),
    )
    service = CopyTraderService(
        config,
        store=store,
        info_client=FakeInfoClient(),
        execution_adapter=FakeExecutionAdapter(positions={"BTC": Position("BTC", Decimal("0.005"))}),
    )
    service.safe_mode.trip(SafeModeReason.ORDER_TIMEOUT, "existing blocker")
    result = service.resume()
    assert result["cleared"] is False
    assert service.safe_mode.reason == SafeModeReason.RESTART_MID_FILL
    assert "must settle" in service.safe_mode.detail


def test_exchange_resume_refuses_stale_reconcile(base_config, store):
    append_desired(store, btc_size=Decimal("0.005"))
    risk = replace(base_config.risk, stale_follower_ms=1)
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        risk=risk,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            testnet_enable=True,
        ),
    )
    service = CopyTraderService(
        config,
        store=store,
        info_client=FakeInfoClient(),
        execution_adapter=StaleReconcileAdapter(positions={"BTC": Position("BTC", Decimal("0.005"))}),
    )
    service.safe_mode.trip(SafeModeReason.ORDER_TIMEOUT, "existing blocker")
    result = service.resume()
    assert result["cleared"] is False
    assert service.safe_mode.reason == SafeModeReason.STALE_FOLLOWER


def test_exchange_resume_trips_stale_follower_when_reconcile_raises(base_config, store):
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            testnet_enable=True,
        ),
    )
    service = CopyTraderService(
        config,
        store=store,
        info_client=FakeInfoClient(),
        execution_adapter=FailingReconcileAdapter(),
    )
    service.safe_mode.trip(SafeModeReason.ORDER_TIMEOUT, "existing blocker")
    result = service.resume()
    assert result["cleared"] is False
    assert service.safe_mode.reason == SafeModeReason.STALE_FOLLOWER
    assert "resume follower reconcile failed: reconcile down" in service.safe_mode.detail
    assert store.runtime_lease(service._runtime_lease_name("resume")) is None


def test_manual_reconcile_does_not_clear_with_pending_intents(base_config, store):
    append_desired(store, btc_size=Decimal("0.005"))
    pending = FollowerIntent(
        intent_id="pending-manual",
        cloid="0x55555555555555555555555555555555",
        action=IntentAction.OPEN,
        coin="BTC",
        side="buy",
        size=Decimal("0.01"),
        price=Decimal("50000"),
        reduce_only=False,
        mode=Mode.TESTNET,
        source_event_key="old",
        reason="old unresolved intent",
        created_ms=now_ms(),
    )
    store.append_intent(pending)
    config = replace(base_config, mode=Mode.TESTNET)
    service = CopyTraderService(
        config,
        store=store,
        info_client=FakeInfoClient(),
        execution_adapter=FakeExecutionAdapter(positions={"BTC": Position("BTC", Decimal("0.005"))}),
    )
    service.safe_mode.trip(SafeModeReason.ORDER_TIMEOUT, "existing blocker")
    result = service.manual_reconcile()
    assert result["safe_mode"]["cleared"] is False
    assert service.safe_mode.reason == SafeModeReason.RESTART_MID_FILL


def test_local_resume_refuses_active_kill_switch(base_config, store, tmp_path):
    kill = tmp_path / "KILL_SWITCH"
    kill.write_text("stop", encoding="utf-8")
    config = replace(base_config, mode=Mode.PAPER, ops=replace(base_config.ops, kill_switch_path=kill))
    service = CopyTraderService(config, store=store, info_client=FakeInfoClient())
    service.safe_mode.trip(SafeModeReason.OPERATOR_KILL_SWITCH, "existing kill")
    result = service.resume("operator attempted resume")
    assert result["cleared"] is False
    assert service.safe_mode.reason == SafeModeReason.OPERATOR_KILL_SWITCH
    assert str(kill) in service.safe_mode.detail


def test_local_manual_reconcile_refuses_active_kill_switch(base_config, store, tmp_path):
    kill = tmp_path / "KILL_SWITCH"
    kill.write_text("stop", encoding="utf-8")
    config = replace(base_config, mode=Mode.PAPER, ops=replace(base_config.ops, kill_switch_path=kill))
    service = CopyTraderService(config, store=store, info_client=FakeInfoClient())
    service.safe_mode.trip(SafeModeReason.OPERATOR_KILL_SWITCH, "existing kill")
    result = service.manual_reconcile()
    assert result["cleared"] is False
    assert service.safe_mode.reason == SafeModeReason.OPERATOR_KILL_SWITCH
    assert str(kill) in service.safe_mode.detail


def test_manual_reconcile_does_not_clear_live_blocked_preflight(base_config, store):
    config = replace(
        base_config,
        mode=Mode.LIVE,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
        ),
    )
    service = CopyTraderService(
        config,
        store=store,
        info_client=FakeInfoClient(),
        execution_adapter=FakeExecutionAdapter(),
    )
    service.safe_mode.trip(SafeModeReason.LIVE_BLOCKED, "existing live blocker")
    result = service.manual_reconcile()
    assert result["safe_mode"]["cleared"] is False
    assert service.safe_mode.reason == SafeModeReason.LIVE_BLOCKED
    assert "HLCT_LIVE_ENABLE=true" in service.safe_mode.detail


def test_manual_reconcile_refuses_concurrent_exchange_lease(base_config, store):
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            testnet_enable=True,
        ),
    )
    service = CopyTraderService(
        config,
        store=store,
        info_client=FakeInfoClient(),
        execution_adapter=FakeExecutionAdapter(),
    )
    store.acquire_runtime_lease(
        name=service._runtime_lease_name("run_once"),
        owner="other-runner",
        ttl_ms=10_000,
    )
    result = service.manual_reconcile()
    assert result["cleared"] is False
    assert service.safe_mode.reason == SafeModeReason.CONCURRENT_INSTANCE


def test_testnet_mode_is_env_gated(base_config, store):
    config = replace(base_config, mode=Mode.TESTNET)
    service = CopyTraderService(
        config,
        store=store,
        info_client=FakeInfoClient(),
        execution_adapter=FakeExecutionAdapter(),
    )
    report = service.preflight()
    assert not report.passed
    assert service.safe_mode.enabled


def test_testnet_startup_auto_clears_dead_man_volume_gate(base_config, store):
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            testnet_enable=True,
        ),
    )
    detail = (
        "{'scheduled_time_ms': 123, 'response': {'status': 'err', "
        "'response': 'Cannot set scheduled cancel time until enough volume traded. "
        "Required: $1000000. Traded: $81484.85.'}}"
    )
    first = CopyTraderService(
        config,
        store=store,
        info_client=FakeInfoClient(),
        execution_adapter=FakeExecutionAdapter(),
    )
    first.safe_mode.trip(SafeModeReason.AMBIGUOUS_EXCHANGE_RESPONSE, detail)

    second = CopyTraderService(
        config,
        store=store,
        info_client=FakeInfoClient(),
        execution_adapter=FakeExecutionAdapter(),
    )

    assert not second.safe_mode.enabled
    assert second.safe_mode.reason == SafeModeReason.NONE
    assert store.latest_safe_mode()["detail"] == "auto-cleared testnet-only scheduleCancel volume rejection"


def test_live_startup_keeps_dead_man_volume_gate_safe_mode(base_config, store):
    config = replace(
        base_config,
        mode=Mode.LIVE,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            live_enable=True,
            confirm_mainnet_live=True,
        ),
    )
    detail = "Cannot set scheduled cancel time until enough volume traded."
    first = CopyTraderService(
        config,
        store=store,
        info_client=FakeInfoClient(),
        execution_adapter=FakeExecutionAdapter(),
    )
    first.safe_mode.trip(SafeModeReason.AMBIGUOUS_EXCHANGE_RESPONSE, detail)

    second = CopyTraderService(
        config,
        store=store,
        info_client=FakeInfoClient(),
        execution_adapter=FakeExecutionAdapter(),
    )

    assert second.safe_mode.enabled
    assert second.safe_mode.reason == SafeModeReason.AMBIGUOUS_EXCHANGE_RESPONSE


def test_exchange_preflight_runs_signed_auth_probe_once_per_cooldown(base_config, store):
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            testnet_enable=True,
        ),
    )
    adapter = FakeExecutionAdapter()
    service = CopyTraderService(
        config,
        store=store,
        info_client=FakeInfoClient(),
        execution_adapter=adapter,
    )

    first = service.preflight()
    second = service.preflight()

    assert first.passed
    assert second.passed
    assert [report.exchange_status for report in adapter.auth_probe_reports] == ["auth_probe_ok"]
    assert store.count("execution_reports") == 1
    row = store.latest_successful_auth_probe(
        mode=Mode.TESTNET,
        account="0xf000000000000000000000000000000000000000",
        since_ms=now_ms() - config.ops.auth_probe_interval_ms,
    )
    assert row is not None


def test_exchange_preflight_rejected_auth_probe_blocks_exchange_mode(base_config, store):
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            testnet_enable=True,
        ),
    )
    adapter = FakeExecutionAdapter(auth_probe_status=IntentStatus.REJECTED)
    service = CopyTraderService(
        config,
        store=store,
        info_client=FakeInfoClient(),
        execution_adapter=adapter,
    )

    report = service.preflight()

    assert not report.passed
    assert any("exchange auth probe failed" in blocker for blocker in report.blockers)
    assert service.safe_mode.reason == SafeModeReason.TESTNET_BLOCKED
    assert store.count("execution_reports") == 1


def test_exchange_preflight_slow_auth_probe_does_not_seed_cooldown(base_config, store):
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            testnet_enable=True,
        ),
        ops=OpsConfig(
            exchange_action_timeout_s=Decimal("0.01"),
            exchange_expires_after_ms=1,
        ),
    )
    adapter = FakeExecutionAdapter(auth_probe_delay_s=0.02)
    service = CopyTraderService(
        config,
        store=store,
        info_client=FakeInfoClient(),
        execution_adapter=adapter,
    )

    first = service.preflight()
    second = service.preflight()

    assert not first.passed
    assert not second.passed
    assert len(adapter.auth_probe_reports) == 2
    rows = store.conn.execute(
        "SELECT exchange_status FROM execution_reports ORDER BY seq DESC LIMIT 2"
    ).fetchall()
    assert [row["exchange_status"] for row in rows] == ["auth_probe_timeout", "auth_probe_timeout"]
    assert store.latest_successful_auth_probe(
        mode=Mode.TESTNET,
        account="0xf000000000000000000000000000000000000000",
        since_ms=now_ms() - config.ops.auth_probe_interval_ms,
    ) is None


def test_testnet_smoke_returns_safe_payload_when_preflight_fails(base_config, store):
    config = replace(base_config, mode=Mode.TESTNET)
    service = CopyTraderService(
        config,
        store=store,
        info_client=FakeInfoClient(),
        execution_adapter=FakeExecutionAdapter(),
    )
    result = service.testnet_smoke("BTC")
    assert result["preflight"]["passed"] is False
    assert result["place"] is None
    assert result["cancel"] is None
    assert result["reconcile"] is None
    assert result["safe_mode"]["reason"] == "testnet_blocked"
    assert store.count("follower_intents") == 0
    assert store.count("execution_reports") == 0


def test_testnet_smoke_places_cancels_and_reconciles_when_gated(base_config, store):
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            testnet_enable=True,
        ),
    )
    adapter = FakeExecutionAdapter()
    service = CopyTraderService(
        config,
        store=store,
        info_client=FakeInfoClient(),
        execution_adapter=adapter,
    )
    result = service.testnet_smoke("BTC")
    assert result["place"]["status"] == "acked"
    assert result["cancel"]["status"] == "canceled"
    assert result["dead_man"]["exchange_status"] == "dead_man_scheduled"
    assert result["dead_man_clear"]["exchange_status"] == "dead_man_cleared"
    assert result["reconcile"]["source"] == "fake"
    assert store.count("execution_reports") == 5


def test_testnet_smoke_continues_when_dead_man_schedule_fails(base_config, store):
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            testnet_enable=True,
        ),
    )
    adapter = FakeExecutionAdapter(schedule_cancel_status=IntentStatus.REJECTED)
    service = CopyTraderService(
        config,
        store=store,
        info_client=FakeInfoClient(),
        execution_adapter=adapter,
    )
    result = service.testnet_smoke("BTC")
    assert result["dead_man"]["status"] == "rejected"
    assert result["place"]["status"] == "acked"
    assert result["cancel"]["status"] == "canceled"
    assert result["dead_man_clear"] is None
    assert result["safe_mode"]["reason"] == "none"


def test_testnet_active_smoke_fills_closes_and_validates_balance_delta(base_config, store):
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            testnet_enable=True,
        ),
    )
    adapter = FillingActiveSmokeAdapter()
    service = CopyTraderService(
        config,
        store=store,
        info_client=FakeInfoClient(),
        execution_adapter=adapter,
    )

    result = service.testnet_active_smoke("BTC")

    assert result["passed"] is True
    assert result["entry"]["status"] == "filled"
    assert result["exit"]["status"] == "filled"
    assert result["after_reconcile"]["positions"] == {}
    assert result["after_reconcile"]["open_orders"] == []
    assert Decimal(result["balance_delta"]) != Decimal("0")
    assert result["safe_mode"]["enabled"] is False
    assert store.pending_intent_count(Mode.TESTNET) == 0


def test_testnet_smoke_market_data_failure_trips_rest_lag(base_config, store):
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            testnet_enable=True,
        ),
    )
    service = CopyTraderService(
        config,
        store=store,
        info_client=FailingInfoClient("allMids", "mids down"),
        execution_adapter=FakeExecutionAdapter(),
    )
    result = service.testnet_smoke("BTC")
    assert result["preflight"]["passed"] is True
    assert result["place"] is None
    assert result["cancel"] is None
    assert result["reconcile"] is None
    assert result["safe_mode"]["reason"] == "rest_lag"
    assert "testnet smoke market data load failed: mids down" in result["safe_mode"]["detail"]
    assert store.count("follower_intents") == 0
    assert store.count("execution_reports") == 1
    assert store.runtime_lease(service._runtime_lease_name("testnet_smoke")) is None


def test_testnet_smoke_honors_runtime_rate_limiter(base_config, store):
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            testnet_enable=True,
        ),
        ops=replace(base_config.ops, max_exchange_actions_per_minute=2),
    )
    adapter = FakeExecutionAdapter()
    service = CopyTraderService(config, store=store, info_client=FakeInfoClient(), execution_adapter=adapter)
    service.exchange_rate_limiter.record()
    result = service.testnet_smoke("BTC")
    assert result["place"]["status"] == "skipped"
    assert result["place"]["exchange_status"] == "blocked:rate_limit"
    assert result["cancel"] is None
    assert adapter.reports == []
    assert service.safe_mode.reason.value == "rate_limit"


def test_testnet_smoke_honors_persistent_rate_limiter_after_restart(base_config, store):
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            testnet_enable=True,
        ),
        ops=replace(base_config.ops, max_exchange_actions_per_minute=2),
    )
    first_adapter = FakeExecutionAdapter()
    first = CopyTraderService(
        config,
        store=store,
        info_client=FakeInfoClient(),
        execution_adapter=first_adapter,
    )
    first_result = first.testnet_smoke("BTC")
    assert first_result["place"]["status"] == "acked"
    assert first_result["cancel"]["status"] == "canceled"

    second_adapter = FakeExecutionAdapter(positions={"BTC": Position("BTC", Decimal("0.005"))})
    second = CopyTraderService(
        config,
        store=store,
        info_client=FakeInfoClient(),
        execution_adapter=second_adapter,
    )
    result = second.testnet_smoke("BTC")
    assert result["dead_man"]["status"] == "skipped"
    assert result["dead_man"]["exchange_status"] == "blocked:rate_limit"
    assert result["place"]["exchange_status"] == "blocked:rate_limit"
    assert "persistent action rate limit hit" in result["dead_man"]["payload"]["detail"]
    assert result["cancel"] is None
    assert second_adapter.reports == []
    assert second.safe_mode.reason == SafeModeReason.RATE_LIMIT


def test_testnet_smoke_trips_circuit_breaker_on_rejected_place(base_config, store):
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            testnet_enable=True,
        ),
        ops=replace(base_config.ops, circuit_breaker_failure_threshold=1),
    )
    adapter = FakeExecutionAdapter(forced_status=IntentStatus.REJECTED)
    service = CopyTraderService(config, store=store, info_client=FakeInfoClient(), execution_adapter=adapter)
    result = service.testnet_smoke("BTC")
    assert result["place"]["status"] == "rejected"
    assert result["cancel"] is None
    assert service.safe_mode.reason.value == "circuit_breaker"


def test_testnet_smoke_records_timeout_but_still_attempts_cancel(base_config, store):
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            testnet_enable=True,
        ),
        ops=replace(
            base_config.ops,
            exchange_action_timeout_s=Decimal("0.001"),
            exchange_expires_after_ms=1,
        ),
    )
    adapter = FakeExecutionAdapter(delay_s=0.01)
    service = CopyTraderService(config, store=store, info_client=FakeInfoClient(), execution_adapter=adapter)
    result = service.testnet_smoke("BTC")
    assert result["place"]["status"] == "acked"
    assert result["cancel"]["status"] == "canceled"
    assert Decimal(result["place"]["payload"]["elapsed_s"]) > Decimal("0.001")
    assert service.safe_mode.reason.value == "order_timeout"


def test_testnet_smoke_cancel_reject_trips_cancel_reject(base_config, store):
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            testnet_enable=True,
        ),
    )
    adapter = RejectingCancelAdapter(forced_status=IntentStatus.ACKED)
    service = CopyTraderService(config, store=store, info_client=FakeInfoClient(), execution_adapter=adapter)

    result = service.testnet_smoke("BTC")

    assert result["place"]["status"] == "acked"
    assert result["cancel"]["status"] == "rejected"
    assert result["safe_mode"]["enabled"] is True
    assert service.safe_mode.reason == SafeModeReason.CANCEL_REJECT
    assert "status=open" in service.safe_mode.detail


def test_testnet_smoke_place_exception_records_report_and_skips_cancel(base_config, store):
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            testnet_enable=True,
        ),
    )
    service = CopyTraderService(
        config,
        store=store,
        info_client=FakeInfoClient(),
        execution_adapter=RaisingLimitOrderAdapter(),
    )
    result = service.testnet_smoke("BTC")
    assert result["place"]["status"] == "rejected"
    assert result["place"]["exchange_status"] == "exception"
    assert "exchange action raised: limit placement exploded" in result["place"]["payload"]["error"]
    assert result["cancel"] is None
    assert result["reconcile"] is None
    assert service.safe_mode.reason == SafeModeReason.AMBIGUOUS_EXCHANGE_RESPONSE
    assert store.count("execution_reports") == 3
    assert store.pending_intent_count() == 0


def test_testnet_smoke_reconcile_exception_trips_stale_follower(base_config, store):
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            testnet_enable=True,
        ),
    )
    service = CopyTraderService(
        config,
        store=store,
        info_client=FakeInfoClient(),
        execution_adapter=FailingReconcileAdapter(),
    )
    result = service.testnet_smoke("BTC")
    assert result["place"]["status"] == "acked"
    assert result["cancel"]["status"] == "canceled"
    assert result["reconcile"] == {"error": "reconcile down"}
    assert result["dead_man_clear"] is None
    assert service.safe_mode.reason == SafeModeReason.STALE_FOLLOWER
    assert "testnet smoke follower reconcile failed: reconcile down" in service.safe_mode.detail
    assert store.count("execution_reports") == 4
    assert store.count("reconcile_snapshots") == 0


def test_live_mode_stays_blocked_by_default(base_config, store):
    config = replace(base_config, mode=Mode.LIVE)
    service = CopyTraderService(
        config,
        store=store,
        info_client=FakeInfoClient(),
        execution_adapter=FakeExecutionAdapter(),
    )
    result = service.run_once()
    assert result["intents"] == []
    assert service.safe_mode.enabled
    assert service.safe_mode.reason.value == "live_blocked"


def test_testnet_smoke_refuses_non_testnet(base_config, store):
    service = CopyTraderService(base_config, store=store, info_client=FakeInfoClient())
    with pytest.raises(RuntimeError):
        service.testnet_smoke("BTC")


def test_testnet_active_smoke_refuses_non_testnet(base_config, store):
    service = CopyTraderService(base_config, store=store, info_client=FakeInfoClient())
    with pytest.raises(RuntimeError):
        service.testnet_active_smoke("BTC")


def test_exchange_mode_refuses_restart_with_unresolved_prior_intent(base_config, store):
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            testnet_enable=True,
        ),
    )
    pending = FollowerIntent(
        intent_id="pending-1",
        cloid="0x11111111111111111111111111111111",
        action=IntentAction.OPEN,
        coin="BTC",
        side="buy",
        size=Decimal("0.01"),
        price=Decimal("50000"),
        reduce_only=False,
        mode=Mode.TESTNET,
        source_event_key="old",
        reason="old unresolved intent",
        created_ms=now_ms(),
    )
    store.append_intent(pending)
    adapter = FakeExecutionAdapter()
    service = CopyTraderService(
        config,
        store=store,
        info_client=FakeInfoClient(),
        execution_adapter=adapter,
    )
    result = service.run_once()
    assert result["intents"] == []
    assert service.safe_mode.reason.value == "restart_mid_fill"
    assert adapter.reports == []


def test_exchange_mode_refuses_concurrent_runtime_lease_owner(base_config, store):
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            testnet_enable=True,
        ),
    )
    adapter = FakeExecutionAdapter()
    service = CopyTraderService(
        config,
        store=store,
        info_client=FakeInfoClient(),
        execution_adapter=adapter,
    )
    store.acquire_runtime_lease(
        name=service._runtime_lease_name("run_once"),
        owner="other-instance",
        ttl_ms=10_000,
    )
    result = service.run_once()
    assert result["intents"] == []
    assert service.safe_mode.reason.value == "concurrent_instance"
    assert adapter.reports == []


def test_exchange_runtime_lease_is_account_wide_across_operations(base_config, store):
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            testnet_enable=True,
        ),
    )
    service = CopyTraderService(
        config,
        store=store,
        info_client=FakeInfoClient(),
        execution_adapter=FakeExecutionAdapter(),
    )
    assert service._runtime_lease_name("run_once") == service._runtime_lease_name("settle_pending")
    assert service._runtime_lease_name("run_once") == service._runtime_lease_name("testnet_smoke")


def test_exchange_lease_diagnostics_classify_clear_active_and_stale(base_config, store):
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            testnet_enable=True,
        ),
    )
    service = CopyTraderService(
        config,
        store=store,
        info_client=FakeInfoClient(),
        execution_adapter=FakeExecutionAdapter(),
    )
    assert service._exchange_lease_diagnostics()["status"] == "clear"
    store.acquire_runtime_lease(
        name=service._runtime_lease_name("run_once"),
        owner="active",
        ttl_ms=10_000,
    )
    assert service._exchange_lease_diagnostics()["status"] == "active"
    with store.lock:
        with store.conn:
            store.conn.execute(
                "UPDATE runtime_leases SET expires_ms = ? WHERE name = ?",
                (1, service._runtime_lease_name("run_once")),
            )
    assert service._exchange_lease_diagnostics()["status"] == "stale"


def test_settlement_refuses_runtime_lease_held_by_run(base_config, store):
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            testnet_enable=True,
        ),
    )
    pending = FollowerIntent(
        intent_id="pending-lease",
        cloid="0x22222222222222222222222222222222",
        action=IntentAction.OPEN,
        coin="BTC",
        side="buy",
        size=Decimal("0.01"),
        price=Decimal("50000"),
        reduce_only=False,
        mode=Mode.TESTNET,
        source_event_key="old",
        reason="old unresolved intent",
        created_ms=now_ms(),
    )
    store.append_intent(pending)
    service = CopyTraderService(
        config,
        store=store,
        info_client=FakeInfoClient(),
        execution_adapter=FakeExecutionAdapter(),
    )
    store.acquire_runtime_lease(
        name=service._runtime_lease_name("run_once"),
        owner="other-runner",
        ttl_ms=10_000,
    )
    result = service.settle_pending_intents()
    assert result["settled"] == []
    assert result["pending_after"] == 1
    assert service.safe_mode.reason.value == "concurrent_instance"


def test_exchange_mode_releases_runtime_lease_after_successful_run(base_config, store):
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            testnet_enable=True,
        ),
    )
    adapter = FakeExecutionAdapter(forced_status=IntentStatus.FILLED)
    service = CopyTraderService(
        config,
        store=store,
        info_client=FakeInfoClient(),
        execution_adapter=adapter,
    )
    service.run_once()
    assert store.runtime_lease(service._runtime_lease_name("run_once")) is None
    assert adapter.reports


def test_exchange_ack_pauses_before_second_same_cycle_intent(base_config, store):
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            testnet_enable=True,
        ),
    )
    adapter = FakeExecutionAdapter()
    service = CopyTraderService(
        config,
        store=store,
        info_client=add_eth_position(FakeInfoClient()),
        execution_adapter=adapter,
    )
    result = service.run_once()
    assert len(result["intents"]) == 2
    assert len(adapter.reports) == 2
    assert adapter.leverage_updates == [("BTC", 2, True)]
    assert result["reports"][0]["exchange_status"] == "leverage_updated"
    assert result["reports"][1]["exchange_status"] == "dead_man_scheduled"
    assert result["reports"][2]["status"] == "acked"
    assert result["reports"][3]["exchange_status"] == "blocked:restart_mid_fill"
    assert service.safe_mode.reason == SafeModeReason.RESTART_MID_FILL
    assert store.pending_intent_count() == 1


def test_exchange_partial_fill_pauses_before_second_same_cycle_intent(base_config, store):
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            testnet_enable=True,
        ),
    )
    adapter = PartialFillAdapter()
    service = CopyTraderService(
        config,
        store=store,
        info_client=add_eth_position(FakeInfoClient()),
        execution_adapter=adapter,
    )
    result = service.run_once()
    assert len(result["intents"]) == 2
    assert len(adapter.reports) == 2
    assert adapter.leverage_updates == [("BTC", 2, True)]
    assert result["reports"][0]["exchange_status"] == "leverage_updated"
    assert result["reports"][1]["exchange_status"] == "dead_man_scheduled"
    assert result["reports"][2]["exchange_status"] == "partial_fill"
    assert result["reports"][3]["exchange_status"] == "blocked:partial_fill"
    assert service.safe_mode.reason == SafeModeReason.PARTIAL_FILL
    assert store.pending_intent_count() == 1


def test_exchange_overfill_pauses_before_second_same_cycle_intent(base_config, store):
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            testnet_enable=True,
        ),
    )
    adapter = OverfillAdapter()
    service = CopyTraderService(
        config,
        store=store,
        info_client=add_eth_position(FakeInfoClient()),
        execution_adapter=adapter,
    )
    result = service.run_once()
    assert len(result["intents"]) == 2
    assert result["reports"][0]["exchange_status"] == "leverage_updated"
    assert result["reports"][1]["exchange_status"] == "dead_man_scheduled"
    assert result["reports"][2]["exchange_status"] == "overfill"
    assert result["reports"][3]["exchange_status"] == "blocked:ambiguous_exchange_response"
    assert service.safe_mode.reason == SafeModeReason.AMBIGUOUS_EXCHANGE_RESPONSE
    assert "greater than expected" in service.safe_mode.detail
    assert store.pending_intent_count() == 1


def test_testnet_smoke_releases_runtime_lease_after_validation_exception(base_config, store):
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            testnet_enable=True,
        ),
    )
    service = CopyTraderService(
        config,
        store=store,
        info_client=FakeInfoClient(),
        execution_adapter=FakeExecutionAdapter(),
    )
    with pytest.raises(RuntimeError):
        service.testnet_smoke("DOGE")
    assert store.runtime_lease(service._runtime_lease_name("testnet_smoke")) is None


def test_exchange_mode_blocks_same_cycle_close_and_reopen(base_config, store):
    append_desired(store, btc_size=Decimal("0.005"))
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            testnet_enable=True,
        ),
    )
    info = FakeInfoClient()
    info.state["assetPositions"][0]["position"]["szi"] = "-1.0"
    adapter = FakeExecutionAdapter(positions={"BTC": Position("BTC", Decimal("0.005"))})
    service = CopyTraderService(config, store=store, info_client=info, execution_adapter=adapter)
    result = service.run_once()
    assert service.safe_mode.reason.value == "rapid_flip"
    assert len(result["intents"]) == 2
    assert {report["status"] for report in result["reports"]} == {"skipped"}
    assert adapter.reports == []
    assert store.count("desired_states") == 1


def test_kill_switch_blocks_paper_execution(base_config, store, tmp_path):
    kill = tmp_path / "KILL_SWITCH"
    kill.write_text("stop", encoding="utf-8")
    config = replace(base_config, mode=Mode.PAPER, ops=replace(base_config.ops, kill_switch_path=kill))
    service = CopyTraderService(config, store=store, info_client=FakeInfoClient())
    result = service.run_once()
    assert service.safe_mode.reason.value == "operator_kill_switch"
    assert result["reports"][0]["exchange_status"] == "blocked:operator_kill_switch"
    assert service.paper.positions == {}
    assert store.count("desired_states") == 0


def test_kill_switch_does_not_promote_exchange_desired_baseline(base_config, store, tmp_path):
    kill = tmp_path / "KILL_SWITCH"
    kill.write_text("stop", encoding="utf-8")
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        ops=replace(base_config.ops, kill_switch_path=kill),
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            testnet_enable=True,
        ),
    )
    adapter = FakeExecutionAdapter()
    service = CopyTraderService(config, store=store, info_client=FakeInfoClient(), execution_adapter=adapter)
    result = service.run_once()
    assert service.safe_mode.reason == SafeModeReason.OPERATOR_KILL_SWITCH
    assert result["reports"][0]["exchange_status"] == "blocked:operator_kill_switch"
    assert adapter.reports == []
    assert store.count("desired_states") == 0
    assert store.latest_desired_positions(Mode.TESTNET) is None


def test_exchange_runtime_rate_limiter_blocks_burst(base_config, store):
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            testnet_enable=True,
        ),
        ops=replace(base_config.ops, max_exchange_actions_per_minute=1),
    )
    adapter = FakeExecutionAdapter(forced_status=IntentStatus.FILLED)
    service = CopyTraderService(
        config,
        store=store,
        info_client=add_eth_position(FakeInfoClient()),
        execution_adapter=adapter,
    )
    result = service.run_once()
    assert len(result["intents"]) == 2
    assert len(adapter.reports) == 1
    assert service.safe_mode.reason.value == "rate_limit"
    assert any(report["exchange_status"] == "blocked:rate_limit" for report in result["reports"])


def test_exchange_order_arms_and_clears_dead_man_cancel(base_config, store):
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            testnet_enable=True,
        ),
    )
    info = FakeInfoClient()
    info.state["assetPositions"][0]["position"].pop("leverage", None)
    adapter = FakeExecutionAdapter(forced_status=IntentStatus.FILLED)
    service = CopyTraderService(config, store=store, info_client=info, execution_adapter=adapter)

    result = service.run_once()

    assert [report["exchange_status"] for report in result["reports"]] == [
        "dead_man_scheduled",
        "filled",
        "dead_man_cleared",
    ]
    assert len(adapter.reports) == 1
    assert adapter.scheduled_cancel_times[0] >= now_ms() + config.ops.dead_man_cancel_ms - 1000
    assert adapter.scheduled_cancel_times[-1] is None


def test_testnet_order_continues_when_dead_man_schedule_fails(base_config, store):
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            testnet_enable=True,
        ),
    )
    info = FakeInfoClient()
    info.state["assetPositions"][0]["position"].pop("leverage", None)
    adapter = FakeExecutionAdapter(
        forced_status=IntentStatus.FILLED,
        schedule_cancel_status=IntentStatus.REJECTED,
    )
    service = CopyTraderService(config, store=store, info_client=info, execution_adapter=adapter)

    result = service.run_once()

    assert [report["exchange_status"] for report in result["reports"]] == ["rejected", "filled"]
    assert len(adapter.reports) == 1
    assert service.safe_mode.reason == SafeModeReason.NONE


def test_live_order_blocks_when_dead_man_schedule_fails(base_config, store):
    config = replace(
        base_config,
        mode=Mode.LIVE,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            live_enable=True,
            confirm_mainnet_live=True,
        ),
    )
    info = FakeInfoClient()
    info.state["assetPositions"][0]["position"].pop("leverage", None)
    adapter = FakeExecutionAdapter(schedule_cancel_status=IntentStatus.REJECTED)
    service = CopyTraderService(config, store=store, info_client=info, execution_adapter=adapter)

    result = service.run_once()

    assert adapter.reports == []
    assert result["reports"][0]["exchange_status"] == "rejected"
    assert result["reports"][1]["exchange_status"].startswith("blocked:")
    assert service.safe_mode.reason == SafeModeReason.AMBIGUOUS_EXCHANGE_RESPONSE


def test_exchange_persistent_rate_limiter_blocks_after_restart(base_config, store):
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            testnet_enable=True,
        ),
        ops=replace(base_config.ops, max_exchange_actions_per_minute=1),
    )
    first = CopyTraderService(
        config,
        store=store,
        info_client=FakeInfoClient(),
        execution_adapter=FakeExecutionAdapter(forced_status=IntentStatus.FILLED),
    )
    first_result = first.run_once()
    assert first_result["reports"][0]["status"] == "filled"

    second_adapter = FakeExecutionAdapter(positions={"BTC": Position("BTC", Decimal("0.005"))})
    second = CopyTraderService(
        config,
        store=store,
        info_client=add_eth_position(FakeInfoClient()),
        execution_adapter=second_adapter,
    )
    result = second.run_once()
    assert second.safe_mode.reason == SafeModeReason.RATE_LIMIT
    assert any(
        "persistent action rate limit hit" in report["payload"]["detail"]
        for report in result["reports"]
        if report["exchange_status"] == "blocked:rate_limit"
    )
    assert second_adapter.reports == []


def test_exchange_circuit_breaker_blocks_after_reject(base_config, store):
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            testnet_enable=True,
        ),
        ops=replace(base_config.ops, circuit_breaker_failure_threshold=1),
    )
    adapter = FakeExecutionAdapter(forced_status=IntentStatus.REJECTED)
    service = CopyTraderService(
        config,
        store=store,
        info_client=add_eth_position(FakeInfoClient()),
        execution_adapter=adapter,
    )
    result = service.run_once()
    assert len(adapter.reports) == 1
    assert service.safe_mode.reason.value == "circuit_breaker"
    assert any(report["exchange_status"] == "blocked:circuit_breaker" for report in result["reports"])


def test_exchange_persistent_circuit_breaker_blocks_after_restart(base_config, store):
    store.append_execution_report(
        ExecutionReport(
            report_id="prior-reject",
            intent_id="prior-intent",
            cloid="0x66666666666666666666666666666666",
            status=IntentStatus.REJECTED,
            exchange_status="rejected",
            exchange_ts_ms=now_ms(),
            payload={"error": "prior reject"},
        )
    )
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            testnet_enable=True,
        ),
        ops=replace(base_config.ops, circuit_breaker_failure_threshold=1),
    )
    adapter = FakeExecutionAdapter()
    service = CopyTraderService(
        config,
        store=store,
        info_client=FakeInfoClient(),
        execution_adapter=adapter,
    )
    result = service.run_once()
    assert service.safe_mode.reason == SafeModeReason.CIRCUIT_BREAKER
    assert service.circuit_breaker.opened_ms is not None
    assert any(
        "circuit breaker open" in report["payload"]["detail"]
        for report in result["reports"]
        if report["exchange_status"] == "blocked:circuit_breaker"
    )
    assert adapter.reports == []


def test_exchange_circuit_breaker_seeds_failures_from_journal_after_restart(base_config, store):
    store.append_execution_report(
        ExecutionReport(
            report_id="prior-reject-seed",
            intent_id="prior-intent-seed",
            cloid="0x77777777777777777777777777777777",
            status=IntentStatus.REJECTED,
            exchange_status="rejected",
            exchange_ts_ms=now_ms(),
            payload={"error": "prior reject"},
        )
    )
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            testnet_enable=True,
        ),
        ops=replace(base_config.ops, circuit_breaker_failure_threshold=2),
    )
    adapter = FakeExecutionAdapter(forced_status=IntentStatus.REJECTED)
    service = CopyTraderService(
        config,
        store=store,
        info_client=FakeInfoClient(),
        execution_adapter=adapter,
    )
    result = service.run_once()
    assert len(adapter.reports) == 1
    assert result["reports"][0]["status"] == "rejected"
    assert service.safe_mode.reason == SafeModeReason.CIRCUIT_BREAKER


def test_exchange_slow_action_trips_timeout(base_config, store):
    config = replace(
        base_config,
        mode=Mode.TESTNET,
        exchange=ExchangeConfig(
            follower_account_address="0xf000000000000000000000000000000000000000",
            api_private_key="0x" + "1" * 64,
            testnet_enable=True,
        ),
        ops=replace(
            base_config.ops,
            exchange_action_timeout_s=Decimal("0.001"),
            exchange_expires_after_ms=1,
        ),
    )
    adapter = FakeExecutionAdapter(delay_s=0.01)
    service = CopyTraderService(config, store=store, info_client=FakeInfoClient(), execution_adapter=adapter)
    result = service.run_once()
    assert result["reports"][0]["status"] == "acked"
    assert service.safe_mode.reason.value == "order_timeout"
