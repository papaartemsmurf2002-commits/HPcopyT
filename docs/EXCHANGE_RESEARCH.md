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
- `userFills` or `userFillsByTime`: fill backfill after websocket gaps and on startup.
- `orderStatus`: lookup by oid or cloid after placing/canceling.
- `userRateLimit`: preflight and diagnostics.
- `spotClearinghouseState`: optional balance source when unified/portfolio margin is enabled.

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

Primary subscriptions:

- `userEvents` for fills, liquidations, funding, non-funding ledger updates, and related user events.
- `userFills` for fill stream with optional `aggregateByTime`.
- `orderUpdates` for order lifecycle changes.
- `openOrders` for open-order stream.
- `clearinghouseState` for source/follower position state stream.
- `allMids` for live mid prices used by slippage-aware paper/testnet decisions.

Operational decisions:

- Send subscription messages as `{"method":"subscribe","subscription":{...}}`.
- Snapshot acks can include `isSnapshot: true`; the observer stores them with an idempotency key
  and can ignore duplicates already represented in the DB.
- Server disconnects may happen periodically and without announcement. On every reconnect,
  run REST reconciliation and fill backfill before allowing new risk.
- Websocket events are non-authoritative stream hints. The implementation dedupes already-seen
  idempotency keys, trips safe mode on out-of-order event timestamps, and treats disconnects as
  requiring REST reconcile.
- If a websocket payload explicitly contains a `user`, `userAddress`, `account`, or
  `accountAddress` that does not match the configured source wallet, treat the stream as
  contaminated: do not journal the event, trip `missed_event_gap`, and reconcile from REST.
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

- Testnet mode is disabled unless `HLCT_TESTNET_ENABLE=true`.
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
- Snapshot messages after reconnect may contain missed data and must be deduped.
- Nonces are tracked per signer/API wallet and must be unique within the tracked nonce set.
- Nonces must be within the documented time window around block timestamp.
- Terminal order statuses include normal fills/cancels plus rejection/cancel variants such as
  margin-canceled, open-interest-cap canceled, self-trade canceled, reduce-only canceled, scheduled
  cancel, and other rejected states.

Implementation decisions:

- Any ambiguous exchange response pauses new risk until REST reconcile proves follower state.
- Action ACKs are not considered fills. Only terminal fill evidence updates projected exposure;
  open, no-fill, and partial-fill responses leave the cloid pending and pause later risk.
- Exchange action responses are parsed from structured `response.type` and `data.statuses` fields
  instead of broad string matching. Documented order `filled` statuses are terminal fills, `resting`
  statuses are non-terminal ACKs, per-item `error` statuses are rejects, and documented cancel
  `success` statuses are terminal `canceled` reports.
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
