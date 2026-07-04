# Runbook

## Install

```powershell
python -m venv .venv
. .\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
Copy-Item .env.example .env
```

Edit `.env` before running exchange modes.

## Environment Variables

Malformed numeric, boolean, or mode environment values are collected as preflight blockers. A bad
env value stops the run before source observation, desired-state creation, or exchange activity.

- `HLCT_SOURCE_WALLET`: source account to observe. Defaults to the requested wallet.
- `HLCT_MODE`: `shadow`, `paper`, `testnet`, or `live`.
- `HLCT_DB_PATH`: SQLite journal path.
- `HLCT_ALLOWED_SYMBOLS`: comma-separated copy allowlist.
- `HLCT_FIXED_MULTIPLIER`: multiplier applied after automatic follower/source accountValue sizing.
- `HLCT_BALANCE_SIZING_ENABLE`: when true, copy size is scaled by fresh follower accountValue
  divided by source accountValue before `HLCT_FIXED_MULTIPLIER`.
- `HLCT_MAX_BALANCE_SCALE`: cap on the automatic follower/source accountValue ratio.
- `HLCT_EQUITY_RATIO`: explicit scale override. When set, it disables automatic accountValue
  sizing and preflight emits a warning.
- `HLCT_MAX_NOTIONAL_USD`: nonzero per-symbol/order risk cap.
- `HLCT_MAX_GROSS_EXPOSURE_USD`: nonzero portfolio gross exposure cap across projected positions.
- `HLCT_MAX_LEVERAGE`: maximum copied source-reported leverage. If the source snapshot omits
  leverage, the planner does not invent one.
- `HLCT_MIN_ORDER_SIZE`: minimum base size.
- `HLCT_SLIPPAGE_BPS`: entry IOC drift padding. Default `20` is 0.2%.
- `HLCT_CLOSE_SLIPPAGE_BPS`: reduce-only close IOC padding. Default `9500` is panic-close
  tolerance; the local guard validates that the order reduces exposure instead of applying the
  normal entry-drift bound to closes.
- `HLCT_STALE_SOURCE_MS`: source data freshness limit.
- `HLCT_STALE_FOLLOWER_MS`: follower data freshness limit.
- `HLCT_RAPID_FLIP_MS`: rapid-flip pause window.
- `HLCT_KILL_SWITCH_PATH`: local file that blocks all non-shadow execution when present.
- `HLCT_MAX_NEW_INTENTS_PER_CYCLE`: max non-NOOP intents allowed in one loop.
- `HLCT_MAX_OPEN_INTENTS`: max unresolved pending/sent/acked intents before restart guard pauses.
- `HLCT_MAX_EXCHANGE_ACTIONS_PER_MINUTE`: local exchange action burst limiter.
- `HLCT_CIRCUIT_BREAKER_FAILURE_THRESHOLD`: consecutive failures before pausing.
- `HLCT_CIRCUIT_BREAKER_COOLDOWN_MS`: minimum circuit-breaker cooldown.
- `HLCT_EXCHANGE_ACTION_TIMEOUT_S`: maximum acceptable exchange action latency.
- `HLCT_EXCHANGE_EXPIRES_AFTER_MS`: signed exchange-action deadline window; must not exceed
  `HLCT_EXCHANGE_ACTION_TIMEOUT_S`.
- `HLCT_DEAD_MAN_CANCEL_MS`: future `scheduleCancel` deadline armed before exchange order
  placement; must be at least 6000ms in exchange modes.
- `HLCT_CONNECTION_SIREN_AFTER_MS`: dashboard siren threshold for latest source event age.
- `HLCT_AUTH_PROBE_INTERVAL_MS`: minimum interval between signed no-op auth probes.
- `HLCT_INFO_TIMEOUT_S`: timeout for source and follower `/info` calls, including source
  reconcile/backfill and exchange-mode account checks.
- `HLCT_FOLLOWER_ACCOUNT_ADDRESS`: master/subaccount/vault address to query.
- `HLCT_API_WALLET_ADDRESS`: optional public API wallet address used to verify that the configured
  private key or key file derives to the intended signer.
- `HLCT_API_PRIVATE_KEY`: API wallet private key used only for signing; must be a `0x`-prefixed
  32-byte hex value in exchange modes.
- `HLCT_API_PRIVATE_KEY_FILE`: optional local file containing only the API wallet private key.
  `HLCT_API_PRIVATE_KEY` takes precedence if both are set.
- `HLCT_VAULT_ADDRESS`: optional vault/subaccount action address; must be a 42-character hex
  address when configured. If set, it must match `HLCT_FOLLOWER_ACCOUNT_ADDRESS` so signed actions
  and reconciliation target the same account.
- Testnet is selected with `HLCT_MODE=testnet` or `--mode testnet`; no separate enable flag is
  required.
- `HLCT_LIVE_ENABLE`: must be true for live.
- `HLCT_CONFIRM_MAINNET_LIVE`: second explicit mainnet live confirmation.
- `HLCT_HOST`, `HLCT_PORT`: local GUI bind address.
- `HLCT_GUI_TOKEN`: optional token required for GUI control POSTs; required for non-loopback host.
- `HLCT_RUNTIME_LEASE_TTL_MS`: SQLite lease TTL that blocks concurrent exchange actors.
- `HLCT_DASHBOARD_SECURITY_AUDIT_TTL_MS`: cache TTL for the expensive GUI/metrics journal
  secret scan. `verify` still runs an exact scan.
- `HLCT_SOURCE_REACTION_QUEUE_SIZE`: bounded queue for websocket-triggered copy validations.
  Overflow trips safe mode because events may have been missed.
- `HLCT_SOURCE_WEBSOCKET_IDLE_TIMEOUT_MS`: maximum time without any server message before sending
  Hyperliquid's application-level heartbeat ping. Keep it below 60000ms.
- `HLCT_SOURCE_WEBSOCKET_HEARTBEAT_TIMEOUT_MS`: maximum time to wait for any server response after
  heartbeat ping before treating the source stream as disconnected.
- `HLCT_SOURCE_WEBSOCKET_RECONNECT_ATTEMPTS`: bounded source websocket reconnect attempts after a
  disconnect. Each attempt is preceded by gap backfill and REST source reconciliation.
- `HLCT_SOURCE_WEBSOCKET_RECONNECT_BACKOFF_MS`: base reconnect backoff. Repeated retries use
  exponential backoff from this value.
- `HLCT_SOURCE_FILL_BACKFILL_LOOKBACK_MS`: startup fill/TWAP-slice backfill window when no prior
  source event exists for that stream.
- `HLCT_SOURCE_FILL_BACKFILL_OVERLAP_MS`: overlap before each latest journaled ordinary fill or
  TWAP slice fill timestamp when backfilling after a gap or restart.
- `HLCT_SOURCE_FILL_BACKFILL_MAX_PAGES`: maximum `userFillsByTime` or
  `userTwapSliceFillsByTime` pages to read before fail-closing with `missed_event_gap`.
- `HLCT_LEADERBOARD_ENABLE`: enables the read-only dashboard leaderboard.
- `HLCT_LEADERBOARD_URL`: public stats-data source for leaderboard rows.
- `HLCT_LEADERBOARD_CACHE_TTL_MS`: cache TTL for leaderboard responses.
- `HLCT_LEADERBOARD_TIMEOUT_S`: public leaderboard fetch timeout.
- `HLCT_LEADERBOARD_MIN_VOLUME_USD`: minimum 7D volume required for leaderboard rows. Rows with
  zero volume are always treated as inactive.
- `HLCT_LEADERBOARD_LIMIT`: maximum leaderboard rows returned to the GUI. It must be between 1 and
  20 so the dashboard remains a bounded top-20 panel.
- `HLCT_ADDRESS_ANALYTICS_ENABLE`: enables the read-only address analyzer panel and endpoint.
- `HLCT_ADDRESS_ANALYTICS_URL`: public Hyperliquid info base URL used by the analyzer.
- `HLCT_ADDRESS_ANALYTICS_CACHE_TTL_MS`: cache TTL for address analysis responses.
- `HLCT_ADDRESS_ANALYTICS_TIMEOUT_S`: HTTP timeout for public info calls made by the analyzer.
- `HLCT_ADDRESS_ANALYTICS_WINDOW_DAYS`: default lookback window for compacted fills and PnL stats.
- `HLCT_ADDRESS_ANALYTICS_MAX_PAGES`: maximum `userFillsByTime` pages fetched per analysis. It is
  capped at 30 to keep the GUI responsive and analytics bounded. The default is 12.
- `HLCT_SUBACCOUNT_ASSIGNMENTS_JSON`: optional JSON array of planned manual
  source-to-subaccount assignments shown in the GUI monitor. Example:
  `[{"slot":"btc-copy","subaccount":"0x...","source_wallet":"0x...","mode":"testnet","enabled":true}]`.
  These rows preload operator assignments; they do not enable multi-source execution by themselves.
  Use `scripts/validate_slot_plan.py` for the richer multi-slot shadow/replay plan schema.

## Preflight

```powershell
hl-copytrader preflight
hl-copytrader preflight --mode testnet
hl-copytrader preflight --mode live
hl-copytrader readiness
hl-copytrader verify
hl-copytrader settle-pending --mode testnet
```

Live should fail by default. Do not bypass preflight errors; fix the blocker before running. A
preflight blocker stops run cycles in every mode, including shadow and paper, so invalid config
cannot journal misleading desired states or paper fills.

Preflight rejects malformed exchange credentials, unusable private-key scalars, source-wallet
signer keys, vault/subaccount signer collisions, vault/query target mismatches, invalid GUI ports,
and unsafe slippage settings before any exchange-mode action can run. If the signer address equals
the follower main account, preflight warns because an approved API wallet is safer than running the
bot with the main wallet private key.

In testnet/live, account preflight also queries Hyperliquid `/info` for follower
`clearinghouseState`, `openOrders`, `userRateLimit`, `userRole`, `userAbstraction`, and
`userDexAbstraction`. The follower address must return a non-empty account-state object with an
`assetPositions` list and positive margin account value. An empty state usually means
`HLCT_FOLLOWER_ACCOUNT_ADDRESS` is an API wallet address or otherwise not the real
master/subaccount/vault trading account. `agent` and `missing` roles block. `vault` and
`subAccount` roles require `HLCT_VAULT_ADDRESS` to be set to the same address as the follower
account; a normal `user` role blocks if a vault address is configured. Unified account, portfolio
margin, enabled DEX abstraction, and unknown abstraction responses block exchange modes because
this system does not yet compute spot-aware account equity or liquidation risk.

After read-only account checks pass in testnet/live, preflight sends a signed Hyperliquid `noop`
through the SDK unless a recent successful `auth_probe_ok` execution report exists within
`HLCT_AUTH_PROBE_INTERVAL_MS`. This proves the API signer and vault/subaccount target are accepted
without placing an order. The probe is lease-protected, timeout-checked, and journaled. Auth-probe
reports are excluded from trading-action burst and circuit-breaker statistics so a successful
credential check cannot hide prior order/cancel failures.

All signed exchange actions set SDK `expires_after = now_ms + HLCT_EXCHANGE_EXPIRES_AFTER_MS`.
The service restores the previous SDK value after each call and journals the exact deadline in
execution reports. Preflight blocks if the window is longer than the local exchange-action timeout,
because a request that can execute after the local timeout is too stale for deterministic copy
trading. Hyperliquid documents that stale `expiresAfter` rejections consume extra address-based
rate limit, so repeated expiry failures are an incident signal, not a retry prompt.

Before any exchange order placement, the service arms Hyperliquid `scheduleCancel` for
`now_ms + HLCT_DEAD_MAN_CANCEL_MS`. Hyperliquid requires the scheduled time to be at least five
seconds in the future and limits actual triggers to ten per day, so preflight uses a 6000ms minimum
and operators should not set it aggressively low. Clean filled order responses and testnet-smoke
cancel plus successful follower reconcile clear the schedule. Ambiguous acknowledgements, partial
or over fills, placement failures, slow actions, and reconcile failures leave the schedule armed.

`verify` also runs a local DB security audit. A failed `security.passed` means a journal row may
contain unredacted sensitive material; stop the service, preserve the DB for investigation, rotate
affected keys, and start with a clean journal after export/redaction.

## Kill Switch

Create the configured kill-switch file to block execution:

```powershell
New-Item -ItemType File -Force data/KILL_SWITCH
```

The service will journal `operator_kill_switch`, skip non-shadow execution, and keep intended
deltas visible for diagnosis. Remove the file only after manual reconcile:

```powershell
Remove-Item data/KILL_SWITCH
hl-copytrader reconcile
hl-copytrader verify
```

## Shadow Mode

```powershell
hl-copytrader run --mode shadow --once
hl-copytrader observe-source --mode shadow --messages 10
hl-copytrader follow-source --mode shadow --messages 10
hl-copytrader backfill-source-fills --mode shadow
```

Shadow mode observes the source wallet through REST reconcile for one cycle and journals intended
follower deltas. It does not require credentials and does not send exchange actions.

`observe-source` connects to the source websocket and records non-heartbeat source events. Incoming
events use the same dedupe and out-of-order checks as the consistency shield; websocket disconnects
trip `websocket_disconnect` and require REST reconcile before trusting the stream again. Unknown
channels, unsupported data shapes, or nonempty fill/order messages without their official exchange
timestamps trip `missed_event_gap` and are not journaled as trusted source events. Empty
`orderUpdates` arrays and empty `userEvents.fills` arrays are observed-time no-ops. Official
snapshot/control payloads that do not include exchange timestamps are accepted with the local
observed timestamp and show `observed` in the dashboard source-event table.
Out-of-order events that fail the consistency shield are rejected before journal insert and before
`follow-source` reaction callbacks, so they cannot trigger a copy cycle from untrusted stream
ordering.
Malformed JSON frames and JSON values that are not objects also trip `missed_event_gap`; treat them
as untrusted source payloads, not routine disconnects.
Documented `subscriptionResponse` control messages are validated against the subscriptions sent by
this process. Unexpected or malformed subscription responses trip `missed_event_gap`; the exact
Hyperliquid SDK connection banner `Websocket connection established.` is ignored as a benign
control frame.

`follow-source` connects to the same source websocket but uses inserted actionable source events
as triggers for the normal `run_once` path. It does not trade directly from websocket payloads:
normal fills, TWAP slice fills, position snapshots, liquidations, cancels, and configured-symbol
`activeAssetData` leverage/capacity updates enqueue a serialized REST reconcile, planning, guard,
and execution cycle. Terminal TWAP history statuses (`finished`, `terminated`, `error`) also
enqueue validation as a fallback for delayed TWAP slice-fill events; `activated` TWAP history stays
passive until fills or terminal lifecycle events arrive. Filled `orderUpdates`, including mixed
order-update batches that contain at least one `filled` status, also enqueue validation as a
fallback for a delayed fill stream while remaining order-lifecycle rows in the journal. Rejected
and triggered `orderUpdates` also enqueue validation so source order-status truth is reconciled
promptly. Documented `accountClassTransfer` ledger updates also enqueue validation because a source
perp/spot account-class move can alter margin availability without a fill. Funding, other
non-liquidation ledger updates, active TWAP state snapshots, account notifications, web aggregate
state, spot balances, all-dex clearinghouse summaries, open-order snapshots, and duplicate
websocket events are journaled or deduped without triggering a copy cycle.
Zero-count source events are also journaled as no-ops and never trigger a copy cycle.
The reaction worker coalesces immediately queued actionable bursts into one current-truth
validation run; check `validation_runs`, `coalesced_reactions`, and `source_event_keys` in
`follow-source` output when diagnosing burst handling. If the reaction queue overflows, safe mode
records `missed_event_gap`, the dropped trigger is reported as a failed reaction with
`failure_reason=queue_overflow`, and REST reconcile is required before trusting the stream. Once
safe mode is active, new and already queued source-event reactions are reported as
`skipped_reactions` instead of starting another validation cycle. If the reaction worker raises
while validating a batch, the failed reaction uses `failure_reason=reaction_exception` and carries
the covered event keys, subtypes, event age, error, and safe-mode state.
When reading recent source events, `timestamp_source=observed` means the exchange did not include a
stream timestamp, or the only nested timestamp was account telemetry rather than the event push
time, so the local receive time was used. Out-of-order checks compare observed-time and
exchange-time source streams independently, so a local telemetry/account snapshot does not make a
delayed exchange-timestamped fill, funding, TWAP, ledger update, or order update unsafe by itself.
For nonempty lifecycle messages, the trusted event-time fields are strict: `orderUpdates` must have
`statusTimestamp`, and `userTwapHistory` must have history row `time`. Nested order creation
timestamps and TWAP state timestamps are not treated as lifecycle event times.

Before subscribing, `follow-source` runs REST `userFillsByTime` and `userTwapSliceFillsByTime`
backfills from each stream's latest journaled timestamp minus
`HLCT_SOURCE_FILL_BACKFILL_OVERLAP_MS`, or from `HLCT_SOURCE_FILL_BACKFILL_LOOKBACK_MS` when no
event exists for that stream. Backfilled REST rows are deduped and normalized, but they do not
advance the live websocket out-of-order cursor; an overlap window can legitimately discover an older
missing fill that must be journaled and followed by current-truth validation. If startup backfill
returns a malformed response or malformed fill row, `follow-source` trips `missed_event_gap`,
returns a structured `startup_backfill.error` payload, and does not subscribe to the websocket
because source-fill completeness is unproven. If the websocket disconnects, `follow-source` trips
`websocket_disconnect`, runs the same combined fill backfill, reconciles source state through REST,
and reconnects up to `HLCT_SOURCE_WEBSOCKET_RECONNECT_ATTEMPTS`. When a clean backfill inserts
missed events, `follow-source` runs one normal `run_once` validation before subscribing or before a
non-live reconnect continues after auto-resume. Before an actual reconnect attempt, non-live modes
auto-clear only a clean `websocket_disconnect` after backfill plus source reconciliation succeed.
If no server message arrives within `HLCT_SOURCE_WEBSOCKET_IDLE_TIMEOUT_MS`, the observer sends
`{ "method": "ping" }`; if no server message or `pong` arrives within
`HLCT_SOURCE_WEBSOCKET_HEARTBEAT_TIMEOUT_MS`, the stream is treated as disconnected and the same
backfill/reconcile recovery path runs.
Full pages are paginated by fill timestamp; hitting
`HLCT_SOURCE_FILL_BACKFILL_MAX_PAGES` or a non-advancing full page records `missed_event_gap`
because completeness can no longer be proven.

## Live Recording Index

The live recording indexer is read-only. It parses JSONL recorder output and writes a derived
analytics summary next to the recording:

```powershell
python .\scripts\index_live_recording.py .\data\live_recordings\console_20260704-005539
```

The default output is `data\live_recordings\console_20260704-005539\index.json`. Treat nonzero
schema errors as a replay blocker. Shape warnings should be reviewed before building replay logic;
the current 10-hour index has zero schema errors, zero shape warnings, and zero unexpected
websocket channels.

Observed replay-relevant details from that index:

- `userEvents` subscriptions arrive as websocket channel `user`.
- The `user` channel can include `twapHistory` and `twapSliceFills` payloads in addition to the
  dedicated TWAP channels.
- `twapHistory.time` can appear as epoch seconds, while most other event times are epoch
  milliseconds. Replay code must normalize timestamp units before ordering events.

## Replay Reports

The replay harness is read-only and local-file only. It normalizes recorder JSONL rows into
item-level replay events, sorts by exchange timestamp with observed-time fallback, injects synthetic
recovery rows for websocket disconnect/reconnect windows, and can write a cursor checkpoint:

```powershell
python .\scripts\replay_live_recording.py `
  .\data\live_recordings\console_20260704-005539 `
  --address 0x7c930969fcf3e5a5c78bcf2e1cefda3f53e3c8fd `
  --out .\data\replays\console_20260704-005539_0x7c930969_replay_report.json `
  --events-out .\data\replays\console_20260704-005539_0x7c930969_replay_events.jsonl `
  --checkpoint .\data\replays\console_20260704-005539_0x7c930969_replay_checkpoint.json `
  --chunk-size 5000
```

For a quick all-account smoke sample:

```powershell
python .\scripts\replay_live_recording.py `
  .\data\live_recordings\console_20260704-005539 `
  --max-records-per-file 20 `
  --limit-events 50 `
  --out .\data\replays\console_20260704-005539_all_accounts_sample_replay_report.json
```

Snapshot caveat: websocket subscription snapshots can contain old exchange timestamps and can
repeat after reconnect. Replay consumers must inspect `metadata.is_snapshot`; snapshots should seed
or refresh state and be deduped, not blindly treated as new copyable source actions.

## Replay Scorecards

The scorecard classifier consumes replay event JSONL and explains each row as a source action,
passive snapshot, state refresh, account-state update, connection control, recovery decision, or
unknown:

```powershell
python .\scripts\score_replay_events.py `
  .\data\replays\console_20260704-005539_0x7c930969_replay_events.jsonl `
  --out .\data\replays\console_20260704-005539_0x7c930969_scorecard_report.json `
  --rows-out .\data\replays\console_20260704-005539_0x7c930969_scorecard_rows.jsonl
```

Treat `unknown_rows` as a blocker for using that source in later shadow logic. Duplicate
subscription snapshots are expected after reconnects and should appear as
`duplicate_snapshot_skipped`. These rows are passive evidence; they are not follower-order intents.

## Replay State Tracking

The state tracker consumes scorecard rows and writes a read-only source-state report plus optional
policy-neutral facts:

```powershell
python .\scripts\track_replay_state.py `
  .\data\replays\console_20260704-005539_0x7c930969_scorecard_rows.jsonl `
  --out .\data\replays\console_20260704-005539_0x7c930969_state_report.json `
  --facts-out .\data\replays\console_20260704-005539_0x7c930969_state_facts.jsonl `
  --slot replay-0x7c930969 `
  --source-address 0x7c930969fcf3e5a5c78bcf2e1cefda3f53e3c8fd
```

Use the report to inspect source order lifecycle, TWAP lifecycle, source fills, REST account-value
evidence, account-state confidence downgrades, passive snapshot skips, and reconnect recovery
requirements. It is still source-only: follower positions/open orders and drift must be added by
later shadow slot logic. Use the policy comparison step below for read-only sizing and dust-bucket
analysis. If `pending_rest_backfill` or `pending_reconcile` remains true, do not treat live stream
hints as recovered.

## Replay Policy Comparison

The policy comparator consumes scorecard rows and writes read-only shadow decision facts comparing
`pure_compound` and `fixed_risk_budget` sizing. The default min-notional is 10 USD, matching the
current official Hyperliquid `MinTradeNtl` error response docs.

Default fail-closed run:

```powershell
python .\scripts\compare_shadow_policies.py `
  .\data\replays\console_20260704-005539_0x7c930969_scorecard_rows.jsonl `
  --out .\data\replays\console_20260704-005539_0x7c930969_policy_report.json `
  --facts-out .\data\replays\console_20260704-005539_0x7c930969_policy_facts.jsonl `
  --slot replay-0x7c930969 `
  --source-address 0x7c930969fcf3e5a5c78bcf2e1cefda3f53e3c8fd `
  --initial-follower-equity-usd 50 `
  --fixed-risk-budget-usd 50 `
  --min-notional-usd 10
```

If recovery is pending, this default run blocks copy actions. For analysis only, generate a
separate what-if report that clears replay recovery after source REST snapshots:

```powershell
python .\scripts\compare_shadow_policies.py `
  .\data\replays\console_20260704-005539_0x7c930969_scorecard_rows.jsonl `
  --out .\data\replays\console_20260704-005539_0x7c930969_policy_whatif_recovery_report.json `
  --facts-out .\data\replays\console_20260704-005539_0x7c930969_policy_whatif_recovery_facts.jsonl `
  --slot replay-0x7c930969 `
  --source-address 0x7c930969fcf3e5a5c78bcf2e1cefda3f53e3c8fd `
  --initial-follower-equity-usd 50 `
  --fixed-risk-budget-usd 50 `
  --min-notional-usd 10 `
  --analysis-clear-recovery-after-rest-snapshot
```

The what-if flag is not a live recovery shortcut. It exists only to compare sizing and dust behavior
when replay lacks follower truth/backfill completion rows.

## Replay Drift Scorecards

The drift scorer consumes policy facts plus a local follower snapshot JSON. It compares signed
policy target positions against follower positions/open orders and emits recovery-gated repair
intent facts. Pass `--targets-out` to materialize the policy target positions as a separate
read-only JSON artifact:

```powershell
python .\scripts\score_shadow_drift.py `
  .\data\replays\console_20260704-005539_0x7c930969_policy_facts.jsonl `
  .\data\replays\console_20260704-005539_shadow_follower_flat_recovery_incomplete.json `
  --out .\data\replays\console_20260704-005539_0x7c930969_drift_report.json `
  --facts-out .\data\replays\console_20260704-005539_0x7c930969_drift_facts.jsonl `
  --targets-out .\data\replays\console_20260704-005539_0x7c930969_shadow_targets.json `
  --drift-threshold-usd 1
```

Follower snapshot recovery is complete only when `source_backfill_complete`,
`follower_refresh_complete`, and `reconcile_complete` are all true. Until then, repair intents stay
blocked even if target and follower exposure are both flat.

For analysis only, compare the recovery what-if policy facts against a synthetic flat recovered
follower snapshot:

```powershell
python .\scripts\score_shadow_drift.py `
  .\data\replays\console_20260704-005539_0x7c930969_policy_whatif_recovery_facts.jsonl `
  .\data\replays\console_20260704-005539_shadow_follower_flat_recovery_complete_whatif.json `
  --out .\data\replays\console_20260704-005539_0x7c930969_drift_whatif_recovery_report.json `
  --facts-out .\data\replays\console_20260704-005539_0x7c930969_drift_whatif_recovery_facts.jsonl `
  --targets-out .\data\replays\console_20260704-005539_0x7c930969_shadow_targets_whatif_recovery.json `
  --drift-threshold-usd 1
```

The synthetic recovered snapshot is not exchange truth. Replace it with real shadow follower REST
snapshots before treating drift facts as operational repair evidence.
The target snapshot is also not exchange proof; it is a materialized read-only target-position
view derived from policy decision facts so drift and later slot logic do not have to hide target
state inside an aggregate.

## Follower Snapshot Normalization

Use the snapshot normalizer to convert read-only Hyperliquid REST account data into the follower
schema consumed by `score_shadow_drift.py`.

For local recorded JSONL snapshots:

```powershell
python .\scripts\normalize_follower_snapshot.py `
  --input .\data\live_recordings\console_20260704-005539\snapshots\0x7c930969fcf3e5a5c78bcf2e1cefda3f53e3c8fd.jsonl `
  --out .\data\replays\console_20260704-005539_0x7c930969_recorded_rest_snapshot_normalized.json `
  --slot replay-0x7c930969 `
  --follower-subaccount recorded-source-0x7c930969 `
  --notes "Recorded source REST snapshot normalized into follower schema for parser validation only; not verified follower exchange truth."
```

For a future verified follower subaccount, fetch live read-only `/info` state:

```powershell
python .\scripts\normalize_follower_snapshot.py `
  --fetch-address 0x... `
  --out .\data\replays\follower_snapshot.json `
  --slot slot-name `
  --follower-subaccount 0x...
```

Fetch mode sends only `clearinghouseState` and `openOrders` `/info` requests. It does not sign,
read keys, call `/exchange`, or place/cancel orders. Query the actual master/subaccount address,
not an API wallet address.

The normalizer infers `follower_refresh_complete` from successful, parseable
`clearinghouseState` and `openOrders` payloads. It never infers `source_backfill_complete` or
`reconcile_complete`; pass those flags only after separate evidence proves them.

## Multi-Slot Plan Validation

Use the slot-plan validator to check the richer long-term `source_address -> subaccount_address`
configuration model without touching the exchange:

```powershell
python .\scripts\validate_slot_plan.py `
  .\docs\examples\slot_plan.shadow.example.json `
  --out .\data\replays\console_20260704-005539_slot_plan_example_report.json
```

The validator reads local JSON only and emits `read_only=true` and `exchange_touched=false`.
It rejects missing slots, duplicate slot/source/subaccount mappings, malformed addresses, secret
fields such as private keys, missing sizing/risk fields, min-notional below the current official
10 USD `MinTradeNtl` floor, ambiguous coin filters, and any `live` or `mainnet` environment/mode.
Disabled shadow slots may remain unverified, but the report warns for each unverified subaccount;
an enabled slot requires `subaccount_verified=true`.

The example plan is deliberately a shadow template with dummy subaccount addresses. It is useful
for schema validation and docs, not execution. Verified follower subaccount addresses still need
read-only `/info` snapshot evidence and explicit operator approval before any testnet phase.

## Shadow Slot State Reports

Use the slot-state builder to join a validated slot-plan report, a materialized target snapshot,
and a follower snapshot into one read-only per-slot state report:

```powershell
python .\scripts\build_shadow_slot_state.py `
  .\data\replays\console_20260704-005539_slot_plan_example_report.json `
  .\data\replays\console_20260704-005539_0x7c930969_shadow_targets_whatif_recovery.json `
  .\data\replays\console_20260704-005539_shadow_follower_flat_recovery_complete_whatif.json `
  --source-state-report .\data\replays\console_20260704-005539_0x7c930969_state_report.json `
  --source-state-facts .\data\replays\console_20260704-005539_0x7c930969_state_facts.jsonl `
  --out .\data\replays\console_20260704-005539_shadow_slot_state_whatif_recovery_report.json `
  --drift-threshold-usd 1
```

The builder reads local JSON only and emits `read_only=true`, `exchange_touched=false`, and
`execution_ready=false` for every slot. It matches target snapshots to plan slots by source address
or configured slot name, then scores target positions against follower positions plus open orders.
With `--source-state-report`, it also attaches source order, TWAP, fill, account-value confidence,
and recovery summaries from `track_replay_state.py`. Recovery remains authoritative: if source
backfill, follower refresh, and reconcile completion are not all proven, every position state is
`blocked_recovery_incomplete`, and if the attached source-state report still has pending
backfill/reconcile, the slot is blocked even when the follower snapshot is marked recovered.
With `--source-state-facts`, it also materializes target order and TWAP intents from source facts,
including source lifecycle status, source notional, intended target action, and the reason the
action is blocked or would be evaluated. Order intents use source order/fill notional. TWAP intents
derive source notional by summing `source_notional_usd` across `twap_slice_fill_seen` facts and
record `source_notional_basis="twap_slice_fill_seen_sum"`. Each intent includes a read-only sizing
block using `source_notional_usd * follower_equity / source_account_value` when those inputs are
available; missing inputs are listed explicitly instead of inferred.
Each slot also emits a `sizing_context.source_denominator` block, and each intent sizing repeats a
serialized `denominator` block. The denominator records source account-value observations, equity
confidence, the configured `equity_confidence_policy`, the decision to use/block/degrade the latest
source account value, and the fallback decision. `block_low` prevents sizing when denominator
confidence is low; `degrade_low` keeps the read-only calculation but labels it
`computed_low_confidence`.
When source facts are attached, the report also emits `source_cashflows`. This summarizes recorded
source fill and TWAP-slice notional, `closed_pnl_usd`, and `fee_usd`, plus account-context event
counts for funding and non-funding ledger updates. Ledger and funding amounts are not invented:
until the source-state facts preserve amount fields for those event types,
`ledger_amounts_available=false` and `funding_amounts_available=false`.

The current generated report is analysis-only and fully blocked. `slot-01` matches the replay
target source and joins source orders/TWAPs, pure-compound target positions, and the synthetic flat
follower snapshot, but it is `blocked` because the attached source-state report still has pending
source backfill/reconcile. It now exposes 77 target order intents and 64 target TWAP intents, all
`blocked_source_recovery_pending`. All 141 lifecycle intents have computed pure-compound sizing
from the synthetic 50 USD follower equity and latest source account value; TWAP sizing is based on
summed TWAP slice-fill notional and includes the source-notional observation count. The current
source denominator decision is `use_latest_source_account_value` with high confidence under
`block_low`, so no denominator fallback is needed in this artifact. Its source cashflow summary
contains 13,092 fill/TWAP-slice cashflow rows, 29,358,134.686932 USD recorded source notional,
-283,302.069078 USD closed PnL, 5,863.660008 USD recorded fees, and 1,039 account-context rows
covering 1,038 funding updates and 1 non-funding ledger send. `slot-02` is `blocked` because no
target snapshot matched its template source. Treat this report as shared replay/shadow state, not
execution evidence.

## Paper Mode

```powershell
hl-copytrader run --mode paper --once
```

Paper mode applies follower intents to local deterministic paper state. Use this for replay and
risk-config tuning before any exchange mode.

## Testnet Mode

Required:

- valid `HLCT_FOLLOWER_ACCOUNT_ADDRESS`
- valid `HLCT_API_PRIVATE_KEY`
- follower `/info` state with positive margin account value
- follower `userRole` compatible with `HLCT_VAULT_ADDRESS`
- follower account abstraction mode `disabled` or `default`, and DEX abstraction disabled
- successful signed no-op auth probe, or a recent journaled success inside the cooldown
- nonzero risk caps
- gross exposure cap large enough for the smoke order and intended portfolio
- passing preflight

Run:

```powershell
hl-copytrader preflight --mode testnet
hl-copytrader testnet-smoke --coin BTC
hl-copytrader testnet-active-smoke --coin BTC --size 0.0001
hl-copytrader run --mode testnet --once
```

The smoke command places a small passive GTC testnet order, cancels by cloid, then reconciles.
Smoke placement uses the local rate limiter and circuit breaker. If placement succeeds, cancel is
still attempted even when latency is slow, then safe mode explains any timeout or reject. A rejected
smoke cancel queries order status and trips `cancel_reject` unless the order is already provably
terminal.
If testnet `scheduleCancel` is unavailable because the account lacks the exchange's required traded
volume, the rejected dead-man report is journaled but does not block testnet placement/cancel. A
later testnet startup auto-clears that specific volume-gate safe-mode row so the canary does not
need operator approval to proceed through readiness.
If testnet preflight or market-data loading fails, smoke returns a structured safe-mode payload and
does not journal an intent or exchange report.

`testnet-active-smoke` is a separate intentional-fill check. It requires a flat follower account,
places a tiny marketable IOC buy, immediately closes the filled size with a reduce-only IOC sell,
then reconciles. Treat it as passed only when both legs are filled, final reconcile is flat with no
open orders, no safe mode is active, and the account-value delta is nonzero.

## Live Mode

Mainnet live requires all of:

- `HLCT_LIVE_ENABLE=true`
- `HLCT_CONFIRM_MAINNET_LIVE=true`
- valid account address and API wallet key
- nonzero max notional and max leverage caps
- nonzero gross exposure cap
- source and follower accounts are different
- API signer is not the source wallet and is not the configured vault/subaccount action address
- if `HLCT_VAULT_ADDRESS` is configured, it matches the follower account used for reconciliation
- follower account abstraction mode `disabled` or `default`, and DEX abstraction disabled
- account preflight passes

Live remains blocked by default. Any safe-mode transition blocks new risk until manual reconcile
or operator review clears it.

The source and follower account must be different in every exchange mode, including testnet. This
prevents accidental self-copy loops during dry runs.

## GUI

```powershell
hl-copytrader serve --mode shadow
```

Open http://127.0.0.1:8080 unless `HLCT_HOST` or `HLCT_PORT` was changed.

For any non-loopback bind, set a long random token:

```powershell
$env:HLCT_GUI_TOKEN = "<long-random-token>"
```

The HTML operator page embeds the token into local control forms. External sites cannot read it
through the browser same-origin policy, and POST controls also reject cross-origin requests.
Authorized GUI control failures, including invalid form values or unexpected service exceptions,
trip safe mode and redirect back to the dashboard. Read the safe-mode detail before retrying.
The dashboard and `/api/status` also include incident severity, the required action, and the
resume gate for the active safe-mode reason. Treat that guidance as the minimum recovery checklist;
do not clear safe mode until the listed gate is true.

Read-only operational endpoints:

- `/api/status`: full dashboard and recent journal state. Use
  `/api/status?include_recent=false` for frequent polling; it skips recent journal table reads and
  returns only current gates, counters, and compact runtime state.
- `/api/readiness`: compact readiness checks derived from local dashboard state.
- `/api/leaderboard`: cached public top-20 7D ROI leaderboard filtered for active volume.
- `/metrics`: Prometheus text metrics for readiness, safe mode, pending intents, kill switch,
  security audit, circuit breaker, runtime lease, rate-limit counters, and source-websocket
  heartbeat timing gauges.

These endpoints do not run exchange preflight, signed auth probes, order placement, or cancels.
They also avoid recent-journal table reads where possible and cache the expensive security scan for
`HLCT_DASHBOARD_SECURITY_AUDIT_TTL_MS`, so frequent browser refreshes and metrics scrapes do not
compete with copytrading for long SQLite read locks. Run `hl-copytrader verify` for an exact
uncached security audit.
The browser status and leaderboard refreshers are single-flight and abort slow requests, so a slow
local dashboard or public leaderboard source cannot build an unbounded client-side request backlog.
The server-side leaderboard service is also single-flight: direct API callers return cached rows or
a `refreshing` payload while another refresh owns the public analytics fetch.
Use `scripts\testnet-canary.ps1` or the manual `preflight --mode testnet`, `testnet-smoke`,
`settle-pending`, and `verify --mode testnet` sequence for the passive canary. Use
`testnet-active-smoke` separately when you need a filled balance-moving round trip.
Leaderboard refreshes are isolated from copytrading; they are triggered by the browser or direct
API calls and use cache/stale responses when the public analytics source is slow or unavailable.

## Recovery

1. Stop adding risk by pausing in the GUI or letting safe mode remain enabled.
2. Run manual reconcile.
3. Run pending settlement for exchange modes:

```powershell
hl-copytrader settle-pending --mode testnet
```

4. Run `hl-copytrader verify`.
5. Inspect `source_events`, `follower_intents`, `execution_reports`, and `reconcile_snapshots`.
   Repeated REST source polls should have distinct event keys but stable `planning_key` values when
   the source exposure is unchanged. If the source exits and later re-enters the same exposure,
   `planning_exposure_key` can repeat but `planning_key` should advance to a new epoch.
   Pending-intent guards are mode-scoped, so shadow journal rows do not count as unresolved
   exchange orders for testnet/live.
6. Verify exchange truth directly on Hyperliquid if needed.
7. Resume only after the blocker is understood and the follower state is intentional. In exchange
   modes, resume is guarded: preflight must pass, no pending intents may remain, the runtime lease
   must be available, the kill switch must be absent, and a fresh follower reconcile must match
   journaled desired state.

If safe mode reports `startup_reconcile` with a journal baseline rebuild failure, do not resume or
edit around the latest desired state blindly. Back up the SQLite DB, inspect the malformed
`desired_states` row, compare against exchange truth, and only repair or replace the baseline after
operator review.

`settle-pending` never assumes success from silence. It closes pending cloids only when order status
is terminal. Only `filled` is treated as a successful terminal outcome. Documented canceled variants
such as `scheduledCancel`, `siblingFilledCanceled`, and `liquidatedCanceled` close as cancels, while
documented reject variants such as `iocCancelRejected` close as rejects. `rejected` is classified
through the exchange-error shield, and `canceled` open/reduce/close intents trip `restart_mid_fill`
until fresh follower reconcile and operator review prove the account is safe. Open or unknown
statuses remain pending and keep safe mode active.

Exchange ACKs are not treated as fills. A submitted order that is merely acknowledged, open, no-fill,
or partially filled remains pending and blocks further exchange risk until `settle-pending` or a
manual reconcile proves terminal exchange truth. Partial fills trip `partial_fill` with the observed
filled size in the execution-report payload. Reported fills larger than the requested size trip
`ambiguous_exchange_response`; do not trust local projected state until follower reconcile confirms
actual exposure. Terminal fill/cancel classification comes only from structured Hyperliquid
`response.type` and `data.statuses` fields; free-text mentions of `filled` or `canceled` remain
ambiguous and keep the cloid pending. Top-level exchange error statuses such as `err`, `error`,
`failed`, or `rejected` are terminal rejects and flow through the exchange-error shield and circuit
breaker.

Exchange modes treat follower exchange truth as operator-owned unless it matches the latest
journaled desired state and known pending cloids. If the follower account has positions before any
desired state exists, has positions or reported leverage that differ from the last desired state, or
has open orders with unknown or missing cloids, new risk is blocked with `manual_intervention`.
Known pending cloids are also checked against journaled order details; mismatched coin, side, size,
price, or reduce-only flag is treated as manual exchange-side intervention.

## Runtime Protections

The rate limiter protects against accidental action bursts even when exchange limits are not yet
hit. It uses both process memory and recent SQLite execution reports, so a restart does not reset
the effective per-minute action count. If it trips, new exchange actions are skipped and safe mode
explains the retry window.

The signed auth probe is a no-risk exchange action. It is throttled by
`HLCT_AUTH_PROBE_INTERVAL_MS` and can trip timeout/preflight blockers, but it does not consume the
local trading-action budget or reset the trading circuit breaker.

Signed action deadlines are independent of the local runtime timeout. If reports show repeated
stale `expiresAfter` failures, pause the process, check network latency, verify the machine clock,
and run manual reconcile. Do not raise `HLCT_EXCHANGE_EXPIRES_AFTER_MS` above
`HLCT_EXCHANGE_ACTION_TIMEOUT_S`; increase both only after reviewing why exchange actions are too
slow.

Dead-man schedule reports appear as `dead_man_scheduled` and `dead_man_cleared` execution reports.
If `dead_man_scheduled` fails, the related order is blocked before placement. If the schedule
triggers while the process is down or paused, treat the resulting canceled orders as an incident:
run `settle-pending`, reconcile follower truth, and review why the process failed to clear or
refresh the schedule before resuming.

The circuit breaker opens after repeated exchange failures. It is seeded from recent SQLite
execution reports on startup, so a restart does not erase consecutive failures. While open, all new
exchange actions are skipped. Manual reconcile and operator review are required before resuming.

Slow exchange actions are treated as ambiguous. Even if the adapter eventually reports an ack, the
service trips safe mode when observed latency exceeds `HLCT_EXCHANGE_ACTION_TIMEOUT_S`; reconcile
before placing more risk.

For exchange opens, known source leverage is enforced just-in-time with an SDK `update_leverage`
call before the order. The leverage update is journaled as an exchange report and counts against the
local action rate limit. If it rejects, times out, or trips the circuit breaker, the associated order
is skipped and safe mode must be reconciled before retrying. Ambiguous leverage responses are not
treated as success; the response must explicitly show `updateLeverage` success before the order path
continues.

Exchange action exceptions during order placement, cancel, or smoke testing are written as terminal
`rejected` execution reports with `exchange_status=exception`, then classified through the exchange
error shield and circuit breaker. This removes the cloid from pending rebuilds, but safe mode stays
enabled because a request may have reached the exchange without a usable client response. Resume
only after fresh follower reconcile proves the desired state and open cloids are consistent.

Source and follower freshness thresholds are enforced from reconciliation snapshot age. If source
REST reconciliation or follower exchange reconciliation is older than its configured threshold,
the run cycle stops before planning and records no desired state, follower intents, or execution
reports. Safe mode explains `stale_source` or `stale_follower`. A stale manual reconcile does not
clear safe mode.

If source REST calls or asset metadata loading raise, the run cycle records `rest_lag` and creates
no desired state, follower intents, or exchange reports for that cycle. If follower exchange
reconcile raises during a run, resume, or manual reconcile, the service records `stale_follower`,
releases the runtime lease, and requires connectivity plus fresh exchange truth before resuming.

If websocket observation trips `missed_event_gap` with a source user mismatch, treat the stream as
contaminated or incorrectly multiplexed. Stop websocket observation, verify `HLCT_SOURCE_WALLET`,
run `backfill-source-fills`, run REST reconcile, and do not resume until new source events are
proven to belong to the configured source wallet. Non-funding ledger updates are checked against
their top-level subscription owner because nested transfer participants may be counterparties.
`userEvents.liquidation` is checked against the documented `liquidated_user`/`liquidatedUser`
owner field.

If a plan cannot price a source position or follower delta because a mid price or metadata is
missing, the cycle blocks with `stale_source` or `unsupported_symbol`. That blocked plan is not
promoted to the latest desired-state baseline.

Manual reconcile and GUI resume are lease-protected in exchange modes. They do not clear safe mode
while unresolved pending cloids exist, while preflight is failing, while the kill switch file exists,
or while follower truth is stale or mismatched. Use `settle-pending` first when a prior ACK/open
order is unresolved.

The runtime lease prevents two processes using the same DB and follower from sending exchange
actions concurrently. The lease is shared by run, pending-settlement, and testnet-smoke operations.
If `concurrent_instance` trips, stop duplicate CLIs/servers, wait for
`HLCT_RUNTIME_LEASE_TTL_MS` to expire if the old process crashed, run `verify`, then reconcile.

## Secret Handling

Do not put secrets in docs, screenshots, bug reports, or copied DB rows. The service redacts
sensitive fields before normal journal writes, but legacy rows or unexpected exchange payloads can
still be checked with:

```powershell
hl-copytrader verify
```

If a leak is reported, rotate the API wallet key and GUI token before resuming exchange modes.

## Validation

```powershell
python -m compileall src tests
python -m pytest
python -m ruff check .
python -m build
python -m twine check dist/*
python -m pip check
```

For CI parity, install with:

```powershell
python -m pip install -e ".[dev]"
hl-copytrader --help
```

See `docs/DEPLOYMENT.md`, `docs/MONITORING.md`, `docs/TESTNET_CANARY.md`, and
`docs/SECURITY.md` before any exchange-mode canary.
