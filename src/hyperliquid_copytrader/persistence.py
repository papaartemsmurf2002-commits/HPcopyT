from __future__ import annotations

import json
import sqlite3
from threading import RLock
from pathlib import Path
from typing import Any, Iterable

from .models import (
    DesiredState,
    ExecutionReport,
    FollowerIntent,
    Mode,
    Position,
    ReconcileSnapshot,
    SafeModeTransition,
    SourceEvent,
    now_ms,
    parse_decimal,
    to_jsonable,
)
from .security import is_sensitive_key, redact_secrets


SCHEMA_VERSION = 1
PENDING_INTENT_STATUSES = ("pending", "sent", "acked")
TERMINAL_REPORT_STATUSES = ("filled", "canceled", "rejected", "skipped")


class JournalIntegrityError(RuntimeError):
    pass


class SQLiteStore:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = RLock()
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.initialize()

    def close(self) -> None:
        with self.lock:
            self.conn.close()

    def initialize(self) -> None:
        with self.lock:
            cur = self.conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA foreign_keys=ON")
            cur.execute("PRAGMA busy_timeout=5000")
            cur.executescript(
                """
            CREATE TABLE IF NOT EXISTS schema_meta (
              key TEXT PRIMARY KEY,
              value TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS source_events (
              seq INTEGER PRIMARY KEY AUTOINCREMENT,
              idempotency_key TEXT NOT NULL UNIQUE,
              event_type TEXT NOT NULL,
              exchange_ts_ms INTEGER NOT NULL,
              observed_ts_ms INTEGER NOT NULL,
              payload_json TEXT NOT NULL,
              created_ms INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS desired_states (
              seq INTEGER PRIMARY KEY AUTOINCREMENT,
              state_id TEXT NOT NULL UNIQUE,
              source_event_key TEXT NOT NULL,
              mode TEXT NOT NULL,
              payload_json TEXT NOT NULL,
              created_ms INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS follower_intents (
              seq INTEGER PRIMARY KEY AUTOINCREMENT,
              intent_id TEXT NOT NULL UNIQUE,
              cloid TEXT NOT NULL UNIQUE,
              source_event_key TEXT NOT NULL,
              action TEXT NOT NULL,
              coin TEXT NOT NULL,
              mode TEXT NOT NULL,
              status TEXT NOT NULL,
              payload_json TEXT NOT NULL,
              created_ms INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS execution_reports (
              seq INTEGER PRIMARY KEY AUTOINCREMENT,
              report_id TEXT NOT NULL UNIQUE,
              intent_id TEXT NOT NULL,
              cloid TEXT NOT NULL,
              status TEXT NOT NULL,
              exchange_status TEXT NOT NULL,
              payload_json TEXT NOT NULL,
              created_ms INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS reconcile_snapshots (
              seq INTEGER PRIMARY KEY AUTOINCREMENT,
              snapshot_id TEXT NOT NULL UNIQUE,
              account TEXT NOT NULL,
              source TEXT NOT NULL,
              observed_ms INTEGER NOT NULL,
              payload_json TEXT NOT NULL,
              created_ms INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS safe_mode_transitions (
              seq INTEGER PRIMARY KEY AUTOINCREMENT,
              transition_id TEXT NOT NULL UNIQUE,
              enabled INTEGER NOT NULL,
              reason TEXT NOT NULL,
              detail TEXT NOT NULL,
              payload_json TEXT NOT NULL,
              created_ms INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS config_revisions (
              seq INTEGER PRIMARY KEY AUTOINCREMENT,
              revision_id TEXT NOT NULL UNIQUE,
              payload_json TEXT NOT NULL,
              created_ms INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS runtime_leases (
              name TEXT PRIMARY KEY,
              owner TEXT NOT NULL,
              expires_ms INTEGER NOT NULL,
              updated_ms INTEGER NOT NULL
            );
            """
            )
            cur.execute(
                "INSERT OR REPLACE INTO schema_meta(key, value) VALUES (?, ?)",
                ("schema_version", str(SCHEMA_VERSION)),
            )
            self.conn.commit()

    def _insert(
        self,
        sql: str,
        params: Iterable[Any],
        *,
        ignore_duplicate: bool = False,
    ) -> bool:
        try:
            with self.lock:
                with self.conn:
                    self.conn.execute(sql, tuple(params))
            return True
        except sqlite3.IntegrityError:
            if ignore_duplicate:
                return False
            raise

    @staticmethod
    def _json(payload: Any) -> str:
        return json.dumps(to_jsonable(redact_secrets(payload)), sort_keys=True, separators=(",", ":"))

    def append_source_event(self, event: SourceEvent) -> bool:
        return self._insert(
            """
            INSERT INTO source_events(
              idempotency_key, event_type, exchange_ts_ms, observed_ts_ms, payload_json, created_ms
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                event.idempotency_key,
                event.event_type.value,
                event.exchange_ts_ms,
                event.observed_ts_ms,
                self._json(event),
                now_ms(),
            ),
            ignore_duplicate=True,
        )

    def append_desired_state(self, state: DesiredState) -> bool:
        return self._insert(
            """
            INSERT INTO desired_states(state_id, source_event_key, mode, payload_json, created_ms)
            VALUES (?, ?, ?, ?, ?)
            """,
            (state.state_id, state.source_event_key, state.mode.value, self._json(state), state.created_ms),
            ignore_duplicate=True,
        )

    def append_intent(self, intent: FollowerIntent) -> bool:
        return self._insert(
            """
            INSERT INTO follower_intents(
              intent_id, cloid, source_event_key, action, coin, mode, status, payload_json, created_ms
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                intent.intent_id,
                intent.cloid,
                intent.source_event_key,
                intent.action.value,
                intent.coin,
                intent.mode.value,
                intent.status.value,
                self._json(intent),
                intent.created_ms,
            ),
            ignore_duplicate=True,
        )

    def append_execution_report(self, report: ExecutionReport) -> bool:
        return self._insert(
            """
            INSERT INTO execution_reports(
              report_id, intent_id, cloid, status, exchange_status, payload_json, created_ms
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                report.report_id,
                report.intent_id,
                report.cloid,
                report.status.value,
                report.exchange_status,
                self._json(report),
                now_ms(),
            ),
            ignore_duplicate=True,
        )

    def append_reconcile_snapshot(self, snapshot: ReconcileSnapshot) -> bool:
        return self._insert(
            """
            INSERT INTO reconcile_snapshots(
              snapshot_id, account, source, observed_ms, payload_json, created_ms
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                snapshot.snapshot_id,
                snapshot.account,
                snapshot.source,
                snapshot.observed_ms,
                self._json(snapshot),
                now_ms(),
            ),
            ignore_duplicate=True,
        )

    def append_safe_mode(self, transition: SafeModeTransition) -> bool:
        return self._insert(
            """
            INSERT INTO safe_mode_transitions(
              transition_id, enabled, reason, detail, payload_json, created_ms
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                transition.transition_id,
                1 if transition.enabled else 0,
                transition.reason.value,
                transition.detail,
                self._json(transition),
                transition.created_ms,
            ),
            ignore_duplicate=True,
        )

    def append_config_revision(self, revision_id: str, payload: dict[str, Any]) -> bool:
        return self._insert(
            "INSERT INTO config_revisions(revision_id, payload_json, created_ms) VALUES (?, ?, ?)",
            (revision_id, self._json(payload), now_ms()),
            ignore_duplicate=True,
        )

    def recent(self, table: str, limit: int = 50) -> list[dict[str, Any]]:
        allowed = {
            "source_events",
            "desired_states",
            "follower_intents",
            "execution_reports",
            "reconcile_snapshots",
            "safe_mode_transitions",
            "config_revisions",
        }
        if table not in allowed:
            raise ValueError(f"unsupported journal table: {table}")
        with self.lock:
            rows = self.conn.execute(
                f"SELECT * FROM {table} ORDER BY seq DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(row) for row in rows]

    def count(self, table: str) -> int:
        with self.lock:
            return int(self.conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0])

    def latest_source_event(self) -> dict[str, Any] | None:
        with self.lock:
            row = self.conn.execute(
                "SELECT * FROM source_events ORDER BY seq DESC LIMIT 1"
            ).fetchone()
        return None if row is None else dict(row)

    def has_source_event(self, idempotency_key: str) -> bool:
        with self.lock:
            row = self.conn.execute(
                "SELECT 1 FROM source_events WHERE idempotency_key = ?", (idempotency_key,)
            ).fetchone()
        return row is not None

    def latest_source_event_ts(self, event_types: Iterable[str] | None = None) -> int:
        where = ""
        params: tuple[Any, ...] = ()
        if event_types is not None:
            values = tuple(event_types)
            if not values:
                return 0
            placeholders = ",".join("?" for _ in values)
            where = f"WHERE event_type IN ({placeholders})"
            params = values
        with self.lock:
            row = self.conn.execute(
                f"SELECT max(exchange_ts_ms) FROM source_events {where}",
                params,
            ).fetchone()
        return int(row[0] or 0)

    def latest_source_event_ts_by_subtypes(self, subtypes: Iterable[str]) -> int:
        values = set(subtypes)
        if not values:
            return 0
        with self.lock:
            rows = self.conn.execute(
                "SELECT exchange_ts_ms, payload_json FROM source_events WHERE event_type = ?",
                ("fill",),
            ).fetchall()
        latest = 0
        for row in rows:
            try:
                event = json.loads(row["payload_json"])
            except (TypeError, json.JSONDecodeError):
                continue
            payload = event.get("payload") if isinstance(event, dict) else None
            if not isinstance(payload, dict):
                continue
            if payload.get("event_subtype") in values:
                latest = max(latest, int(row["exchange_ts_ms"] or 0))
        return latest

    def latest_safe_mode(self) -> dict[str, Any] | None:
        with self.lock:
            row = self.conn.execute(
                "SELECT * FROM safe_mode_transitions ORDER BY seq DESC LIMIT 1"
            ).fetchone()
        return None if row is None else dict(row)

    def latest_desired_positions(self, mode: Mode) -> dict[str, Position] | None:
        with self.lock:
            row = self.conn.execute(
                """
                SELECT seq, payload_json FROM desired_states
                WHERE mode = ?
                ORDER BY seq DESC LIMIT 1
                """,
                (mode.value,),
            ).fetchone()
        if row is None:
            return None
        try:
            payload = json.loads(row["payload_json"])
        except json.JSONDecodeError as exc:
            raise JournalIntegrityError(
                f"desired state seq {row['seq']} payload is not valid JSON"
            ) from exc
        if not isinstance(payload, dict):
            raise JournalIntegrityError(f"desired state seq {row['seq']} payload is not an object")
        if "positions" not in payload or not isinstance(payload["positions"], dict):
            raise JournalIntegrityError(
                f"desired state seq {row['seq']} positions payload is malformed"
            )
        raw_positions = payload["positions"]
        positions: dict[str, Position] = {}
        for coin, item in raw_positions.items():
            if not isinstance(item, dict):
                raise JournalIntegrityError(
                    f"desired state seq {row['seq']} position {coin} is malformed"
                )
            try:
                symbol = str(item.get("coin") or coin).upper()
                size = parse_decimal(item.get("size"))
                if size == 0:
                    continue
                entry_px = item.get("entry_px")
                leverage = item.get("leverage")
                positions[symbol] = Position(
                    coin=symbol,
                    size=size,
                    entry_px=parse_decimal(entry_px) if entry_px not in {None, ""} else None,
                    leverage=int(leverage) if leverage not in {None, ""} else None,
                    updated_ms=int(item.get("updated_ms") or 0),
                )
            except Exception as exc:
                raise JournalIntegrityError(
                    f"desired state seq {row['seq']} position {coin} cannot be rebuilt: {exc}"
                ) from exc
        return positions

    def rebuild_runtime_state(self, mode: Mode | None = None) -> dict[str, Any]:
        return {
            "source_event_count": self.count("source_events"),
            "desired_state_count": self.desired_state_count(mode),
            "pending_intents": self.pending_intents(mode),
            "latest_safe_mode": self.latest_safe_mode(),
            "latest_source_events": self.recent("source_events", 10),
        }

    def desired_state_count(self, mode: Mode | None = None) -> int:
        if mode is None:
            return self.count("desired_states")
        with self.lock:
            row = self.conn.execute(
                "SELECT count(*) FROM desired_states WHERE mode = ?",
                (mode.value,),
            ).fetchone()
        return int(row[0])

    def recent_intents(self, mode: Mode | None = None, limit: int = 50) -> list[dict[str, Any]]:
        if mode is None:
            return self.recent("follower_intents", limit)
        with self.lock:
            rows = self.conn.execute(
                """
                SELECT * FROM follower_intents
                WHERE mode = ?
                ORDER BY seq DESC LIMIT ?
                """,
                (mode.value, limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def intent_by_cloid(self, cloid: str) -> dict[str, Any] | None:
        with self.lock:
            row = self.conn.execute(
                "SELECT * FROM follower_intents WHERE cloid = ? ORDER BY seq DESC LIMIT 1",
                (cloid,),
            ).fetchone()
        return None if row is None else dict(row)

    def execution_reports_for_cloid(self, cloid: str) -> list[dict[str, Any]]:
        with self.lock:
            rows = self.conn.execute(
                "SELECT * FROM execution_reports WHERE cloid = ? ORDER BY seq DESC",
                (cloid,),
            ).fetchall()
        return [dict(row) for row in rows]

    def has_execution_report_for_cloid(self, cloid: str) -> bool:
        with self.lock:
            row = self.conn.execute(
                "SELECT 1 FROM execution_reports WHERE cloid = ? LIMIT 1",
                (cloid,),
            ).fetchone()
        return row is not None

    def recent_counted_exchange_action_stats(self, since_ms: int) -> dict[str, int]:
        with self.lock:
            row = self.conn.execute(
                """
                SELECT count(*) AS count, min(created_ms) AS oldest_ms
                FROM execution_reports
                WHERE created_ms >= ?
                  AND exchange_status NOT LIKE 'blocked:%'
                  AND exchange_status NOT LIKE 'settled:%'
                  AND exchange_status NOT LIKE 'paper_%'
                  AND exchange_status != 'skipped'
                  AND intent_id NOT LIKE 'auth-probe:%'
                  AND intent_id NOT LIKE 'cancel:%'
                  AND intent_id NOT LIKE 'dead-man-clear:%'
                """,
                (since_ms,),
            ).fetchone()
        return {
            "count": int(row["count"] or 0),
            "oldest_ms": int(row["oldest_ms"] or 0),
        }

    def latest_successful_auth_probe(
        self,
        *,
        mode: Mode,
        account: str,
        since_ms: int,
    ) -> dict[str, Any] | None:
        intent_id = f"auth-probe:{mode.value}:{account.lower()}"
        with self.lock:
            row = self.conn.execute(
                """
                SELECT *
                FROM execution_reports
                WHERE intent_id = ?
                  AND status = 'acked'
                  AND exchange_status = 'auth_probe_ok'
                  AND created_ms >= ?
                ORDER BY seq DESC
                LIMIT 1
                """,
                (intent_id, since_ms),
            ).fetchone()
        return None if row is None else dict(row)

    def consecutive_exchange_failure_stats(self, limit: int = 100) -> dict[str, int]:
        with self.lock:
            rows = self.conn.execute(
                """
                SELECT intent_id, status, created_ms
                FROM execution_reports
                WHERE exchange_status NOT LIKE 'blocked:%'
                  AND exchange_status NOT LIKE 'settled:%'
                  AND exchange_status NOT LIKE 'paper_%'
                  AND exchange_status != 'skipped'
                  AND intent_id NOT LIKE 'auth-probe:%'
                ORDER BY seq DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        failures = 0
        latest_failure_ms = 0
        for row in rows:
            status = str(row["status"])
            intent_id = str(row["intent_id"] or "")
            if status == "rejected":
                failures += 1
                if latest_failure_ms == 0:
                    latest_failure_ms = int(row["created_ms"] or 0)
                continue
            if intent_id.startswith("dead-man-"):
                continue
            if status in {"filled", "acked", "canceled"}:
                break
            break
        return {"consecutive_failures": failures, "latest_failure_ms": latest_failure_ms}

    def pending_intents(self, mode: Mode | None = None) -> list[dict[str, Any]]:
        placeholders = ",".join("?" for _ in PENDING_INTENT_STATUSES)
        terminal_placeholders = ",".join("?" for _ in TERMINAL_REPORT_STATUSES)
        mode_filter = "AND mode = ?" if mode is not None else ""
        params: list[Any] = [*PENDING_INTENT_STATUSES]
        if mode is not None:
            params.append(mode.value)
        params.extend(TERMINAL_REPORT_STATUSES)
        with self.lock:
            rows = self.conn.execute(
                f"""
                SELECT * FROM follower_intents
                WHERE status IN ({placeholders})
                  {mode_filter}
                  AND NOT EXISTS (
                    SELECT 1 FROM execution_reports
                    WHERE execution_reports.cloid = follower_intents.cloid
                      AND execution_reports.status IN ({terminal_placeholders})
                  )
                ORDER BY seq
                """,
                tuple(params),
            ).fetchall()
        return [dict(row) for row in rows]

    def pending_intent_count(self, mode: Mode | None = None) -> int:
        placeholders = ",".join("?" for _ in PENDING_INTENT_STATUSES)
        terminal_placeholders = ",".join("?" for _ in TERMINAL_REPORT_STATUSES)
        mode_filter = "AND mode = ?" if mode is not None else ""
        params: list[Any] = [*PENDING_INTENT_STATUSES]
        if mode is not None:
            params.append(mode.value)
        params.extend(TERMINAL_REPORT_STATUSES)
        with self.lock:
            row = self.conn.execute(
                f"""
                SELECT count(*) FROM follower_intents
                WHERE status IN ({placeholders})
                  {mode_filter}
                  AND NOT EXISTS (
                    SELECT 1 FROM execution_reports
                    WHERE execution_reports.cloid = follower_intents.cloid
                      AND execution_reports.status IN ({terminal_placeholders})
                  )
                """,
                tuple(params),
            ).fetchone()
        return int(row[0])

    def sensitive_value_findings(self) -> list[dict[str, Any]]:
        findings: list[dict[str, Any]] = []
        for table in (
            "source_events",
            "desired_states",
            "follower_intents",
            "execution_reports",
            "reconcile_snapshots",
            "safe_mode_transitions",
            "config_revisions",
        ):
            with self.lock:
                rows = self.conn.execute(
                    f"SELECT seq, payload_json FROM {table} WHERE payload_json IS NOT NULL"
                ).fetchall()
            for row in rows:
                try:
                    payload = json.loads(row["payload_json"])
                except json.JSONDecodeError:
                    findings.append({"table": table, "seq": row["seq"], "path": "payload_json"})
                    continue
                findings.extend(
                    {
                        "table": table,
                        "seq": row["seq"],
                        "path": path,
                    }
                    for path in _find_unredacted_sensitive_values(payload)
                )
        return findings

    def find_text_occurrences(self, values: Iterable[str]) -> list[dict[str, Any]]:
        needles = [value for value in values if value]
        if not needles:
            return []
        findings: list[dict[str, Any]] = []
        searchable_columns = {
            "source_events": ("payload_json",),
            "desired_states": ("payload_json",),
            "follower_intents": ("payload_json", "cloid", "source_event_key"),
            "execution_reports": ("payload_json", "cloid", "exchange_status"),
            "reconcile_snapshots": ("payload_json", "account"),
            "safe_mode_transitions": ("payload_json", "detail"),
            "config_revisions": ("payload_json", "revision_id"),
        }
        for table, columns in searchable_columns.items():
            with self.lock:
                rows = self.conn.execute(f"SELECT * FROM {table}").fetchall()
            for row in rows:
                row_dict = dict(row)
                for column in columns:
                    haystack = str(row_dict.get(column) or "")
                    if any(needle in haystack for needle in needles):
                        findings.append({"table": table, "seq": row_dict["seq"], "column": column})
        return findings

    def acquire_runtime_lease(
        self,
        *,
        name: str,
        owner: str,
        ttl_ms: int,
        observed_ms: int | None = None,
    ) -> bool:
        if ttl_ms <= 0:
            raise ValueError("ttl_ms must be positive")
        observed = observed_ms or now_ms()
        expires = observed + ttl_ms
        with self.lock:
            with self.conn:
                row = self.conn.execute(
                    "SELECT owner, expires_ms FROM runtime_leases WHERE name = ?",
                    (name,),
                ).fetchone()
                if row is not None and row["owner"] != owner and int(row["expires_ms"]) > observed:
                    return False
                self.conn.execute(
                    """
                    INSERT INTO runtime_leases(name, owner, expires_ms, updated_ms)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(name) DO UPDATE SET
                      owner = excluded.owner,
                      expires_ms = excluded.expires_ms,
                      updated_ms = excluded.updated_ms
                    """,
                    (name, owner, expires, observed),
                )
        return True

    def release_runtime_lease(self, *, name: str, owner: str) -> bool:
        with self.lock:
            with self.conn:
                cur = self.conn.execute(
                    "DELETE FROM runtime_leases WHERE name = ? AND owner = ?",
                    (name, owner),
                )
        return cur.rowcount > 0

    def runtime_lease(self, name: str) -> dict[str, Any] | None:
        with self.lock:
            row = self.conn.execute(
                "SELECT * FROM runtime_leases WHERE name = ?",
                (name,),
            ).fetchone()
        return None if row is None else dict(row)


def _find_unredacted_sensitive_values(value: Any, path: str = "$") -> list[str]:
    findings: list[str] = []
    if isinstance(value, dict):
        for key, item in value.items():
            child_path = f"{path}.{key}"
            if is_sensitive_key(str(key)):
                if item not in {"", None, "<redacted>"}:
                    findings.append(child_path)
            else:
                findings.extend(_find_unredacted_sensitive_values(item, child_path))
    elif isinstance(value, list):
        for idx, item in enumerate(value):
            findings.extend(_find_unredacted_sensitive_values(item, f"{path}[{idx}]"))
    return findings
