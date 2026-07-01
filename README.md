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
- `testnet`: requires `HLCT_TESTNET_ENABLE=true`, credentials, nonzero risk caps, and preflight.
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
hl-copytrader run --mode shadow --once
hl-copytrader settle-pending --mode testnet
hl-copytrader serve
pytest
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

## Documents

- [Exchange research](docs/EXCHANGE_RESEARCH.md)
- [Architecture](docs/ARCHITECTURE.md)
- [Runbook](docs/RUNBOOK.md)
- [Limitations](docs/LIMITATIONS.md)
