from __future__ import annotations

import asyncio
import contextlib
import json
from dataclasses import asdict, replace
from decimal import Decimal
from threading import RLock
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
from .incidents import incident_guidance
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
    SourceEvent,
    SourceEventType,
    now_ms,
    parse_decimal,
    to_jsonable,
)
from .observer import (
    FillBackfillReport,
    HyperliquidInfoClient,
    InfoClient,
    SourceObserver,
    SourceGapBackfillReport,
    SourceWebsocketMessageError,
)
from .ops import prometheus_metrics, readiness_snapshot
from .paper import PaperAccount
from .persistence import JournalIntegrityError, SQLiteStore
from .preflight import PreflightReport, build_preflight_report
from .precision import aggressive_ioc_price, quantize_price, quantize_size
from .runtime import CircuitBreaker, RuntimeDecision, SlidingWindowRateLimiter
from .safety import ConsistencyShield, SafeModeController
from .security import redact_secrets


def _prefixed_backfill_warnings(prefix: str, report: FillBackfillReport) -> list[str]:
    return [f"{prefix}: {warning}" for warning in report.warnings]


def _backfill_report_int(report: dict[str, Any], key: str) -> int:
    try:
        return int(report.get(key) or 0)
    except (TypeError, ValueError):
        return 0


def _source_event_has_status(event: SourceEvent, expected: str) -> bool:
    expected = expected.strip().lower()
    return any(status == expected for status in _source_event_statuses(event))


def _source_event_statuses(event: SourceEvent) -> list[str]:
    raw_statuses = event.payload.get("statuses")
    if isinstance(raw_statuses, list):
        statuses = raw_statuses
    elif raw_statuses in (None, ""):
        subtype = str(event.payload.get("event_subtype") or "")
        _, _, raw_subtype_statuses = subtype.partition(":")
        statuses = raw_subtype_statuses.split(",") if raw_subtype_statuses else []
    else:
        statuses = [raw_statuses]
    return [str(status).strip().lower() for status in statuses if str(status).strip()]


def _source_event_has_rejected_order_status(event: SourceEvent) -> bool:
    return any(status == "rejected" or status.endswith("rejected") for status in _source_event_statuses(event))


def _source_event_has_triggered_order_status(event: SourceEvent) -> bool:
    return any(status == "triggered" for status in _source_event_statuses(event))


def _source_event_has_terminal_twap_status(event: SourceEvent) -> bool:
    subtype = str(event.payload.get("event_subtype") or "").lower()
    if not subtype.startswith("twap_history"):
        return False
    return any(status in {"finished", "terminated", "error"} for status in _source_event_statuses(event))


def _source_event_has_margin_transfer_ledger_type(event: SourceEvent) -> bool:
    raw_types = event.payload.get("ledger_types")
    if isinstance(raw_types, list):
        ledger_types = raw_types
    elif raw_types in (None, ""):
        subtype = str(event.payload.get("event_subtype") or "")
        _, _, raw_subtype_types = subtype.partition(":")
        ledger_types = raw_subtype_types.split(",") if raw_subtype_types else []
    else:
        ledger_types = [raw_types]
    return any(str(item).strip().lower() == "accountclasstransfer" for item in ledger_types)


class CopyTraderService:
    ORDINARY_FILL_SUBTYPES = ("fill", "fill_snapshot", "fill_backfill")
    TWAP_SLICE_FILL_SUBTYPES = (
        "twap_slice_fill",
        "twap_slice_fill_snapshot",
        "twap_slice_fill_backfill",
    )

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
        self.info_client = info_client or HyperliquidInfoClient(
            config.rest_url,
            timeout_s=float(config.ops.info_timeout_s),
        )
        self.safe_mode = SafeModeController(self.store)
        self._clear_testnet_dead_man_volume_blocker()
        self.shield = ConsistencyShield(self.safe_mode, rapid_flip_ms=config.risk.rapid_flip_ms)
        self.observer = SourceObserver(
            source_wallet=config.source_wallet,
            info_client=self.info_client,
            store=self.store,
            ws_url=config.ws_url,
            shield=self.shield,
            active_asset_symbols=config.risk.allowed_symbols,
            websocket_idle_timeout_ms=config.ops.source_websocket_idle_timeout_ms,
            websocket_heartbeat_timeout_ms=config.ops.source_websocket_heartbeat_timeout_ms,
        )
        self.paper = paper_account or PaperAccount()
        self.exchange_rate_limiter = SlidingWindowRateLimiter(
            max_events=config.ops.max_exchange_actions_per_minute
        )
        self.circuit_breaker = CircuitBreaker(
            failure_threshold=config.ops.circuit_breaker_failure_threshold,
            cooldown_ms=config.ops.circuit_breaker_cooldown_ms,
        )
        self._security_audit_lock = RLock()
        self._security_audit_cache: dict[str, Any] | None = None
        self._security_audit_cache_ms = 0
        self._last_source_account_value: Decimal | None = None
        self._last_follower_account_value: Decimal | None = None
        self._last_sizing: dict[str, Any] = self._initial_sizing_status()
        if config.mode in {Mode.TESTNET, Mode.LIVE}:
            self._seed_circuit_breaker_from_journal()
        self.execution_adapter = execution_adapter
        if self.execution_adapter is None and config.mode in {Mode.TESTNET, Mode.LIVE}:
            self.execution_adapter = HyperliquidExecutionAdapter(config)

    def _clear_testnet_dead_man_volume_blocker(self) -> None:
        if self.config.mode != Mode.TESTNET or not self.safe_mode.enabled:
            return
        if not self._is_testnet_dead_man_volume_rejection(self.safe_mode.detail):
            return
        self.safe_mode.clear("auto-cleared testnet-only scheduleCancel volume rejection")

    @staticmethod
    def _is_testnet_dead_man_volume_rejection(detail: str) -> bool:
        return (
            "cannot set scheduled cancel time until enough volume traded"
            in str(detail).lower()
        )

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

    def backfill_source_fills(
        self,
        *,
        start_time_ms: int | None = None,
        end_time_ms: int | None = None,
    ) -> dict[str, Any]:
        end = end_time_ms if end_time_ms is not None else now_ms()
        if start_time_ms is None:
            fill_start = self._source_backfill_start(self.ORDINARY_FILL_SUBTYPES, end)
            twap_start = self._source_backfill_start(self.TWAP_SLICE_FILL_SUBTYPES, end)
        else:
            fill_start = start_time_ms
            twap_start = start_time_ms
        fill_report = self.observer.backfill_fills_by_time(
            start_time_ms=fill_start,
            end_time_ms=end,
            max_pages=self.config.ops.source_fill_backfill_max_pages,
        )
        twap_report = self.observer.backfill_twap_slice_fills_by_time(
            start_time_ms=twap_start,
            end_time_ms=end,
            max_pages=self.config.ops.source_fill_backfill_max_pages,
        )
        report = SourceGapBackfillReport(
            start_time_ms=min(fill_report.start_time_ms, twap_report.start_time_ms),
            end_time_ms=end,
            pages=fill_report.pages + twap_report.pages,
            fetched=fill_report.fetched + twap_report.fetched,
            inserted=fill_report.inserted + twap_report.inserted,
            duplicates=fill_report.duplicates + twap_report.duplicates,
            warnings=[
                *_prefixed_backfill_warnings("fills", fill_report),
                *_prefixed_backfill_warnings("twap_slice_fills", twap_report),
            ],
            fills=fill_report,
            twap_slice_fills=twap_report,
        )
        return to_jsonable(report)

    def _source_backfill_start(self, subtypes: tuple[str, ...], end_time_ms: int) -> int:
        latest_ts = self.store.latest_source_event_ts_by_subtypes(subtypes)
        if latest_ts > 0:
            return max(0, latest_ts - self.config.ops.source_fill_backfill_overlap_ms)
        return max(0, end_time_ms - self.config.ops.source_fill_backfill_lookback_ms)

    async def follow_source_websocket(self, stop_after_messages: int | None = None) -> dict[str, Any]:
        queue: asyncio.Queue[SourceEvent] = asyncio.Queue(
            maxsize=self.config.ops.source_reaction_queue_size
        )
        stats: dict[str, int] = {
            "observed_events": 0,
            "duplicate_events": 0,
            "ignored_events": 0,
            "scheduled_reactions": 0,
            "completed_reactions": 0,
            "failed_reactions": 0,
            "skipped_reactions": 0,
            "validation_runs": 0,
            "coalesced_reactions": 0,
            "queue_overflows": 0,
            "websocket_attempts": 0,
            "websocket_errors": 0,
            "websocket_reconnects": 0,
        }
        reactions: list[dict[str, Any]] = []
        backfill_reactions: list[dict[str, Any]] = []
        try:
            startup_backfill = await asyncio.to_thread(self.backfill_source_fills)
        except Exception as exc:
            detail = f"source websocket startup backfill failed: {exc}"
            if not self.safe_mode.enabled:
                self.safe_mode.trip(SafeModeReason.MISSED_EVENT_GAP, detail)
            return {
                "source_events": self.store.count("source_events"),
                "reaction_queue_size": self.config.ops.source_reaction_queue_size,
                "startup_backfill": {"error": str(exc)},
                "disconnect_backfill": None,
                "disconnect_recoveries": [],
                "websocket_error": "",
                "stats": stats,
                "reactions": reactions,
                "backfill_reactions": backfill_reactions,
                "safe_mode": {
                    "enabled": self.safe_mode.enabled,
                    "reason": self.safe_mode.reason.value,
                    "detail": self.safe_mode.detail,
                },
            }
        startup_backfill_reaction = await asyncio.to_thread(
            self._validate_recovered_backfill,
            startup_backfill,
            stage="startup_backfill",
        )
        if startup_backfill_reaction is not None:
            backfill_reactions.append(startup_backfill_reaction)
        disconnect_backfill: dict[str, Any] | None = None
        disconnect_recoveries: list[dict[str, Any]] = []
        websocket_error = ""

        async def on_event(event: SourceEvent, inserted: bool) -> None:
            stats["observed_events"] += 1
            if not inserted:
                stats["duplicate_events"] += 1
                return
            if not self._source_event_triggers_copy_validation(event):
                stats["ignored_events"] += 1
                return
            if self.safe_mode.enabled:
                stats["skipped_reactions"] += 1
                reactions.append(self._safe_mode_reaction_skip([event]))
                return
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                detail = (
                    "source websocket reaction queue overflowed; "
                    "REST reconcile is required before trusting the stream"
                )
                stats["queue_overflows"] += 1
                stats["failed_reactions"] += 1
                self.safe_mode.trip(SafeModeReason.MISSED_EVENT_GAP, detail)
                reactions.append(
                    {
                        "source_event_key": event.idempotency_key,
                        "source_event_keys": [event.idempotency_key],
                        "event_type": event.event_type.value,
                        "event_subtype": self._source_event_subtype(event),
                        "action": "failed",
                        "failure_reason": "queue_overflow",
                        "batched_event_count": 1,
                        "source_event_age_ms": self._source_event_age_ms(event),
                        "error": detail,
                        "safe_mode": self._safe_mode_status(),
                    }
                )
                return
            stats["scheduled_reactions"] += 1

        async def worker() -> None:
            while True:
                event = await queue.get()
                batch = [event]
                try:
                    while True:
                        try:
                            batch.append(queue.get_nowait())
                        except asyncio.QueueEmpty:
                            break
                    stats["coalesced_reactions"] += max(0, len(batch) - 1)
                    reaction = await asyncio.to_thread(self.react_to_source_events, batch)
                except Exception as exc:  # pragma: no cover - defensive runtime path
                    stats["failed_reactions"] += len(batch)
                    keys = [item.idempotency_key for item in batch]
                    detail = f"source websocket reaction failed for {keys}: {exc}"
                    self.safe_mode.trip(SafeModeReason.AMBIGUOUS_EXCHANGE_RESPONSE, detail)
                    reactions.append(
                        {
                            "source_event_key": event.idempotency_key,
                            "source_event_keys": keys,
                            "event_type": event.event_type.value,
                            "event_types": [item.event_type.value for item in batch],
                            "event_subtype": self._source_event_subtype(event),
                            "event_subtypes": [self._source_event_subtype(item) for item in batch],
                            "batched_event_count": len(batch),
                            "source_event_age_ms": max(
                                (self._source_event_age_ms(item) for item in batch),
                                default=0,
                            ),
                            "action": "failed",
                            "failure_reason": "reaction_exception",
                            "error": str(exc),
                            "safe_mode": self._safe_mode_status(),
                        }
                    )
                else:
                    if reaction.get("action") == "run_once":
                        stats["validation_runs"] += 1
                    elif reaction.get("action") == "skipped":
                        stats["skipped_reactions"] += len(batch)
                    stats["completed_reactions"] += len(batch)
                    reactions.append(reaction)
                finally:
                    for _ in batch:
                        queue.task_done()

        worker_task = asyncio.create_task(worker())
        try:
            reconnects_used = 0
            try:
                while True:
                    if stop_after_messages is not None:
                        remaining = stop_after_messages - stats["observed_events"]
                        if remaining <= 0:
                            break
                    else:
                        remaining = None
                    stats["websocket_attempts"] += 1
                    await self.observer.observe_websocket(
                        stop_after_messages=remaining,
                        on_event=on_event,
                    )
                    break
            except Exception as exc:
                while True:
                    stats["websocket_errors"] += 1
                    websocket_error = str(exc)
                    message_gap = isinstance(exc, SourceWebsocketMessageError)
                    can_retry = (
                        not message_gap
                        and reconnects_used < self.config.ops.source_websocket_reconnect_attempts
                    )
                    if not self.safe_mode.enabled:
                        if message_gap:
                            self.safe_mode.trip(
                                SafeModeReason.MISSED_EVENT_GAP,
                                f"source websocket message could not be trusted: {exc}",
                            )
                        else:
                            self.shield.websocket_disconnect(f"source websocket disconnected: {exc}")
                    recovery = await asyncio.to_thread(
                        self._recover_source_websocket_gap,
                        allow_auto_clear=can_retry,
                    )
                    disconnect_recoveries.append(recovery)
                    backfill = recovery.get("backfill") if isinstance(recovery, dict) else None
                    disconnect_backfill = backfill if isinstance(backfill, dict) else None
                    if not can_retry:
                        break
                    reconnects_used += 1
                    stats["websocket_reconnects"] += 1
                    backoff_ms = self.config.ops.source_websocket_reconnect_backoff_ms
                    if backoff_ms > 0:
                        await asyncio.sleep((backoff_ms * (2 ** (reconnects_used - 1))) / 1000)
                    try:
                        while True:
                            if stop_after_messages is not None:
                                remaining = stop_after_messages - stats["observed_events"]
                                if remaining <= 0:
                                    break
                            else:
                                remaining = None
                            stats["websocket_attempts"] += 1
                            await self.observer.observe_websocket(
                                stop_after_messages=remaining,
                                on_event=on_event,
                            )
                            break
                        break
                    except Exception as retry_exc:
                        exc = retry_exc
                        continue
            await queue.join()
        finally:
            worker_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await worker_task

        return {
            "source_events": self.store.count("source_events"),
            "reaction_queue_size": self.config.ops.source_reaction_queue_size,
            "startup_backfill": startup_backfill,
            "disconnect_backfill": disconnect_backfill,
            "disconnect_recoveries": disconnect_recoveries,
            "websocket_error": websocket_error,
            "stats": stats,
            "reactions": reactions,
            "backfill_reactions": backfill_reactions,
            "safe_mode": {
                "enabled": self.safe_mode.enabled,
                "reason": self.safe_mode.reason.value,
                "detail": self.safe_mode.detail,
            },
        }

    def _recover_source_websocket_gap(self, *, allow_auto_clear: bool) -> dict[str, Any]:
        recovery: dict[str, Any] = {
            "backfill": None,
            "backfill_validation": None,
            "source_reconcile": None,
            "auto_resume": None,
            "auto_resume_skipped": "",
        }
        backfill_ok = False
        source_ok = False
        try:
            backfill = self.backfill_source_fills()
        except Exception as exc:  # pragma: no cover - defensive runtime path
            detail = f"source websocket disconnect backfill failed: {exc}"
            self.safe_mode.trip(SafeModeReason.MISSED_EVENT_GAP, detail)
            recovery["backfill"] = {"error": str(exc)}
        else:
            recovery["backfill"] = backfill
            backfill_ok = not bool(backfill.get("warnings")) and "error" not in backfill
        try:
            source_snapshot = self.observer.reconcile_once()
        except Exception as exc:  # pragma: no cover - defensive runtime path
            detail = f"source websocket disconnect source reconcile failed: {exc}"
            self.safe_mode.trip(SafeModeReason.REST_LAG, detail)
            recovery["source_reconcile"] = {"error": str(exc)}
        else:
            source_ok = True
            recovery["source_reconcile"] = {
                "observed_ms": source_snapshot.observed_ms,
                "state_key": source_snapshot.state_key,
                "planning_key": source_snapshot.planning_key,
                "positions": sorted(source_snapshot.positions),
                "open_orders": len(source_snapshot.open_orders),
            }
        if not allow_auto_clear:
            recovery["auto_resume_skipped"] = "no reconnect attempt remains"
            return recovery
        if self.config.mode == Mode.LIVE:
            recovery["auto_resume_skipped"] = "live mode requires explicit reconcile"
            return recovery
        if self.safe_mode.reason != SafeModeReason.WEBSOCKET_DISCONNECT:
            recovery["auto_resume_skipped"] = f"safe mode reason is {self.safe_mode.reason.value}"
            return recovery
        if not backfill_ok or not source_ok:
            recovery["auto_resume_skipped"] = "gap backfill or source reconcile did not complete cleanly"
            return recovery
        resume = self.manual_reconcile()
        recovery["auto_resume"] = {
            "cleared": not self.safe_mode.enabled,
            "safe_mode": self._safe_mode_status(),
            "result": resume,
        }
        if not self.safe_mode.enabled:
            recovery["backfill_validation"] = self._validate_recovered_backfill(
                backfill,
                stage="disconnect_backfill",
            )
        return recovery

    def _validate_recovered_backfill(
        self,
        backfill: dict[str, Any],
        *,
        stage: str,
    ) -> dict[str, Any] | None:
        inserted = _backfill_report_int(backfill, "inserted")
        if inserted <= 0:
            return None
        warnings = backfill.get("warnings") if isinstance(backfill, dict) else None
        if warnings:
            return {
                "stage": stage,
                "action": "skipped",
                "inserted": inserted,
                "detail": "backfill warnings require manual reconcile before validation",
                "warnings": warnings,
            }
        if self.safe_mode.enabled:
            return {
                "stage": stage,
                "action": "skipped",
                "inserted": inserted,
                "detail": "safe mode is active; recovered backfill validation is blocked",
                "safe_mode": self._safe_mode_status(),
            }
        try:
            result = self.run_once()
        except Exception as exc:  # pragma: no cover - defensive runtime path
            detail = f"{stage} validation failed after recovered source fills: {exc}"
            self.safe_mode.trip(SafeModeReason.AMBIGUOUS_EXCHANGE_RESPONSE, detail)
            return {
                "stage": stage,
                "action": "failed",
                "inserted": inserted,
                "error": str(exc),
                "safe_mode": self._safe_mode_status(),
            }
        return {
            "stage": stage,
            "action": "run_once",
            "inserted": inserted,
            "result": result,
        }

    def react_to_source_event(self, event: SourceEvent) -> dict[str, Any]:
        if not self._source_event_triggers_copy_validation(event):
            return {
                "source_event_key": event.idempotency_key,
                "event_type": event.event_type.value,
                "event_subtype": self._source_event_subtype(event),
                "action": "ignored",
                "detail": "source event does not change copy exposure",
            }
        if self.safe_mode.enabled:
            return self._safe_mode_reaction_skip([event])
        started = monotonic()
        result = self.run_once()
        return {
            "source_event_key": event.idempotency_key,
            "event_type": event.event_type.value,
            "event_subtype": self._source_event_subtype(event),
            "action": "run_once",
            "batched_event_count": 1,
            "source_event_age_ms": self._source_event_age_ms(event),
            "elapsed_s": round(monotonic() - started, 6),
            "result": result,
        }

    def react_to_source_events(self, events: list[SourceEvent]) -> dict[str, Any]:
        actionable = [event for event in events if self._source_event_triggers_copy_validation(event)]
        if not actionable:
            return {
                "source_event_key": events[0].idempotency_key if events else "",
                "source_event_keys": [event.idempotency_key for event in events],
                "event_types": [event.event_type.value for event in events],
                "event_subtypes": [self._source_event_subtype(event) for event in events],
                "action": "ignored",
                "batched_event_count": len(events),
                "detail": "source events do not change copy exposure",
            }
        if self.safe_mode.enabled:
            return self._safe_mode_reaction_skip(actionable)
        if len(actionable) == 1 and len(events) == 1:
            return self.react_to_source_event(actionable[0])
        started = monotonic()
        result = self.run_once()
        ages = [self._source_event_age_ms(event) for event in actionable]
        return {
            "source_event_key": actionable[-1].idempotency_key,
            "source_event_keys": [event.idempotency_key for event in actionable],
            "event_types": [event.event_type.value for event in actionable],
            "event_subtypes": [self._source_event_subtype(event) for event in actionable],
            "action": "run_once",
            "batched_event_count": len(actionable),
            "source_event_age_ms": max(ages, default=0),
            "elapsed_s": round(monotonic() - started, 6),
            "result": result,
        }

    def _safe_mode_reaction_skip(self, events: list[SourceEvent]) -> dict[str, Any]:
        return {
            "source_event_key": events[-1].idempotency_key if events else "",
            "source_event_keys": [event.idempotency_key for event in events],
            "event_types": [event.event_type.value for event in events],
            "event_subtypes": [self._source_event_subtype(event) for event in events],
            "action": "skipped",
            "batched_event_count": len(events),
            "source_event_age_ms": max(
                (self._source_event_age_ms(event) for event in events),
                default=0,
            ),
            "detail": "safe mode is active; source event validation requires reconcile",
            "safe_mode": self._safe_mode_status(),
        }

    @staticmethod
    def _source_event_subtype(event: SourceEvent) -> str:
        return str(event.payload.get("event_subtype") or event.event_type.value)

    @staticmethod
    def _source_event_age_ms(event: SourceEvent) -> int:
        if event.observed_ts_ms <= 0:
            return 0
        return max(0, now_ms() - event.observed_ts_ms)

    @staticmethod
    def _source_event_triggers_copy_validation(event: SourceEvent) -> bool:
        raw_event_count = event.payload.get("event_count")
        try:
            event_count = 1 if raw_event_count in (None, "") else int(raw_event_count)
        except (TypeError, ValueError):
            event_count = 1
        if event_count == 0:
            return False
        if event.event_type in {SourceEventType.FILL, SourceEventType.POSITION, SourceEventType.LEVERAGE}:
            return True
        if event.event_type == SourceEventType.CANCEL:
            return True
        if event.event_type == SourceEventType.OPEN_ORDER and (
            _source_event_has_status(event, "filled")
            or _source_event_has_rejected_order_status(event)
            or _source_event_has_triggered_order_status(event)
        ):
            return True
        if event.event_type == SourceEventType.SNAPSHOT and _source_event_has_margin_transfer_ledger_type(event):
            return True
        if event.event_type == SourceEventType.SNAPSHOT and _source_event_has_terminal_twap_status(event):
            return True
        return False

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
        self._last_source_account_value = self._source_snapshot_account_value(snapshot)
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
            source_account_value=self._last_source_account_value,
            follower_account_value=self._last_follower_account_value,
        )
        self._last_sizing = dict(result.sizing)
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
            dead_man: ExecutionReport | None = None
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
                if self.safe_mode.enabled or self._dead_man_blocks_execution(dead_man):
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
                    if (
                        not self.safe_mode.enabled
                        and dead_man is not None
                        and dead_man.status == IntentStatus.ACKED
                    ):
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
            self._last_follower_account_value = None
            return dict(self.paper.positions), [], observed
        if self.config.mode in {Mode.TESTNET, Mode.LIVE} and self.execution_adapter is not None:
            snapshot = self.execution_adapter.reconcile()
            self.store.append_reconcile_snapshot(snapshot)
            self._last_follower_account_value = self._reconcile_account_value(snapshot)
            return snapshot.positions, snapshot.open_orders, snapshot.observed_ms
        self._last_follower_account_value = None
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
        is_dead_man = str(report.intent_id).startswith("dead-man-")
        if is_dead_man and self.config.mode == Mode.TESTNET:
            return
        elapsed_s = (
            Decimal(str(report.payload.get("elapsed_s", "0")))
            if isinstance(report.payload, dict)
            else Decimal("0")
        )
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
        elif is_dead_man:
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

    def _handle_cancel_report(self, report: ExecutionReport) -> None:
        if self.config.mode not in {Mode.TESTNET, Mode.LIVE}:
            return
        if report.status == IntentStatus.CANCELED:
            return
        if (
            self.safe_mode.enabled
            and self.safe_mode.reason != SafeModeReason.AMBIGUOUS_EXCHANGE_RESPONSE
        ):
            return
        order_status = None
        if self.execution_adapter is not None:
            try:
                payload = self.execution_adapter.order_status(report.cloid)
            except Exception as exc:
                order_status = f"lookup_failed:{exc}"
            else:
                _, order_status = classify_order_status(payload)
        self.shield.cancel_reject(report.cloid, order_status=order_status)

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

    def _dead_man_blocks_execution(self, report: ExecutionReport | None) -> bool:
        if report is None or report.status == IntentStatus.ACKED:
            return False
        return self.config.mode == Mode.LIVE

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
            "safe_mode": self._safe_mode_status(),
        }

    def _safe_mode_status(self) -> dict[str, Any]:
        return {
            "enabled": self.safe_mode.enabled,
            "reason": self.safe_mode.reason.value,
            "detail": self.safe_mode.detail,
            "incident": incident_guidance(self.safe_mode.reason, enabled=self.safe_mode.enabled),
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
            "safe_mode": self._safe_mode_status(),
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
            if self.safe_mode.enabled or self._dead_man_blocks_execution(dead_man):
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
                self._handle_cancel_report(cancel)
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
                    if not self.safe_mode.enabled and self._check_follower_freshness(reconcile.observed_ms):
                        self._check_manual_intervention(reconcile.positions, reconcile.open_orders)
                    if (
                        cancel.status == IntentStatus.CANCELED
                        and not self.safe_mode.enabled
                        and dead_man is not None
                        and dead_man.status == IntentStatus.ACKED
                    ):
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

    def testnet_active_smoke(
        self, coin: str = "BTC", size: Decimal = Decimal("0.0001")
    ) -> dict[str, Any]:
        if self.config.mode != Mode.TESTNET:
            raise RuntimeError("testnet active smoke only runs in testnet mode")
        report = self.preflight()
        if not report.passed:
            return to_jsonable(
                {
                    "passed": False,
                    "preflight": report,
                    "before_reconcile": None,
                    "dead_man": None,
                    "dead_man_clear": None,
                    "entry": None,
                    "exit": None,
                    "after_reconcile": None,
                    "balance_before": None,
                    "balance_after": None,
                    "balance_delta": None,
                    **self._safe_mode_payload(cleared=False),
                }
            )
        if self.execution_adapter is None:
            raise RuntimeError("execution adapter is not configured")
        if not self._acquire_exchange_lease("testnet_active_smoke"):
            raise RuntimeError(self.safe_mode.detail)
        try:
            try:
                before_reconcile = self.execution_adapter.reconcile()
                self.store.append_reconcile_snapshot(before_reconcile)
            except Exception as exc:
                self.safe_mode.trip(
                    SafeModeReason.STALE_FOLLOWER,
                    f"testnet active smoke initial follower reconcile failed: {exc}",
                )
                return to_jsonable(
                    {
                        "passed": False,
                        "preflight": report,
                        "before_reconcile": {"error": str(exc)},
                        "dead_man": None,
                        "dead_man_clear": None,
                        "entry": None,
                        "exit": None,
                        "after_reconcile": None,
                        "balance_before": None,
                        "balance_after": None,
                        "balance_delta": None,
                        **self._safe_mode_payload(cleared=False),
                    }
                )
            balance_before = self._reconcile_account_value(before_reconcile)
            if before_reconcile.positions or before_reconcile.open_orders:
                self.safe_mode.trip(
                    SafeModeReason.MANUAL_INTERVENTION,
                    "testnet active smoke requires a flat follower with no open orders",
                )
                return to_jsonable(
                    {
                        "passed": False,
                        "preflight": report,
                        "before_reconcile": before_reconcile,
                        "dead_man": None,
                        "dead_man_clear": None,
                        "entry": None,
                        "exit": None,
                        "after_reconcile": None,
                        "balance_before": balance_before,
                        "balance_after": None,
                        "balance_delta": None,
                        **self._safe_mode_payload(cleared=False),
                    }
                )
            try:
                mids = {
                    str(k).upper(): Decimal(str(v))
                    for k, v in dict(self.info_client.info({"type": "allMids"})).items()
                }
                meta = self.load_asset_meta()
            except Exception as exc:
                self.safe_mode.trip(
                    SafeModeReason.REST_LAG,
                    f"testnet active smoke market data load failed: {exc}",
                )
                return to_jsonable(
                    {
                        "passed": False,
                        "preflight": report,
                        "before_reconcile": before_reconcile,
                        "dead_man": None,
                        "dead_man_clear": None,
                        "entry": None,
                        "exit": None,
                        "after_reconcile": None,
                        "balance_before": balance_before,
                        "balance_after": None,
                        "balance_delta": None,
                        **self._safe_mode_payload(cleared=False),
                    }
                )
            coin = coin.upper()
            if coin not in mids or coin not in meta:
                raise RuntimeError(f"{coin} is missing from testnet mids or metadata")
            entry_price = aggressive_ioc_price(
                mids[coin],
                is_buy=True,
                slippage_bps=self.config.risk.slippage_bps,
                sz_decimals=meta[coin].sz_decimals,
            )
            smoke_size = quantize_size(max(size, Decimal("11") / entry_price), meta[coin].sz_decimals)
            if smoke_size * entry_price < Decimal("10"):
                step = Decimal(1).scaleb(-meta[coin].sz_decimals)
                smoke_size += step
            notional = smoke_size * entry_price
            if notional > self.config.risk.max_notional_usd:
                raise RuntimeError("testnet active smoke size would exceed max notional cap")
            if notional > self.config.risk.max_gross_exposure_usd:
                raise RuntimeError("testnet active smoke size would exceed max gross exposure cap")

            dead_man = self._schedule_dead_man_cancel(
                scheduled_time_ms=now_ms() + self.config.ops.dead_man_cancel_ms,
                operation="testnet_active_smoke",
                count_rate=True,
            )
            if dead_man is not None:
                self.store.append_execution_report(dead_man)
            entry = None
            exit_report = None
            after_reconcile = None
            dead_man_clear = None
            if self.safe_mode.enabled or self._dead_man_blocks_execution(dead_man):
                blocked = self._blocked_exchange_report(
                    intent_id="active-entry:blocked",
                    cloid=deterministic_cloid("testnet-active-smoke-blocked", coin, now_ms()),
                    reason=self.safe_mode.reason,
                    detail=self.safe_mode.detail,
                )
                self.store.append_execution_report(blocked)
                return to_jsonable(
                    {
                        "passed": False,
                        "preflight": report,
                        "before_reconcile": before_reconcile,
                        "dead_man": dead_man,
                        "dead_man_clear": None,
                        "entry": blocked,
                        "exit": None,
                        "after_reconcile": None,
                        "balance_before": balance_before,
                        "balance_after": None,
                        "balance_delta": None,
                        **self._safe_mode_payload(cleared=False),
                    }
                )

            entry_cloid = deterministic_cloid("testnet-active-smoke-entry", coin, size, now_ms())
            entry_intent = self._active_smoke_intent(
                cloid=entry_cloid,
                coin=coin,
                side="buy",
                size=smoke_size,
                price=entry_price,
                reduce_only=False,
                reason="operator testnet active smoke entry",
            )
            entry = self._timed_exchange_action(
                intent_id=entry_intent.intent_id,
                cloid=entry_cloid,
                count_rate=True,
                action=lambda: self.execution_adapter.place_limit_order(
                    coin=coin,
                    side="buy",
                    size=smoke_size,
                    price=entry_price,
                    cloid=entry_cloid,
                    reduce_only=False,
                    tif="Ioc",
                ),
            )
            self.store.append_intent(entry_intent)
            self.store.append_execution_report(entry)
            filled_size = self._report_filled_size(entry)
            if filled_size > 0:
                exit_price = aggressive_ioc_price(
                    mids[coin],
                    is_buy=False,
                    slippage_bps=self.config.risk.slippage_bps,
                    sz_decimals=meta[coin].sz_decimals,
                )
                exit_cloid = deterministic_cloid("testnet-active-smoke-exit", entry_cloid, now_ms())
                exit_intent = self._active_smoke_intent(
                    cloid=exit_cloid,
                    coin=coin,
                    side="sell",
                    size=filled_size,
                    price=exit_price,
                    reduce_only=True,
                    reason="operator testnet active smoke reduce-only exit",
                )
                exit_report = self._timed_exchange_action(
                    intent_id=exit_intent.intent_id,
                    cloid=exit_cloid,
                    count_rate=True,
                    action=lambda: self.execution_adapter.place_limit_order(
                        coin=coin,
                        side="sell",
                        size=filled_size,
                        price=exit_price,
                        cloid=exit_cloid,
                        reduce_only=True,
                        tif="Ioc",
                    ),
                )
                self.store.append_intent(exit_intent)
                self.store.append_execution_report(exit_report)
            try:
                after_reconcile = self.execution_adapter.reconcile()
            except Exception as exc:
                after_reconcile = {"error": str(exc)}
                self.safe_mode.trip(
                    SafeModeReason.STALE_FOLLOWER,
                    f"testnet active smoke final follower reconcile failed: {exc}",
                )
            else:
                self.store.append_reconcile_snapshot(after_reconcile)
                if not self._active_smoke_flat(after_reconcile):
                    self.safe_mode.trip(
                        SafeModeReason.MANUAL_INTERVENTION,
                        "testnet active smoke did not reconcile back to flat",
                    )
                if (
                    self._active_smoke_flat(after_reconcile)
                    and dead_man is not None
                    and dead_man.status == IntentStatus.ACKED
                ):
                    dead_man_clear = self._schedule_dead_man_cancel(
                        scheduled_time_ms=None,
                        operation="testnet_active_smoke",
                        count_rate=False,
                    )
                    if dead_man_clear is not None:
                        self.store.append_execution_report(dead_man_clear)
            if entry.status != IntentStatus.FILLED and not self.safe_mode.enabled:
                self.safe_mode.trip(
                    SafeModeReason.RESTART_MID_FILL,
                    f"testnet active smoke entry did not fill completely: {entry.exchange_status}",
                )
            if (
                entry.status == IntentStatus.FILLED
                and (exit_report is None or exit_report.status != IntentStatus.FILLED)
                and not self.safe_mode.enabled
            ):
                status = "missing" if exit_report is None else exit_report.exchange_status
                self.safe_mode.trip(
                    SafeModeReason.AMBIGUOUS_EXCHANGE_RESPONSE,
                    f"testnet active smoke exit did not fill completely: {status}",
                )
            balance_after = (
                self._reconcile_account_value(after_reconcile)
                if not isinstance(after_reconcile, dict)
                else None
            )
            balance_delta = (
                balance_after - balance_before
                if balance_before is not None and balance_after is not None
                else None
            )
            passed = (
                entry.status == IntentStatus.FILLED
                and exit_report is not None
                and exit_report.status == IntentStatus.FILLED
                and not self.safe_mode.enabled
                and not isinstance(after_reconcile, dict)
                and self._active_smoke_flat(after_reconcile)
                and balance_delta is not None
                and balance_delta != 0
            )
            return to_jsonable(
                {
                    "passed": passed,
                    "preflight": report,
                    "coin": coin,
                    "size": smoke_size,
                    "entry_price": entry_price,
                    "notional": notional,
                    "before_reconcile": before_reconcile,
                    "dead_man": dead_man,
                    "dead_man_clear": dead_man_clear,
                    "entry": entry,
                    "exit": exit_report,
                    "after_reconcile": after_reconcile,
                    "balance_before": balance_before,
                    "balance_after": balance_after,
                    "balance_delta": balance_delta,
                    "safe_mode": {
                        "enabled": self.safe_mode.enabled,
                        "reason": self.safe_mode.reason.value,
                        "detail": self.safe_mode.detail,
                    },
                }
            )
        finally:
            self._release_exchange_lease("testnet_active_smoke")

    def _active_smoke_intent(
        self,
        *,
        cloid: str,
        coin: str,
        side: str,
        size: Decimal,
        price: Decimal,
        reduce_only: bool,
        reason: str,
    ) -> FollowerIntent:
        return FollowerIntent(
            intent_id=deterministic_cloid("testnet-active-smoke-intent", cloid),
            cloid=cloid,
            action=IntentAction.REDUCE if reduce_only else IntentAction.OPEN,
            coin=coin,
            side=side,
            size=size,
            price=price,
            reduce_only=reduce_only,
            mode=Mode.TESTNET,
            source_event_key="testnet-active-smoke",
            reason=reason,
            created_ms=now_ms(),
            status=IntentStatus.PENDING,
        )

    @staticmethod
    def _report_filled_size(report: ExecutionReport) -> Decimal:
        if report.status != IntentStatus.FILLED:
            payload_size = report.payload.get("filled_size") if isinstance(report.payload, dict) else None
            return parse_decimal(payload_size) if payload_size not in {None, ""} else Decimal("0")
        payload_size = report.payload.get("filled_size") if isinstance(report.payload, dict) else None
        expected_size = report.payload.get("expected_size") if isinstance(report.payload, dict) else None
        if payload_size not in {None, ""}:
            return parse_decimal(payload_size)
        if expected_size not in {None, ""}:
            return parse_decimal(expected_size)
        return Decimal("0")

    @staticmethod
    def _active_smoke_flat(snapshot: Any) -> bool:
        return not bool(getattr(snapshot, "positions", None)) and not bool(
            getattr(snapshot, "open_orders", None)
        )

    @staticmethod
    def _reconcile_account_value(snapshot: Any) -> Decimal | None:
        payload = getattr(snapshot, "payload", None)
        if not isinstance(payload, dict):
            return None
        return CopyTraderService._account_value_from_clearinghouse_state(
            payload.get("clearinghouseState")
        )

    @staticmethod
    def _source_snapshot_account_value(snapshot: Any) -> Decimal | None:
        raw_state = getattr(snapshot, "raw_state", None)
        if not isinstance(raw_state, dict):
            return None
        return CopyTraderService._account_value_from_clearinghouse_state(
            raw_state.get("clearinghouseState")
        )

    @staticmethod
    def _account_value_from_clearinghouse_state(state: Any) -> Decimal | None:
        if not isinstance(state, dict):
            return None
        for key in ("marginSummary", "crossMarginSummary"):
            summary = state.get(key)
            if isinstance(summary, dict) and summary.get("accountValue") is not None:
                return parse_decimal(summary["accountValue"])
        return None

    def _initial_sizing_status(self) -> dict[str, Any]:
        return {
            "mode": "not_calculated",
            "fixed_multiplier": self.config.risk.fixed_multiplier,
            "equity_ratio": self.config.risk.equity_ratio,
            "balance_sizing_enabled": self.config.risk.balance_sizing_enabled,
            "source_account_value": None,
            "follower_account_value": None,
            "raw_balance_scale": None,
            "balance_scale": None,
            "max_balance_scale": self.config.risk.max_balance_scale,
            "effective_scale": self.config.risk.equity_ratio or self.config.risk.fixed_multiplier,
            "entry_slippage_bps": self.config.risk.slippage_bps,
            "close_slippage_bps": self.config.risk.close_slippage_bps,
            "detail": "waiting for a copy cycle",
        }

    def _sizing_status(self) -> dict[str, Any]:
        status = {**self._initial_sizing_status(), **self._last_sizing}
        status["source_account_value"] = self._last_source_account_value or status.get(
            "source_account_value"
        )
        status["follower_account_value"] = self._last_follower_account_value or status.get(
            "follower_account_value"
        )
        status["entry_slippage_bps"] = self.config.risk.slippage_bps
        status["close_slippage_bps"] = self.config.risk.close_slippage_bps
        return status

    def _connection_integrity(self, source_health: dict[str, Any]) -> dict[str, Any]:
        threshold = self.config.ops.connection_siren_after_ms
        age_ms = source_health.get("latest_age_ms")
        event_count = int(source_health.get("event_count") or 0)
        if age_ms is None:
            status = "waiting_for_source"
            siren = False
            detail = "no source events have been journaled yet"
        elif age_ms > threshold:
            status = "lost"
            siren = True
            detail = f"latest source event is older than {threshold}ms"
        else:
            status = "ok"
            siren = False
            detail = "source event freshness is within the siren threshold"
        return {
            "status": status,
            "siren": siren,
            "latest_age_ms": age_ms,
            "threshold_ms": threshold,
            "event_count": event_count,
            "required_action": (
                "Check network/source websocket immediately; consider external flattening if exposed."
                if siren
                else "Monitor source stream and copy loop."
            ),
            "detail": detail,
        }

    def _subaccount_monitoring(self, connection_integrity: dict[str, Any]) -> list[dict[str, Any]]:
        follower = self.config.exchange.follower_account_address or "local paper/shadow"
        primary = [
            {
                "slot": "primary",
                "subaccount": follower,
                "assigned_source": self.config.source_wallet,
                "mode": self.config.mode.value,
                "status": "active" if self.config.mode in {Mode.TESTNET, Mode.LIVE} else "simulated",
                "connection": connection_integrity["status"],
                "pending_intents": self.store.pending_intent_count(self.config.mode),
                "note": "manual source-to-subaccount assignment",
            },
        ]
        configured = [
            {
                "slot": assignment.slot,
                "subaccount": assignment.subaccount,
                "assigned_source": assignment.source_wallet,
                "mode": assignment.mode,
                "status": "enabled" if assignment.enabled else "preloaded",
                "connection": (
                    connection_integrity["status"]
                    if (
                        assignment.subaccount == self.config.exchange.follower_account_address
                        and assignment.source_wallet == self.config.source_wallet
                    )
                    else "not_connected"
                ),
                "pending_intents": (
                    self.store.pending_intent_count(self.config.mode)
                    if assignment.subaccount == self.config.exchange.follower_account_address
                    else 0
                ),
                "note": assignment.note,
            }
            for assignment in self.config.subaccount_assignments
        ]
        reserves = [
            {
                "slot": "reserve-1",
                "subaccount": "unassigned",
                "assigned_source": "unassigned",
                "mode": "planned",
                "status": "placeholder",
                "connection": "not_connected",
                "pending_intents": 0,
                "note": "future simultaneous copytrading slot",
            },
            {
                "slot": "reserve-2",
                "subaccount": "unassigned",
                "assigned_source": "unassigned",
                "mode": "planned",
                "status": "placeholder",
                "connection": "not_connected",
                "pending_intents": 0,
                "note": "future manual account assignment slot",
            },
        ]
        return [*primary, *configured, *reserves]

    def dashboard(
        self,
        *,
        include_recent: bool = True,
        security_cached: bool = True,
    ) -> dict[str, Any]:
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
        recent_source_events: list[dict[str, Any]] = []
        recent_intents: list[dict[str, Any]] = []
        recent_reports: list[dict[str, Any]] = []
        recent_reconciles: list[dict[str, Any]] = []
        recent_safe_mode: list[dict[str, Any]] = []
        if include_recent:
            recent_source_events = self._recent_source_event_rows(20)
            recent_intents = self.store.recent_intents(self.config.mode, 20)
            recent_reports = self.store.recent("execution_reports", 20)
            recent_reconciles = self.store.recent("reconcile_snapshots", 20)
            recent_safe_mode = self.store.recent("safe_mode_transitions", 10)
        runtime_state = self._runtime_state(include_recent=include_recent)
        source_health = self._source_health(runtime_state, recent_source_events)
        connection_integrity = self._connection_integrity(source_health)
        local_preflight = to_jsonable(build_preflight_report(self.config))
        return {
            "mode": self.config.mode.value,
            "source_wallet": self.config.source_wallet,
            "preflight": {
                **local_preflight,
                "scope": "local_config",
                "signed_account_probe": False,
            },
            "safe_mode": self._safe_mode_status(),
            "risk": to_jsonable(asdict(self.config.risk)),
            "paper_positions": to_jsonable(self.paper.positions),
            "recent_source_events": recent_source_events,
            "recent_intents": recent_intents,
            "recent_reports": recent_reports,
            "recent_reconciles": recent_reconciles,
            "recent_safe_mode": recent_safe_mode,
            "runtime_state": runtime_state,
            "source_health": source_health,
            "connection_integrity": connection_integrity,
            "sizing": to_jsonable(self._sizing_status()),
            "subaccount_monitoring": to_jsonable(
                self._subaccount_monitoring(connection_integrity)
            ),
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
                "dashboard_security_audit_ttl_ms": (
                    self.config.ops.dashboard_security_audit_ttl_ms
                ),
                "source_reaction_queue_size": self.config.ops.source_reaction_queue_size,
                "source_websocket_idle_timeout_ms": (
                    self.config.ops.source_websocket_idle_timeout_ms
                ),
                "source_websocket_heartbeat_timeout_ms": (
                    self.config.ops.source_websocket_heartbeat_timeout_ms
                ),
                "source_websocket_reconnect_attempts": (
                    self.config.ops.source_websocket_reconnect_attempts
                ),
                "source_websocket_reconnect_backoff_ms": (
                    self.config.ops.source_websocket_reconnect_backoff_ms
                ),
                "source_fill_backfill_lookback_ms": (
                    self.config.ops.source_fill_backfill_lookback_ms
                ),
                "source_fill_backfill_overlap_ms": self.config.ops.source_fill_backfill_overlap_ms,
                "source_fill_backfill_max_pages": self.config.ops.source_fill_backfill_max_pages,
                "connection_siren_after_ms": self.config.ops.connection_siren_after_ms,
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
            "security": self.cached_security_audit() if security_cached else self.security_audit(),
        }

    def _source_health(
        self,
        runtime_state: dict[str, Any],
        recent_source_events: list[dict[str, Any]],
    ) -> dict[str, Any]:
        latest = recent_source_events[0] if recent_source_events else None
        if latest is None:
            latest_rows = runtime_state.get("latest_source_events") or []
            latest = latest_rows[0] if latest_rows else None
        if latest is None:
            latest = runtime_state.get("latest_source_event")
        if latest is None:
            return {
                "event_count": int(runtime_state.get("source_event_count") or 0),
                "latest_age_ms": None,
                "latest_exchange_ts_ms": None,
                "latest_observed_ts_ms": None,
                "latest_type": "",
                "latest_subtype": "",
                "latest_symbols": "",
                "latest_timestamp_source": "",
                "latest_key": "",
            }
        payload = self._source_event_payload(latest.get("payload_json"))
        observed_ts_ms = self._int_field(latest.get("observed_ts_ms"))
        exchange_ts_ms = self._int_field(latest.get("exchange_ts_ms"))
        latest_age_ms = max(now_ms() - observed_ts_ms, 0) if observed_ts_ms else None
        return {
            "event_count": int(runtime_state.get("source_event_count") or 0),
            "latest_age_ms": latest_age_ms,
            "latest_exchange_ts_ms": exchange_ts_ms or None,
            "latest_observed_ts_ms": observed_ts_ms or None,
            "latest_type": str(latest.get("event_type") or ""),
            "latest_subtype": str(
                payload.get("event_subtype") or latest.get("event_subtype") or latest.get("event_type") or ""
            ),
            "latest_symbols": self._format_event_values(
                payload.get("coins") or latest.get("event_symbols")
            ),
            "latest_timestamp_source": str(payload.get("timestamp_source") or "exchange"),
            "latest_key": str(latest.get("idempotency_key") or ""),
        }

    def _runtime_state(self, *, include_recent: bool) -> dict[str, Any]:
        if include_recent:
            return self.store.rebuild_runtime_state(self.config.mode)
        return {
            "source_event_count": self.store.count("source_events"),
            "desired_state_count": self.store.desired_state_count(self.config.mode),
            "pending_intents": [],
            "latest_safe_mode": self.store.latest_safe_mode(),
            "latest_source_events": [],
            "latest_source_event": self.store.latest_source_event(),
        }

    def _recent_source_event_rows(self, limit: int) -> list[dict[str, Any]]:
        rows = self.store.recent("source_events", limit)
        enriched: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            payload = self._source_event_payload(item.get("payload_json"))
            item["event_subtype"] = str(payload.get("event_subtype") or item.get("event_type") or "")
            item["event_symbols"] = self._format_event_values(payload.get("coins"))
            item["event_statuses"] = self._format_event_values(payload.get("statuses"))
            item["event_dexs"] = self._format_event_values(payload.get("dexs"))
            item["event_leverage"] = self._format_event_values(payload.get("leverage"))
            item["event_available_to_trade"] = self._format_event_values(payload.get("available_to_trade"))
            item["event_count"] = payload.get("event_count", "")
            item["timestamp_source"] = str(payload.get("timestamp_source") or "exchange")
            enriched.append(item)
        return enriched

    @staticmethod
    def _source_event_payload(payload_json: Any) -> dict[str, Any]:
        if not isinstance(payload_json, str):
            return {}
        try:
            event = json.loads(payload_json)
        except json.JSONDecodeError:
            return {}
        payload = event.get("payload") if isinstance(event, dict) else None
        return payload if isinstance(payload, dict) else {}

    @staticmethod
    def _format_event_values(values: Any) -> str:
        if isinstance(values, list):
            return ", ".join(str(value) for value in values)
        if values is None or values == "":
            return ""
        return str(values)

    @staticmethod
    def _int_field(value: Any) -> int:
        try:
            return int(value or 0)
        except (TypeError, ValueError):
            return 0

    def readiness(self) -> dict[str, Any]:
        return readiness_snapshot(self.dashboard(include_recent=False))

    def metrics_text(self) -> str:
        return prometheus_metrics(self.dashboard(include_recent=False))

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

    def cached_security_audit(self) -> dict[str, Any]:
        observed = now_ms()
        ttl_ms = self.config.ops.dashboard_security_audit_ttl_ms
        with self._security_audit_lock:
            if self._security_audit_cache is not None:
                age_ms = observed - self._security_audit_cache_ms
                if age_ms <= ttl_ms:
                    return self._security_audit_with_cache_meta(
                        self._security_audit_cache,
                        cached=True,
                        age_ms=age_ms,
                    )
        audit = self.security_audit()
        cached_at = now_ms()
        with self._security_audit_lock:
            self._security_audit_cache = dict(audit)
            self._security_audit_cache_ms = cached_at
        return self._security_audit_with_cache_meta(audit, cached=False, age_ms=0)

    def invalidate_security_audit_cache(self) -> None:
        with self._security_audit_lock:
            self._security_audit_cache = None
            self._security_audit_cache_ms = 0

    def _security_audit_with_cache_meta(
        self,
        audit: dict[str, Any],
        *,
        cached: bool,
        age_ms: int,
    ) -> dict[str, Any]:
        return {
            **audit,
            "cached": cached,
            "cache_age_ms": max(age_ms, 0),
            "cache_ttl_ms": self.config.ops.dashboard_security_audit_ttl_ms,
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
