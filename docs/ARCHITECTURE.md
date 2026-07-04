# Architecture

This repo is a standalone Hyperliquid copy-trader for source wallet
`0xcf7c4feb434751146a48b895e96caeb15838f92c`.

The system copies target exposure as deterministic best effort. It does not attempt perfect
fill-by-fill replication.

Preflight owns static fail-closed validation: malformed environment values, address formats, API
key shape/loadability, signer/source/vault collisions, vault action-target alignment, risk caps,
slippage bounds, GUI bind/token safety, runtime lease settings, and exchange-mode gates are checked
before testnet or live actions can proceed.

## Components

- Config and preflight: `hyperliquid_copytrader.config`, `hyperliquid_copytrader.preflight`.
- Source observer: `hyperliquid_copytrader.observer`.
- Copy engine: `hyperliquid_copytrader.copy_engine`.
- Execution adapter: `hyperliquid_copytrader.exchange.hyperliquid`.
- Final execution guard: `hyperliquid_copytrader.guard`.
- Runtime limiter and circuit breaker: `hyperliquid_copytrader.runtime`.
- Consistency shield and safe mode: `hyperliquid_copytrader.safety`.
- SQLite WAL journals: `hyperliquid_copytrader.persistence`.
- Paper simulator: `hyperliquid_copytrader.paper`.
- Service orchestration: `hyperliquid_copytrader.service`.
- CLI: `hyperliquid_copytrader.cli`.
- Local GUI: `hyperliquid_copytrader.web.app`.
- Readiness and metrics: `hyperliquid_copytrader.ops`.

## Data Flow

1. Observer records source websocket events and REST reconciliation snapshots as append-only
   `SourceEvent` rows. Websocket events pass through duplicate/out-of-order checks before journal
   insert. Supported websocket messages are classified into fill, order-update, cancel,
   liquidation, leverage/capacity, funding, non-funding ledger, TWAP slice-fill,
   TWAP history/state, position-snapshot, open-order-snapshot, account-notification, web-data,
   spot-state, and all-dex clearinghouse subtypes with extracted symbols, order IDs, cloids,
   statuses, TWAP IDs, leverage settings, available trade size, ledger types, dex names, counts,
   and timestamp provenance. Fill, ledger, funding, TWAP-history, and order lifecycle messages must
   carry exchange timestamps; official snapshot/account-state messages that do not include one use
   the local observed timestamp and are marked `timestamp_source=observed`. Snapshot-only account
   and telemetry channels such as `webData3`, `openOrders`, and `clearinghouseState` also use
   observed time when nested fields like `serverTime` or order creation timestamps are not the
   snapshot push timestamp. Malformed JSON frames, non-object websocket messages, unknown websocket
   channels, unsupported shapes, timestampless required-timestamp messages, explicit source-user
   mismatches, unexpected subscription responses, heartbeat timeouts, and disconnects trip safe
   mode before the event is trusted. The exact Hyperliquid SDK connection banner is treated as a
   benign control frame and skipped before JSON parsing. Out-of-order checks keep separate cursors
   per source stream and timestamp source so a fresh telemetry snapshot cannot make a later-arriving
   exchange-timestamped fill, funding, TWAP, ledger, or order update look stale.
   `orderUpdates` event time is taken only from `statusTimestamp`, and `userTwapHistory` lifecycle
   time is taken only from the history row `time`; nested order/TWAP state creation timestamps are
   not accepted as event times. Events rejected by the consistency shield are not journaled and are
   not delivered to follow-source reaction callbacks.
   In `follow-source` mode, inserted actionable websocket events are only triggers: they enqueue a
   single-worker `run_once` validation through REST reconcile, planning, guard, and execution.
   Duplicate, telemetry-only, or non-exposure events do not trigger a copy cycle. Per-asset
   `activeAssetData` subscriptions are bounded to configured allowed symbols and do trigger
   validation because source leverage/capacity can change admissibility. Terminal TWAP history
   statuses (`finished`, `terminated`, `error`) also trigger validation as a fallback for delayed
   or missed TWAP slice-fill events; `activated` remains passive. Filled `orderUpdates`, including
   mixed batches with at least one `filled` status, remain order-lifecycle events in the journal
   but also trigger validation as a fallback if the fill stream lags. Rejected and triggered
   `orderUpdates` also trigger validation so source order-truth changes are reconciled instead of
   being treated as passive telemetry. Documented `accountClassTransfer` ledger updates also trigger
   validation because source perp margin availability can change without a fill. The worker drains any
   immediately queued actionable burst into one validation batch
   because `run_once` reconciles current source/follower truth; the journal still keeps each source
   event and the reaction payload reports the covered event keys. Reaction queue overflow trips
   `missed_event_gap` because the process can no longer prove every source move was handled; the
   overflowed source event is also emitted as a failed reaction with `failure_reason=queue_overflow`
   so operators can see the exact dropped trigger. If a reaction worker raises while validating a
   batch, safe mode trips `ambiguous_exchange_response` and the failed reaction includes
   `failure_reason=reaction_exception`, covered event keys, subtypes, event age, and safe-mode
   state.
   Startup and disconnect recovery use `userFillsByTime` plus `userTwapSliceFillsByTime` backfill
   with independent overlap from the latest journaled ordinary fill and TWAP slice fill. On
   clean inserted recovery events, follow mode runs one normal `run_once` validation before
   subscribing or continuing after auto-resume. REST backfill rows do not advance the live
   websocket ordering cursor, because overlap recovery can legitimately insert older missing fills
   before current-truth validation. Malformed startup backfill responses or rows trip
   `missed_event_gap` and stop websocket subscription before any stream events are trusted. On
   disconnect, follow mode reconciles source state
   through REST and then reconnects with bounded exponential backoff. Backfill pagination is
   bounded; reaching the page cap or a full non-advancing page trips `missed_event_gap` because
   source-fill completeness is unproven.
2. REST reconciliation reads `clearinghouseState`, `openOrders`, and `allMids`. Open-order sides
   are normalized from Hyperliquid `B`/`A` literals to `buy`/`sell` before comparing against
   journaled follower intents.
3. Copy engine converts source positions into follower desired positions using the configured
   multiplier/offline equity-ratio override, allowlist, per-symbol notional cap, portfolio gross exposure cap,
   leverage cap, min size, and slippage.
4. Plans with blockers, active safe mode, kill-switch/cycle-guard failures, rapid-flip blockers,
   missing metadata, or missing mid prices needed for follower deltas do not become the latest
   desired-state baseline. The run result can still return computed desired state and intents for
   diagnosis, but exchange-mode reconcile continues to compare follower truth against the last
   unblocked baseline.
5. Follower intents receive deterministic 128-bit cloids.
6. Shadow mode journals intents only.
7. The final execution guard checks kill switch, idempotency, allowlist, metadata, per-symbol and
   portfolio notional caps, reduce-only correctness, slippage bounds, pending-intent limits, and
   per-cycle intent counts.
8. Runtime protection checks local and journal-backed exchange action rate plus circuit-breaker
   state.
9. Paper mode applies intents to the deterministic `PaperAccount`.
10. Testnet/live modes call the official Hyperliquid Python SDK only after preflight, guard,
    rate-limit, and circuit-breaker gates pass. If source leverage is known and a risk-increasing
    open needs a different follower leverage setting, the service sends a journaled SDK
   `update_leverage` action immediately before that open. A rejected or slow leverage update blocks
   the order. Ambiguous leverage responses are rejected unless they explicitly report
   `updateLeverage` success.
11. Execution reports and reconcile snapshots are journaled.
12. Any unresolved mismatch trips safe mode and blocks new risk.
13. Pending exchange cloids can be settled by querying order status; only terminal exchange truth
    closes a pending intent.

Only terminal filled reports update same-cycle projected follower exposure. ACK/open/no-fill
responses are non-terminal and trip safe mode before any later exchange intent can add risk.
Partial action responses are classified from returned fill size; if filled size is below requested
size, the report is left pending and `partial_fill` explains the mismatch.
If reported filled size is greater than requested size, the report is also left pending and
`ambiguous_exchange_response` requires follower reconcile before any projection is trusted.
The exchange adapter parses action responses from structured Hyperliquid `response.type` and
`data.statuses` fields: order `resting` remains non-terminal, order `filled` is terminal only when
fill size evidence is sufficient, per-item errors are rejected, and cancel `success` is terminal
`canceled`. Free-text mentions of `filled` or `canceled` are not terminal evidence; malformed
responses with terminal-looking prose stay ambiguous until REST settlement/reconcile proves truth.
Top-level exchange error statuses such as `err`, `error`, `failed`, or `rejected` are terminal
rejects and are routed through the exchange-error shield.

The planner does not invent leverage when the source snapshot omits it. Source-reported leverage is
copied only when it is positive and within both `HLCT_MAX_LEVERAGE` and the exchange metadata max
for the symbol.

Sizing uses fresh source and follower `accountValue` snapshots when they are available. The
effective scale is `HLCT_FIXED_MULTIPLIER * min(followerAccountValue / sourceAccountValue,
HLCT_MAX_BALANCE_SCALE)`. `HLCT_EQUITY_RATIO` remains available as an explicit override and
preflight warns because it disables automatic accountValue scaling. Entry orders use
`HLCT_SLIPPAGE_BPS`; reduce-only close orders use the wider `HLCT_CLOSE_SLIPPAGE_BPS`.
The execution guard does not apply the entry slippage bound to reduce-only closes; it verifies that
the projected exposure shrinks, preventing close attempts from being blocked by entry-drift rules.

Source and follower reconciliation snapshots carry observation timestamps. The service compares
those timestamps with `HLCT_STALE_SOURCE_MS` and `HLCT_STALE_FOLLOWER_MS` before planning; stale
snapshots trip safe mode and do not create desired states, follower intents, or execution reports.
REST source snapshots remain append-only and keep unique observed event keys, but each snapshot also
stores timestamp-free `state_key`, `planning_exposure_key`, and `planning_key` fingerprints.
`state_key` covers positions and open orders for audit comparisons. `planning_exposure_key` covers
the source exposure used by the planner. `planning_key` is the current exposure epoch: it is reused
while consecutive REST snapshots report the same exposure, but changes after the source leaves that
exposure and later returns. Desired-state IDs and follower cloids use `planning_key`, so repeated
identical REST reconciles do not create fresh action identities solely because the poll timestamp
changed, while legitimate re-entry cycles still get fresh cloids.

## SQLite Journals

SQLite uses WAL mode and append-only tables:

- `source_events`
- `desired_states`
- `follower_intents`
- `execution_reports`
- `reconcile_snapshots`
- `safe_mode_transitions`
- `config_revisions`

Runtime state is rebuilt from the DB plus fresh exchange truth. If local DB state and exchange
truth disagree, exchange truth wins but new risk is paused until reconcile explains the mismatch.
Malformed desired-state journal baselines are not treated as empty state: rebuild failures trip
`startup_reconcile`, block new planning, and require operator/database review.

For exchange modes, the latest journaled desired state is the expected follower baseline. A fresh
follower reconcile must match that baseline and any known pending cloids before new exchange risk is
allowed. Existing follower positions without a desired-state baseline, unexpected position sizes,
reported leverage drift from the desired baseline, unknown cloids, or uncloided open orders trip
`manual_intervention`. A known pending cloid is not accepted by identity alone: when the journal has
the pending intent details, the exchange open order must also match coin, side, size, price, and
reduce-only flag.
Pending-intent restart guards, settlement, resume, manual reconcile, and dashboard counts are scoped
to the active mode. Shadow-mode intended deltas remain in the append-only journal for diagnosis but
do not block a later testnet/live run as unresolved exchange orders. The dashboard's runtime state
and recent intent table are also active-mode scoped; raw journal table counts remain available via
`verify` and direct DB inspection.

Journal serialization redacts sensitive keys such as private keys, tokens, passwords, seeds, and
secrets before storage. Config revision IDs are derived from redacted config snapshots, not raw
secret material. The `verify` command scans persisted JSON for unredacted sensitive-key values and
for currently configured secret values.
Safe-mode transition IDs include a collision-resistant nonce so repeated identical blockers in the
same millisecond remain append-only audit rows instead of collapsing into one row.

`runtime_leases` stores short-lived DB leases used by exchange-mode operations. The lease name is
account-wide for a mode, source wallet, and follower account, so run, settlement, and smoke actions
cannot overlap. A second process that cannot acquire the lease trips `concurrent_instance` safe
mode and sends no exchange action.

The action rate limiter also reads recent `execution_reports` so process restarts do not reset the
per-minute exchange-action backstop. Locally blocked reports, settlement read-backs, paper reports,
and cancel reports are excluded from that counted-action window.

The circuit breaker is seeded from recent actual exchange reports on startup. Consecutive rejected
outcomes before the latest filled/acked/canceled outcome restore the in-memory failure count and can
reopen the breaker for the configured cooldown.

Signed exchange actions also carry an SDK `expires_after` deadline. The service sets a fresh
absolute deadline immediately before auth probes, orders, cancels, and leverage updates, restores
the SDK client afterward, and journals the deadline in the execution report payload. Static
preflight requires the deadline window to be positive and no longer than the local exchange-action
timeout.

Exchange order placement is also guarded by a scheduled-cancel dead man. Before an exchange order
intent or the testnet-smoke GTC order is placed, the service schedules cancel-all for
`HLCT_DEAD_MAN_CANCEL_MS` in the future. Clean filled order reports and smoke cancel plus follower
reconcile clear it; ambiguous acknowledgements, partial/over fills, timeouts, placement failures,
and reconcile failures leave it armed. Successful dead-man heartbeat reports are journaled but do
not reset prior order/cancel failures in the restart-seeded circuit breaker.
If testnet rejects `scheduleCancel` because the account has not met the exchange volume threshold,
the report is journaled and placement/cancel can continue. Testnet startup auto-clears only that
specific volume-gate safe-mode row so the automated canary can proceed; live still fails closed on
that rejection.

## Exchange Adapter

The real adapter delegates signed actions to the official SDK. This avoids hand-rolled signing,
nonce, msgpack ordering, and trailing-zero bugs called out in official docs.

Static exchange preflight derives the signer address from the configured private key. It blocks a
signer that is the observed source wallet, blocks a signer that is the configured vault/subaccount
action address, and warns when the signer is the follower main wallet instead of an approved API
wallet. If `HLCT_VAULT_ADDRESS` is set, it must equal `HLCT_FOLLOWER_ACCOUNT_ADDRESS` so SDK
actions and `/info` reconciliation refer to the same account.

Runtime exchange account preflight also proves that `/info` can read the configured follower as a
real trading account before any order path runs. The `clearinghouseState` response must include an
`assetPositions` list, a parseable positive margin account value, `openOrders` must be list-shaped,
`userRateLimit` diagnostics must be reachable, and `userRole` must be compatible with the configured
action target. Empty account-state objects are treated as a likely API-wallet-address or
wrong-account query and block exchange modes. `agent` and `missing` roles block outright. `vault`
and `subAccount` roles require `HLCT_VAULT_ADDRESS` to be set to the follower account, while a
normal `user` role blocks if a vault address is configured. It also checks `userAbstraction` and
`userDexAbstraction`: unified account, portfolio margin, enabled DEX abstraction, unknown response
shapes, and query failures block exchange modes because this copytrader's risk math is based on
standard perp account semantics.
After those read-only checks pass, exchange-mode preflight runs a signed SDK `noop` auth probe
unless a recent successful `auth_probe_ok` report exists within `HLCT_AUTH_PROBE_INTERVAL_MS`.
The probe is lease-protected, timeout-checked, and journaled as an execution report. It proves the
configured signer can authenticate for the configured action target without placing market risk.
Auth-probe reports are excluded from trading-action burst and circuit-breaker statistics so a
successful credential check cannot mask prior order/cancel failures.

The adapter supports:

- account preflight,
- signed auth probe,
- deterministic cloid order placement,
- GTC place/cancel testnet smoke,
- cancel by cloid,
- order status lookup,
- follower open-order and position reconcile.

## Safe Mode

Safe mode is a state journal, not just an in-memory flag. It is tripped by:

- operator kill-switch file,
- startup reconcile mismatch,
- duplicate/out-of-order/missed events where dedupe or backfill cannot prove state,
- websocket disconnect or REST lag,
- restart with pending intents,
- partial fills, cancel rejects, order timeouts,
- source rapid flips,
- unsupported symbols,
- rate-limit, precision, margin, and clock/nonce errors,
- stale source or follower data,
- manual exchange-side intervention.
- duplicate cloid/intents with incompatible evidence.
- local rate-limit burst protection,
- circuit breaker after repeated exchange failures,
- exchange actions whose observed latency exceeds the configured timeout.
- concurrent CLI/GUI/service instances sharing the same DB and follower account.

Pending-intent settlement is conservative: `filled`, documented cancel variants, and documented
reject variants append terminal execution reports and trigger follower reconcile, but only `filled`
is considered a successful terminal outcome. Canceled variants such as `scheduledCancel`,
`siblingFilledCanceled`, and `liquidatedCanceled` are treated as terminal cancels. Reject variants
such as `iocCancelRejected` remain rejects even when their name contains `Cancel`. Settled
`rejected` reports are classified through the exchange-error shield, and settled `canceled`
open/reduce/close intents trip `restart_mid_fill` until operator review confirms follower truth.
`open` stays pending. Unknown/missing status leaves safe mode active and requires operator review.

Testnet smoke is also lease-protected and runtime-instrumented. Placement consumes local action
rate budget and obeys circuit breaker state. Cancel is still attempted after a successful placement
as a risk-reducing action, while latency and rejection outcomes are journaled and can trip safe mode.

For exchange modes, a same-cycle close-and-reopen on one symbol is blocked. The system must
prove the close through exchange truth before opening the opposite side.

## GUI

The GUI is local-only by default. It exposes status, source/follower identity, risk preview,
pending intents, recent source events, execution reports, reconcile snapshots/open orders,
safe-mode reason, structured incident guidance, pause/resume, run-once, manual reconcile, and
testnet smoke controls. It also exposes read-only `/api/status`, `/api/readiness`, and `/metrics`
surfaces for dashboards and Prometheus-compatible scraping. These read-only surfaces are derived
from local dashboard state and do not run exchange preflight, signed auth probes, order placement,
or cancels. The rendered page loads recent tables once, while browser background status refreshes
use `/api/status?include_recent=false`; readiness and metrics also use lightweight dashboard
snapshots without recent journal tables. GUI/metrics security status uses a short TTL cache for the
expensive full-journal secret scan. `verify` remains the exact uncached audit path. Incident
guidance is exhaustive over
`SafeModeReason` values and reports severity, whether new risk is blocked, the required operator
action, and the gate that must pass before resume.

The 7D profit leaderboard is intentionally outside the copy loop. `/api/leaderboard` fetches the
public Hyperliquid stats-data leaderboard, normalizes active rows with positive weekly volume at or
above `HLCT_LEADERBOARD_MIN_VOLUME_USD`, sorts by weekly ROI percentage, and caches the trimmed top
20 for the GUI. If the upstream analytics source is slow, unavailable, or already refreshing, the
endpoint returns cached rows, a stale snapshot, or a lightweight `refreshing`/error payload without
touching source observation, planning, exchange leases, or order execution.

Source websocket heartbeat configuration is surfaced through `/api/status`, the local dashboard,
and `/metrics` as second-based Prometheus gauges. These are read-only reflections of preflighted
configuration and do not run source observation or exchange actions.

In exchange modes, resume is not a blind safe-mode clear. It acquires the account-wide lease, runs
preflight, requires zero pending intents, requires the kill switch to be absent, reconciles follower
truth, and clears only when freshness and manual-intervention checks pass. Manual reconcile follows
the same clearance gate: it may journal follower truth while blocked, but it does not clear safe mode
until preflight passes and the kill switch is absent.

State-changing GUI controls enforce same-origin checks. If `HLCT_GUI_TOKEN` is configured, POST
controls must also include the operator token. Preflight rejects non-loopback GUI binds without a
token. Authorized control exceptions are converted into safe-mode transitions and redirected back to
the dashboard so the operator sees the blocker instead of a raw server error.

The readiness snapshot intentionally does not mark `live` mode as production-ready. Live remains
blocked at the operational-readiness layer until canary, monitoring, alerting, deployment, and
security review are complete. Testnet readiness is derived from local dashboard gates; the automated
canary script performs the active signed preflight and smoke placement/cancel checks.
