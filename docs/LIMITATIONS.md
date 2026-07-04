# Limitations

This system is deterministic best-effort. It cannot provide perfect copying.

Known limitations:

- It copies target exposure, not exact queue priority, matching path, or source fill prices.
- Source websocket data can disconnect or arrive out of order; REST reconciliation is mandatory.
- Hyperliquid REST and websocket snapshots can lag each other.
- Missing mids or exchange metadata pause planning instead of estimating prices.
- Partial fills, cancel races, and manual exchange-side intervention can require operator review.
- Unsupported symbols are skipped and can trigger safe mode.
- Small residual positions may fall below minimum notional and require manual handling.
- Portfolio gross exposure is capped and fail-closed; the system does not automatically rescale
  multiple symbols to fit a breached aggregate cap.
- Exchange modes intentionally pause if the follower account already has unjournaled exposure or
  open orders. Bootstrap live/testnet accounts from a clean state or reconcile and review manually.
- Unified account, portfolio margin, and DEX abstraction are blocked in exchange preflight. They
  require spot-aware equity, borrow/lend, and liquidation-risk accounting before support can be
  added.
- Automatic source/follower accountValue sizing is implemented for ordinary perpetual account
  snapshots. `HLCT_EQUITY_RATIO` is still an explicit override and disables that automatic sizing.
  Unified account, portfolio margin, and DEX abstraction modes remain blocked separately until
  their account-value semantics are reviewed.
- The first implementation focuses on perpetuals, not spot copying.
- Testnet behavior and liquidity can differ from mainnet.
- The GUI has same-origin and optional token protection, but it is still intended for localhost
  or a trusted private network behind additional access controls; it is not a full multi-user
  authentication system.
- Secrets are read from environment variables; production deployments need a real secrets manager.
- Journals redact sensitive-key fields and `verify` scans for leaks, but redaction is a last line
  of defense. Production still needs key rotation, scoped API wallets, encrypted backups, and
  restricted filesystem access.
- CI and local deployment runbooks are scaffolding for repeatable operation, not proof that an
  account is safe to trade. Operators still need environment-specific hardening, monitoring,
  backups, and secret management.
- Live trading is blocked by default and should stay blocked until canary, monitoring, alerting,
  and production security reviews are complete.
- No software can be protected from all incidents or all mis-trades. This repo reduces risk by
  failing closed, journaling decisions, enforcing deterministic cloids, and requiring exchange
  reconciliation before ambiguous new risk.
- HTTP timeouts and slow-action detection cannot prove whether Hyperliquid accepted an action just
  before a client-side timeout. The correct response is safe mode plus exchange reconciliation, not
  automatic retry.
- Pending settlement depends on Hyperliquid order-status availability. Unknown or missing status is
  treated as unresolved, not as canceled or safe to retry.
- Runtime leases protect processes that share the same SQLite DB. They do not coordinate separate
  deployments using different DB files against the same follower account.
- Testnet smoke is designed to cancel after a successful placement, but a cancel can still fail at
  the exchange. Any failure must be reconciled before further testing.

Next hardening prompt:

Continue hardening `hyperliquid-copytrader` for production by implementing latency tuning,
multi-source and multi-follower account support, deployment manifests, structured monitoring,
alerting, a canary process, exchange-key rotation, GUI authentication, secrets management,
source/follower equity-ratio accounting for unified, portfolio margin, and DEX abstraction modes,
and a production security review.
