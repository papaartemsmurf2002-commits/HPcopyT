# Hyperliquid Exchange Research

Research date: 2026-07-01 Europe/Moscow.

This project intentionally uses only official Hyperliquid documentation and the official
Python SDK as implementation references for signing, endpoints, stream semantics, precision,
and known failure modes.

## Official Sources

- API overview: https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api
- Info endpoint: https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint
- Perpetual info endpoint: https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint/perpetuals
- Exchange endpoint: https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/exchange-endpoint
- WebSocket overview: https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/websocket
- WebSocket subscriptions: https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/websocket/subscriptions
- WebSocket post requests: https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/websocket/post-requests
- WebSocket timeouts and heartbeats: https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/websocket/timeouts-and-heartbeats
- Tick and lot size: https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/tick-and-lot-size
- Nonces and API wallets: https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/nonces-and-api-wallets
- Signing: https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/signing
- Error responses: https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/error-responses
- Rate limits and user limits: https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/rate-limits-and-user-limits
- Testnet faucet: https://hyperliquid.gitbook.io/hyperliquid-docs/onboarding/testnet-faucet
- Official Python SDK: https://github.com/hyperliquid-dex/hyperliquid-python-sdk
- SDK package: https://pypi.org/project/hyperliquid-python-sdk/
- SDK exchange actions: https://raw.githubusercontent.com/hyperliquid-dex/hyperliquid-python-sdk/master/hyperliquid/exchange.py
- SDK constants: https://raw.githubusercontent.com/hyperliquid-dex/hyperliquid-python-sdk/master/hyperliquid/utils/constants.py
- SDK websocket manager: https://raw.githubusercontent.com/hyperliquid-dex/hyperliquid-python-sdk/master/hyperliquid/websocket_manager.py
- SDK typed models and `Cloid`: https://raw.githubusercontent.com/hyperliquid-dex/hyperliquid-python-sdk/master/hyperliquid/utils/types.py

## Endpoint Decisions

Base URLs:

- Mainnet REST: `https://api.hyperliquid.xyz`
- Mainnet WebSocket: `wss://api.hyperliquid.xyz/ws`
- Testnet REST: `https://api.hyperliquid-testnet.xyz`
- Testnet WebSocket: `wss://api.hyperliquid-testnet.xyz/ws`

Implementation decisions:

- Use the official `hyperliquid-python-sdk` for signed exchange actions. The signing docs
  explicitly warn that manual signing is easy to get wrong because field order, trailing
  zeroes, address casing, and multiple signing schemes matter.
- Use REST `/info` for deterministic snapshots and reconciliation.
- Use REST `/exchange` only through the SDK for signed follower order/cancel/leverage actions.
- Use the SDK `update_leverage(leverage, coin, is_cross=True)` primitive just-in-time before
  risk-increasing opens when source leverage is known and within configured/exchange caps.
- Prefer websocket streams for low-latency observation, but treat them as non-authoritative
  until reconciled with `/info` snapshots after reconnect, startup, or ambiguity.
- Use the SDK `noop(nonce)` as a signed exchange-mode auth probe before testnet/live actions. The
  official exchange docs describe `noop` as a no-operation that marks a nonce used; it proves
  signing, API-wallet authorization, and vault/subaccount action targeting without placing market
  risk.
- The official SDK package is current on PyPI and supports Python 3.11 as a runtime. This repo
  still tests its adapter boundaries with fakes because SDK development docs historically mentioned
  narrower dev-environment constraints.

## Source Wallet

Observed source wallet:

`0xcf7c4feb434751146a48b895e96caeb15838f92c`

The info endpoint docs warn that account data must be queried with the actual master or
sub-account address, not an agent wallet address. This observer therefore stores the configured
source address verbatim and never substitutes an API wallet address.

## Info Endpoint Usage

REST endpoint:

`POST /info`

Required request types:

- `meta`: asset universe and `szDecimals` for perpetuals.
- `metaAndAssetCtxs`: metadata plus live asset contexts where available from SDK/docs examples.
- `allMids`: mid prices for slippage and notional estimates.
- `clearinghouseState`: source and follower perp account summary, open positions, margin summary.
- `openOrders` or `frontendOpenOrders`: open orders for source/follower reconciliation.
- Open-order side values can appear as SDK `B`/`A` literals; normalize `B` to `buy` and `A` to
  `sell` before comparing exchange truth with journaled intent details.
- REST reconcile rows are append-only even when the source state is unchanged. Planner identity is
  derived from timestamp-free source exposure fingerprints plus a journaled exposure epoch, not
  directly from the unique poll event key, so duplicate polls do not create new desired-state or
  cloid identities by themselves while later re-entry into the same exposure still gets fresh cloids.
- `userFills` or `userFillsByTime`: ordinary fill backfill after websocket gaps and on startup.
- `userTwapSliceFills` or `userTwapSliceFillsByTime`: TWAP slice fill observation and gap
  backfill after websocket gaps and on startup.
- `orderStatus`: lookup by oid or cloid after placing/canceling.
- `userRateLimit`: preflight and diagnostics.
- `spotClearinghouseState`: optional balance source when unified/portfolio margin is enabled.
- `https://stats-data.hyperliquid.xyz/Mainnet/leaderboard`: public cached analytics source for
  the GUI-only 7D ROI leaderboard. It is not used for copy decisions or exchange safety gates.

Pagination decision:

- Time-range responses are limited by the docs. Reconcile code must page by the last returned
  timestamp rather than assuming a single request is complete.

Account-state decision:

- `clearinghouseState` is the state snapshot for perp positions and margin.
- Under unified account or portfolio margin, the docs say spot balances are the source of truth
  for trading account balance across spot and perps and that individual perp dex user states are
  not meaningful. This repo handles perp-only copying from `clearinghouseState`, so exchange-mode
  preflight must block `userAbstraction` values other than standard-style `disabled` or `default`
  until spot-aware equity and liquidation-risk accounting is implemented.
- Always query the master/subaccount/vault address for state. API wallets sign actions but are
  not the account address for state queries.
- If a vault/subaccount action address is configured, use the same address for follower
  reconciliation. Otherwise signed actions and `/info` truth can refer to different accounts.
- Static preflight derives the signing address from the configured private key. It blocks source
  wallet signer collisions, vault/subaccount signer collisions, and unusable key scalars before any
  SDK call.
- Runtime account preflight rejects empty or malformed `clearinghouseState` results, non-list
  `openOrders`, non-positive margin account value, and unavailable/erroring `userRateLimit`
  diagnostics before any exchange action. This directly addresses the documented pitfall where
  querying an API wallet address can appear as an empty account.
- Runtime account preflight also queries `userRole`, whose documented roles are `User`, `Agent`,
  `Vault`, `Subaccount`, and `Missing`. `Agent` and `Missing` block. `Vault` and `Subaccount`
  require `HLCT_VAULT_ADDRESS` to be configured to the same follower address because signed
  exchange actions for those accounts must carry `vaultAddress`. `User` blocks if a vault address
  is configured.
- Runtime account preflight queries `userAbstraction` and `userDexAbstraction`. It allows only
  `disabled`/`default` account abstraction and false/disabled DEX abstraction. It blocks
  `unifiedAccount`, `portfolioMargin`, `dexAbstraction`, enabled DEX abstraction, unrecognized
  response shapes, and query failures. This implements the official account-abstraction warning
  as a fail-closed gate rather than a runtime risk disclaimer.
- Signed `noop` auth probe success is cached by journaled `auth_probe_ok` execution reports for
  `HLCT_AUTH_PROBE_INTERVAL_MS`; stale or failed probes block exchange-mode preflight.

## WebSocket Usage

Primary source subscriptions:

- `userEvents` for fills, liquidations, funding, non-user cancels, and related user events.
- `userFills` for fill stream with optional `aggregateByTime`.
- `userFundings` for direct funding-payment snapshots and hourly updates.
- `userNonFundingLedgerUpdates` for deposits, withdrawals, transfers, liquidation ledger updates,
  vault deltas, and rewards claims.
- `userTwapSliceFills` for TWAP slice executions.
- `userTwapHistory` and `twapStates` for TWAP lifecycle and active TWAP state snapshots.
- `notification`, `webData3`, `spotState`, and `allDexsClearinghouseState` for account-state
  telemetry that should be visible in the journal/dashboard without driving exchange actions.
- `orderUpdates` for order lifecycle changes.
- `openOrders` for open-order stream.
- `clearinghouseState` for source/follower position state stream.
- `activeAssetData` per configured allowed symbol for source leverage, maximum trade size, and
  available-to-trade capacity.
- `allMids` for live mid prices used by slippage-aware paper/testnet decisions.

Operational decisions:

- Send subscription messages as `{"method":"subscribe","subscription":{...}}`.
- The server documents successful subscription responses as
  `{"channel":"subscriptionResponse","data":<original subscription>}` before the subscribed data
  channel starts. If such a response is received, validate that its subscription matches one sent
  by this process; unexpected or malformed subscription responses trip `missed_event_gap` because
  the stream control plane can no longer be trusted. The official Python SDK also ignores the exact
  text banner `Websocket connection established.`, so the observer treats that one banner as a
  benign connection control frame rather than malformed source data.
- Snapshot acks can include `isSnapshot: true`; the observer stores them with an idempotency key
  and can ignore duplicates already represented in the DB.
- Source websocket payloads are classified before journaling. `userEvents.fills`, `userFills`, and
  `userTwapSliceFills` become fill events, `userEvents.liquidation` and liquidation ledger updates
  become position events, `userEvents.nonUserCancel` becomes a cancel event, funding/TWAP
  history/TWAP state/non-liquidation ledger updates become snapshot events, account-state feeds
  become telemetry snapshots, `activeAssetData` becomes a leverage/capacity event,
  `orderUpdates` stay order lifecycle events unless the documented status is a canceled variant,
  and `clearinghouseState`/`openOrders` are state snapshots. Any `orderUpdates` batch containing a
  `filled` status is kept as an order-lifecycle event so it does not perturb fill-stream ordering,
  but it still wakes validation as a lagging-fill fallback. Documented rejected order statuses also
  wake validation because they close source-side order intent without a fill. The documented
  `triggered` status wakes validation as well because triggered TP/SL or stop orders can precede
  immediate position changes. `userTwapHistory` statuses `finished`, `terminated`, and `error`
  wake validation as a fallback for delayed TWAP slice-fill events; `activated` remains passive.
  Documented `accountClassTransfer` non-funding ledger updates also wake validation because a source
  perp/spot account-class move can alter margin availability before the next fill or order update.
- The journal payload keeps the raw message plus extracted subtype, symbol list, order IDs, cloids,
  statuses, hashes, TWAP IDs, leverage settings, available trade size, max trade sizes, ledger
  types, dex names, event count, snapshot flag, and timestamp provenance.
  Nonempty fills, TWAP slice fills, funding, non-funding ledger updates, TWAP history, and
  nonempty order updates require official exchange timestamps. Liquidation, non-user-cancel,
  clearinghouse-state, TWAP state, `activeAssetData`, account-state telemetry, empty
  `userEvents.fills` arrays, empty order-update arrays, and empty open-order snapshots may
  legitimately lack a timestamp, so they use local observed time and are marked
  `timestamp_source=observed`. Snapshot-only account and telemetry channels such as `webData3`,
  `openOrders`, and `clearinghouseState` also use observed time when nested fields like `serverTime`
  or order creation timestamps are not the snapshot push timestamp.
- For event-time streams with nested objects, only the documented event-time field is trusted:
  `orderUpdates` uses `statusTimestamp`, not `order.timestamp`, and `userTwapHistory` uses the
  history row `time`, not `state.timestamp`.
- The out-of-order shield tracks exchange timestamps separately from local observed timestamps and
  scopes cursors by source stream. This prevents telemetry/account snapshots or unrelated event
  streams from poisoning the ordering cursor for later exchange-timestamped fills, funding, TWAP,
  ledger, or order updates.
- `activeAssetData` subscriptions are emitted only for `HLCT_ALLOWED_SYMBOLS`; this keeps source
  websocket load bounded while still validating leverage/capacity changes that can affect risk
  admission for copied symbols.
- Server disconnects may happen periodically and without announcement. On every reconnect,
  run REST reconciliation plus ordinary fill and TWAP slice fill backfill before allowing new risk.
- Clean recovered backfill insertions wake one normal `run_once` validation cycle; recovered fills
  are not treated as trusted execution instructions by themselves. REST backfill rows are not used
  to advance the live websocket ordering cursor, because overlap windows may legitimately discover
  an older missing fill that still needs to be journaled before current-truth validation.
- Websocket events are non-authoritative stream hints. The implementation dedupes already-seen
  idempotency keys, trips safe mode on out-of-order event timestamps, and treats disconnects as
  requiring REST reconcile.
- The official websocket data format is JSON messages with `channel` and `data`. Malformed JSON
  frames or JSON values that are not objects are treated as `missed_event_gap`, not as ordinary
  network disconnects, because no source-event truth can be proven from that frame.
- Event-driven following uses those stream hints only to wake the existing copy cycle. It does not
  derive exchange orders directly from websocket payloads. A bounded queue preserves ordering into
  one `run_once` worker. The worker drains any immediately queued actionable burst into one
  current-truth validation, which cuts redundant REST and exchange pressure without dropping
  journaled source-event evidence. Zero-count events are treated as journaled no-ops and do not
  wake validation. Overflow is treated as `missed_event_gap` because a source move could have been
  skipped.
- Source fill backfill uses REST `userFillsByTime` with `aggregateByTime=false`; TWAP slice fill
  recovery uses `userTwapSliceFillsByTime`. The official docs cap `userFillsByTime` responses at
  2000 fills and make only the 10000 most recent ordinary fills available, and the rate-limit docs
  list `userTwapSliceFillsByTime` as a time-windowed info endpoint. The implementation pages each
  stream by fill timestamp with independent overlap and a configurable max page count, then fails
  closed if the page window cannot prove completeness. Non-list backfill responses and malformed
  backfilled fill rows trip `missed_event_gap`; `follow-source` reports startup backfill failures
  in its JSON output and does not subscribe to websocket streams until backfill integrity is proven.
- If a websocket payload explicitly contains a `user`, `userAddress`, `account`, or
  `accountAddress` that does not match the configured source wallet, treat the stream as
  contaminated: do not journal the event, trip `missed_event_gap`, and reconcile from REST.
  For `userEvents.liquidation`, also validate the documented `liquidated_user`/`liquidatedUser`
  owner field against the configured source wallet.
  Non-funding ledger updates validate only the top-level subscription owner because nested ledger
  transfer participants can be counterparties rather than the subscribed source.
- The server can close idle connections if it has not sent a message for 60 seconds. Send
  `{"method":"ping"}` and expect `{"channel":"pong"}` for low-volume subscriptions.
- WebSocket post requests are supported, but this repo uses HTTP `/info` and SDK-backed
  `/exchange` first for simpler observability and deterministic tests.
- The official SDK websocket router does not include the user in all user-specific routing keys.
  For multiple leaders/followers, use separate websocket managers or a custom demultiplexer. This
  repo starts with one source wallet and one follower account.

## Rate Limit Decisions

Official IP limits:

- REST aggregated weight: 1200 per minute.
- Exchange requests: weight `1 + floor(batch_length / 40)`.
- Low-weight info requests include `l2Book`, `allMids`, `clearinghouseState`, `orderStatus`,
  `spotClearinghouseState`, and `exchangeStatus` at weight 2.
- Most other documented info requests weigh 20.
- Historical/list responses such as `userFills` have additional response-size-based weight.
- WebSocket limits include 10 connections, 30 new connections/minute, 1000 subscriptions,
  10 unique users across user-specific subscriptions, 2000 sent messages/minute, and 100
  simultaneous inflight websocket post messages.
- Address-based action limits start with a finite buffer and are affected by cumulative trading
  activity; batches are cheap for IP limits but still count by contained actions for address limits.

Implementation decisions:

- Keep one source websocket and one follower websocket/client at most.
- Reconciliation loops use jittered intervals and a local token bucket so startup or reconnect
  cannot spam REST.
- Any 429/rate-limit-like response transitions to safe mode for new risk while continuing
  low-frequency reconciliation.
- Batch cancels/orders where possible, but never batch unrelated risk-increasing actions if one
  ambiguous failure would be hard to attribute.

## Precision and Sizing Decisions

Official precision rules:

- Perp price decimals are limited by `MAX_DECIMALS - szDecimals`, with `MAX_DECIMALS = 6`.
- Spot price decimals use `MAX_DECIMALS = 8`.
- Prices may have up to 5 significant figures, though integer prices are always allowed.
- Sizes must be rounded to the asset `szDecimals` from metadata.
- Signing docs note trailing zeroes should be removed.

Implementation decisions:

- This project starts with perpetuals only.
- Load `szDecimals` from `meta` on startup and cache by coin.
- Normalize size down toward zero to avoid oversizing.
- Normalize aggressive IOC price by 5 significant figures and perp decimal caps, matching the
  SDK slippage-price pattern.
- Use `Decimal` for final price/size formatting. Floats may be used only for UI display or
  approximate notional estimates after canonical Decimal values are already stored.
- Enforce minimum trade notional before order creation. Hyperliquid can reject orders under
  `$10`; this code prevents sub-minimum intents and records a safe explanation.

## Cloid Decisions

Official docs:

- Client order ID (`cloid`) is optional and is a 128-bit hex string, for example
  `0x1234567890abcdef1234567890abcdef`.
- `orderStatus` accepts either an oid or a 16-byte hex cloid.
- The SDK supports `cancel_by_cloid`.
- The SDK exposes both `query_order_by_oid` and `query_order_by_cloid`; cloid settlement lookups
  should use the cloid-specific helper where available.

Implementation decisions:

- Every follower intent gets a deterministic cloid derived from:
  `(source event key, mode, follower address, coin, side, normalized size, reduce_only, strategy version)`.
- Cloids are 16-byte BLAKE2s digests rendered as lowercase `0x` + 32 hex chars.
- On restart, the DB stores the intent-to-cloid mapping so retry/reconcile is idempotent.
- Pending-intent settlement validates cloids and queries order status with SDK `Cloid.from_str`
  through `query_order_by_cloid`; numeric oids still use `query_order_by_oid`.
- If a cloid already exists with incompatible desired order fields, pause new risk and require
  manual reconcile.

## Testnet Decisions

Official docs:

- API examples use mainnet URLs, but requests can be made against
  `https://api.hyperliquid-testnet.xyz`.
- Testnet websocket URL is `wss://api.hyperliquid-testnet.xyz/ws`.
- Testnet faucet requires the same address to have deposited on mainnet, then can claim mock USDC.

Implementation decisions:

- Testnet mode is enabled by selecting `HLCT_MODE=testnet` or `--mode testnet`.
- Testnet smoke requires account address, API private key, nonzero per-symbol and portfolio
  gross exposure risk caps, and preflight.
- Smoke uses a tiny IOC/post-cancel sequence on an allowed symbol and always reconciles afterward.
- Mainnet live is separately gated and remains blocked by default.

## Known Failure Modes and Safe Responses

Official error responses include:

- Tick/precision errors.
- Minimum trade notional errors.
- Insufficient perp margin.
- Reduce-only order would increase position.
- Post-only would immediately match.
- IOC could not match.
- Invalid trigger price.
- No liquidity for market order.
- Open-interest-cap errors.
- Oracle price too far away.
- Perp max-position limit exceeded.
- Cancel `MissingOrder`.
- Payload-level pre-validation errors not tied to a specific order.

Additional operational failures from docs:

- Server-side websocket disconnects can occur without announcement.
- Hyperliquid documents a 60-second server-message heartbeat window. The source observer sends
  application-level pings before that window expires and treats a missing heartbeat response as a
  disconnect that requires fill backfill plus REST source reconciliation before retry.
- Snapshot messages after reconnect may contain missed data and must be deduped.
- Nonces are tracked per signer/API wallet and must be unique within the tracked nonce set.
- Nonces must be within the documented time window around block timestamp.
- Terminal order statuses include normal fills/cancels plus rejection/cancel variants such as
  margin-canceled, open-interest-cap canceled, self-trade canceled, reduce-only canceled,
  sibling-filled canceled, scheduled cancel, liquidated canceled, and other rejected states.

Implementation decisions:

- Any ambiguous exchange response pauses new risk until REST reconcile proves follower state.
- Action ACKs are not considered fills. Only terminal fill evidence updates projected exposure;
  open, no-fill, and partial-fill responses leave the cloid pending and pause later risk.
- Exchange action responses are parsed from structured `response.type` and `data.statuses` fields
  instead of broad string matching. Documented order `filled` statuses are terminal fills, `resting`
  statuses are non-terminal ACKs, per-item `error` statuses are rejects, and documented cancel
  `success` statuses are terminal `canceled` reports. Free-text mentions of `filled` or `canceled`
  in malformed responses remain ambiguous, because the official examples put terminal evidence in
  `data.statuses`.
- Whole-payload exchange errors are terminal rejects. Official docs note Exchange endpoint errors
  can still return HTTP 200 and that deterministic pre-validation can return a single payload error;
  public SDK/testnet traces also show top-level `status: err` responses. Top-level `err`, `error`,
  `failed`, or `rejected` statuses therefore flow through the exchange-error shield instead of
  remaining ambiguous ACKs.
- Order status settlement classifies documented reject variants before cancel variants, so
  `iocCancelRejected` is rejected while `scheduledCancel` and `siblingFilledCanceled` are canceled.
- Cancel `MissingOrder` is not automatically fatal if order status/fills prove the order is gone
  and desired state is satisfied; otherwise safe mode.
- Precision, min-notional, unsupported-symbol, max-leverage, and margin errors are deterministic
  blocker reasons recorded in the journal.
- Clock skew or nonce errors fail closed and tell the operator to fix system time/API wallet use.
- Manual exchange-side intervention is detected when follower exchange truth no longer matches
  open intents/positions; new risk is paused until manual reconcile clears it.
- Signed exchange actions use SDK `expires_after` with a fresh deadline of
  `now_ms + HLCT_EXCHANGE_EXPIRES_AFTER_MS`. The local preflight requires this window to be
  positive and not greater than `HLCT_EXCHANGE_ACTION_TIMEOUT_S`, so an action that arrives after
  the local timeout cannot still execute as new risk. The deadline and configured window are
  journaled in execution report payloads. Official docs note stale `expiresAfter` rejections
  consume 5x address-based rate limit, so expiry failures still trip the normal exchange error,
  local rate-limit, and circuit-breaker path.
- Before exchange order placement, the service arms SDK `schedule_cancel` for
  `now_ms + HLCT_DEAD_MAN_CANCEL_MS`. Official docs require the scheduled time to be at least
  five seconds in the future and note that only ten schedule-cancel triggers are allowed per day.
  Preflight therefore requires at least 6000ms in exchange modes. Clean terminal fills and
  successful testnet-smoke cancel plus follower reconcile clear the schedule; ambiguous, slow,
  rejected, or unreconciled outcomes leave it armed so unexpected resting orders are canceled by
  the exchange.

## Copy-Trading Semantics

This system must never claim perfect copying. It is deterministic best-effort:

- It copies source target exposure, not every microstructure detail.
- It can miss exact fill price, queue priority, liquidation/funding effects, or unsupported assets.
- It fails closed when source/follower state is stale, ambiguous, unsupported, or over configured
  per-symbol or portfolio gross exposure risk.
- Shadow mode emits intended deltas only.
- Paper mode applies the same deterministic intent model to an in-memory/persisted simulator.
- Testnet mode can place/cancel/reconcile only when explicitly enabled.
- Live mode remains blocked unless all live gates, credentials, nonzero caps, and preflight pass.
