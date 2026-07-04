# Deployment

This project is intended to be straightforward to run from a Python virtual environment on
Windows. The repository does not include container or Linux service-manager manifests; keeping the
operator path explicit avoids a second deployment model that can drift from the local workflow.

## Local Install

```powershell
python -m venv .venv
. .\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -e ".[dev]"
hl-copytrader --help
hl-copytrader verify
```

For reproducible local deployments, create a constraints artifact after a fully validated run and
store it with the operator notes:

```powershell
python -m pip freeze --all > constraints.local.txt
```

Do not commit files that contain private package indexes, credentials, or environment-specific
secrets.

## Windows Operation

Use a dedicated data directory for SQLite and the kill switch:

```powershell
$env:HLCT_DB_PATH = "C:\hlct\data\copytrader.sqlite3"
$env:HLCT_KILL_SWITCH_PATH = "C:\hlct\data\KILL_SWITCH"
hl-copytrader serve --mode shadow
```

For a long-running Windows process, use the simplest service manager your environment already
supports, such as Task Scheduler, a supervised PowerShell session, NSSM, or WinSW. The command
should remain explicit and shadow-first:

```powershell
C:\path\to\repo\.venv\Scripts\hl-copytrader.exe serve --mode shadow
```

Before starting any service wrapper:

- keep `.env` outside source control;
- restrict `.env` and SQLite paths with NTFS permissions for the operator account only;
- keep `HLCT_HOST=127.0.0.1` unless the GUI is behind trusted private access controls;
- set `HLCT_GUI_TOKEN` before any non-loopback bind;
- confirm `HLCT_LIVE_ENABLE=false` and `HLCT_CONFIRM_MAINNET_LIVE=false` for shadow/paper
  operation.

## Testnet Helper

Use `scripts\testnet-canary.ps1` when you are ready to test with real testnet credentials. Put the
API key in `.secrets\testnet-api-private-key.txt` or pass `-ApiPrivateKeyFile <path>`. The helper
sets `HLCT_API_PRIVATE_KEY_FILE`, runs preflight/auth probe plus verification, places/cancels a
small passive testnet order, settles pending intents, and verifies again. Use `-SkipSmoke` for a
read-only probe.

## Persistence And Backups

SQLite uses WAL mode, so back up the DB, WAL, and SHM files together while the process is stopped,
or use a SQLite-aware backup procedure:

```powershell
Stop-Process -Name python -ErrorAction SilentlyContinue
Copy-Item C:\hlct\data\copytrader.sqlite3* C:\hlct\backups\
```

Avoid placing active SQLite WAL files under sync tools that can lock or partially copy them during
writes.

## Kill Switch

Create the kill switch to block all non-shadow execution:

```powershell
New-Item -ItemType File -Force C:\hlct\data\KILL_SWITCH
```

Remove it only after operator review, pending settlement, manual reconcile, and `verify` pass.

## Promotion Gates

- Shadow: operational after local install, `verify`, and a one-cycle run pass.
- Paper: locally testable after local install and test coverage pass.
- Testnet: ready when local gates are clear; use the automated canary for signed preflight and
  smoke placement/cancel evidence.
- Live: blocked until canary, monitoring, alerting, deployment, and security review are complete.
