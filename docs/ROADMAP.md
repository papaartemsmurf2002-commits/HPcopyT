# Hyperliquid Copytrader Roadmap

Last updated: 2026-07-04

This roadmap continues from `docs/NEXT_AGENT_HANDOFF.md`. It keeps the project read-only,
replay, shadow, or testnet until the operator explicitly asks for a mainnet phase.

## Simple Pass

Local verification run on 2026-07-04:

- `python -m ruff check .` passed.
- `python -m pytest` passed: 393 tests.
- The 10-hour live recording exists at `data/live_recordings/console_20260704-005539`.
- Recorder metrics show `final: true`, 36,000 seconds uptime, 1,694,153 websocket messages,
  1,480,644 `orderUpdates`, 82,206 `userFills`, 86,315 `user` events, 43,805 `twapStates`,
  644 `userTwapSliceFills`, and 196-197 REST snapshot cycles per account.
- The live-recording indexer exists at `scripts/index_live_recording.py` with fixture coverage in
  `tests/test_live_recording_indexer.py`.
- The generated index exists at `data/live_recordings/console_20260704-005539/index.json`.
  It parsed 1,694,195 event lines plus 1,180 REST snapshots with 0 required schema errors,
  0 shape warnings, and 0 unexpected websocket channels.
- The index found 12,316,750 order-update items, 125,640 direct `userFills` items, 133,262
  `user` payload items, 7,435 TWAP state items, 5,014 direct TWAP slice-fill items, and
  2,399 non-funding ledger items.
- Replay should start with `0x7c930969fcf3e5a5c78bcf2e1cefda3f53e3c8fd` because it has the
  richest TWAP activity in the recording: 79 TWAP IDs, 376 TWAP history items, and 9,628 TWAP
  slice fills.
- The first deterministic replay event bus exists at `scripts/replay_live_recording.py` with
  fixture coverage in `tests/test_live_recording_replay.py`.
- The first one-account replay report exists at
  `data/replays/console_20260704-005539_0x7c930969_replay_report.json`.
  It emitted 23,378 normalized read-only replay events for `0x7c9309...`, including 9,628 TWAP
  slice fills, 7,435 TWAP state items, 376 TWAP history items, and 6 synthetic recovery events.
- The first replay scorecard classifier exists at `scripts/score_replay_events.py` with fixture
  coverage in `tests/test_replay_scorecard.py`.
- The first scorecard report exists at
  `data/replays/console_20260704-005539_0x7c930969_scorecard_report.json`.
  It scored all 23,378 TWAP-heavy replay events with 0 unknown rows, 13,502 source-action rows,
  7,632 state-refresh rows, 1,160 passive snapshot rows, 1,039 account-state rows, and 6 recovery
  rows.
- The scorecard deduped 479 repeated websocket subscription snapshot items and kept 681 unique
  subscription snapshot items as passive state seed/refresh evidence.
- The first replay state tracker exists at `scripts/track_replay_state.py` with fixture coverage in
  `tests/test_replay_state_tracker.py`.
- The first state report exists at
  `data/replays/console_20260704-005539_0x7c930969_state_report.json`.
  It processed all 23,378 scorecard rows, emitted 23,378 policy-neutral facts, tracked 77 source
  orders to filled terminal state, tracked 64 TWAP IDs to terminal state, kept 0 unknown rows, and
  left reconnect recovery pending because follower refresh/backfill completion is not proven by
  source replay rows.
- Replay metadata now preserves order/fill/TWAP-slice price, size, notional, fee, and closed-PnL
  fields when present, so downstream shadow logic can size from actual recorded source actions.
- The first replay policy comparator exists at `scripts/compare_shadow_policies.py` with fixture
  coverage in `tests/test_shadow_policy_comparison.py`.
- The default fail-closed policy report exists at
  `data/replays/console_20260704-005539_0x7c930969_policy_report.json`. It processed all 23,378
  rows and blocked all 13,169 copyable source-notional rows because reconnect recovery has no
  follower/backfill completion proof in the replay.
- The analysis-only recovery what-if report exists at
  `data/replays/console_20260704-005539_0x7c930969_policy_whatif_recovery_report.json`. It is not
  live recovery evidence, but it compares sizing/dust behavior after source REST snapshots:
  33 immediate sends, 184 accumulated-dust sends, 12,952 dust accumulations, 3,193.65691069 USD
  target notional sent, and 2,689.88570591 USD target notional accumulated as dust per policy.
- The first replay drift scorer exists at `scripts/score_shadow_drift.py` with fixture coverage in
  `tests/test_shadow_drift_scorecard.py`.
- The default fail-closed drift report exists at
  `data/replays/console_20260704-005539_0x7c930969_drift_report.json`. It consumes policy facts
  plus an incomplete synthetic follower snapshot and emits 2 `blocked_recovery_incomplete` facts,
  one per policy.
- The analysis-only flat-follower drift report exists at
  `data/replays/console_20260704-005539_0x7c930969_drift_whatif_recovery_report.json`. It is not
  exchange truth, but it proves follower snapshot ingestion, open-order projection logic, drift
  classification, and repair-intent explanations. With a 1 USD threshold it found 58 drift facts
  and 26 in-sync facts across the two policies.
- The first materialized shadow target snapshot exists at
  `data/replays/console_20260704-005539_0x7c930969_shadow_targets_whatif_recovery.json`. It is
  read-only and exchange-untouched, and it exposes 54 target-position coin rows per policy, 42
  nonzero target rows per policy, side, signed target notional, and executed/dust action counts.
- The first shared shadow slot-state builder exists at `scripts/build_shadow_slot_state.py` with
  fixture coverage in `tests/test_shadow_slot_state_builder.py`.
- The first slot-state report exists at
  `data/replays/console_20260704-005539_shadow_slot_state_whatif_recovery_report.json`. It joins
  the validated example slot plan, materialized target snapshot, source-state report, and
  synthetic follower snapshot into 2 blocked slot states. The matched replay slot carries 77
  source orders, 64 source TWAPs, 9,508 TWAP slice fills, high source equity confidence, 54
  pure-compound target-position states, 42 nonzero target positions, 29 drift rows, and 25 in-sync
  rows under a 1 USD threshold. It also materializes 77 target order intents and 64 target TWAP
  intents from source-state facts, all `blocked_source_recovery_pending`. All 77 order intents have
  computed pure-compound sizing; all 64 TWAP intents now derive source notional from summed
  `twap_slice_fill_seen` notional and have computed sizing too. Slot and intent sizing now expose
  source denominator confidence and the `block_low`/`degrade_low` decision path. It also summarizes
  13,092 fill/TWAP-slice cashflow rows, 1,039 funding/ledger account-context rows, and explicitly
  marks ledger/funding amount fields unavailable until source-state facts preserve them. It remains
  blocked because the attached source-state report still has pending source backfill/reconcile.
- The first follower REST snapshot normalizer exists at `scripts/normalize_follower_snapshot.py`
  with fixture coverage in `tests/test_follower_snapshot_normalizer.py`.
- The normalized recorded REST snapshot exists at
  `data/replays/console_20260704-005539_0x7c930969_recorded_rest_snapshot_normalized.json`.
  It converted the latest recorded REST snapshot into the drift-scorer follower schema with 52
  positions, 0 open orders, account value 355,307.755873 USD, and 0 warnings. This validates parser
  compatibility but is not verified follower truth because it is a recorded source account.
- The drift report using the normalized recorded REST snapshot exists at
  `data/replays/console_20260704-005539_0x7c930969_drift_recorded_rest_snapshot_report.json`.
  It emitted 104 `blocked_recovery_incomplete` facts and 104
  `do_not_repair_until_recovery_complete` intents because source backfill and reconcile completion
  were not proven.
- The first multi-slot plan validator exists at `scripts/validate_slot_plan.py` with fixture
  coverage in `tests/test_slot_plan_validator.py`.
- The shadow slot-plan example exists at `docs/examples/slot_plan.shadow.example.json`, and its
  validation report exists at
  `data/replays/console_20260704-005539_slot_plan_example_report.json`. It validates 2 disabled
  shadow slots with 0 blockers and 2 expected warnings for unverified dummy subaccounts.
- The corrected 180-day backtest exists at
  `data/backtests/copy10_180d_20260704-000211.json`.
- Aggregate backtest warning: `risk_budget_50_cap_10x` ended at about 4,148.89 USD from
  500 USD total start, but it skipped 36,207 dust fills and zeroed 2 slots. `compound_cap_10x`
  produced unrealistic explosive growth, so replay and shadow evidence must precede live risk.

## Research Anchors

Official sources checked on 2026-07-04:

- Hyperliquid API overview:
  https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api
- Info endpoint:
  https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint
- WebSocket subscriptions:
  https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/websocket/subscriptions
- WebSocket timeouts and heartbeats:
  https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/websocket/timeouts-and-heartbeats
- Exchange endpoint:
  https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/exchange-endpoint
- Error responses:
  https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/error-responses
- Rate limits and user limits:
  https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/rate-limits-and-user-limits
- Official Python SDK:
  https://github.com/hyperliquid-dex/hyperliquid-python-sdk

Current implications:

- Query account state with the actual master, subaccount, or vault address, not an API wallet.
- Use official SDK signing for exchange actions. Subaccounts and vaults have no private keys;
  actions must be signed by the master/API wallet path with `vaultAddress` set to the target.
- Websocket streams expose the needed source signals: `orderUpdates`, `userEvents`,
  `userFills`, `userFundings`, `userNonFundingLedgerUpdates`, `activeAssetData`,
  `userTwapSliceFills`, `userTwapHistory`, `twapStates`, `openOrders`,
  `clearinghouseState`, `spotState`, and `allDexsClearinghouseState`.
- The server can close idle websocket connections after 60 seconds without outbound messages;
  low-volume streams need ping/pong heartbeats.
- REST time-range pagination and history caps matter. `userFillsByTime` returns at most 2,000
  fills per response and only the 10,000 most recent fills are available.
- Perp orders below current minimum notional are rejected. Official error docs currently list
  `MinTradeNtl` as a $10 minimum order value.
- Rate budgets shape architecture: 1,200 REST weight/min/IP, 10 websocket connections,
  10 unique users across user-specific websocket subscriptions, 1,000 subscriptions, and
  2,000 client-sent websocket messages/minute. Address-based action limits are per user, with
  subaccounts treated separately.

## Non-Negotiable Safety

- Do not place mainnet orders from this roadmap.
- Do not request, print, persist, or invent private keys.
- Keep kill switch, safe mode, resume gates, runtime lease, circuit breaker, action rate
  counters, settlement, and dead-man cancel behavior authoritative.
- Public analytics, scrapers, recorders, indexers, replay, and shadow must remain read-only.
- Any eventual subaccount execution must use the official signer path and `vaultAddress`.
- Mainnet work requires a separate explicit operator request, fresh preflight, verified
  subaccount addresses, canary evidence, and visible rollback steps.

## Architecture Direction

The live copier should be state-aware and action-aware, not fill-only:

- One logical slot per `source_address -> follower_subaccount`.
- One execution gateway for signing, nonce control, batching, throttling, settlement, and
  ambiguous exchange responses.
- Source action stream plus periodic REST truth.
- Slot-local source state, follower state, target positions, target orders, target TWAPs, dust
  buckets, and confidence flags.
- Replay and shadow use the same slot decision logic as later testnet/live paths.
- Emergency risk guards are separate from sizing policy. A selected `pure_compound` policy should
  not be silently converted into fixed-cap sizing.

## Milestones

### 1. Live-Recording Indexer

Status: complete.

Read-only indexer for `data/live_recordings/console_20260704-005539`:

- script: `scripts/index_live_recording.py`
- tests: `tests/test_live_recording_indexer.py`
- generated summary: `data/live_recordings/console_20260704-005539/index.json`

Deliverables:

- Done: streaming JSONL parser that does not load the full 3GB recording into memory.
- Done: per-account/channel counts, first/last timestamps, malformed schema report, event lag summary,
  reconnect windows, symbol activity, order status transitions, TWAP usage, cancel/modify rates,
  and ledger/cashflow events.
- Done: machine-readable summary at `data/live_recordings/console_20260704-005539/index.json`.
- Done: tests using small JSONL fixtures.

Acceptance:

- Done: the indexer exits nonzero on malformed required fields.
- Done: it can be rerun idempotently.
- Done: it produces enough detail to choose which streams need first-class replay support.

Important findings:

- `userEvents` subscription data arrives as websocket channel `user`.
- The live `user` channel can carry `twapHistory` and `twapSliceFills` payloads; replay/shadow
  should treat those as TWAP evidence instead of ignoring them.
- `twapHistory.time` appeared as epoch seconds in the recording, while most other event times were
  epoch milliseconds. Replay ordering must normalize timestamp units carefully.
- REST snapshot cadence is intentionally separated from event/control gap reporting in the index.

### 2. Replay Harness

Status: first event-bus, scorecard-classifier, source-state tracker, policy/dust comparator,
  synthetic follower drift-scorer, first-class target snapshot, and REST snapshot normalizer passes
  complete; verified follower snapshot collection, shared slot target state, and live-grade recovery
  completion remain next.

Build a replay event bus over recorded JSONL events.

Deliverables:

- Done: merge events across accounts by exchange timestamp with observed-time fallback and stable tie
  breaking.
- Done: gap injection to simulate websocket expiry and reconnect windows.
- Done: replay cursor checkpoints so long runs can resume.
- Done: CLI/report mode for bounded samples and one full recorded account.
- Done: state/action classifier over replay event JSONL.
- Done: snapshot seed/refresh vs duplicate-snapshot skip classification.
- Done: source order/TWAP/fill/equity-context state tracking over scorecard rows.
- Done: policy-neutral state facts for actions, skips, confidence downgrades, and recovery rows.
- Done: order/fill/TWAP-slice notional preservation for replay scorecards.
- Done: pure-compound versus fixed-risk-budget comparison over scorecard rows.
- Done: first min-notional dust bucket accounting by policy, coin, side, and reduce-only flag.
- Done: follower snapshot schema for replay drift scoring.
- Done: first drift facts and recovery-gated repair-intent explanations.
- Done: REST `clearinghouseState` and `openOrders` normalizer into follower snapshot schema.
- Done: materialized target-position snapshot artifact from policy decision facts.
- Remaining: verified follower subaccount snapshot collection, live-grade recovery completion
  reports, and shared slot target state that models positions, orders, and TWAPs together.

Acceptance:

- Done: replay never touches `/exchange`; generated reports include `exchange_touched: false`.
- Done: same input and policy produce deterministic reports, covered by fixture tests.
- Done: reconnect gaps trigger degraded-confidence and recovery decision rows in the report.

Important findings:

- Item-level sorting by exchange time exposes old subscription snapshot payloads before live
  actions. This is correct for an event bus but unsafe for a copier unless the next layer treats
  `metadata.is_snapshot` as state seed/refresh evidence, not as a new source action.
- The scorecard classifier now marks those rows as passive snapshots and dedupes repeated
  subscription snapshots across reconnects.
- The source-state tracker now consumes scorecard rows, not raw replay events, and leaves recovery
  pending after reconnect because source-only rows cannot prove follower refresh/backfill
  completion.
- The policy comparator defaults to that same fail-closed recovery posture. Its what-if recovery
  flag is explicitly analysis-only and must not be treated as live recovery proof.
- The drift scorer also blocks repair intent until source backfill, follower refresh, and reconcile
  completion are all present in the follower snapshot.
- The snapshot normalizer infers follower refresh from `clearinghouseState` and `openOrders`, but
  never infers source backfill or reconcile completion.
- A bounded all-account sample report exists at
  `data/replays/console_20260704-005539_all_accounts_sample_replay_report.json`.

### 3. Multi-Slot Config Model

Status: first offline validator pass complete; runtime slot actor integration remains pending.

Define explicit slot config before implementing live behavior.

Required fields:

- `slot`
- `source_address`
- `subaccount_address`
- `sizing_policy`: `pure_compound` or `fixed_risk_budget`
- `initial_budget_usd` and optional fixed risk budget
- allowed coins or denylist
- min-notional and dust policy
- entry and reduce-only slippage thresholds
- max emergency leverage/capacity guard
- expected margin/account mode and equity-confidence policy

Acceptance:

- Done: offline plan validation rejects missing slots, duplicate slots/sources/subaccounts,
  malformed addresses, unsafe live/mainnet combinations, embedded secret fields, missing sizing
  fields, ambiguous coin filters, and min-notional below the current official 10 USD floor.
- Done: disabled shadow slots can be represented before subaccount verification, but the report
  warns for each unverified subaccount and blocks enabled slots without `subaccount_verified=true`.
- Remaining: wire validated slot plans into shared replay/shadow state and require API/UI
  subaccount verification before any testnet execution path can consume a slot.

### 4. Source/Follower State Model

Status: first read-only slot-state report pass complete; full shared state engine remains pending.

Create a state model shared by replay, shadow, and future execution.

Track:

- Positions, open orders, TWAP states, ledger/cashflows, account value, spot/perp balances,
  leverage/capacity metadata, last trusted stream timestamp, and denominator confidence.
- Source intent: place, cancel, modify, TWAP, fill-confirmation, deposit/withdrawal, leverage or
  margin change.
- Follower mapped intent and actual follower truth.

Acceptance:

- Done: first report joins validated slot config, materialized target positions, follower positions,
  follower open orders, source order/TWAP/fill/account summaries, recovery booleans, drift
  decisions, and repair-intent explanations.
- Done: source-state facts now materialize target order and target TWAP intents with lifecycle
  status, intended target action, and recovery-gated decision reasons.
- Done: order and TWAP intents now include read-only scaled sizing fields when source notional,
  source account value, and follower equity are available. TWAP source notional is derived from
  summed `twap_slice_fill_seen` facts and exposes its derivation basis and observation count.
- Done: slot-state sizing now records source account-value denominator confidence, the configured
  equity-confidence policy, and fallback/block/degrade decisions.
- Done: slot-state now records source fill/TWAP-slice cashflow summaries and funding/ledger
  account-context counts without inventing unavailable ledger/funding amounts.
- Done: the report remains read-only, exchange-untouched, and explicitly marks all slots
  `execution_ready=false`.
- Done: incomplete recovery blocks position repair decisions.
- Remaining: preserve ledger/funding amount fields in source-state facts, add richer denominator
  fallback options, and carry margin/leverage metadata through the same shared slot-state model.

### 5. Dust And Precision Policy

Implement dust handling as a first-class component.

Rules:

- Derive tick, lot, and notional constraints from exchange metadata/errors.
- Bucket dust by `slot + coin + direction + reduceOnly`.
- Do not round every tiny source trade up to the minimum by default.
- Execute accumulated deltas only after recomputing against current target state.
- Keep entry slippage around the discussed 20 bps default; risk-reducing corrections may use a
  separate looser policy.

Acceptance:

- Unit tests cover min-notional accumulation, stale bucket expiry, reduce-only corrections,
  position flips, and source reversal before dust reaches executable size.

### 6. Reconnect Recovery

Make disconnect recovery a blocking state transition.

Required sequence:

- Mark confidence degraded.
- Stop acting on live stream hints.
- Backfill ordinary fills with `userFillsByTime` and `aggregateByTime=false`.
- Backfill TWAP slice fills with `userTwapSliceFillsByTime`.
- Use overlap around disconnect windows.
- Refresh source positions, open orders, TWAP states, ledger/equity state.
- Refresh follower positions and open orders.
- Reconcile target vs actual.
- Resume only after a recovery report is written.

Acceptance:

- Recovery reports include backfill ranges, inserted events, skipped duplicates, snapshot times,
  drift, and final confidence.
- Page caps or incomplete windows fail closed.

### 7. Shadow Slot Actor

Run the copy engine without placing orders.

Deliverables:

- One async logical actor per slot.
- Source action to target follower action mapping for limit, trigger, cancel, modify, TWAP, fills,
  ledger changes, and leverage/capacity changes.
- Shadow journal rows that explain every would-send, would-skip, dust bucket, slippage block,
  reconnect recovery, equity-confidence downgrade, and drift repair.

Acceptance:

- The operator can inspect why each source action did or did not produce a follower action.
- Replay and live-shadow produce comparable scorecards.

### 8. Replay Scorecards And Source Selection

Use the 10-hour data before any exchange-mode canary.

Metrics:

- Drift notional and size by slot/coin.
- Missed/late action count.
- Dust accumulated, executed, expired, and over/under exposure.
- Cancel/modify race outcomes.
- TWAP replication quality.
- Recovery duration and post-recovery mismatch.
- Source equity confidence.
- Policy comparison: `pure_compound` vs `fixed_risk_budget`.

Acceptance:

- At least one full 10-hour replay completes.
- Failure cases are categorized, not hidden in aggregate PnL.
- Risky sources can be excluded before testnet.

### 9. Testnet Canary

Only after shadow/replay evidence looks sane, run controlled testnet work.

Scope:

- Start with one verified source/subaccount slot.
- Use the existing preflight, readiness, kill-switch, runtime lease, action deadlines,
  scheduled-cancel, settlement, and flat-cleanup workflow.
- Exercise subaccount action targeting with `vaultAddress`.
- Keep order sizes tiny and intentional.

Acceptance:

- Canary exits flat, with no open orders and no unresolved pending intents.
- Settlement proves terminal exchange truth for every placed/canceled cloid.
- Any ambiguity leaves safe mode active.

### 10. Mainnet Design Gate

This is not authorized by the handoff. Treat it as a future design gate only.

Before mainnet:

- Operator explicitly requests mainnet in a new instruction.
- All 10 subaccount addresses are verified through Hyperliquid UI/API.
- API wallet permissions and `vaultAddress` behavior are verified.
- Monitoring and alerting are live.
- First phase uses tiny controlled scope and a written rollback.
- Every slot has independent stop/disable controls.

## Immediate Next Task

Extend the source-state facts to preserve ledger/funding amount fields, then carry those richer
cashflow amounts and denominator fallback options alongside the position, lifecycle intent, and
denominator-confidence state the slot-state report now emits. When a verified follower subaccount
address is available, use
`scripts/normalize_follower_snapshot.py --fetch-address` to collect real read-only shadow follower
snapshots and feed them into `scripts/score_shadow_drift.py`. Do not mark repair intent actionable
until a recovery-completion report proves source backfill, follower refresh, and reconcile
completion.
