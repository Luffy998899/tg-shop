# Nova Keys architecture

## Runtime boundaries

- FastAPI owns the application API and dependency wiring.
- Async SQLAlchemy and PostgreSQL are authoritative for catalog, inventory, wallet ledger, orders, payments, RBAC, and audit records.
- Domain services own prices, balances, stock locks, checkout, invoice credit, and admin delivery. Telegram and web layers call those services.
- Aiogram is a separate polling process and uses the same service layer and database.
- The payment worker resumes persisted OPEN/CONFIRMING invoices at startup. BSC uses `eth_getLogs` over configured RPC endpoints; LTC is an adapter over a configured node/provider. Redis is for distributed rate limiting and worker coordination, never the ledger.
- Next.js is a TypeScript admin client. The API enforces role permissions regardless of UI visibility.

## Data and transaction rules

Money uses `NUMERIC` and Python `Decimal`. Wallet changes lock the wallet row and append a wallet transaction in the same database transaction. A unique external transaction key prevents duplicate credits. Checkout locks user wallet and inventory rows, computes prices and coupons on the server, writes order snapshots, ledger debit, inventory sale, and events atomically. Manual orders enter `PAID_AWAITING_ADMIN`; delivery locks the order and stores the admin, timestamp, and content exactly once.

Blockchain events are keyed by chain/provider plus transaction hash and event/output index. An invoice is matched by network, asset, receiver/address, exact amount, and creation/expiry window. It remains confirming until the configured depth; only then is a unique credit ledger row committed. A worker crash is recovered by rescanning with overlap and relying on idempotency keys.

## Interfaces

Telegram handlers render compact inline keyboards and pass opaque IDs to services; every callback rechecks ownership and current state. Admin APIs authenticate a signed session and enforce permission codes server-side. Mutating web routes require same-site CSRF protection and restrictive CORS. Secrets are read from environment/secret storage and never returned by settings APIs.

## Deployment

Compose runs PostgreSQL, Redis, API, bot, payment worker, broadcast worker, and Next.js. Alembic owns schema changes. Liveness/readiness endpoints check process and database health. Production requires TLS termination, protected admin access, encrypted backups, key rotation, RPC/provider monitoring, and tested restore procedures.
