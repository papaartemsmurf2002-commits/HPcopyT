from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from threading import Lock
from typing import Any
from urllib.request import Request, urlopen

from .config import MAX_LEADERBOARD_ROWS, LeaderboardConfig
from .models import now_ms, to_jsonable


FetchJSON = Callable[[str, Decimal], Any]
MAX_DISPLAY_NAME_CHARS = 64


@dataclass(frozen=True)
class LeaderboardRow:
    rank: int
    address: str
    display_name: str
    account_value_usd: Decimal
    pnl_7d_usd: Decimal
    roi_7d_pct: Decimal
    volume_7d_usd: Decimal
    day_roi_pct: Decimal
    month_roi_pct: Decimal
    all_time_roi_pct: Decimal
    day_pnl_usd: Decimal
    month_pnl_usd: Decimal
    all_time_pnl_usd: Decimal
    chart: list[dict[str, Any]]


class LeaderboardService:
    def __init__(
        self,
        config: LeaderboardConfig,
        *,
        fetch_json: FetchJSON | None = None,
        clock_ms: Callable[[], int] = now_ms,
    ) -> None:
        self.config = config
        self._fetch_json = fetch_json or fetch_public_json
        self._clock_ms = clock_ms
        self._lock = Lock()
        self._cache: dict[str, Any] | None = None
        self._cache_ms = 0

    def snapshot(self, *, force_refresh: bool = False) -> dict[str, Any]:
        observed = self._clock_ms()
        if not self.config.enabled:
            return {
                "status": "disabled",
                "source": self.config.url,
                "generated_ms": observed,
                "cache_age_ms": None,
                "rows": [],
                "warnings": ["leaderboard disabled"],
            }

        if not self._lock.acquire(blocking=False):
            cached = self._cached_snapshot(
                status="refreshing",
                observed=observed,
                warning="refresh already in progress",
            )
            if cached is not None:
                return cached
            return self._empty_snapshot(
                status="refreshing",
                observed=observed,
                warnings=["refresh already in progress"],
            )

        try:
            cache_fresh = (
                self._cache is not None
                and observed - self._cache_ms <= self.config.cache_ttl_ms
            )
            if cache_fresh and not force_refresh:
                cached = self._cached_snapshot(status="cached", observed=observed)
                if cached is not None:
                    return cached

            try:
                payload = self._fetch_json(self.config.url, self.config.timeout_s)
                rows, warnings = normalize_leaderboard_rows(
                    payload,
                    limit=self.config.limit,
                    min_volume_usd=self.config.min_volume_usd,
                )
            except Exception as exc:
                cached = self._cached_snapshot(
                    status="stale",
                    observed=observed,
                    warning=f"refresh failed: {exc}",
                )
                if cached is not None:
                    return cached
                return self._empty_snapshot(
                    status="error",
                    observed=observed,
                    warnings=[str(exc)],
                )

            snapshot = {
                "status": "fresh",
                "source": self.config.url,
                "generated_ms": observed,
                "cache_age_ms": 0,
                "window": "7d",
                "sort": "roi_7d_pct_desc",
                "active_volume_filter_usd": to_jsonable(self.config.min_volume_usd),
                "rows": [to_jsonable(row) for row in rows],
                "warnings": warnings,
            }
            self._cache_ms = observed
            self._cache = snapshot
            return snapshot
        finally:
            self._lock.release()

    def _cached_snapshot(
        self,
        *,
        status: str,
        observed: int,
        warning: str | None = None,
    ) -> dict[str, Any] | None:
        if self._cache is None:
            return None
        cached = dict(self._cache)
        cached["status"] = status
        cached["cache_age_ms"] = max(0, observed - self._cache_ms)
        if warning is not None:
            cached["warnings"] = [*cached.get("warnings", []), warning]
        return cached

    def _empty_snapshot(
        self,
        *,
        status: str,
        observed: int,
        warnings: list[str],
    ) -> dict[str, Any]:
        return {
            "status": status,
            "source": self.config.url,
            "generated_ms": observed,
            "cache_age_ms": None,
            "window": "7d",
            "sort": "roi_7d_pct_desc",
            "active_volume_filter_usd": to_jsonable(self.config.min_volume_usd),
            "rows": [],
            "warnings": warnings,
        }


def fetch_public_json(url: str, timeout_s: Decimal) -> Any:
    request = Request(url, headers={"Accept": "application/json", "User-Agent": "hl-copytrader/0.1"})
    with urlopen(request, timeout=float(timeout_s)) as response:
        raw = response.read()
    return json.loads(raw.decode("utf-8"))


def normalize_leaderboard_rows(
    payload: Any,
    *,
    limit: int = 20,
    min_volume_usd: Decimal = Decimal("1"),
) -> tuple[list[LeaderboardRow], list[str]]:
    rows_payload = _leaderboard_rows_payload(payload)
    warnings: list[str] = []
    candidates: list[LeaderboardRow] = []

    for raw in rows_payload:
        if not isinstance(raw, Mapping):
            warnings.append("skipped non-object leaderboard row")
            continue
        try:
            performances = _window_performances(raw.get("windowPerformances"))
            week = performances["week"]
            volume = _decimal(week.get("vlm"))
            if volume <= 0 or volume < min_volume_usd:
                continue
            address = str(raw.get("ethAddress") or raw.get("address") or "").lower()
            if not _valid_address(address):
                warnings.append("skipped row with invalid address")
                continue
            day = performances.get("day", {})
            month = performances.get("month", {})
            all_time = performances.get("allTime", {})
            row = LeaderboardRow(
                rank=0,
                address=address,
                display_name=_display_name(raw.get("displayName")),
                account_value_usd=_decimal(raw.get("accountValue")),
                pnl_7d_usd=_decimal(week.get("pnl")),
                roi_7d_pct=_decimal(week.get("roi")) * Decimal("100"),
                volume_7d_usd=volume,
                day_roi_pct=_decimal(day.get("roi")) * Decimal("100"),
                month_roi_pct=_decimal(month.get("roi")) * Decimal("100"),
                all_time_roi_pct=_decimal(all_time.get("roi")) * Decimal("100"),
                day_pnl_usd=_decimal(day.get("pnl")),
                month_pnl_usd=_decimal(month.get("pnl")),
                all_time_pnl_usd=_decimal(all_time.get("pnl")),
                chart=_chart_points(day, week, month, all_time),
            )
        except (KeyError, InvalidOperation, ValueError) as exc:
            warnings.append(f"skipped malformed leaderboard row: {exc}")
            continue
        candidates.append(row)

    candidates.sort(
        key=lambda row: (row.roi_7d_pct, row.pnl_7d_usd, row.volume_7d_usd),
        reverse=True,
    )
    effective_limit = max(0, min(limit, MAX_LEADERBOARD_ROWS))
    ranked = [
        LeaderboardRow(**{**row.__dict__, "rank": rank})
        for rank, row in enumerate(candidates[:effective_limit], start=1)
    ]
    return ranked, warnings[:10]


def _leaderboard_rows_payload(payload: Any) -> list[Any]:
    if isinstance(payload, Mapping):
        rows = payload.get("leaderboardRows") or payload.get("rows") or payload.get("data")
        if isinstance(rows, list):
            return rows
    if isinstance(payload, list):
        return payload
    raise ValueError("leaderboard payload does not contain rows")


def _window_performances(value: Any) -> dict[str, Mapping[str, Any]]:
    if isinstance(value, Mapping):
        return {str(key): item for key, item in value.items() if isinstance(item, Mapping)}
    if isinstance(value, list):
        result: dict[str, Mapping[str, Any]] = {}
        for item in value:
            if (
                isinstance(item, list)
                and len(item) == 2
                and isinstance(item[1], Mapping)
            ):
                result[str(item[0])] = item[1]
        return result
    raise ValueError("missing window performances")


def _chart_points(
    day: Mapping[str, Any],
    week: Mapping[str, Any],
    month: Mapping[str, Any],
    all_time: Mapping[str, Any],
) -> list[dict[str, Any]]:
    del month, all_time
    week_roi = _decimal(week.get("roi")) * Decimal("100")
    day_roi = _decimal(day.get("roi")) * Decimal("100")
    week_pnl = _decimal(week.get("pnl"))
    day_pnl = _decimal(day.get("pnl"))
    week_volume = _decimal(week.get("vlm"))
    day_volume = _decimal(day.get("vlm"))
    prior_six_roi = week_roi - day_roi
    prior_six_pnl = week_pnl - day_pnl
    prior_six_volume = max(Decimal("0"), week_volume - day_volume)
    points: list[dict[str, Any]] = []
    cumulative_roi = Decimal("0")
    cumulative_pnl = Decimal("0")
    cumulative_volume = Decimal("0")
    for index in range(7):
        is_today = index == 6
        bucket_roi = day_roi if is_today else prior_six_roi / Decimal("6")
        bucket_pnl = day_pnl if is_today else prior_six_pnl / Decimal("6")
        bucket_volume = day_volume if is_today else prior_six_volume / Decimal("6")
        cumulative_roi += bucket_roi
        cumulative_pnl += bucket_pnl
        cumulative_volume += bucket_volume
        if is_today:
            cumulative_roi = week_roi
            cumulative_pnl = week_pnl
            cumulative_volume = week_volume
        points.append(
            {
                "label": "Today" if is_today else f"D-{6 - index}",
                "day_index": index + 1,
                "roi_pct": cumulative_roi,
                "bucket_roi_pct": bucket_roi,
                "pnl_usd": cumulative_pnl,
                "bucket_pnl_usd": bucket_pnl,
                "volume_usd": cumulative_volume,
                "bucket_volume_usd": bucket_volume,
                "estimated": not is_today,
            }
        )
    return points


def _decimal(value: Any) -> Decimal:
    if value is None or value == "":
        return Decimal("0")
    return Decimal(str(value))


def _display_name(value: Any) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    text = "".join(ch if ch.isprintable() else " " for ch in text)
    text = text.replace("<", "").replace(">", "")
    text = " ".join(text.split())
    return text[:MAX_DISPLAY_NAME_CHARS]


def _valid_address(value: str) -> bool:
    return len(value) == 42 and value.startswith("0x") and all(c in "0123456789abcdef" for c in value[2:])
