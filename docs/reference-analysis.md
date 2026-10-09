# Reference repository analysis

Research was performed against the public repository pages and README/source views on 2026-10-05. These are design references, not code dependencies.

## interlumpen/Telegram-shop

Useful: a balance-based checkout flow, per-unit inventory, atomic stock consumption, unique provider transaction keys, server-calculated prices, granular roles, audit history, and Redis for shared ephemeral state. Its README describes asynchronous SQLAlchemy/PostgreSQL, transactional checkout, and idempotent top-ups.

Reuse conceptually: separate listing, inventory unit, order snapshot, wallet ledger, and coupon redemption records; require authorization for each admin capability; retain immutable purchase and audit history.

Do not copy blindly: it is a mature but separate bot application with framework and feature choices that differ from Nova Keys. Its in-process caches and optional Redis degradation need deliberate consistency analysis before adoption.

Security notes: money must be represented as NUMERIC/Decimal; provider event identity must be unique; web session and webhook protections must be added for this deployment. Source: [repository README](https://github.com/interlumpen/Telegram-shop).

## TonThong/BotTelegram

Useful: documented BEP20 flow scans USDT Transfer logs to a configured receiver, matches the requested amount, and waits for a configured confirmation count. It supports primary and fallback BSC RPC endpoints and persists active payment requests/order history.

Reuse conceptually: bounded log-range scanning, RPC failover, exact receiver and token checks, unique fractional invoice amounts, persistent cursor/recovery, and explicit confirmation tracking.

Do not copy blindly: its README describes a single-receiver order payment / product fulfillment flow and a SQLite-backed bot. Nova Keys credits a wallet, so invoice crediting must be independently idempotent and separated from later purchases.

Security notes: never trust amount-only matching; validate chain ID, token contract, destination, event index, invoice lifetime, and confirmations. Unique fractional amounts require collision prevention and safe rounding. Source: [repository](https://github.com/TonThong/BotTelegram).

## tgarmy500-ai/replit-auto

Useful: persisted active payment rows are queried on startup and monitors are resumed; the code also tracks transaction confirmation state and uses provider adapters for wallet data.

Do not reuse: the README identifies an escrow bot, and its monitor treats `balance.total >= required * 0.99` as payment evidence. That can credit unrelated funds, underpayments, or already present balance and is unsuitable for a shop deposit.

Security notes: the monitor and wallet files include deal-specific Discord/escrow behavior; unique addresses and transaction records must be mapped to invoices, never accepted from total balance alone. Avoid private key handling in the web/bot process. Sources: [monitor.js](https://github.com/tgarmy500-ai/replit-auto/blob/main/monitor.js), [wallets.js](https://github.com/tgarmy500-ai/replit-auto/blob/main/wallets.js), [database.js](https://github.com/tgarmy500-ai/replit-auto/blob/main/database.js), [config.js](https://github.com/tgarmy500-ai/replit-auto/blob/main/config.js).

## ggwmwgg/tg_seller_crypto

Useful: modular Aiogram handlers, keyboards, states, and middleware; PostgreSQL/Redis and separate periodic payment/order checkers are useful operational concepts for an LTC seller workflow.

Do not reuse: its README asks operators to configure a main encryption password and wallet and its codebase is a one-commit seller bot with test-data commands. The documentation alone does not establish a production-grade key custody model or transaction-specific credit correctness.

Security notes: use an LTC provider adapter that identifies transaction outputs and confirmations, persist invoice/output identity with uniqueness, and keep signing material out of the application. Source: [repository README](https://github.com/ggwmwgg/tg_seller_crypto).
