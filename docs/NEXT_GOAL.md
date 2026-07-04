# Next Goal

Build the next read-only layer for the Hyperliquid copytrader: a live-recording indexer and replay foundation that turns `data/live_recordings/console_20260704-005539` into deterministic, inspectable evidence for future shadow copying.

Constraints:

- Do not place mainnet orders.
- Do not request, print, or store private keys.
- Keep existing fail-closed gates intact.
- Work only in read-only analytics, replay, shadow, or explicit testnet paths.
- Preserve the operator preference for close behavioral copying: ratio recalculated per source action, with both `pure_compound` and `fixed_risk_budget` policies visible.

Deliverables:

- Streaming JSONL indexer for the 10-hour recording that reports per-account/channel counts, first/last timestamps, symbols, order lifecycle patterns, TWAP usage, cancel/modify rates, reconnect windows, ledger/cashflow activity, malformed schemas, and activity by source.
- Machine-readable index output under the recording directory.
- Replay event bus design or first implementation that feeds recorded events in deterministic timestamp order without touching `/exchange`.
- Tests with small fixtures for malformed rows, ordering, reconnect gaps, and idempotent reruns.
- Updated docs explaining how to run the indexer/replay and how results should gate later shadow/testnet work.

Success criteria:

- `python -m ruff check .` passes.
- `python -m pytest` passes.
- The indexer can process the local recording without loading the full 3GB dataset into memory.
- Output makes every mismatch or unsupported schema visible instead of silently skipping it.
- The next agent can proceed from the generated summary into state-aware shadow slot logic, dust policy, and reconnect recovery.
