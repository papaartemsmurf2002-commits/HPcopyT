# Security

## Secrets

Secrets are read from environment variables and redacted before normal journal persistence. The
`verify` command scans SQLite JSON payloads for configured secret values and sensitive fields that
were not redacted.

Do not store real values in `.env.example`, docs, screenshots, issue reports, or copied database
rows. Do not commit `.env`, local constraints with private indexes, or service manager environment
files.

Recommended secret sources:

- local `.env` for development only;
- ignored local key files such as `.secrets\testnet-api-private-key.txt`;
- CI or orchestrator secret injection for automation;
- Windows service wrapper or Task Scheduler environment protected by restricted NTFS ACLs;
- a cloud or enterprise secret manager that exports process environment at startup.

The application does not require a specific secret manager because deployments vary, but production
operators should use one before considering live mode.

## Filesystem

SQLite journals are the audit trail. Protect the DB, WAL, and backup files:

- use a dedicated service account;
- set data directory permissions to `0700` on Linux or restricted NTFS ACLs on Windows;
- keep environment files mode `0600`;
- back up `copytrader.sqlite3`, `copytrader.sqlite3-wal`, and `copytrader.sqlite3-shm` together
  while the service is stopped, or use a SQLite-aware backup procedure;
- encrypt backups at rest;
- do not place active SQLite WAL files in sync folders that can lock or partially copy them.

## Key Rotation Checklist

Rotate API wallet keys and GUI tokens when:

- `verify` reports a secret leak;
- an operator account changes;
- a testnet canary is complete;
- a deployment host is rebuilt or decommissioned;
- logs, screenshots, or DB rows may have left the trusted environment.

Rotation steps:

1. Create or approve a new API wallet at the exchange.
2. Stop the service and create a DB backup.
3. Replace the secret in the deployment secret store.
4. Remove old API wallet permissions at the exchange.
5. Run `hl-copytrader preflight --mode testnet` or the intended non-live mode.
6. Run `hl-copytrader verify`.
7. Restart in shadow, or in testnet mode only when running the automated canary.

Never rotate by editing historical SQLite journal rows unless preserving evidence would expose a
real secret; in that case, preserve a restricted forensic copy first and start from a clean journal.
