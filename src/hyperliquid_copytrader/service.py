from __future__ import annotations

import json
from dataclasses import asdict, replace
from decimal import Decimal
from time import monotonic
from typing import Any
from uuid import uuid4

from .cloid import deterministic_cloid
from .config import AppConfig
from .copy_engine import AssetMeta, CopyEngine
from .exchange.hyperliquid import (
    ExecutionAdapter,
    HyperliquidExecutionAdapter,
    classify_order_status,
)
from .guard import ExecutionGuard
from .models import (
    DesiredState,
    ExecutionReport,
    FollowerIntent,
    IntentAction,
    IntentStatus,
    Mode,
    OpenOrder,
    Position,
    SafeModeReason,
    now_ms,
    parse_decimal,
    to_jsonable,
)
from .observer import HyperliquidInfoClient, InfoClient, SourceObserver
from .paper import PaperAccount
from .persistence import JournalIntegrityError, SQLiteStore
from .preflight import PreflightReport, build_preflight_report
from .precision import quantize_price, quantize_size
from .runtime import CircuitBreaker, RuntimeDecision, SlidingWindowRateLimiter
from .safety import ConsistencyShield, SafeModeController
from .security import redact_secrets


class CopyTraderService:
    def __init__(
        self,
        config: AppConfig,
        *,
        store: SQLiteStore | None = None,
        info_client: InfoClient | None = None,
        execution_adapter: ExecutionAdapter | None = None,
        paper_account: PaperAccount | None = None,
    ):
        self.config = config
        self.instance_id = uuid4().hex
        self.store = store or SQLiteStore(config.db_path)
        self.info_client = info_client or HyperliquidInfoClient(config.rest_url)
        self.safe_mode = SafeModeController(self.store)
        self.shield = ConsistencyShield(self.safe_mode, rapid_flip_ms=config.risk.rapid_flip_ms)
        self.observer = SourceObserver(
            source_wallet=config.source_wallet,
            info_client=self.info_client,
            store=self.store,
            ws_url=config.ws_url,
            shield=self.shield,
        )
        self.paper = paper_account or PaperAccount()
        self.exchange_rate_limiter = SlidingWindowRateLimiter(
            max_events=config.ops.max_exchange_actions_per_minute
        )
        self.circuit_breaker = CircuitBreaker(
            failure_threshold=config.ops.circuit_breaker_failure_threshold,
            cooldown_ms=config.ops.circuit_breaker_cooldown_ms,
        )
        if config.mode in {Mode.TESTNET, Mode.LIVE}:
            self._seed_circuit_breaker_from_journal()
        self.execution_adapter = execution_adapter
        if self.execution_adapter is None and config.mode in {Mode.TESTNET, Mode.LIVE}:
            self.execution_adapter = HyperliquidExecutionAdapter(config)

    def _seed_circuit_breaker_from_journal(self) -> None:
        stats = self.store.consecutive_exchange_failure_stats()
        failures = stats["consecutive_failures"]
        if failures <= 0:
            return
        if failures >= self.config.ops.circuit_breaker_failure_threshold:
            latest = stats["latest_failure_ms"] or now_ms()
            if now_ms() - latest >= self.config.ops.circuit_breaker_cooldown_ms:
                return
            self.circuit_breaker.consecutive_failures = failures
            self.circuit_breaker.opened_ms = latest
            return
        self.circuit_breaker.consecutive_failures = failures

    def preflight(self) -> PreflightReport:
        client = self.execution_adapter if self.config.mode in {Mode.TESTNET, Mode.LIVE} else None
        report = build_preflight_report(self.config, client=client)
        if report.passed:
            report = self._preflight_auth_probe(report)
        if not report.passed:
            if self.safe_mode.enabled and self.safe_mode.reason == SafeModeReason.CONCURRENT_INSTANCE:
                return report
            reason = SafeModeReason.LIVE_BLOCKED if self.config.mode == Mode.LIVE else SafeModeReason.PREFLIGHT_FAILED
            if self.config.mode == Mode.TESTNET:
                reason = SafeModeReason.TESTNET_BLOCKED
            self.safe_mode.trip(reason, "; ".join(report.blockers))
        return report

    def _preflight_auth_probe(self, report: PreflightReport) -> PreflightReport:
        if self.config.mode not in {Mode.TESTNET, Mode.LIVE}:
            return report
        if self.execution_adapter is None:
            return self._preflight_with_blocker(report, "exchange auth probe requires execution adapter")
        if self._recent_auth_probe_ok():
            return report
        if not self._acquire_exchange_lease("auth_probe"):
            return self._preflight_with_blocker(
                report,
                f"exchange auth probe could not acquire runtime lease: {self.safe_mode.detail}",
            )
        try:
            account = self.config.exchange.follower_account_address.lower()
            intent_id = f"auth-probe:{self.config.mode.value}:{account}"
            cloid = deterministic_cloid("auth-probe", self.config.mode.value, account, now_ms())
            started = monotonic()
            try:
                probe = self.execution_adapter.auth_probe(intent_id=intent_id, cloid=cloid)
            except Exception as exc:
                elapsed_s = Decimal(str(round(monotonic() - started, 6)))
                probe = self._exception_exchange_report(
                    intent_id=intent_id,
                    cloid=cloid,
                    detail=f"auth_probe raised: {exc}",
                    elapsed_s=elapsed_s,
                )
            elapsed_s = Decimal(str(round(monotonic() - started, 6)))
            payload = dict(probe.payload)
            payload["elapsed_s"] = elapsed_s
            probe = replace(probe, payload=payload)
            if elapsed_s > self.config.ops.exchange_action_timeout_s:
                probe = replace(
                    probe,
                    status=IntentStatus.REJECTED,
                    exchange_status="auth_probe_timeout",
                    payload={
                        **payload,
                        "original_status": probe.status.value,
                        "original_exchange_status": probe.exchange_status,
                    },
                )
                self.store.append_execution_report(probe)
                return self._preflight_with_blocker(
                    report,
                    (
                        f"exchange auth probe took {elapsed_s}s > "
                        f"{self.config.ops.exchange_action_timeout_s}s"
                    ),
                )
            self.store.append_execution_report(probe)
            if probe.status == IntentStatus.ACKED and probe.exchange_status == "auth_probe_ok":
                return report
            detail = f"exchange auth probe failed: {probe.exchange_status}"
            if isinstance(probe.payload, dict):
                error = probe.payload.get("error") or probe.payload.get("detail")
                if error:
                    detail = f"{detail}: {error}"
            return self._preflight_with_blocker(report, detail)
        finally:
            self._release_exchange_lease("auth_probe")

    def _recent_auth_probe_ok(self) -> bool:
        account = self.config.exchange.follower_account_address.lower()
        since_ms = now_ms() - self.config.ops.auth_probe_interval_ms
        return self.store.latest_successful_auth_probe(
            mode=self.config.mode,
            account=account,
            since_ms=since_ms,
        ) is not None

    @staticmethod
    def _preflight_with_blocker(report: PreflightReport, blocker: str) -> PreflightReport:
        return replace(report, passed=False, blockers=[*report.blockers, blocker])

    def load_asset_meta(self) -> dict[str, AssetMeta]:
        payload = self.info_client.info({"type": "meta"})
        universe = payload.get("universe", []) if isinstance(payload, dict) else []
        result: dict[str, AssetMeta] = {}
        for item in universe:
            coin = str(item.get("name", "")).upper()
            if not coin:
                continue
            result[coin] = AssetMeta(
                coin=coin,
                sz_decimals=int(item.get("szDecimals", 0)),
                max_leverage=int(item["maxLeverage"]) if item.get("maxLeverage") else None,
            )
        return result

    def run_once(self) -> dict[str, Any]:
        config_revision = to_jsonable(redact_secrets(asdict(self.config)))
        self.store.append_config_revision(
            deterministic_cloid("config", self.config.mode.value, config_revision),
            config_revision,
        )
        preflight = self.preflight()
        if not preflight.passed:
            return {
                "preflight": to_jsonable(preflight),
                **self._safe_mode_payload(cleared=False),
                "intents": [],
                "reports": [],
            }

        if not self._acquire_exchange_lease("run_once"):
            return {
                "preflight": to_jsonable(preflight),
                "safe_mode": {
                    "enabled": self.safe_mode.enabled,
                    "reason": self.safe_mode.reason.value,
                    "detail": self.safe_mode.detail,
                },
                "intents": [],
            }

        try:
            return self._run_once_with_lease(preflight)
        finally:
            self._release_exchange_lease("run_once")

    async def observe_source_websocket(self, stop_after_messages: int | None = None) -> dict[str, Any]:
        await self.observer.observe_websocket(stop_after_messages=stop_after_messages)
        return {
            "source_events": self.store.count("source_events"),
            "safe_mode": {
                "enabled": self.safe_mode.enabled,
                "reason": self.safe_mode.reason.value,
                "detail": self.safe_mode.detail,
            },
        }

    def _run_once_with_lease(self, preflight: PreflightReport) -> dict[str, Any]:
        if self.config.mode in {Mode.TESTNET, Mode.LIVE}:
            pending = self.store.pending_intents(self.config.mode)
            if pending:
                detail = f"{len(pending)} unresolved prior intents require reconcile before new risk"
                self.safe_mode.trip(SafeModeReason.RESTART_MID_FILL, detail)
                return {
                    "preflight": to_jsonable(preflight),
                    "safe_mode": {
                        "enabled": self.safe_mode.enabled,
                        "reason": self.safe_mode.reason.value,
                        "detail": self.safe_mode.detail,
                    },
                    "intents": [],
                }
        try:
            snapshot = self.observer.reconcile_once()
        except Exception as exc:
            return self._blocked_cycle_payload(
                preflight,
                SafeModeReason.REST_LAG,
                f"source REST reconcile failed: {exc}",
            )
        if not self._check_source_freshness(snapshot.observed_ms):
            return {
                "preflight": to_jsonable(preflight),
                "source_positions": to_jsonable(snapshot.positions),
                **self._safe_mode_payload(cleared=False),
                "intents": [],
                "reports": [],
            }
        try:
            asset_meta = self.load_asset_meta()
        except Exception as exc:
            return self._blocked_cycle_payload(
                preflight,
                SafeModeReason.REST_LAG,
                f"asset metadata load failed: {exc}",
            )
        try:
            follower_positions, follower_open_orders, follower_observed_ms = self._current_follower_truth()
        except Exception as exc:
            return self._blocked_cycle_payload(
                preflight,
                SafeModeReason.STALE_FOLLOWER,
                f"follower reconcile failed: {exc}",
            )
        follower_fresh = self._check_follower_freshness(follower_observed_ms)
        if not follower_fresh:
            return {
                "preflight": to_jsonable(preflight),
                "source_positions": to_jsonable(snapshot.positions),
                **self._safe_mode_payload(cleared=False),
                "intents": [],
                "reports": [],
            }
        manual_ok = True
        try:
            manual_ok = self._check_manual_intervention(follower_positions, follower_open_orders)
        except JournalIntegrityError as exc:
            return self._blocked_cycle_payload(
                preflight,
                SafeModeReason.STARTUP_RECONCILE,
                f"journal baseline rebuild failed: {exc}",
            )
        engine = CopyEngine(
            self.config.risk,
            self.config.mode,
            follower_account=self.config.exchange.follower_account_address,
        )
        source_event_key = snapshot.planning_key
        result = engine.plan(
            source_event_key=source_event_key,
            source_positions=snapshot.positions,
            follower_positions=follower_positions,
            asset_meta=asset_meta,
            mids=snapshot.mids,
        )
        for blocker in result.blockers:
            if "allowlist" in blocker or "metadata" in blocker:
                self.safe_mode.trip(SafeModeReason.UNSUPPORTED_SYMBOL, blocker)
            elif "mid price" in blocker or "mid" in blocker:
                self.safe_mode.trip(SafeModeReason.STALE_SOURCE, blocker)
            elif "exceeds cap" in blocker or "leverage" in blocker:
                self.safe_mode.trip(SafeModeReason.RISK_LIMIT, blocker)
            else:
                self.safe_mode.trip(SafeModeReason.CONFIG_INVALID, blocker)

        guard = ExecutionGuard(
            risk=self.config.risk,
            ops=self.config.ops,
            store=self.store,
            asset_meta=asset_meta,
            mids=snapshot.mids,
            mode=self.config.mode,
        )
        cycle_decision = guard.check_cycle(result.intents)
        if not cycle_decision.ok:
            self.safe_mode.trip(cycle_decision.reason, cycle_decision.detail)

        if self.config.mode in {Mode.TESTNET, Mode.LIVE} and manual_ok:
            flip_detail = self._exchange_cycle_flip_risk(result.intents)
            if flip_detail:
                self.safe_mode.trip(SafeModeReason.RAPID_FLIP, flip_detail)

        if not result.blockers and not self.safe_mode.enabled:
            self.store.append_desired_state(result.desired_state)

        reports = []
        projected_positions = dict(follower_positions)
        for intent in result.intents:
            inserted = self.store.append_intent(intent)
            if not inserted and self.config.mode != Mode.SHADOW:
                report = self._blocked_report(
                    intent,
                    SafeModeReason.DUPLICATE_INTENT,
                    "intent cloid already exists in journal",
                )
                self.store.append_execution_report(report)
                reports.append(report)
                continue

            guard_decision = guard.check_intent(intent, projected_positions=projected_positions)
            if not guard_decision.ok:
                if not guard_decision.terminal_skip:
                    self.safe_mode.trip(guard_decision.reason, guard_decision.detail)
                if self.config.mode != Mode.SHADOW:
                    report = self._blocked_report(
                        intent,
                        guard_decision.reason,
                        guard_decision.detail,
                    )
                    self.store.append_execution_report(report)
                    reports.append(report)
                continue

            if self.safe_mode.enabled and intent.action != IntentAction.NOOP:
                if self.config.mode != Mode.SHADOW:
                    report = self._blocked_report(intent, self.safe_mode.reason, self.safe_mode.detail)
                    self.store.append_execution_report(report)
                    reports.append(report)
                continue
            leverage_report = self._ensure_exchange_leverage_for_intent(
                intent,
                desired_state=result.desired_state,
                follower_positions=projected_positions,
            )
            if leverage_report is not None:
                reports.append(leverage_report)
                if self.safe_mode.enabled:
                    if self.config.mode != Mode.SHADOW:
                        report = self._blocked_report(intent, self.safe_mode.reason, self.safe_mode.detail)
                        self.store.append_execution_report(report)
                        reports.append(report)
                    continue
            if self.config.mode in {Mode.TESTNET, Mode.LIVE} and intent.action in {
                IntentAction.OPEN,
                IntentAction.REDUCE,
                IntentAction.CLOSE,
            }:
                dead_man = self._schedule_dead_man_cancel(
                    scheduled_time_ms=now_ms() + self.config.ops.dead_man_cancel_ms,
                    operation="run_once",
                    count_rate=True,
                )
                if dead_man is not None:
                    self.store.append_execution_report(dead_man)
                    reports.append(dead_man)
                if self.safe_mode.enabled or (
                    dead_man is not None and dead_man.status != IntentStatus.ACKED
                ):
                    report = self._blocked_report(intent, self.safe_mode.reason, self.safe_mode.detail)
                    self.store.append_execution_report(report)
                    reports.append(report)
                    continue
            runtime_decision = self._runtime_allows_execution(intent)
            if not runtime_decision.ok:
                self.safe_mode.trip(runtime_decision.reason, runtime_decision.detail)
                if self.config.mode != Mode.SHADOW:
                    report = self._blocked_report(
                        intent,
                        runtime_decision.reason,
                        runtime_decision.detail,
                    )
                    self.store.append_execution_report(report)
                    reports.append(report)
                continue
            report = self._execute_intent(intent)
            if report is not None:
                self.store.append_execution_report(report)
                reports.append(report)
                self._record_runtime_result(report)
                self._handle_non_terminal_exchange_ack(report)
                if report.status == IntentStatus.FILLED:
                    guard.apply_projection(intent, projected_positions)
                    if not self.safe_mode.enabled:
                        dead_man_clear = self._schedule_dead_man_cancel(
                            scheduled_time_ms=None,
                            operation="run_once",
                            count_rate=False,
                        )
                        if dead_man_clear is not None:
                            self.store.append_execution_report(dead_man_clear)
                            reports.append(dead_man_clear)
        payload = {
            "preflight": to_jsonable(preflight),
            "source_positions": to_jsonable(snapshot.positions),
            "desired_state": to_jsonable(result.desired_state),
            "intents": to_jsonable(result.intents),
            "reports": to_jsonable(reports),
            "safe_mode": {
                "enabled": self.safe_mode.enabled,
                "reason": self.safe_mode.reason.value,
                "detail": self.safe_mode.detail,
            },
        }
        return payload

    def _acquire_exchange_lease(self, operation: str) -> bool:
        if self.config.mode not in {Mode.TESTNET, Mode.LIVE}:
            return True
        name = self._runtime_lease_name(operation)
        owner = self._runtime_lease_owner(operation)
        acquired = self.store.acquire_runtime_lease(
            name=name,
            owner=owner,
            ttl_ms=self.config.ops.runtime_lease_ttl_ms,
        )
        if not acquired:
            detail = f"another instance owns runtime lease {name}"
            self.safe_mode.trip(SafeModeReason.CONCURRENT_INSTANCE, detail)
        return acquired

    def _release_exchange_lease(self, operation: str) -> None:
        if self.config.mode not in {Mode.TESTNET, Mode.LIVE}:
            return
        self.store.release_runtime_lease(
            name=self._runtime_lease_name(operation),
            owner=self._runtime_lease_owner(operation),
        )

    def _runtime_lease_name(self, operation: str) -> str:
        account = self.config.exchange.follower_account_address or "unconfigured"
        return f"exchange:{self.config.mode.value}:{self.config.source_wallet}:{account}"

    def _runtime_lease_owner(self, operation: str) -> str:
        return f"{self.instance_id}:{operation}"

    def _current_follower_truth(self) -> tuple[dict[str, Position], list[OpenOrder], int]:
        observed = now_ms()
        if self.config.mode == Mode.PAPER:
            return dict(self.paper.positions), [], observed
        if self.config.mode in {Mode.TESTNET, Mode.LIVE} and self.execution_adapter is not None:
            snapshot = self.execution_adapter.reconcile()
            self.store.append_reconcile_snapshot(snapshot)
            return snapshot.positions, snapshot.open_orders, snapshot.observed_ms
        return {}, [], observed

    def _check_source_freshness(self, observed_ms: int) -> bool:
        age_ms = max(0, now_ms() - observed_ms)
        return self.shield.stale_source(age_ms, self.config.risk.stale_source_ms).ok

    def _check_follower_freshness(self, observed_ms: int) -> bool:
        age_ms = max(0, now_ms() - observed_ms)
        return self.shield.stale_follower(age_ms, self.config.risk.stale_follower_ms).ok

    def _check_manual_intervention(
        self,
        follower_positions: dict[str, Position],
        follower_open_orders: list[OpenOrder],
    ) -> bool:
        if self.config.mode not in {Mode.TESTNET, Mode.LIVE}:
            return True
        expected_positions = self.store.latest_desired_positions(self.config.mode)
        pending_rows = self.store.pending_intents(self.config.mode)
        expected_open_cloids = {row["cloid"].lower() for row in pending_rows}
        expected_open_orders = self._expected_open_orders_from_pending(pending_rows)
        if expected_positions is None:
            if follower_positions or follower_open_orders:
                detail = (
                    "follower has exchange exposure before any journaled desired state; "
                    "manual reconcile and operator review required"
                )
                self.safe_mode.trip(SafeModeReason.MANUAL_INTERVENTION, detail)
                return False
            expected_positions = {}
        return self.shield.manual_intervention(
            expected_positions=expected_positions,
            actual_positions=follower_positions,
            expected_open_cloids=expected_open_cloids,
            actual_open_orders=follower_open_orders,
            expected_open_orders=expected_open_orders,
        ).ok

    def _expected_open_orders_from_pending(self, pending_rows: list[dict[str, Any]]) -> dict[str, OpenOrder]:
        expected: dict[str, OpenOrder] = {}
        for row in pending_rows:
            try:
                payload = json.loads(row["payload_json"])
            except json.JSONDecodeError as exc:
                raise JournalIntegrityError(
                    f"pending intent {row['intent_id']} payload is not valid JSON"
                ) from exc
            if not isinstance(payload, dict):
                raise JournalIntegrityError(f"pending intent {row['intent_id']} payload is malformed")
            try:
                cloid = str(payload.get("cloid") or row["cloid"]).lower()
                expected[cloid] = OpenOrder(
                    coin=str(payload.get("coin") or row["coin"]).upper(),
                    side=str(payload["side"]).lower(),
                    size=parse_decimal(payload["size"]),
                    price=parse_decimal(payload["price"]) if payload.get("price") is not None else None,
                    cloid=cloid,
                    reduce_only=bool(payload.get("reduce_only", False)),
                    updated_ms=int(payload.get("created_ms") or row["created_ms"] or 0),
                )
            except Exception as exc:
                raise JournalIntegrityError(
                    f"pending intent {row['intent_id']} cannot be rebuilt: {exc}"
                ) from exc
        return expected

    def _execute_intent(self, intent: FollowerIntent):
        if self.config.mode == Mode.SHADOW:
            return None
        if self.config.mode == Mode.PAPER:
            return self.paper.apply(intent)
        if self.config.mode in {Mode.TESTNET, Mode.LIVE} and self.execution_adapter is not None:
            started = monotonic()
            try:
                report = self.execution_adapter.place_intent(intent)
            except Exception as exc:
                elapsed_s = Decimal(str(round(monotonic() - started, 6)))
                return self._exception_exchange_report(
                    intent_id=intent.intent_id,
                    cloid=intent.cloid,
                    detail=f"place_intent raised: {exc}",
                    elapsed_s=elapsed_s,
                )
            elapsed_s = Decimal(str(round(monotonic() - started, 6)))
            payload = dict(report.payload)
            payload["elapsed_s"] = elapsed_s
            return replace(report, payload=payload)
        return None

    def _runtime_allows_execution(self, intent: FollowerIntent) -> RuntimeDecision:
        if intent.action == IntentAction.NOOP:
            return RuntimeDecision(True, SafeModeReason.NONE, "")
        return self._runtime_allows_exchange_action(count_rate=True)

    def _runtime_allows_exchange_action(self, *, count_rate: bool) -> RuntimeDecision:
        if self.config.mode not in {Mode.TESTNET, Mode.LIVE}:
            return RuntimeDecision(True, SafeModeReason.NONE, "")
        circuit = self.circuit_breaker.check()
        if not circuit.ok:
            return circuit
        persistent_circuit = self._persistent_circuit_breaker_decision()
        if not persistent_circuit.ok:
            return persistent_circuit
        if not count_rate:
            return RuntimeDecision(True, SafeModeReason.NONE, "")
        persistent_rate = self._persistent_exchange_rate_decision()
        if not persistent_rate.ok:
            return persistent_rate
        rate = self.exchange_rate_limiter.check()
        if not rate.ok:
            return rate
        self.exchange_rate_limiter.record()
        return rate

    def _persistent_exchange_rate_decision(self) -> RuntimeDecision:
        observed = now_ms()
        window_ms = self.exchange_rate_limiter.window_ms
        stats = self.store.recent_counted_exchange_action_stats(observed - window_ms)
        count = stats["count"]
        if count < self.config.ops.max_exchange_actions_per_minute:
            return RuntimeDecision(True, SafeModeReason.NONE, "")
        oldest = stats["oldest_ms"] or observed
        retry_ms = max(0, window_ms - (observed - oldest))
        return RuntimeDecision(
            ok=False,
            reason=SafeModeReason.RATE_LIMIT,
            detail=(
                f"persistent action rate limit hit from journal; "
                f"{count} actions in {window_ms}ms, retry after {retry_ms}ms"
            ),
        )

    def _persistent_circuit_breaker_decision(self) -> RuntimeDecision:
        stats = self.store.consecutive_exchange_failure_stats()
        failures = stats["consecutive_failures"]
        if failures < self.config.ops.circuit_breaker_failure_threshold:
            return RuntimeDecision(True, SafeModeReason.NONE, "")
        latest = stats["latest_failure_ms"] or now_ms()
        elapsed = now_ms() - latest
        cooldown = self.config.ops.circuit_breaker_cooldown_ms
        if elapsed >= cooldown:
            return RuntimeDecision(True, SafeModeReason.NONE, "")
        return RuntimeDecision(
            ok=False,
            reason=SafeModeReason.CIRCUIT_BREAKER,
            detail=(
                f"persistent circuit breaker open after {failures} consecutive journaled "
                f"exchange failures; {cooldown - elapsed}ms cooldown remaining"
            ),
        )

    def _record_runtime_result(self, report: ExecutionReport) -> None:
        if self.config.mode not in {Mode.TESTNET, Mode.LIVE}:
            return
        elapsed_s = Decimal(str(report.payload.get("elapsed_s", "0"))) if isinstance(report.payload, dict) else Decimal("0")
        if elapsed_s > self.config.ops.exchange_action_timeout_s:
            self.safe_mode.trip(
                SafeModeReason.ORDER_TIMEOUT,
                f"{report.cloid} exchange action took {elapsed_s}s > {self.config.ops.exchange_action_timeout_s}s",
            )
        if report.status == IntentStatus.REJECTED:
            decision = self.circuit_breaker.record_failure()
            self.shield.exchange_error(str(report.payload))
            if not decision.ok:
                self.safe_mode.trip(decision.reason, decision.detail)
        elif str(report.intent_id).startswith("dead-man-"):
            return
        elif report.status in {IntentStatus.FILLED, IntentStatus.ACKED, IntentStatus.CANCELED}:
            self.circuit_breaker.record_success()

    def _handle_non_terminal_exchange_ack(self, report: ExecutionReport) -> None:
        if self.config.mode not in {Mode.TESTNET, Mode.LIVE}:
            return
        if report.status != IntentStatus.ACKED or self.safe_mode.enabled:
            return
        if report.exchange_status == "partial_fill":
            expected = Decimal(str(report.payload.get("expected_size", "0")))
            filled = Decimal(str(report.payload.get("filled_size", "0")))
            self.shield.partial_fill(expected, filled, report.cloid)
            return
        if report.exchange_status == "overfill":
            expected = Decimal(str(report.payload.get("expected_size", "0")))
            filled = Decimal(str(report.payload.get("filled_size", "0")))
            self.safe_mode.trip(
                SafeModeReason.AMBIGUOUS_EXCHANGE_RESPONSE,
                f"{report.cloid} reported filled size {filled} greater than expected {expected}; "
                "reconcile follower truth before new risk",
            )
            return
        self.safe_mode.trip(
            SafeModeReason.RESTART_MID_FILL,
            f"{report.cloid} acknowledged but not terminal; settle pending or reconcile before new risk",
        )

    def _blocked_report(
        self, intent: FollowerIntent, reason: SafeModeReason, detail: str
    ) -> ExecutionReport:
        return self._blocked_exchange_report(
            intent_id=intent.intent_id,
            cloid=intent.cloid,
            reason=reason,
            detail=detail,
        )

    def _blocked_exchange_report(
        self, *, intent_id: str, cloid: str, reason: SafeModeReason, detail: str
    ) -> ExecutionReport:
        return ExecutionReport(
            report_id=deterministic_cloid("blocked-report", intent_id, cloid, reason.value, detail),
            intent_id=intent_id,
            cloid=cloid,
            status=IntentStatus.SKIPPED,
            exchange_status="blocked:" + reason.value,
            exchange_ts_ms=now_ms(),
            payload={"reason": reason.value, "detail": detail},
        )

    def _exception_exchange_report(
        self,
        *,
        intent_id: str,
        cloid: str,
        detail: str,
        elapsed_s: Decimal,
    ) -> ExecutionReport:
        return ExecutionReport(
            report_id=deterministic_cloid("exception-report", intent_id, cloid, detail, elapsed_s),
            intent_id=intent_id,
            cloid=cloid,
            status=IntentStatus.REJECTED,
            exchange_status="exception",
            exchange_ts_ms=now_ms(),
            payload={"error": detail, "elapsed_s": elapsed_s},
        )

    def _timed_exchange_action(
        self,
        *,
        intent_id: str,
        cloid: str,
        count_rate: bool,
        action,
    ) -> ExecutionReport:
        decision = self._runtime_allows_exchange_action(count_rate=count_rate)
        if not decision.ok:
            self.safe_mode.trip(decision.reason, decision.detail)
            return self._blocked_exchange_report(
                intent_id=intent_id,
                cloid=cloid,
                reason=decision.reason,
                detail=decision.detail,
            )
        started = monotonic()
        try:
            report = action()
        except Exception as exc:
            elapsed_s = Decimal(str(round(monotonic() - started, 6)))
            report = self._exception_exchange_report(
                intent_id=intent_id,
                cloid=cloid,
                detail=f"exchange action raised: {exc}",
                elapsed_s=elapsed_s,
            )
            self._record_runtime_result(report)
            return report
        elapsed_s = Decimal(str(round(monotonic() - started, 6)))
        payload = dict(report.payload)
        payload["elapsed_s"] = elapsed_s
        report = replace(report, payload=payload)
        self._record_runtime_result(report)
        return report

    def _schedule_dead_man_cancel(
        self,
        *,
        scheduled_time_ms: int | None,
        operation: str,
        count_rate: bool,
    ) -> ExecutionReport | None:
        if self.config.mode not in {Mode.TESTNET, Mode.LIVE}:
            return None
        if self.execution_adapter is None:
            return None
        action_name = "clear" if scheduled_time_ms is None else "schedule"
        account = self.config.exchange.follower_account_address.lower()
        intent_id = f"dead-man-{action_name}:{self.config.mode.value}:{account}"
        cloid = deterministic_cloid(
            "dead-man",
            action_name,
            self.config.mode.value,
            account,
            operation,
            scheduled_time_ms or "none",
            now_ms(),
        )
        return self._timed_exchange_action(
            intent_id=intent_id,
            cloid=cloid,
            count_rate=count_rate,
            action=lambda: self.execution_adapter.schedule_cancel(
                scheduled_time_ms=scheduled_time_ms,
                intent_id=intent_id,
                cloid=cloid,
            ),
        )

    def _ensure_exchange_leverage_for_intent(
        self,
        intent: FollowerIntent,
        *,
        desired_state: DesiredState,
        follower_positions: dict[str, Position],
    ) -> ExecutionReport | None:
        if self.config.mode not in {Mode.TESTNET, Mode.LIVE}:
            return None
        if self.execution_adapter is None or self.safe_mode.enabled:
            return None
        if intent.action != IntentAction.OPEN or intent.status == IntentStatus.SKIPPED:
            return None
        target = desired_state.positions.get(intent.coin)
        if target is None or target.size == 0 or target.leverage is None:
            return None
        current = follower_positions.get(intent.coin)
        if current is not None and current.leverage == target.leverage:
            return None
        leverage = int(target.leverage)
        cloid = deterministic_cloid("leverage", desired_state.state_id, intent.coin, leverage)
        report = self._timed_exchange_action(
            intent_id=f"leverage:{desired_state.state_id}:{intent.coin}:{leverage}",
            cloid=cloid,
            count_rate=True,
            action=lambda coin=intent.coin, leverage=leverage: self.execution_adapter.update_leverage(
                coin,
                leverage,
                is_cross=True,
            ),
        )
        self.store.append_execution_report(report)
        if report.status == IntentStatus.ACKED:
            follower_positions[intent.coin] = Position(
                coin=intent.coin,
                size=current.size if current is not None else Decimal("0"),
                entry_px=current.entry_px if current is not None else None,
                leverage=leverage,
                updated_ms=now_ms(),
            )
        return report

    @staticmethod
    def _exchange_cycle_flip_risk(intents: list[FollowerIntent]) -> str:
        by_coin: dict[str, list[FollowerIntent]] = {}
        for intent in intents:
            if intent.action == IntentAction.NOOP:
                continue
            by_coin.setdefault(intent.coin, []).append(intent)
        risky = {
            coin: coin_intents
            for coin, coin_intents in by_coin.items()
            if len(coin_intents) > 1
        }
        if not risky:
            return ""
        coins = ", ".join(sorted(risky))
        return f"multiple same-cycle exchange intents for {coins}; close must reconcile before reopen"

    def pause(self, reason: str = "operator pause") -> dict[str, Any]:
        transition = self.safe_mode.trip(SafeModeReason.PREFLIGHT_FAILED, reason)
        return to_jsonable(transition)

    def resume(self, detail: str = "operator resume") -> dict[str, Any]:
        report, clearance = self._clearance_gate()
        if clearance is not None:
            return clearance
        if self.config.mode in {Mode.TESTNET, Mode.LIVE}:
            return self._resume_exchange_mode(detail, report)
        transition = self.safe_mode.clear(detail)
        return to_jsonable(transition)

    def _resume_exchange_mode(self, detail: str, report: PreflightReport) -> dict[str, Any]:
        if self.execution_adapter is None:
            self.safe_mode.trip(
                SafeModeReason.ACCOUNT_NOT_CONFIGURED,
                "cannot resume exchange mode without execution adapter",
            )
            return self._safe_mode_payload(cleared=False)
        if not self._acquire_exchange_lease("resume"):
            return self._safe_mode_payload(cleared=False)
        try:
            if not self._check_no_pending_for_clear():
                return {
                    **self._safe_mode_payload(cleared=False),
                    "preflight": to_jsonable(report),
                }
            try:
                snapshot = self.execution_adapter.reconcile()
            except Exception as exc:
                self.safe_mode.trip(
                    SafeModeReason.STALE_FOLLOWER,
                    f"resume follower reconcile failed: {exc}",
                )
                return {
                    **self._safe_mode_payload(cleared=False),
                    "preflight": to_jsonable(report),
                }
            self.store.append_reconcile_snapshot(snapshot)
            cleared = self._clear_after_exchange_reconcile(
                snapshot,
                detail,
                clearance_checked=True,
            )
            return {
                **self._safe_mode_payload(cleared=cleared),
                "preflight": to_jsonable(report),
                "snapshot": to_jsonable(snapshot),
            }
        finally:
            self._release_exchange_lease("resume")

    def manual_reconcile(self) -> dict[str, Any]:
        if self.execution_adapter is not None:
            if not self._acquire_exchange_lease("manual_reconcile"):
                return self._safe_mode_payload(cleared=False)
            try:
                try:
                    snapshot = self.execution_adapter.reconcile()
                except Exception as exc:
                    self.safe_mode.trip(
                        SafeModeReason.STALE_FOLLOWER,
                        f"manual follower reconcile failed: {exc}",
                    )
                    return self._safe_mode_payload(cleared=False)
                self.store.append_reconcile_snapshot(snapshot)
                cleared = self._clear_after_exchange_reconcile(
                    snapshot,
                    "manual reconcile completed",
                )
                payload = to_jsonable(snapshot)
                payload["safe_mode"] = self._safe_mode_payload(cleared=cleared)
                return payload
            finally:
                self._release_exchange_lease("manual_reconcile")
        _, clearance = self._clearance_gate()
        if clearance is not None:
            return clearance
        snapshot = {
            "paper_positions": self.paper.positions,
            "shadow": self.config.mode == Mode.SHADOW,
            "observed_ms": now_ms(),
        }
        self.safe_mode.clear("manual local reconcile completed")
        return to_jsonable(snapshot)

    def _clearance_gate(self) -> tuple[PreflightReport, dict[str, Any] | None]:
        report = self.preflight()
        if not report.passed:
            return report, {
                **self._safe_mode_payload(cleared=False),
                "preflight": to_jsonable(report),
            }
        kill_switch = ExecutionGuard(
            risk=self.config.risk,
            ops=self.config.ops,
            store=self.store,
            asset_meta={},
            mids={},
            mode=self.config.mode,
        ).kill_switch_path()
        if kill_switch.exists():
            self.safe_mode.trip(
                SafeModeReason.OPERATOR_KILL_SWITCH,
                f"kill switch file exists: {kill_switch}",
            )
            return report, {
                **self._safe_mode_payload(cleared=False),
                "preflight": to_jsonable(report),
            }
        return report, None

    def _clear_after_exchange_reconcile(
        self,
        snapshot,
        clear_detail: str,
        *,
        clearance_checked: bool = False,
    ) -> bool:
        if not self._check_no_pending_for_clear():
            return False
        fresh = self._check_follower_freshness(snapshot.observed_ms)
        matched = False
        if fresh:
            try:
                matched = self._check_manual_intervention(snapshot.positions, snapshot.open_orders)
            except JournalIntegrityError as exc:
                self.safe_mode.trip(
                    SafeModeReason.STARTUP_RECONCILE,
                    f"journal baseline rebuild failed: {exc}",
                )
        if fresh and matched:
            if not clearance_checked:
                _, clearance = self._clearance_gate()
                if clearance is not None:
                    return False
            self.safe_mode.clear(clear_detail)
            return True
        return False

    def _check_no_pending_for_clear(self) -> bool:
        pending_count = self.store.pending_intent_count(self.config.mode)
        if pending_count == 0:
            return True
        self.safe_mode.trip(
            SafeModeReason.RESTART_MID_FILL,
            f"{pending_count} unresolved pending intents must settle before safe mode can clear",
        )
        return False

    def _safe_mode_payload(self, *, cleared: bool) -> dict[str, Any]:
        return {
            "cleared": cleared,
            "safe_mode": {
                "enabled": self.safe_mode.enabled,
                "reason": self.safe_mode.reason.value,
                "detail": self.safe_mode.detail,
            },
        }

    def _blocked_cycle_payload(
        self,
        preflight: PreflightReport,
        reason: SafeModeReason,
        detail: str,
    ) -> dict[str, Any]:
        self.safe_mode.trip(reason, detail)
        return {
            "preflight": to_jsonable(preflight),
            "safe_mode": {
                "enabled": self.safe_mode.enabled,
                "reason": self.safe_mode.reason.value,
                "detail": self.safe_mode.detail,
            },
            "intents": [],
            "reports": [],
        }

    def settle_pending_intents(self, limit: int = 100) -> dict[str, Any]:
        pending = self.store.pending_intents(self.config.mode)[:limit]
        settled: list[ExecutionReport] = []
        still_open: list[dict[str, Any]] = []
        ambiguous: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []

        if not pending:
            return {
                "pending_before": 0,
                "settled": [],
                "still_open": [],
                "ambiguous": [],
                "errors": [],
                "pending_after": 0,
            }

        if self.execution_adapter is None:
            detail = "cannot settle pending exchange intents without execution adapter"
            self.safe_mode.trip(SafeModeReason.RESTART_MID_FILL, detail)
            return {
                "pending_before": len(pending),
                "settled": [],
                "still_open": [],
                "ambiguous": [{"detail": detail}],
                "errors": [],
                "pending_after": self.store.pending_intent_count(self.config.mode),
            }

        if not self._acquire_exchange_lease("settle_pending"):
            return {
                "pending_before": len(pending),
                "settled": [],
                "still_open": [],
                "ambiguous": [{"detail": self.safe_mode.detail}],
                "errors": [],
                "pending_after": self.store.pending_intent_count(self.config.mode),
            }

        try:
            status_lookup_failed = False
            for row in pending:
                cloid = row["cloid"]
                try:
                    payload = self.execution_adapter.order_status(cloid)
                except Exception as exc:  # pragma: no cover - defensive runtime path
                    errors.append({"cloid": cloid, "error": str(exc)})
                    status_lookup_failed = True
                    continue
                status, exchange_status = classify_order_status(payload)
                if status in {IntentStatus.FILLED, IntentStatus.CANCELED, IntentStatus.REJECTED}:
                    report = ExecutionReport(
                        report_id=deterministic_cloid("settle-report", row["intent_id"], cloid, payload),
                        intent_id=row["intent_id"],
                        cloid=cloid,
                        status=status,
                        exchange_status="settled:" + exchange_status,
                        exchange_ts_ms=now_ms(),
                        payload={"order_status": payload},
                    )
                    self.store.append_execution_report(report)
                    settled.append(report)
                    self._handle_settled_terminal_report(report, str(row["action"]))
                elif status == IntentStatus.ACKED:
                    still_open.append({"intent_id": row["intent_id"], "cloid": cloid, "status": exchange_status})
                else:
                    ambiguous.append({"intent_id": row["intent_id"], "cloid": cloid, "status": exchange_status})

            if settled:
                try:
                    snapshot = self.execution_adapter.reconcile()
                except Exception as exc:
                    detail = f"follower reconcile after settlement failed: {exc}"
                    errors.append({"operation": "reconcile", "error": str(exc)})
                    self.safe_mode.trip(SafeModeReason.STALE_FOLLOWER, detail)
                else:
                    self.store.append_reconcile_snapshot(snapshot)
                    if self._check_follower_freshness(snapshot.observed_ms):
                        self._check_manual_intervention(snapshot.positions, snapshot.open_orders)
            if still_open or ambiguous or status_lookup_failed:
                detail = (
                    f"pending settlement incomplete: open={len(still_open)} "
                    f"ambiguous={len(ambiguous)} errors={len(errors)}"
                )
                if not self.safe_mode.enabled:
                    self.safe_mode.trip(SafeModeReason.RESTART_MID_FILL, detail)
            return {
                "pending_before": len(pending),
                "settled": to_jsonable(settled),
                "still_open": still_open,
                "ambiguous": ambiguous,
                "errors": errors,
                "pending_after": self.store.pending_intent_count(self.config.mode),
                "safe_mode": {
                    "enabled": self.safe_mode.enabled,
                    "reason": self.safe_mode.reason.value,
                    "detail": self.safe_mode.detail,
                },
            }
        finally:
            self._release_exchange_lease("settle_pending")

    def _handle_settled_terminal_report(self, report: ExecutionReport, intent_action: str) -> None:
        if self.config.mode not in {Mode.TESTNET, Mode.LIVE}:
            return
        if report.status == IntentStatus.REJECTED:
            self._record_runtime_result(report)
            return
        if report.status == IntentStatus.CANCELED and intent_action != IntentAction.CANCEL.value:
            self.safe_mode.trip(
                SafeModeReason.RESTART_MID_FILL,
                f"{report.cloid} settled canceled; reconcile follower truth before new risk",
            )

    def testnet_smoke(self, coin: str = "BTC", size: Decimal = Decimal("0.0001")) -> dict[str, Any]:
        if self.config.mode != Mode.TESTNET:
            raise RuntimeError("testnet smoke only runs in testnet mode")
        report = self.preflight()
        if not report.passed:
            return to_jsonable(
                {
                    "preflight": report,
                    "dead_man": None,
                    "dead_man_clear": None,
                    "place": None,
                    "cancel": None,
                    "reconcile": None,
                    **self._safe_mode_payload(cleared=False),
                }
            )
        if self.execution_adapter is None:
            raise RuntimeError("execution adapter is not configured")
        if not self._acquire_exchange_lease("testnet_smoke"):
            raise RuntimeError(self.safe_mode.detail)
        try:
            try:
                mids = {
                    str(k).upper(): Decimal(str(v))
                    for k, v in dict(self.info_client.info({"type": "allMids"})).items()
                }
                meta = self.load_asset_meta()
            except Exception as exc:
                self.safe_mode.trip(
                    SafeModeReason.REST_LAG,
                    f"testnet smoke market data load failed: {exc}",
                )
                return to_jsonable(
                    {
                        "preflight": report,
                        "dead_man": None,
                        "dead_man_clear": None,
                        "place": None,
                        "cancel": None,
                        "reconcile": None,
                        **self._safe_mode_payload(cleared=False),
                    }
                )
            coin = coin.upper()
            if coin not in mids or coin not in meta:
                raise RuntimeError(f"{coin} is missing from testnet mids or metadata")
            passive_price = quantize_price(mids[coin] * Decimal("0.5"), meta[coin].sz_decimals)
            smoke_size = quantize_size(max(size, Decimal("11") / passive_price), meta[coin].sz_decimals)
            if smoke_size * passive_price < Decimal("10"):
                step = Decimal(1).scaleb(-meta[coin].sz_decimals)
                smoke_size += step
            if smoke_size * passive_price > self.config.risk.max_notional_usd:
                raise RuntimeError("testnet smoke size would exceed max notional cap")
            cloid = deterministic_cloid("testnet-smoke", coin, size, now_ms())
            intent = FollowerIntent(
                intent_id=deterministic_cloid("testnet-smoke-intent", cloid),
                cloid=cloid,
                action=IntentAction.OPEN,
                coin=coin,
                side="buy",
                size=smoke_size,
                price=passive_price,
                reduce_only=False,
                mode=Mode.TESTNET,
                source_event_key="testnet-smoke",
                reason="operator testnet smoke",
                created_ms=now_ms(),
                status=IntentStatus.PENDING,
            )
            dead_man = self._schedule_dead_man_cancel(
                scheduled_time_ms=now_ms() + self.config.ops.dead_man_cancel_ms,
                operation="testnet_smoke",
                count_rate=True,
            )
            if dead_man is not None:
                self.store.append_execution_report(dead_man)
            if self.safe_mode.enabled or (
                dead_man is not None and dead_man.status != IntentStatus.ACKED
            ):
                place = self._blocked_report(intent, self.safe_mode.reason, self.safe_mode.detail)
                self.store.append_execution_report(place)
                return to_jsonable(
                    {
                        "dead_man": dead_man,
                        "dead_man_clear": None,
                        "place": place,
                        "cancel": None,
                        "reconcile": None,
                        "safe_mode": {
                            "enabled": self.safe_mode.enabled,
                            "reason": self.safe_mode.reason.value,
                            "detail": self.safe_mode.detail,
                        },
                    }
                )
            place = self._timed_exchange_action(
                intent_id=intent.intent_id,
                cloid=cloid,
                count_rate=True,
                action=lambda: self.execution_adapter.place_limit_order(
                    coin=coin,
                    side="buy",
                    size=smoke_size,
                    price=passive_price,
                    cloid=cloid,
                    reduce_only=False,
                    tif="Gtc",
                ),
            )
            self.store.append_intent(intent)
            self.store.append_execution_report(place)
            cancel = None
            dead_man_clear = None
            reconcile = None
            if place.status not in {IntentStatus.SKIPPED, IntentStatus.REJECTED}:
                cancel = self._timed_exchange_action(
                    intent_id="cancel:" + cloid,
                    cloid=cloid,
                    count_rate=False,
                    action=lambda: self.execution_adapter.cancel_by_cloid(coin, cloid),
                )
                self.store.append_execution_report(cancel)
                try:
                    reconcile = self.execution_adapter.reconcile()
                except Exception as exc:
                    reconcile = {"error": str(exc)}
                    self.safe_mode.trip(
                        SafeModeReason.STALE_FOLLOWER,
                        f"testnet smoke follower reconcile failed: {exc}",
                    )
                else:
                    self.store.append_reconcile_snapshot(reconcile)
                    if self._check_follower_freshness(reconcile.observed_ms):
                        self._check_manual_intervention(reconcile.positions, reconcile.open_orders)
                    if cancel.status == IntentStatus.CANCELED and not self.safe_mode.enabled:
                        dead_man_clear = self._schedule_dead_man_cancel(
                            scheduled_time_ms=None,
                            operation="testnet_smoke",
                            count_rate=False,
                        )
                        if dead_man_clear is not None:
                            self.store.append_execution_report(dead_man_clear)
            return to_jsonable(
                {
                    "dead_man": dead_man,
                    "dead_man_clear": dead_man_clear,
                    "place": place,
                    "cancel": cancel,
                    "reconcile": reconcile,
                    "safe_mode": {
                        "enabled": self.safe_mode.enabled,
                        "reason": self.safe_mode.reason.value,
                        "detail": self.safe_mode.detail,
                    },
                }
            )
        finally:
            self._release_exchange_lease("testnet_smoke")

    def dashboard(self) -> dict[str, Any]:
        kill_switch = ExecutionGuard(
            risk=self.config.risk,
            ops=self.config.ops,
            store=self.store,
            asset_meta={},
            mids={},
            mode=self.config.mode,
        ).kill_switch_path()
        lease_diag = self._exchange_lease_diagnostics()
        persistent_rate_stats = self.store.recent_counted_exchange_action_stats(
            now_ms() - self.exchange_rate_limiter.window_ms
        )
        persistent_failure_stats = self.store.consecutive_exchange_failure_stats()
        return {
            "mode": self.config.mode.value,
            "source_wallet": self.config.source_wallet,
            "safe_mode": {
                "enabled": self.safe_mode.enabled,
                "reason": self.safe_mode.reason.value,
                "detail": self.safe_mode.detail,
            },
            "risk": to_jsonable(asdict(self.config.risk)),
            "paper_positions": to_jsonable(self.paper.positions),
            "recent_source_events": self.store.recent("source_events", 20),
            "recent_intents": self.store.recent_intents(self.config.mode, 20),
            "recent_reports": self.store.recent("execution_reports", 20),
            "recent_reconciles": self.store.recent("reconcile_snapshots", 20),
            "recent_safe_mode": self.store.recent("safe_mode_transitions", 10),
            "runtime_state": self.store.rebuild_runtime_state(self.config.mode),
            "follower_account": self.config.exchange.follower_account_address or "local paper/shadow",
            "ops": {
                "kill_switch_path": str(kill_switch),
                "kill_switch_active": kill_switch.exists(),
                "pending_intent_count": self.store.pending_intent_count(self.config.mode),
                "max_new_intents_per_cycle": self.config.ops.max_new_intents_per_cycle,
                "max_open_intents": self.config.ops.max_open_intents,
                "max_exchange_actions_per_minute": self.config.ops.max_exchange_actions_per_minute,
                "exchange_action_timeout_s": to_jsonable(self.config.ops.exchange_action_timeout_s),
                "exchange_expires_after_ms": self.config.ops.exchange_expires_after_ms,
                "dead_man_cancel_ms": self.config.ops.dead_man_cancel_ms,
                "auth_probe_interval_ms": self.config.ops.auth_probe_interval_ms,
                "info_timeout_s": to_jsonable(self.config.ops.info_timeout_s),
                "gui_token_configured": bool(self.config.ops.gui_token),
                "runtime_lease_ttl_ms": self.config.ops.runtime_lease_ttl_ms,
            },
            "runtime": {
                "rate_limiter_events": len(self.exchange_rate_limiter.events),
                "persistent_rate_limiter_events": persistent_rate_stats["count"],
                "circuit_breaker_failures": self.circuit_breaker.consecutive_failures,
                "circuit_breaker_open": self.circuit_breaker.opened_ms is not None,
                "persistent_circuit_breaker_failures": persistent_failure_stats["consecutive_failures"],
                "exchange_lease": lease_diag["lease"],
                "exchange_lease_status": lease_diag["status"],
                "exchange_lease_ms_remaining": lease_diag["ms_remaining"],
            },
            "security": self.security_audit(),
        }

    def _exchange_lease_diagnostics(self) -> dict[str, Any]:
        lease = self.store.runtime_lease(self._runtime_lease_name("run_once"))
        if lease is None:
            return {"lease": None, "status": "clear", "ms_remaining": 0}
        remaining = int(lease["expires_ms"]) - now_ms()
        if remaining <= 0:
            return {"lease": lease, "status": "stale", "ms_remaining": 0}
        return {"lease": lease, "status": "active", "ms_remaining": remaining}

    def security_audit(self) -> dict[str, Any]:
        configured_secret_occurrences = self.store.find_text_occurrences(
            [
                self.config.exchange.api_private_key,
                self.config.ops.gui_token,
            ]
        )
        sensitive_value_findings = self.store.sensitive_value_findings()
        return {
            "passed": not configured_secret_occurrences and not sensitive_value_findings,
            "configured_secret_occurrences": configured_secret_occurrences,
            "sensitive_value_findings": sensitive_value_findings,
        }


def infer_manual_intervention(
    expected_positions: dict[str, Position],
    actual_positions: dict[str, Position],
    expected_open_cloids: set[str],
    actual_open_orders: list[OpenOrder],
    service: CopyTraderService,
) -> bool:
    result = service.shield.manual_intervention(
        expected_positions=expected_positions,
        actual_positions=actual_positions,
        expected_open_cloids=expected_open_cloids,
        actual_open_orders=actual_open_orders,
    )
    return not result.ok
