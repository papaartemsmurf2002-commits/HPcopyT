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
- `HLCT_FIXED_MULTIPLIER`: source exposure multiplier.
- `HLCT_EQUITY_RATIO`: offline/paper explicit scale override. Testnet/live block this setting
  until dynamic source/follower equity snapshot sizing is implemented; use `HLCT_FIXED_MULTIPLIER`
  for exchange modes.
- `HLCT_MAX_NOTIONAL_USD`: nonzero per-symbol/order risk cap.
- `HLCT_MAX_GROSS_EXPOSURE_USD`: nonzero portfolio gross exposure cap across projected positions.
- `HLCT_MAX_LEVERAGE`: maximum copied source-reported leverage. If the source snapshot omits
  leverage, the planner does not invent one.
- `HLCT_MIN_ORDER_SIZE`: minimum base size.
- `HLCT_SLIPPAGE_BPS`: IOC slippage padding.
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
- `HLCT_AUTH_PROBE_INTERVAL_MS`: minimum interval between signed no-op auth probes.
- `HLCT_INFO_TIMEOUT_S`: timeout for `/info` calls.
- `HLCT_FOLLOWER_ACCOUNT_ADDRESS`: master/subaccount/vault address to query.
- `HLCT_API_PRIVATE_KEY`: API wallet private key used only for signing; must be a `0x`-prefixed
  32-byte hex value in exchange modes.
- `HLCT_VAULT_ADDRESS`: optional vault/subaccount action address; must be a 42-character hex
  address when configured. If set, it must match `HLCT_FOLLOWER_ACCOUNT_ADDRESS` so signed actions
  and reconciliation target the same account.
- `HLCT_TESTNET_ENABLE`: must be true for testnet.
- `HLCT_LIVE_ENABLE`: must be true for live.
- `HLCT_CONFIRM_MAINNET_LIVE`: second explicit mainnet live confirmation.
- `HLCT_HOST`, `HLCT_PORT`: local GUI bind address.
- `HLCT_GUI_TOKEN`: optional token required for GUI control POSTs; required for non-loopback host.
- `HLCT_RUNTIME_LEASE_TTL_MS`: SQLite lease TTL that blocks concurrent exchange actors.

## Preflight

```powershell
hl-copytrader preflight
hl-copytrader preflight --mode testnet
hl-copytrader preflight --mode live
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
```

Shadow mode observes the source wallet through REST reconcile for one cycle and journals intended
follower deltas. It does not require credentials and does not send exchange actions.

`observe-source` connects to the source websocket and records non-heartbeat source events. Incoming
events use the same dedupe and out-of-order checks as the consistency shield; websocket disconnects
trip `websocket_disconnect` and require REST reconcile before trusting the stream again. Unknown
channels, unsupported data shapes, or messages without exchange timestamps trip `missed_event_gap`
and are not journaled as trusted source events.

## Paper Mode

```powershell
hl-copytrader run --mode paper --once
```

Paper mode applies follower intents to local deterministic paper state. Use this for replay and
risk-config tuning before any exchange mode.

## Testnet Mode

Required:

- `HLCT_TESTNET_ENABLE=true`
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
hl-copytrader run --mode testnet --once
```

The smoke command places a small passive GTC testnet order, cancels by cloid, then reconciles.
Smoke placement uses the local rate limiter and circuit breaker. If placement succeeds, cancel is
still attempted even when latency is slow, then safe mode explains any timeout or reject.
If testnet preflight or market-data loading fails, smoke returns a structured safe-mode payload and
does not journal an intent or exchange report.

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
is terminal. Only `filled` is treated as a successful terminal outcome. `rejected` is classified
through the exchange-error shield, and `canceled` open/reduce/close intents trip `restart_mid_fill`
until fresh follower reconcile and operator review prove the account is safe. Open or unknown
statuses remain pending and keep safe mode active.

Exchange ACKs are not treated as fills. A submitted order that is merely acknowledged, open, no-fill,
or partially filled remains pending and blocks further exchange risk until `settle-pending` or a
manual reconcile proves terminal exchange truth. Partial fills trip `partial_fill` with the observed
filled size in the execution-report payload. Reported fills larger than the requested size trip
`ambiguous_exchange_response`; do not trust local projected state until follower reconcile confirms
actual exposure.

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
run REST reconcile, and do not resume until new source events are proven to belong to the configured
source wallet.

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
```
