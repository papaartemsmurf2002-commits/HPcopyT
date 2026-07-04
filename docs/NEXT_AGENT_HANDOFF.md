# Next Agent Handoff

Last updated: 2026-07-04

This is the canonical handoff for the Hyperliquid copytrader project after the UI analytics work,
leaderboard scrape, copy-trading design discussion, backtest, and 10-hour live recorder stress run.

## Current Objective

Build toward a robust Hyperliquid copytrader that can copy multiple source accounts as closely as
possible, eventually with one source address per Hyperliquid subaccount.

Immediate next work should stay read-only, replay, shadow, or testnet unless the operator explicitly
requests a live mainnet phase and all existing safety gates remain intact. Do not place mainnet
orders from this handoff.

The operator's intended live shape:

- 10 Hyperliquid subaccounts.
- 1 followed/source address per subaccount.
- Initially about 50 USDC per subaccount, money the operator accepts losing.
- Copy source behavior as closely as practical, including ratio adjustment on each action.
- Prefer pure compounding for behavior fidelity: if a subaccount grows, use the larger subaccount
  equity in the copy ratio. Profits are allowed to be at risk unless the operator later chooses a
  fixed risk-budget cap.
- Use unified/cross margin on follower subaccounts where available.
- Mirror source order/TWAP/position intent, not just fills.

## Hard Safety Boundary

Current repo posture is fail-closed and testnet/shadow focused. Preserve it.

- No mainnet orders unless a future explicit operator request changes scope.
- Do not request or print private keys.
- Do not bypass live-mode gates.
- Keep kill switch authoritative.
- Keep safe mode, resume gate, runtime lease, circuit breaker, rate counters, settlement, and
  dead-man cancel behavior.
- Public analytics, scrapers, recorders, and replays must remain read-only.
- Subaccount live execution must go through the official signer path and `vaultAddress`; do not
  invent raw signing shortcuts.

## Important User Preferences

The operator wants close behavioral replication, not a conservative strategy that mutates source
risk too much.

Key preference decisions from discussion:

- Recalculate copy ratio at each source action:
  `ratio = follower_subaccount_equity / source_account_value`.
- Target notional:
  `follower_notional = source_notional * ratio`.
- Target position:
  `follower_position_size = source_position_size * ratio`.
- If source has 100,000 USD account value and opens 50,000 USD BTC short, a 50 USD sub should open
  about 25 USD short.
- If the same source opens 500,000 USD ETH short, the 50 USD sub should open about 250 USD short.
- Effective leverage should match source behavior as much as possible. Exchange leverage settings
  should be high enough to permit the trade; they are not the sizing policy by themselves.
- Pure compounding is acceptable if the goal is a miniature copy of the source. A fixed 50 USD
  sizing cap is more conservative but less faithful.
- The operator is aware that a 50 USD subaccount can go to zero.

Recommended implementation stance:

- Expose both `pure_compound` and `fixed_risk_budget` as explicit policy modes.
- Default shadow/replay comparisons should include both.
- Do not silently cap risk if the selected policy is `pure_compound`.
- Keep emergency risk guards separate from sizing policy and clearly visible in logs/UI.

## Copy Engine Design Direction

The future copy engine should be state-aware and action-aware.

Do not build the live copier as "copy every fill and hope". That loses order intent, TWAP intent,
cancel/modify races, and margin/equity context.

Core components:

1. Live source recorder
   - WebSocket subscriptions for source order, fill, TWAP, ledger, funding, and account-state data.
   - Periodic REST snapshots for source state.
   - Append-only raw event storage for replay.

2. Slot actor
   - One logical actor per `source_address -> follower_subaccount`.
   - Maintains source state, follower state, target positions, target orders, target TWAPs, and
     confidence flags.
   - Does not need one OS thread per slot; async actors with persistent websockets are enough.

3. Execution gateway
   - Single signing/nonce/order layer.
   - Sends subaccount actions using `vaultAddress`.
   - Owns batching, nonce safety, rate-limit throttling, settlement, and ambiguous result handling.

4. Dust accumulator
   - Handles orders below exchange minimum notional.
   - Buckets by `slot + coin + direction + reduceOnly`.
   - Executes accumulated delta only when it reaches current exchange minimum notional.
   - Recomputes against current target state before sending.
   - Entry slippage tolerance discussed: about 20 bps.
   - Risk-reducing corrections may need a looser policy than entries.

5. Reconciler
   - Periodically compares actual follower state against source-scaled target state.
   - Repairs drift from missed events, partial fills, dust accumulation, cancel races, and reconnect
     gaps.
   - Uses reduce-only closes if follower got filled while source did not.

6. Replay simulator
   - Feeds recorded live events through the same slot logic as shadow/live.
   - Used to tune dust handling, slippage, reconnect backfill, cancel/modify races, and source
     selection before any live execution.

## Observable Hyperliquid Data To Use

Hyperliquid exposes enough data to attempt close replication:

- `orderUpdates`
- `userEvents`
- `userFills`
- `userFundings`
- `userNonFundingLedgerUpdates`
- `userTwapSliceFills`
- `userTwapHistory`
- `twapStates`
- `openOrders`
- `clearinghouseState`
- `allDexsClearinghouseState`
- `spotState`
- `webData3`
- `activeAssetData`
- REST `userFillsByTime`
- REST `userTwapSliceFillsByTime`
- REST `portfolio`

Live/shadow engine should prefer intent/state replication:

- Source places limit/trigger order -> follower places scaled equivalent if possible.
- Source places TWAP -> follower places scaled TWAP if possible.
- Source cancels -> follower cancels mapped order/TWAP immediately.
- Source modifies -> follower modifies if still open; otherwise reconcile position state.
- Source fills -> validate target/follower position and repair drift.
- Source deposits/withdrawals/transfers -> update source equity denominator and confidence.
- Source margin/leverage changes -> mirror where meaningful, but still size by target notional.

## Unavoidable Gaps

Even with unified/cross margin, the follower is not literally the source account.

Known differences:

- Latency and different fill prices.
- Minimum notional, tick, and lot restrictions.
- Source may cancel/modify before follower reacts.
- Source may use isolated/cross/portfolio margin or spot collateral in ways a 50 USDC sub cannot
  reproduce exactly.
- Source may deposit/withdraw during a position.
- Some history endpoints are capped.
- WebSocket continuity cannot be trusted without reconnect recovery.

Portfolio/unified margin issue:

- Do not blindly trust one `accountValue` field for every account mode.
- Build an equity-confidence estimator from `spotState`, `allDexsClearinghouseState`,
  `clearinghouseState`, `portfolio`, positions, and ledger changes.
- Mark denominator confidence high/medium/low.
- If confidence is low, either skip the source, reduce risk, or use position-weight replication
  instead of exact account-value replication.

## WebSocket Gap Recovery Requirement

The 10-hour recorder stress run proved reconnects happen and are normal.

Production shadow/live behavior on every disconnect/reconnect:

1. Mark stream confidence degraded.
2. Stop acting on live stream hints for that source.
3. REST backfill ordinary fills with `userFillsByTime` and `aggregateByTime=false`.
4. REST backfill TWAP slice fills with `userTwapSliceFillsByTime`.
5. Use overlap around the disconnect window, not only exact gap timestamps.
6. Refresh source positions, open orders, TWAP states, ledger/equity state.
7. Refresh follower positions and open orders.
8. Reconcile target vs actual.
9. Resume acting on live stream only after recovery is complete.

## User Source Addresses

The operator supplied these 10 target source addresses:

```text
0xb1039883265d21395850d6d9bc4d7d141cc41343
0x0e708a906c47925d07ab25ca55f57be55bf56842
0xcd87ea212314217b6aa64fdffb9954330db5de4f
0x337189f12dccb10013de352f56ba34dc91b580d3
0x8360ca41abec39c46323f90c41b963c7e3251590
0x192dfd9c08cd9e17cc695913bca39b36ec425324
0xf12474d3dc642f9712d94643477affebeebcd738
0x0526345bf8e09eb32256008c2844c8949ee3bb9a
0xc73b427d778bc04728843dc62895b472d7ac1e37
0xf5b0af852e3dedc03b551f7050b616b5c77c7645
```

During the 2026-07-04 live check, only `0x0526345b...` had recent activity among these 10.
Therefore the stress recorder used 5 very active public accounts plus `0x0526345b...`.

Subaccounts were shown in a screenshot, but do not hardcode screenshot addresses without verifying
through Hyperliquid UI/API. Subaccounts do not have private keys; actions are signed by the master
or API wallet with `vaultAddress` set to the subaccount.

## 10-Hour Live Recorder Result

Recorder script:

- `scripts/live_recorder.py`

Foreground launcher:

- `scripts/run-live-recorder.ps1`
- Default duration is now 600 minutes.
- Default profile is `lean`.
- Snapshot interval default is 180 seconds.

Run command:

```powershell
cd "C:\Users\papaa\OneDrive\Документы\copytradehyperliquid\hyperliquid-copytrader"
powershell -ExecutionPolicy Bypass -File .\scripts\run-live-recorder.ps1
```

Completed recording:

- directory: `data/live_recordings/console_20260704-005539`
- duration: exactly 600 minutes
- start: 2026-07-04 00:55:39 local
- end: 2026-07-04 10:55:39 local
- `metrics.final`: `true`
- total size: about 3.12 GB
- JSONL parse errors: 0
- recorder process ended after duration

Recorded accounts:

```text
0xecb63caa47c7c4e77f60f1ce858cf28dc2b82b00
0x023a3d058020fb76cca98f01b3c48c8938a22355
0x7c930969fcf3e5a5c78bcf2e1cefda3f53e3c8fd
0x399965e15d4e61ec3529cc98b7f7ebb93b733336
0xf5d81a135f756ca16544e53c20fc20643ec3ad53
0x0526345bf8e09eb32256008c2844c8949ee3bb9a
```

Final message counts:

- total websocket messages: 1,694,153
- `orderUpdates`: 1,480,644
- `userFills`: 82,206
- `user` events: 86,315
- `twapStates`: 43,805
- `userTwapSliceFills`: 644
- `userTwapHistory`: 152
- `userNonFundingLedgerUpdates`: 121
- `userFundings`: 74
- snapshots: 196-197 per account

Reconnect behavior observed:

- 3 clean WebSocket expirations per address.
- Close reason: `ConnectionClosedOK(Close(code=1000, reason='Expired'), ...)`.
- Reconnect gap: about 5.4-5.7 seconds.
- Max observed data gap: 10.34 seconds.
- This was expected and useful stress data.

Use this dataset to build replay, gap recovery, and shadow copier. It is especially valuable because
the operator's local setup had high ping/unstable connection, which is a useful robustness stress
case before a lower-latency deployment.

## Live Recording Indexer Result

Milestone 1 is now implemented and generated:

- script: `scripts/index_live_recording.py`
- tests: `tests/test_live_recording_indexer.py`
- output: `data/live_recordings/console_20260704-005539/index.json`
- command:

```powershell
python .\scripts\index_live_recording.py .\data\live_recordings\console_20260704-005539
```

Final index result:

- accounts: 6
- event JSONL lines: 1,694,195
- websocket messages: 1,694,153
- control rows: 42
- REST snapshot rows: 1,180
- event bytes: 3,223,482,319
- snapshot bytes: 123,759,295
- required schema errors: 0
- shape warnings: 0
- unexpected websocket channels: 0

Indexed channel message counts:

- `orderUpdates`: 1,480,644 messages, 12,316,750 order items
- `user`: 86,315 messages, 133,262 parsed payload items
- `userFills`: 82,206 messages, 125,640 fill items
- `twapStates`: 43,805 messages, 7,435 TWAP state items
- `userTwapSliceFills`: 644 messages, 5,014 TWAP slice-fill items
- `userTwapHistory`: 152 messages, 296 TWAP history items
- `userNonFundingLedgerUpdates`: 121 messages, 2,399 ledger items
- `userFundings`: 74 messages, 5,222 funding items
- `subscriptionResponse`: 192 messages

Per-account highlights:

| Address | Event rows | Unique fills | Order items | Cancel-like | Reject-like | TWAP IDs | TWAP history | TWAP slices | Ledger |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `0xecb63caa47c7c4e77f60f1ce858cf28dc2b82b00` | 493,679 | 41,373 | 5,771,223 | 2,822,677 | 85,352 | 1 | 8 | 20 | 438 |
| `0x023a3d058020fb76cca98f01b3c48c8938a22355` | 442,461 | 7,898 | 3,775,873 | 1,856,154 | 55,863 | 1 | 40 | 120 | 408 |
| `0x399965e15d4e61ec3529cc98b7f7ebb93b733336` | 376,493 | 16,594 | 1,692,480 | 830,356 | 16,714 | 0 | 0 | 0 | 400 |
| `0xf5d81a135f756ca16544e53c20fc20643ec3ad53` | 362,781 | 57,153 | 1,075,557 | 429,214 | 155,964 | 0 | 0 | 0 | 400 |
| `0x7c930969fcf3e5a5c78bcf2e1cefda3f53e3c8fd` | 10,114 | 6,606 | 154 | 0 | 0 | 79 | 376 | 9,628 | 401 |
| `0x0526345bf8e09eb32256008c2844c8949ee3bb9a` | 8,667 | 322 | 1,463 | 0 | 1,161 | 0 | 0 | 0 | 352 |

Reconnect and lag details from the index:

- Every account had 3 reconnect windows.
- Reconnect gaps were about 5.39-5.66 seconds.
- Max event/control gap by account was 5.63-6.82 seconds after separating REST snapshot cadence.
- Snapshot cadence max gap was about 184-186 seconds, matching the configured 180 second snapshot
  interval plus request time.
- Stream lag averages were roughly 0.71-1.00 seconds; max observed stream lag was 4.742 seconds.

Observed schema notes for replay:

- The `userEvents` subscription arrives as websocket channel `user`.
- The live `user` channel carried `twapHistory` and `twapSliceFills` payloads for
  `0x7c9309...`, duplicating or complementing the dedicated TWAP streams. Treat these as source
  TWAP evidence in replay/shadow, not as malformed data.
- `twapHistory.time` was observed as epoch seconds in this recording, while most other event
  times were epoch milliseconds. The indexer normalizes plausible epoch seconds for lag stats.
- The TWAP-heavy account `0x7c9309...` is the best first replay stress target for TWAP lifecycle,
  slice-fill, and terminal-status behavior.

## Replay Harness Result

Milestone 2 now has a first read-only deterministic event bus:

- script: `scripts/replay_live_recording.py`
- tests: `tests/test_live_recording_replay.py`
- one-account report:
  `data/replays/console_20260704-005539_0x7c930969_replay_report.json`
- one-account emitted events:
  `data/replays/console_20260704-005539_0x7c930969_replay_events.jsonl`
- one-account checkpoint:
  `data/replays/console_20260704-005539_0x7c930969_replay_checkpoint.json`
- bounded all-account sample:
  `data/replays/console_20260704-005539_all_accounts_sample_replay_report.json`

Replay command for the TWAP-heavy account:

```powershell
python .\scripts\replay_live_recording.py `
  .\data\live_recordings\console_20260704-005539 `
  --address 0x7c930969fcf3e5a5c78bcf2e1cefda3f53e3c8fd `
  --out .\data\replays\console_20260704-005539_0x7c930969_replay_report.json `
  --events-out .\data\replays\console_20260704-005539_0x7c930969_replay_events.jsonl `
  --checkpoint .\data\replays\console_20260704-005539_0x7c930969_replay_checkpoint.json `
  --chunk-size 5000
```

Replay implementation details:

- Reads only local recorder JSONL files.
- Does not import the SDK or call `/exchange`.
- Normalizes source events into item-level replay events.
- Sorts deterministically by exchange timestamp when available, otherwise observed timestamp.
- Uses observed timestamp, address, source kind, line number, item index, synthetic flag, and
  event ID as stable tie-breakers.
- Normalizes plausible epoch-second event timestamps, needed for observed `twapHistory.time`.
- Emits synthetic recovery events:
  - `stream_degraded` on websocket error.
  - `reconnect_recovered` on reconnect, with gap duration and recovery decision text.
- Supports cursor checkpoints and resume using the last emitted sort key.
- Supports bounded smoke samples with `--max-records-per-file` and `--limit-events`.
- Uses external sorted chunks so reports do not require loading all normalized events into memory.

Replay report for `0x7c9309...`:

- normalized/emitted events: 23,378
- `exchange_touched`: `false`
- event types:
  - `twap_slice_fill`: 9,628
  - `twap_state`: 7,435
  - `fill`: 3,704
  - `funding`: 1,438
  - `ledger`: 401
  - `twap_history`: 376
  - `snapshot`: 197
  - `order_update`: 154
  - `subscription`: 32
  - `control`: 7
  - synthetic `recovery`: 6
- timestamp sources:
  - exchange: 15,701
  - observed: 7,677
- reconnect recovery decisions:
  - 3 `stream_degraded`
  - 3 `reconnect_recovered`
  - reconnect gaps: 5,604ms, 5,641ms, 5,506ms

Important replay caveat:

- Subscription snapshot payloads can carry old exchange timestamps and repeat after reconnects.
  In the one-account replay, old snapshot ledger rows sorted before many live actions because the
  event bus correctly prefers exchange time. The next state/action layer must treat
  `metadata.is_snapshot` explicitly: use snapshots to seed or refresh state, dedupe them across
  reconnects, and do not blindly turn snapshot items into follower actions.

## Replay Scorecard Classifier Result

The first state/action replay classifier is now implemented:

- script: `scripts/score_replay_events.py`
- tests: `tests/test_replay_scorecard.py`
- report:
  `data/replays/console_20260704-005539_0x7c930969_scorecard_report.json`
- rows:
  `data/replays/console_20260704-005539_0x7c930969_scorecard_rows.jsonl`

Command:

```powershell
python .\scripts\score_replay_events.py `
  .\data\replays\console_20260704-005539_0x7c930969_replay_events.jsonl `
  --out .\data\replays\console_20260704-005539_0x7c930969_scorecard_report.json `
  --rows-out .\data\replays\console_20260704-005539_0x7c930969_scorecard_rows.jsonl
```

Scorecard implementation details:

- Consumes replay event JSONL only; it does not read credentials, import the SDK, or call
  Hyperliquid.
- Classifies source actions, passive subscription snapshots, periodic REST state refreshes,
  account-state context, connection controls, and reconnect recovery rows.
- Dedupes repeated websocket subscription snapshots by stable event content. Duplicates are
  marked `duplicate_snapshot_skipped` and never treated as copyable source actions.
- Keeps periodic REST snapshots as `state_refresh_only`.
- Emits explicit intended follow-up text for every row, such as validate drift, map order intent,
  refresh TWAP state, update equity context, or run REST backfill after reconnect.

Scorecard result for `0x7c9309...`:

- events scored: 23,378
- `exchange_touched`: `false`
- unknown rows: 0
- categories:
  - `source_action`: 13,502
  - `state_refresh`: 7,632
  - `passive_snapshot`: 1,160
  - `account_state`: 1,039
  - `passive_control`: 32
  - `connection_control`: 7
  - `recovery`: 6
- snapshot dedupe:
  - unique subscription snapshots: 681
  - duplicate subscription snapshots skipped: 479
- key source actions:
  - `source_twap_slice_fill`: 9,508
  - `source_fill`: 3,584
  - `source_twap_activated`: 128
  - TWAP terminal rows: 100 `finished`, 8 `terminated`, 20 `error`
  - `source_order_open`: 77
  - `source_order_filled`: 77
- recovery rows:
  - 3 `pause_live_stream_hints`
  - 3 `requires_rest_backfill_and_reconcile`

Important scorecard caveat:

- This classifier explains replay events and intended follow-up; downstream state/policy logic
  should consume the rows instead of reclassifying raw replay events.

## Replay State Tracker Result

The first slot-state replay prototype is now implemented:

- script: `scripts/track_replay_state.py`
- tests: `tests/test_replay_state_tracker.py`
- report:
  `data/replays/console_20260704-005539_0x7c930969_state_report.json`
- facts:
  `data/replays/console_20260704-005539_0x7c930969_state_facts.jsonl`

Command:

```powershell
python .\scripts\track_replay_state.py `
  .\data\replays\console_20260704-005539_0x7c930969_scorecard_rows.jsonl `
  --out .\data\replays\console_20260704-005539_0x7c930969_state_report.json `
  --facts-out .\data\replays\console_20260704-005539_0x7c930969_state_facts.jsonl `
  --slot replay-0x7c930969 `
  --source-address 0x7c930969fcf3e5a5c78bcf2e1cefda3f53e3c8fd
```

State tracker implementation details:

- Consumes scorecard rows only; it does not read credentials, import the SDK, or call Hyperliquid.
- Maintains source order lifecycle, TWAP lifecycle, source fill counts, account/equity context,
  passive snapshot skips, and reconnect recovery state.
- Emits policy-neutral facts for each row so later shadow logic can explain intended actions,
  skipped duplicate snapshots, confidence downgrades, and recovery requirements.
- Keeps follower state explicitly untracked because scorecard rows contain source replay truth only.
- Keeps reconnect recovery fail-closed: a state refresh after reconnect is evidence, but the report
  still leaves `pending_rest_backfill` and `pending_reconcile` true because these rows cannot prove
  follower refresh/backfill completion.

State tracker result for `0x7c9309...`:

- rows processed: 23,378
- facts emitted: 23,378
- `exchange_touched`: `false`
- unknown rows: 0
- source orders: 77 seen, 77 filled, 0 still open, 0 unmatched terminal updates
- TWAP IDs: 64 seen, all terminal at final state
  - final statuses: 50 `finished`, 4 `terminated`, 10 `error`
  - source TWAP terminal event rows: 100 `finished`, 8 `terminated`, 20 `error`
  - TWAP slice fills: 9,508, with 0 missing TWAP IDs
- source fills: 3,584
- source fill notional observations: 3,584, total 18,731,215.78485206 USD
- TWAP slice notional observations: 9,508, total 10,626,918.90208003 USD
- REST snapshots: 197
- latest source `account_value_usd`: 355,307.755873
- final equity confidence: `high`
- recovery: 3 stream degradations and 3 reconnect recoveries; `pending_reconcile` remains `true`

Important state tracker caveat:

- This is still source-state tracking, not a live/shadow follower actor. It has no follower
  positions/open orders. It now preserves source notional metadata for order/fill/TWAP-slice rows,
  but policy sizing and dust accounting live in the separate policy comparator below.

## Replay Policy Comparison Result

The first read-only policy and dust comparator is now implemented:

- script: `scripts/compare_shadow_policies.py`
- tests: `tests/test_shadow_policy_comparison.py`
- default fail-closed report:
  `data/replays/console_20260704-005539_0x7c930969_policy_report.json`
- default fail-closed facts:
  `data/replays/console_20260704-005539_0x7c930969_policy_facts.jsonl`
- analysis-only recovery what-if report:
  `data/replays/console_20260704-005539_0x7c930969_policy_whatif_recovery_report.json`
- analysis-only recovery what-if facts:
  `data/replays/console_20260704-005539_0x7c930969_policy_whatif_recovery_facts.jsonl`

Default fail-closed command:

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

Analysis-only what-if command:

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

Policy comparator implementation details:

- Consumes scorecard rows only; it does not read credentials, import the SDK, or call Hyperliquid.
- Compares `pure_compound` with `fixed_risk_budget` using the latest source REST
  `account_value_usd` as denominator and configurable follower equity/budget.
- Uses the current official Hyperliquid `MinTradeNtl` error-doc value of 10 USD as the default
  perp minimum notional:
  https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/error-responses
- Buckets dust by policy, coin, side, and reduce-only flag. Bucket sends are analysis facts only;
  no exchange intent is sent or authorized.
- Tracks approximate scaled realized net PnL as `closed_pnl_usd - fee_usd` when fill metadata
  contains those fields. This is a sizing comparison, not an exchange-accurate PnL backtest.
- Default behavior is fail-closed: reconnect recovery blocks every policy action until an explicit
  recovery-completion signal exists.
- The `--analysis-clear-recovery-after-rest-snapshot` flag is deliberately labeled what-if. It
  clears recovery after source REST snapshots only to compare sizing/dust behavior in replay; it is
  not valid live recovery proof because follower truth and fill/TWAP backfill completeness are
  absent.

Default fail-closed policy result for `0x7c9309...`:

- rows processed: 23,378
- copyable rows with notional: 13,169
- unknown rows: 0
- `exchange_touched`: `false`
- both policies: 13,169 `blocked_recovery_pending`, 0 sent notional, 0 dust notional
- recovery remains pending: 6 recovery events, 7,576 state refreshes after recovery

Analysis-only recovery what-if result for `0x7c9309...`:

- recovery model: `analysis_clear_recovery_after_rest_snapshot=true`, `not_live_recovery_proof=true`
- analysis recovery clears: 3
- both policies had identical decisions in this run because approximate follower equity fell below
  the 50 USD fixed budget, so pure-compound did not size above the fixed-risk cap.
- decisions per policy:
  - 33 `would_send_now`
  - 184 `would_send_accumulated_dust`
  - 12,952 `would_accumulate_dust`
- target notional sent per policy: 3,193.65691069 USD
- target notional accumulated as dust per policy: 2,689.88570591 USD
- approximate final follower equity per policy: 46.14745979 USD
- approximate realized net PnL per policy: -3.85254021 USD

## Replay Drift Scorecard Result

The first follower-side shadow drift scorer is now implemented:

- script: `scripts/score_shadow_drift.py`
- tests: `tests/test_shadow_drift_scorecard.py`
- default fail-closed follower snapshot:
  `data/replays/console_20260704-005539_shadow_follower_flat_recovery_incomplete.json`
- analysis-only flat follower snapshot:
  `data/replays/console_20260704-005539_shadow_follower_flat_recovery_complete_whatif.json`
- default fail-closed drift report:
  `data/replays/console_20260704-005539_0x7c930969_drift_report.json`
- default fail-closed drift facts:
  `data/replays/console_20260704-005539_0x7c930969_drift_facts.jsonl`
- analysis-only drift report:
  `data/replays/console_20260704-005539_0x7c930969_drift_whatif_recovery_report.json`
- analysis-only drift facts:
  `data/replays/console_20260704-005539_0x7c930969_drift_whatif_recovery_facts.jsonl`
- analysis-only materialized target snapshot:
  `data/replays/console_20260704-005539_0x7c930969_shadow_targets_whatif_recovery.json`

Default fail-closed command:

```powershell
python .\scripts\score_shadow_drift.py `
  .\data\replays\console_20260704-005539_0x7c930969_policy_facts.jsonl `
  .\data\replays\console_20260704-005539_shadow_follower_flat_recovery_incomplete.json `
  --out .\data\replays\console_20260704-005539_0x7c930969_drift_report.json `
  --facts-out .\data\replays\console_20260704-005539_0x7c930969_drift_facts.jsonl `
  --drift-threshold-usd 1
```

Analysis-only what-if command:

```powershell
python .\scripts\score_shadow_drift.py `
  .\data\replays\console_20260704-005539_0x7c930969_policy_whatif_recovery_facts.jsonl `
  .\data\replays\console_20260704-005539_shadow_follower_flat_recovery_complete_whatif.json `
  --out .\data\replays\console_20260704-005539_0x7c930969_drift_whatif_recovery_report.json `
  --facts-out .\data\replays\console_20260704-005539_0x7c930969_drift_whatif_recovery_facts.jsonl `
  --targets-out .\data\replays\console_20260704-005539_0x7c930969_shadow_targets_whatif_recovery.json `
  --drift-threshold-usd 1
```

Drift scorer implementation details:

- Consumes local policy fact JSONL plus a local follower snapshot JSON. It does not read
  credentials, import the SDK, call Hyperliquid, or place/cancel anything.
- Follower snapshots can contain `positions`, `open_orders`, and optional per-policy overrides.
  Positions use `signed_notional_usd` or `notional_usd` plus `side`/`direction`; open orders use
  `notional_usd` plus `side`/`direction`.
- Recovery completion requires all three snapshot booleans:
  `source_backfill_complete`, `follower_refresh_complete`, and `reconcile_complete`.
- If recovery is incomplete, repair intents are blocked even when target/follower exposure is zero.
- Open orders count toward projected exposure, so the scorer can distinguish actual drift from
  `projected_in_sync_position_pending`.
- `--targets-out` writes a first-class target-position snapshot by policy and coin, with signed
  target notional, side, executed/dust/blocked/skipped action counts, and the same
  `read_only=true`, `exchange_touched=false` posture.

Default fail-closed drift result for `0x7c9309...`:

- policy fact rows: 26,338
- global fact rows: 10,209
- recovery complete: `false`
- missing requirements: source backfill, follower refresh, reconcile
- per policy: 13,169 blocked policy rows, 0 executed actions
- drift facts: 2 `blocked_recovery_incomplete`
- repair intents: 2 `do_not_repair_until_recovery_complete`

Analysis-only flat-follower drift result for `0x7c9309...`:

- recovery complete: `true` in the synthetic what-if snapshot only
- target coins per policy: 42
- per policy: 217 executed policy actions, 12,952 dust actions, 13,169 source rows
- materialized target snapshot: 54 target-position coin rows per policy, 42 nonzero target rows
  per policy
- drift facts across both policies:
  - 58 `drift_detected`
  - 26 `in_sync` within the 1 USD threshold
- repair intents across both policies:
  - 58 `would_open_or_place_follower_exposure`
  - 26 `no_repair_needed`
- largest flat-follower target deltas were `xyz:SP500`, `ETH`, `BTC`, and `HYPE`.

Important drift caveat:

- The target snapshot makes replay/shadow target positions explicit, but it is still derived from
  read-only policy facts and is not a full exchange order/TWAP state engine. It is enough to prove
  the follower-truth input model and recovery-gated repair explanations; the next step should feed
  real shadow follower REST snapshots and carry target positions through shared slot state.

## Follower Snapshot Normalizer Result

The first read-only follower REST snapshot normalizer is now implemented:

- script: `scripts/normalize_follower_snapshot.py`
- tests: `tests/test_follower_snapshot_normalizer.py`
- recorded REST snapshot normalized into drift-scorer schema:
  `data/replays/console_20260704-005539_0x7c930969_recorded_rest_snapshot_normalized.json`
- drift report using that normalized snapshot:
  `data/replays/console_20260704-005539_0x7c930969_drift_recorded_rest_snapshot_report.json`
- drift facts using that normalized snapshot:
  `data/replays/console_20260704-005539_0x7c930969_drift_recorded_rest_snapshot_facts.jsonl`

Local recorded-snapshot command:

```powershell
python .\scripts\normalize_follower_snapshot.py `
  --input .\data\live_recordings\console_20260704-005539\snapshots\0x7c930969fcf3e5a5c78bcf2e1cefda3f53e3c8fd.jsonl `
  --out .\data\replays\console_20260704-005539_0x7c930969_recorded_rest_snapshot_normalized.json `
  --slot replay-0x7c930969 `
  --follower-subaccount recorded-source-0x7c930969 `
  --notes "Recorded source REST snapshot normalized into follower schema for parser validation only; not verified follower exchange truth."
```

Optional live read-only fetch shape for a future verified follower subaccount:

```powershell
python .\scripts\normalize_follower_snapshot.py `
  --fetch-address 0x... `
  --out .\data\replays\follower_snapshot.json `
  --slot slot-name `
  --follower-subaccount 0x...
```

The fetch mode posts only read-only `/info` requests for `clearinghouseState` and `openOrders`; it
does not read private keys, sign, call `/exchange`, or place/cancel anything. Hyperliquid's current
official info docs say to query the actual master or subaccount address, not an agent/API wallet:
https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint

Normalizer implementation details:

- Accepts local JSON/JSONL recorder snapshot rows or an explicit read-only `--fetch-address`.
- Converts `clearinghouseState.assetPositions` into signed follower position notional rows.
- Converts `openOrders` into signed projected open-order notional rows.
- Infers `follower_refresh_complete` only when both `clearinghouseState` and `openOrders` payloads
  are successful and parseable.
- Leaves `source_backfill_complete` and `reconcile_complete` false unless explicit CLI flags are
  passed.
- Emits `exchange_touched=false`; fetch mode sets `info_touched=true`.

Recorded snapshot parser result for `0x7c9309...`:

- positions: 52
- open orders: 0
- account value: 355,307.755873 USD
- follower refresh complete: `true`
- source backfill complete: `false`
- reconcile complete: `false`
- warnings: 0
- all 52 positions were short in the latest recorded source REST snapshot.

Drift result using the normalized recorded snapshot:

- policy fact rows: 26,338
- global fact rows: 10,209
- follower positions per policy view: 52
- follower open orders: 0
- recovery complete: `false`
- missing requirements: source backfill and reconcile
- drift facts: 104 `blocked_recovery_incomplete`
- repair intents: 104 `do_not_repair_until_recovery_complete`

Important normalizer caveat:

- The generated artifact is a recorded source account snapshot normalized into the follower schema
  to validate parser compatibility. It is not a verified follower subaccount snapshot. Do not treat
  it as follower exchange truth. A future operator-supplied verified subaccount address is required
  for real shadow follower drift evidence.

## Multi-Slot Plan Validator Result

The first read-only multi-slot plan validator is now implemented:

- script: `scripts/validate_slot_plan.py`
- tests: `tests/test_slot_plan_validator.py`
- example shadow plan: `docs/examples/slot_plan.shadow.example.json`
- example validation report:
  `data/replays/console_20260704-005539_slot_plan_example_report.json`

Command:

```powershell
python .\scripts\validate_slot_plan.py `
  .\docs\examples\slot_plan.shadow.example.json `
  --out .\data\replays\console_20260704-005539_slot_plan_example_report.json
```

Validator implementation details:

- Reads local JSON only; it does not import the SDK, read keys, sign, call `/info`, call
  `/exchange`, or place/cancel anything.
- Emits `read_only=true` and `exchange_touched=false`.
- Validates the intended long-term slot fields: `slot`, `source_address`, `subaccount_address`,
  `sizing_policy`, initial/fixed risk budget fields, coin allowlist or denylist, min-notional,
  dust policy, entry and reduce-only slippage, emergency leverage/capacity guard, expected margin
  and account modes, and equity-confidence policy.
- Rejects missing slots, duplicate slots/sources/subaccounts, malformed addresses, source equal to
  subaccount, embedded secret/private-key fields, missing sizing/risk fields, both allowlist and
  denylist, min-notional below the current official 10 USD `MinTradeNtl` floor, and `live` or
  `mainnet` environments/modes.
- Allows disabled shadow slots with unverified subaccounts, but warns for each one. An enabled slot
  requires `subaccount_verified=true`.

Example validation result:

- slots: 2
- blockers: 0
- warnings: 2
- reason for both warnings: dummy subaccount addresses are deliberately unverified and disabled.

Important validator caveat:

- This is schema and safety validation only. It does not make any subaccount usable for execution,
  and it does not replace the existing preflight/readiness/testnet/live gates. Verified
  subaccount evidence still needs API/UI confirmation before any testnet slot can be consumed by a
  future slot actor.

## Shadow Slot-State Builder Result

The first read-only shared slot-state report builder is now implemented:

- script: `scripts/build_shadow_slot_state.py`
- tests: `tests/test_shadow_slot_state_builder.py`
- report:
  `data/replays/console_20260704-005539_shadow_slot_state_whatif_recovery_report.json`

Command:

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

Builder implementation details:

- Reads local JSON only; it does not import the SDK, read keys, sign, call `/info`, call
  `/exchange`, or place/cancel anything.
- Emits `read_only=true`, `exchange_touched=false`, and `execution_ready=false` for every slot.
- Joins validated slot config, materialized target positions, follower positions, follower open
  orders, source order/TWAP/fill/account summaries, recovery booleans, drift decisions, and
  repair-intent explanations.
- Matches a target snapshot to a plan slot by source address or configured slot name.
- Keeps recovery fail-closed: if source backfill, follower refresh, and reconcile completion are
  not all proven, every position state is `blocked_recovery_incomplete`.
- With `--source-state-report`, pending source recovery also blocks the slot even if the follower
  snapshot is marked recovered.
- With `--source-state-facts`, materializes target order and TWAP intents from source facts,
  including lifecycle status, source notional, intended target action, and the blocked or
  would-evaluate decision reason.
- Order intents include read-only sizing when `source_notional_usd`, latest source account value,
  and follower equity are available. TWAP intents derive `source_notional_usd` by summing
  `source_notional_usd` across `twap_slice_fill_seen` facts and record
  `source_notional_basis="twap_slice_fill_seen_sum"` plus the observation count. Missing sizing
  inputs are listed explicitly instead of guessed.
- Each slot now emits `sizing_context.source_denominator`, and each order/TWAP sizing row repeats a
  serialized `denominator` block. It records source account-value observations, equity confidence,
  `equity_confidence_policy`, denominator decision, and fallback decision. `block_low` blocks
  low-confidence denominator sizing; `degrade_low` computes read-only sizing as
  `computed_low_confidence`.
- Each slot now emits `source_cashflows`. It summarizes source fill/TWAP-slice notional,
  `closed_pnl_usd`, and `fee_usd`, plus account-context funding and ledger counts. It does not
  invent missing ledger/funding amount fields; those remain marked unavailable until the
  source-state facts preserve them.

Generated report result:

- slots: 2
- slot statuses: 2 `blocked`
- matched slot: `slot-01`, source `0x7c9309...`, configured `pure_compound`
- matched slot position states: 54 total, 42 nonzero target positions
- matched slot decisions at 1 USD threshold: 29 `drift_detected`, 25 `in_sync`
- matched source state: 77 source orders, 64 source TWAPs, 9,508 TWAP slice fills, high equity
  confidence, latest source account value 355,307.755873 USD
- matched target lifecycle intents: 77 target order intents and 64 target TWAP intents, all
  `blocked_source_recovery_pending`
- target intent sizing: all 141 lifecycle intents have computed pure-compound sizing using
  synthetic 50 USD follower equity and latest source account value; TWAP source notional is derived
  from summed slice-fill notional
- source denominator: high confidence, 197 account-value observations,
  `decision=use_latest_source_account_value`, `fallback_decision=not_needed`,
  `equity_confidence_policy=block_low`
- source cashflows: 13,092 fill/TWAP-slice cashflow rows, 29,358,134.686932 USD source notional,
  -283,302.069078 USD closed PnL, 5,863.660008 USD recorded fees, and 1,039 account-context rows
  covering 1,038 funding updates and 1 non-funding ledger send. Ledger/funding amounts are
  explicitly unavailable in this artifact.
- matched source blocker: source-state recovery completion is not proven because pending REST
  backfill/reconcile remains true in the source-state report
- blocked slot: `slot-02`, because no target snapshot matched its template source.

Important slot-state caveat:

- The generated report uses a synthetic flat follower snapshot and dummy unverified subaccount
  addresses from the example plan, so it is analysis-only and execution-ineligible. The next
  implementation step is to preserve ledger/funding amount fields in source-state facts, then add
  richer denominator fallback options through this same shared slot-state model.

## Live Recorder Profiles

`lean` profile records actionable streams live and uses REST snapshots for state:

- `orderUpdates`
- `userEvents`
- `userFills`
- `userFundings`
- `userNonFundingLedgerUpdates`
- `userTwapSliceFills`
- `userTwapHistory`
- `twapStates`

`full` profile also streams bulky account state telemetry. It was tested briefly and then stopped
because it was too large for overnight storage. Prefer `lean` for long runs.

## Backtest Work

Backtest script:

- `scripts/backtest_copy_slots.py`

Corrected output:

- `data/backtests/copy10_180d_20260704-000211.csv`
- `data/backtests/copy10_180d_20260704-000211.json`

Setup:

- 10 user-supplied source addresses.
- 180-day read-only public data backtest.
- Initial equity: 50 USD per slot.
- Approximate fill-level simulation using source `closedPnl - fee`, scaled by copied notional over
  source notional.
- Liquidation/zero-equity cap fixed so loss stops at remaining subaccount budget.
- No source history fetch truncation in corrected run.

Strategies compared:

- `risk_budget_50_cap_20x`
- `risk_budget_50_cap_10x`
- `risk_budget_50_cap_5x`
- `compound_cap_10x`
- `fixed_start_ratio_cap_10x`

Important result:

- `risk_budget_50_cap_10x`: start 500 USD total, ending 4,148.89 USD, net +3,648.89 USD, 28,770
  copied fills out of 66,612 source fills, 36,207 skipped dust fills, 413 leverage-capped fills,
  2 dead/zeroed slots, no truncation.
- `compound_cap_10x` produced absurdly large totals in the simple simulator. That does not mean
  compounding is logically wrong; it means compounding makes later risk grow massively and the
  approximate fill-PnL simulator is not sufficient as a live-risk proof.

Backtest caveats:

- Historical fills alone do not fully reconstruct order intent, open unrealized PnL, margin mode,
  liquidation path, manual intervention, or exact source/follower fill slippage.
- Use this script for rough strategy comparison, not live deployment proof.
- The replay simulator built from live recordings is the next higher-fidelity test.

## Leaderboard Scrape Work

Public leaderboard endpoint used:

- `https://stats-data.hyperliquid.xyz/Mainnet/leaderboard`

Generated files:

- `data/scrapes/hyperliquid_top100_30d_roi_min5k_min100k_20260703-224726.csv`
- `data/scrapes/hyperliquid_top100_30d_roi_min5k_min100k_20260703-224726.json`
- `data/scrapes/hyperliquid_top100_30d_roi_min5k_min100k_20260703-224726.txt`

Filter:

- top 100 30-day highest ROI
- account value >= 5,000 USD
- 30-day volume >= 100,000 USD
- TXT contains addresses only

This scrape was used for source discovery and active-account thinking, but live recorder final
selection was based on recent fill activity checks.

## UI And Address Analytics Work

Recent implemented improvements:

- Leaderboard 7D ROI mini charts now represent seven daily points instead of a four-point sparse
  line.
- Address analyzer now has fuller daily buckets and better long-horizon coverage.
- Long trade histories are not cut off as aggressively; bounded paging and partial-data warnings
  are explicit.
- Main PnL chart has more useful bubbles and per-day details.
- Bubble intensity uses blue gradient by trade count; no-trade days use grey.
- Clickable day/bubble details include PnL, trade breakdown, cashflow/no-trade notes, and relevant
  daily context.
- Clicking an already-open bubble collapses details.
- Big drawdowns show more explanation through largest loss/order details and cashflow flags.
- Cash injections/outflows and non-trade account value changes are represented in analysis output.
- UI is more useful for human analysis and less barebone.

Relevant files:

- `src/hyperliquid_copytrader/leaderboard.py`
- `src/hyperliquid_copytrader/address_analysis.py`
- `src/hyperliquid_copytrader/web/templates/index.html`
- `tests/test_leaderboard.py`
- `tests/test_address_analysis.py`
- `tests/test_gui.py`

Latest full verification after the TWAP source-notional, denominator-confidence, and source-cashflow
slot-state work:

```powershell
python -m ruff check .
python -m pytest
```

Result from that pass:

- ruff passed
- pytest passed: 393 passed
- Chrome/local UI verification was not rerun during the denominator-confidence pass

Do not claim a new UI browser verification unless you run it again.

## Running The Dashboard

Typical testnet dashboard run:

```powershell
cd "C:\Users\papaa\OneDrive\Документы\copytradehyperliquid\hyperliquid-copytrader"
$env:HLCT_MODE='testnet'
$env:HLCT_API_PRIVATE_KEY_FILE=(Resolve-Path '.secrets\testnet-api-private-key.txt').Path
.\.venv\Scripts\hl-copytrader.exe serve --mode testnet
```

If port 8080 is busy:

```powershell
$env:HLCT_PORT='8095'
.\.venv\Scripts\hl-copytrader.exe serve --mode testnet
```

Open:

```text
http://127.0.0.1:8080/
```

The repo path contains Cyrillic characters. Prefer quoted PowerShell paths or relative paths from
repo root. A previous Python one-liner failed when an absolute path was mojibaked by console
encoding.

## Suggested Next Build Steps

1. Live-recording indexer
   - Done: `scripts/index_live_recording.py`.
   - Done: generated `data/live_recordings/console_20260704-005539/index.json`.
   - Done: tests in `tests/test_live_recording_indexer.py`.
   - Keep this script read-only; extend it only if replay needs additional derived fields.

2. Build replay harness
   - Done: `scripts/replay_live_recording.py`.
   - Done: deterministic item-level event sorting by exchange timestamp with observed fallback.
   - Done: synthetic reconnect recovery events and checkpoint/resume support.
   - Done: one-account report for `0x7c930969fcf3e5a5c78bcf2e1cefda3f53e3c8fd`.
   - Done: `scripts/score_replay_events.py` classifies source actions, passive snapshots, recovery
     rows, and account-state context, with duplicate subscription snapshot skipping.
   - Done: source/follower state tracking, policy-aware shadow target rows, and slot-state lifecycle
     intents now build on top of the scorecard output.

3. Define multi-slot config
   - Done: `scripts/validate_slot_plan.py` validates the richer offline plan schema.
   - Done: `docs/examples/slot_plan.shadow.example.json` provides a disabled shadow template.
   - Done: duplicate slots/sources/subaccounts, malformed addresses, live/mainnet modes, secret
     fields, missing sizing/risk fields, low min-notional, and ambiguous coin filters are blocked.
   - Done: validated slot records are passed into replay/shadow state; UI/API-verified subaccount
     evidence is still required before any testnet slot can become enabled.

4. Implement source/follower state model
   - positions
   - open orders
   - TWAP states
   - ledger/cashflows
   - Done: account value/equity confidence denominator decisions in slot-state sizing
   - margin/leverage metadata

5. Implement dust accumulator
   - accumulate sub-minimum target deltas
   - execute when valid
   - recompute before sending
   - expire stale deltas
   - separate entry vs reduce-only slippage behavior

6. Implement reconnect recovery
   - Use REST fill and TWAP backfill on reconnect.
   - Refresh source and follower state before resuming.
   - Record recovery reports.

7. Implement shadow engine
   - No orders.
   - For every source action, calculate what follower would do.
   - Compare intended follower state vs source-scaled target state.
   - Report skipped dust, slippage blocks, reconnect recovery, drift, and false fills.

8. Replay stress data before live
   - First use the 10-hour dataset.
   - Then record more active accounts if needed.
   - Tune policies against real order/TWAP/cancel bursts.

9. Only after shadow looks sane, test on testnet
   - Preserve existing preflight/readiness/canary workflow.
   - Confirm flat cleanup, no open orders, no pending intents.

10. Only after explicit operator approval, design mainnet subaccount execution
    - Verify subaccount addresses through API/UI.
    - Verify API wallet permissions and `vaultAddress` behavior.
    - Start with tiny controlled scope.

## Useful Commands

Run recorder foreground:

```powershell
cd "C:\Users\papaa\OneDrive\Документы\copytradehyperliquid\hyperliquid-copytrader"
powershell -ExecutionPolicy Bypass -File .\scripts\run-live-recorder.ps1
```

Run shorter recorder:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\run-live-recorder.ps1 -DurationMin 60
```

Monitor recorder metrics:

```powershell
Get-Content .\data\live_recordings\console_20260704-005539\metrics.json
```

Check if recorder is running:

```powershell
Get-CimInstance Win32_Process |
  Where-Object { $_.CommandLine -like '*scripts\live_recorder.py*' -or $_.CommandLine -like '*scripts/live_recorder.py*' } |
  Select-Object ProcessId,CommandLine
```

Run backtest:

```powershell
python .\scripts\backtest_copy_slots.py --days 180 --equity 50 --max-pages 30 --timeout-s 20
```

Index the 10-hour live recording:

```powershell
python .\scripts\index_live_recording.py .\data\live_recordings\console_20260704-005539
```

Replay one source account:

```powershell
python .\scripts\replay_live_recording.py `
  .\data\live_recordings\console_20260704-005539 `
  --address 0x7c930969fcf3e5a5c78bcf2e1cefda3f53e3c8fd `
  --out .\data\replays\console_20260704-005539_0x7c930969_replay_report.json
```

Replay a bounded all-account smoke sample:

```powershell
python .\scripts\replay_live_recording.py `
  .\data\live_recordings\console_20260704-005539 `
  --max-records-per-file 20 `
  --limit-events 50 `
  --out .\data\replays\console_20260704-005539_all_accounts_sample_replay_report.json
```

Classify replay events into scorecard rows:

```powershell
python .\scripts\score_replay_events.py `
  .\data\replays\console_20260704-005539_0x7c930969_replay_events.jsonl `
  --out .\data\replays\console_20260704-005539_0x7c930969_scorecard_report.json `
  --rows-out .\data\replays\console_20260704-005539_0x7c930969_scorecard_rows.jsonl
```

Validate the example multi-slot shadow plan:

```powershell
python .\scripts\validate_slot_plan.py `
  .\docs\examples\slot_plan.shadow.example.json `
  --out .\data\replays\console_20260704-005539_slot_plan_example_report.json
```

Build the shared shadow slot-state report:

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

Quality checks:

```powershell
python -m ruff check .
python -m pytest
```

## Current Dirty Worktree Note

The worktree has many modified/untracked files from the broader project work. Do not revert
anything unless explicitly asked. Treat existing changes as user/agent work and inspect before
editing.

Key newer files from this phase:

- `scripts/backtest_copy_slots.py`
- `scripts/index_live_recording.py`
- `scripts/live_recorder.py`
- `scripts/replay_live_recording.py`
- `scripts/run-live-recorder.ps1`
- `scripts/score_replay_events.py`
- `scripts/build_shadow_slot_state.py`
- `scripts/validate_slot_plan.py`
- `docs/examples/slot_plan.shadow.example.json`
- `data/backtests/copy10_180d_20260704-000211.csv`
- `data/backtests/copy10_180d_20260704-000211.json`
- `data/live_recordings/console_20260704-005539`
- `data/live_recordings/console_20260704-005539/index.json`
- `data/replays/console_20260704-005539_0x7c930969_replay_report.json`
- `data/replays/console_20260704-005539_0x7c930969_replay_events.jsonl`
- `data/replays/console_20260704-005539_0x7c930969_replay_checkpoint.json`
- `data/replays/console_20260704-005539_0x7c930969_scorecard_report.json`
- `data/replays/console_20260704-005539_0x7c930969_scorecard_rows.jsonl`
- `data/replays/console_20260704-005539_all_accounts_sample_replay_report.json`
- `data/replays/console_20260704-005539_0x7c930969_shadow_targets_whatif_recovery.json`
- `data/replays/console_20260704-005539_shadow_slot_state_whatif_recovery_report.json`
- `data/replays/console_20260704-005539_slot_plan_example_report.json`
- `data/scrapes/hyperliquid_top100_30d_roi_min5k_min100k_20260703-224726.txt`
- `tests/test_live_recording_indexer.py`
- `tests/test_live_recording_replay.py`
- `tests/test_replay_scorecard.py`
- `tests/test_shadow_slot_state_builder.py`
- `tests/test_slot_plan_validator.py`

## What Not To Do Next

- Do not jump straight from recorder data to live orders.
- Do not rely only on websocket events without REST backfill after reconnect.
- Do not hardcode min order size as 1 USD; derive from exchange metadata/errors and handle current
  Hyperliquid constraints.
- Do not use a single global account ratio across all subaccounts.
- Do not assume screenshot subaccount addresses are verified execution targets.
- Do not treat account value as high-confidence for portfolio/unified margin cases until the
  estimator is implemented.
- Do not round every dust trade up to minimum notional by default; that overweights tiny source
  trades.
- Do not ignore cancel/modify races. If follower fills and source does not, reconcile and close the
  unintended follower exposure.

## Mental Model For Future Agents

The operator is not asking for a generic conservative bot. They want a close behavioral copy system
with practical safeguards around market microstructure, data gaps, and exchange constraints.

The right path is:

```text
record real active accounts -> replay exact event streams -> build shadow copier -> stress gap and
dust logic -> compare policies -> testnet canary -> controlled subaccount live
```

Keep the implementation honest by making every mismatch visible:

- source action observed
- target follower action
- reason if skipped
- dust accumulated
- slippage block
- reconnect recovery
- REST backfill range
- equity denominator confidence
- follower drift
- reconcile action that would be sent

That visibility is what will make the eventual live copier debuggable instead of mysterious.
