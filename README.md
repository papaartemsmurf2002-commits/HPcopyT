# Hyperliquid Copytrader

Standalone Python 3.11+ copy-trading system for observing source wallet
`0xcf7c4feb434751146a48b895e96caeb15838f92c` and producing deterministic
best-effort follower intents.

It never claims perfect copying. It fails closed on stale data, unsupported symbols,
ambiguous exchange responses, manual exchange-side intervention, rate limits, precision
errors, margin errors, unsupported account abstraction modes, portfolio exposure cap breaches,
and missing preflight requirements.

## Modes

- `shadow`: observe source state and journal intended follower deltas only.
- `paper`: run the same intent model against a deterministic paper follower.
- `testnet`: requires credentials, nonzero risk caps, and preflight.
- `live`: blocked by default. Requires `HLCT_LIVE_ENABLE=true`,
  `HLCT_CONFIRM_MAINNET_LIVE=true`, credentials, nonzero caps, and preflight.

## Quick Start

```powershell
python -m venv .venv
. .\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
Copy-Item .env.example .env
hl-copytrader preflight
hl-copytrader verify
hl-copytrader readiness
hl-copytrader run --mode shadow --once
hl-copytrader settle-pending --mode testnet
hl-copytrader serve
python -m pytest
python -m ruff check .
python -m build
```

The GUI defaults to http://127.0.0.1:8080.

Create the configured kill-switch file, default `data/KILL_SWITCH`, to block all non-shadow
execution immediately. Remove it only after reconciling and understanding the incident.

Risk controls include a per-symbol/order notional cap (`HLCT_MAX_NOTIONAL_USD`) and a separate
portfolio gross exposure cap (`HLCT_MAX_GROSS_EXPOSURE_USD`) checked against projected follower
positions before any order is sent.

Runtime protections also enforce local exchange action rate limits, circuit breaking after
repeated exchange failures, signed exchange-action deadlines, scheduled-cancel dead-man protection,
and safe-mode pauses on slow/ambiguous exchange actions. Safe-mode status includes structured
incident severity, required action, and resume-gate guidance in both the GUI and `/api/status`.
Source websocket following covers fills, TWAP slice fills, order updates, position snapshots,
liquidations, cancels, per-asset leverage/capacity updates for configured symbols, funding,
non-funding ledger updates, TWAP lifecycle/state snapshots, account notifications, web aggregate
state, spot balances, and all-dex clearinghouse summaries. Startup and disconnect recovery
backfills both ordinary fills and TWAP slice fills before a non-live reconnect can auto-resume.
Clean recovered events force one normal validation cycle so missed fills are not merely journaled.
Filled order-update statuses also wake validation as a fallback signal when the fill stream lags.
Rapid actionable websocket bursts are coalesced into a single current-truth validation run to reduce
REST/exchange pressure while preserving every source event in the journal.

GUI POST controls enforce same-origin checks. Set `HLCT_GUI_TOKEN` before binding the GUI to any
non-loopback address.

Config revisions and journal payloads are redacted before persistence. `hl-copytrader verify`
includes a DB security audit that reports sensitive-field leaks by table/row without printing the
secret value.

Use `hl-copytrader settle-pending` after exchange ACKs, restarts, or timeouts. It queries order
status by cloid, journals terminal reports, reconciles follower truth, and leaves unresolved or
terminal non-filled outcomes in safe mode until operator review.

Resume and manual reconcile do not blindly clear safe mode. Preflight must pass, the kill switch
must be absent, and exchange modes also require fresh follower truth that matches journaled intent.

Exchange-mode operations also use one account-wide SQLite runtime lease so two CLI/GUI processes
cannot run, settle, or smoke-test the same follower account through the same DB at the same time.
Testnet smoke uses the same runtime circuit/timeout accounting as normal exchange actions; after a
successful placement it still attempts cancel as a risk-reducing action.

Operational readiness is intentionally scoped:

- Shadow: operational after install, preflight/verify, and a one-cycle run pass.
- Paper: locally testable with deterministic local state.
- Testnet: ready when local gates are clear; use the automated smoke canary to exercise signed
  preflight, placement, cancel, settlement, and verify.
- Live: blocked until canary, monitoring, alerting, deployment, and security review are complete.

The GUI also exposes read-only `/api/status`, `/api/readiness`, and `/metrics` endpoints for local
dashboards and alerting. These endpoints do not run signed probes or place orders, and they do not
perform the active smoke canary.

The GUI fetches `/api/leaderboard` asynchronously for the top 20 active Hyperliquid traders by 7D
ROI using the public stats-data leaderboard. Active rows must have positive weekly volume at or
above `HLCT_LEADERBOARD_MIN_VOLUME_USD`. This panel is cached, read-only, and isolated from the copy
loop so upstream analytics latency cannot delay source observation or exchange actions.

The same dashboard exposes `/api/address-analysis` as a read-only address checker. Paste any
address, or click a leaderboard row, to fetch compacted recent fills, realized PnL after fees,
trade-frequency stats, max drawdown, most-traded assets, recent compacted trades, and portfolio PnL
charts. It uses public info endpoints only, applies timeouts/page caps, and is isolated from the
copy loop.

For testnet credentials, put the API key in an ignored local file such as
`.secrets\testnet-api-private-key.txt`, then use `scripts\testnet-canary.ps1`. The script passes
only the file path and runs preflight, readiness, verify, a passive smoke order, cancel, settlement,
and final verify. Use `-SkipSmoke` for a read-only probe.

Use `hl-copytrader testnet-active-smoke --coin BTC --size 0.0001` only when you intentionally want
to prove a filled testnet round trip. It sends a tiny marketable IOC buy, immediately sends a
reduce-only IOC sell for the filled size, reconciles back to flat, and reports the account-value
delta. It is testnet-only and still uses the same preflight, runtime lease, rate-limit, timeout,
and circuit-breaker gates.

## Documents

- [Exchange research](docs/EXCHANGE_RESEARCH.md)
- [Architecture](docs/ARCHITECTURE.md)
- [Runbook](docs/RUNBOOK.md)
- [Deployment](docs/DEPLOYMENT.md)
- [Monitoring](docs/MONITORING.md)
- [Testnet canary](docs/TESTNET_CANARY.md)
- [Security](docs/SECURITY.md)
- [Limitations](docs/LIMITATIONS.md)
- [Next agent handoff](docs/NEXT_AGENT_HANDOFF.md)
