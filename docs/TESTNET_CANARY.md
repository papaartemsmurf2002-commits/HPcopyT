# Testnet Canary

This procedure is testnet-only. It automatically places and cancels a small passive testnet order
after preflight and verification pass.

## Preconditions

- Use an isolated testnet follower account with no manual positions or unknown open orders.
- Use an API wallet key approved for the testnet account. Do not use the observed source wallet.
- Set `HLCT_API_WALLET_ADDRESS` when you know the API wallet public address so preflight can prove
  the key file matches the intended signer.
- Do not paste the API private key into chat, docs, screenshots, or committed files. Put only the
  key in an ignored local file such as `.secrets\testnet-api-private-key.txt`.
- Keep `HLCT_MODE=testnet`.
- Keep `HLCT_LIVE_ENABLE=false` and `HLCT_CONFIRM_MAINNET_LIVE=false`.
- Set nonzero risk caps large enough for the smoke order.
- Ensure the kill-switch file is absent for the automated smoke run.
- Back up the SQLite DB before and after the canary.

## Smoke Checklist

Create the ignored key file locally:

```powershell
New-Item -ItemType Directory -Force .secrets
notepad .secrets\testnet-api-private-key.txt
```

Paste only the `0x`-prefixed private key into that file. Then run the Windows helper:

```powershell
.\scripts\testnet-canary.ps1
```

That command passes only the file path to the app, then runs preflight/auth probe, readiness, and
verify, then places and cancels one passive testnet smoke order, settles pending intents, and runs a
final verify. For a read-only probe without smoke placement, run:

```powershell
.\scripts\testnet-canary.ps1 -SkipSmoke
```

The manual command sequence is below for operators who prefer not to use the helper.

1. Static and account preflight:

```powershell
hl-copytrader preflight --mode testnet
```

This must pass and either perform a signed no-op auth probe or find a recent journaled
`auth_probe_ok`. A failed auth probe blocks the canary.

2. Readiness snapshot:

```powershell
hl-copytrader readiness --mode testnet
hl-copytrader verify --mode testnet
```

Resolve any safe mode, pending intent, security audit, runtime lease, or kill-switch blocker.

3. Testnet smoke order:

```powershell
hl-copytrader testnet-smoke --coin BTC --size 0.0001
```

Expected result:

- dead-man cancel schedules before placement, or a testnet-only scheduled-cancel rejection is
  journaled;
- passive GTC order is placed with deterministic cloid;
- cancel by cloid succeeds;
- follower reconcile runs after cancel;
- dead-man cancel clears only after cancel plus reconcile are clean.

If cancel by cloid is rejected or cannot prove a terminal order status, the smoke command trips
`cancel_reject` safe mode and returns the rejected cancel report. This is still automatic testnet
handling: no live approval gate is involved, but new risk stays blocked until exchange truth and the
journal agree.

For an intentional filled round trip, run the separate active smoke:

```powershell
hl-copytrader testnet-active-smoke --coin BTC --size 0.0001
```

It passes only when the entry IOC fills, the reduce-only exit IOC fills, final reconcile is flat
with no open orders, safe mode is clear, and account value changed. Do not use this as the routine
passive canary because it intentionally realizes testnet PnL/fees.

Some testnet accounts cannot use Hyperliquid `scheduleCancel` until they have enough traded volume.
In testnet only, that rejected dead-man report is journaled but does not block smoke placement or
cancel. A later testnet service startup auto-clears that specific volume-gate safe-mode row so the
automated canary can continue from readiness without operator approval. Live mode still treats
dead-man scheduling failure as a blocker.

4. Pending settlement:

```powershell
hl-copytrader settle-pending --mode testnet
hl-copytrader verify --mode testnet
```

Any open, unknown, rejected, canceled, partial, or overfilled status must remain safe-mode blocked
until exchange truth and the SQLite journal agree.

5. Restart fail-closed check:

```powershell
hl-copytrader verify --mode testnet
hl-copytrader run --mode testnet --once
```

If pending cloids exist, the run must fail closed with `restart_mid_fill` and send no new order.

6. Kill-switch check:

```powershell
New-Item -ItemType File -Force data/KILL_SWITCH
hl-copytrader run --mode testnet --once
hl-copytrader readiness --mode testnet
Remove-Item data/KILL_SWITCH
```

The run must block with `operator_kill_switch`. Do not remove the kill switch until the operator has
reviewed the incident and reconciled state.

## Exit Criteria

The canary is successful only when testnet preflight, auth probe, smoke placement/cancel/reconcile,
pending settlement, restart fail-closed behavior, kill-switch behavior, `verify`, tests, and lint
all pass. A successful testnet canary is not live approval.
