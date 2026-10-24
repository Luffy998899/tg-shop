# Nova Keys

Nova Keys is a service-first Telegram digital goods shop. PostgreSQL is the source of truth; Redis is reserved for shared coordination and rate limiting. The current implementation includes the catalog, wallet ledger, inventory-backed checkout, BEP20 deposit invoices and scanner, manual order fulfillment, a read-only admin overview, and Docker services.

## Architecture

See [docs/architecture.md](docs/architecture.md) for boundaries and transaction rules and [docs/reference-analysis.md](docs/reference-analysis.md) for the four requested repository reviews. Telegram uses Aiogram 3 and calls backend services directly. FastAPI exposes catalog and read-only dashboard routes. Async SQLAlchemy models cover customers, admins/roles, products, inventory, orders/events, wallets/ledger, deposits/blockchain events, coupons, tiers, broadcasts, replacements, settings, and audit logs.

## Local setup

Requires Python 3.12+, PostgreSQL 16+, and Redis 7+. Copy `.env.example` to `.env`, then configure unique secrets, Telegram credentials, and payment receiver/RPC information. Generate an inventory key:

```powershell
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Set that result as `INVENTORY_ENCRYPTION_KEY`. Never rotate it without first decrypting and re-encrypting existing inventory. Create a virtual environment and install the backend:

```powershell
cd backend
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install .
alembic upgrade head
python -m app.seed
```

### Using Neon Postgres

Create a Neon project and database, then open **Project Dashboard → Connect**. Select the database and role the app should use, enable **Pooled connection**, and copy the connection string. Set it as `DATABASE_URL` in `.env` locally and as a shared secret variable for the API, bot, payment worker, and broadcast worker in your hosting provider. Prefer Neon's pooled connection URL (the hostname contains `-pooler`). The app converts the standard `postgresql://` URL for its async SQLAlchemy driver and enforces TLS. Keep the URL private and out of source control.

The current Docker database is test data, so no data copy is needed for this setup. Neon starts empty: run `alembic upgrade head` from `backend/` to create the schema, then run `python -m app.seed` only if you want the sample catalog/admin data. For any future move containing real customer data, export and verify a backup before changing `DATABASE_URL`. After setting the Neon URL, test it without displaying credentials by running `python -m app.check_database` from `backend/`.

Set `TELEGRAM_OWNER_ID` before seeding to create the first OWNER admin account. Set `TELEGRAM_BOT_TOKEN` before starting the bot. Install the test extra with `pip install ".[test]"` when running the BEP20 decoder unit tests.

## Docker Compose

```powershell
Copy-Item .env.example .env
# edit .env and set secrets, credentials, receiver, and RPC endpoints
docker compose up --build -d
docker compose exec api python -m app.seed
```

The API is at `http://localhost:8000`, docs at `/docs`, and the read-only web overview is at `http://localhost:3000`. Compose applies Alembic migrations before starting the API; workers wait for API readiness.

## BSC and USDT BEP20 deposits

The Add Funds flow now assigns each Telegram user a stable BSC address derived from a dedicated BIP-39 deposit wallet. The database stores only the public address and derivation index; the mnemonic is read from `BSC_DEPOSIT_MNEMONIC` and must be kept in your deployment secret manager. Never send the mnemonic to Telegram, paste it into chat, commit it, or reuse a personal wallet seed. If the mnemonic is lost, previously generated addresses cannot be recovered by this application.

Configure `BSC_CHAIN_ID=56`, `BSC_DEPOSIT_MNEMONIC`, `USDT_BEP20_CONTRACT`, `BSC_CONFIRMATIONS`, and `ALCHEMY_BSC_RPC_URL`. `BSC_RPC_URLS` can contain fallback providers; RPCs are chain-ID checked before use. After adding the secret, apply migrations with `alembic upgrade head` (Docker Compose runs this for the API) before users request deposit addresses. A generated address is enrolled in an Alchemy Address Activity webhook when `ALCHEMY_NOTIFY_AUTH_TOKEN` and `ALCHEMY_BSC_WEBHOOK_ID` are configured.

Create an Alchemy **Address Activity** webhook for BNB Chain mainnet with callback URL `https://YOUR_PUBLIC_API/api/v1/webhooks/alchemy/bsc`. Put its webhook signing key in `ALCHEMY_BSC_WEBHOOK_SIGNING_KEY`, the Alchemy Notify auth token in `ALCHEMY_NOTIFY_AUTH_TOKEN`, and the webhook ID in `ALCHEMY_BSC_WEBHOOK_ID`. The callback verifies Alchemy's HMAC-SHA256 signature and only wakes the scanner; the worker independently checks BSC chain ID, the configured USDT contract, transfer log, registered destination address, canonical block hash, and confirmation depth. The worker also polls with an overlapping block cursor, so webhook delivery is an accelerator rather than the only detection path. Keep Alchemy credentials server-side.

Wallet deposits accept each individual transfer from 0.01 through 10,000 USDT and credit the actual on-chain USDT amount at token precision (not an invoice's requested amount). Duplicate events are blocked by the unique network/transaction/log index and wallet-ledger idempotency key. The admin Deposits view includes these on-chain transfer records. Existing fixed-amount invoices remain in place for product checkout and legacy records.

Confirmed transfers below 0.01 USDT appear as **Below credit minimum** and do not credit the shop wallet or block consolidation of other deposits at the same address. This also covers small transfers marked `FAILED` by older workers, without rewriting their historical records. Unconfirmed transfers and unresolved credit issues still block sweeps. The manual sweep action bypasses the automatic $10 threshold. Deploy the API, payment worker, and admin web together for this behavior; no database migration is needed.

The admin Deposits view also has a separate **Recover mistakenly sent BNB** action. An administrator submits the native BNB transaction hash; the API verifies a successful, sufficiently confirmed plain BNB transfer to a registered customer deposit address, and the payment worker queues a native BNB transfer of that address's available balance to `BSC_TREASURY_ADDRESS`, after reserving network fees. This is manual and requires `BSC_SWEEP_ENABLED=true`, the payment worker running, and the existing deposit mnemonic. It does not credit the customer's shop wallet or fulfill an order; handle that separately in the admin order/customer tools. Never expose `BSC_DEPOSIT_MNEMONIC`.

The payment worker signs sweeps from the derived deposit addresses, so `BSC_DEPOSIT_MNEMONIC` is a hot-wallet signing secret: restrict access and never expose it. Each source-wallet sweep is a separate on-chain transaction. USDT automatic sweeps remain controlled by the configured threshold; native BNB recovery is always initiated manually from the admin panel.

## Litecoin

Litecoin model/provider settings are included, but the Litecoin invoice address derivation, USD/LTC quote source, output scanner, and confirmation credit path are not implemented yet. Do not advertise LTC deposits or send funds to an address from this application. Configure an isolated Litecoin Core wallet/node or audited provider before completing that worker; never infer payment from total wallet balance.

## Admin and operations

### Product coupons and required channel membership

The **Coupons** page supports a fixed discounted unit price for a selected product, automatically displays its current price, and provides **Uses per customer** (1–100), a **Customer limit** (blank means unlimited), and **Single** or **Bulk** conditions. Bulk coupons require a minimum quantity (2–100); single coupons can be used at any purchase quantity. A fixed coupon price does not stack with tier discounts or increase a lower existing price. Legacy percentage coupons remain supported. The bot asks **Do you have a coupon code?** after quantity selection, accepts Yes/No, and displays the final price before payment.

A valid code entry for an eligible checkout claims one customer slot immediately, including when the customer has not paid yet. Uses count completed purchases per customer, not individual units. For example, a code with one customer and one use is reserved to the first eligible customer who enters it, and that customer can complete one discounted purchase. The admin coupon details show claimed customers, completed orders, and remaining allowances; admins can edit per-customer limits (0–100) or disable a claim to free its slot. Removing a coupon archives and disables it while preserving claims and purchase history. Archived coupons can be restored through the edit form.

Customers must join [e_bundle_tools_Shopee](https://t.me/e_bundle_tools_Shopee) and press **Verify membership**. `REQUIRED_CHANNEL_USERNAME` defaults to `@e_bundle_tools_Shopee`. Add the shop bot as a channel **administrator** before deploying this requirement. Telegram membership and the bot's administrator status are checked on every customer message/callback; leaving invalidates verification and any pending checkout. Check failures deny the attempted action. Active administrators retain access to operator tools independently of the channel. **Health** shows the required-channel configuration and bot access status.

Usernames and display names refresh on each incoming message/callback, including before channel verification. `/credit TELEGRAM_ID amount [reason]` credits a registered customer without a username. Username credits verify the stored account's current Telegram handle; if a customer recently changes their username, they should send `/start` or any message to refresh it. The numeric ID remains stable. Repeated delivery of the same credit command does not add funds twice.

These additions require migration `0018_product_coupons_membership`. See [coupon and channel rollout notes](docs/coupons-channel-rollout.md).

### Customer account tools

The **Customers** workspace searches usernames (with or without `@`), names, Telegram IDs, customer UUIDs, and order codes/UUIDs. Sort by wallet transaction count, order count, lifetime spend, balance, recent purchase/wallet activity, or registration date; filter by activity and bot-block status. Lists and customer histories are paginated. Open a customer to review purchased products and order details, wallet entries with resulting balances, invoice and personal-address deposits, and customer/order admin audit records. Customer workspace timestamps use India time (IST).

**Update balance** supports adding funds, deducting funds, setting an exact balance, or resetting it to zero. A reason and a balance preview accompany every change. Deductions cannot overdraw the wallet. The web form supplies the balance being reviewed and a request ID: changed balances must be reviewed again, and a repeated submission returns the original adjustment instead of posting twice. Balance changes and audit records commit together, retaining before/after balances and the ledger transaction ID. Web actions continue to use the existing configured owner identity; these records do not establish separate identities for people sharing the web login.

These customer improvements use the existing schema and require API and admin-web deployments, without a new database migration. See [customer admin rollout notes](docs/customer-admin-rollout.md) for validation and deployment details.

The web panel supports product, category, available stock, order, customer wallet, broadcast, and settings workflows. Telegram `/help` shows admin-only commands to authorized accounts. `/products` lists products for admins with the `products:manage` permission (or OWNER); tap a product to edit its details, manage automatic stock, or enable/disable it. `/product_add` guides an admin through creating a product, including delivery mode, warranty, description, instructions, category, and optional initial stock. Product/stock changes are audited, and new-product/stock notices are queued to customers through the broadcast worker. `/deliver ORDER_CODE delivery-content` fulfills an order, and `/credit @username amount [reason]` is restricted to roles with `wallet:adjust` (or OWNER). These private admin commands are omitted from Telegram's public command menu.

`python -m app.seed` creates Streaming, Gaming, VPN & Security, AI Tools, the specified sample products, bulk prices, customer tiers, and the configured first OWNER. To import stock from a protected local file with one sellable item per line, run `python -m app.inventory_import PRODUCT_UUID stock.txt` from `backend/`. Inventory values are encrypted before insertion and duplicate payloads are rejected. Remove the source file securely after the import. This operator command is not a substitute for a web inventory workflow.

## Railway deployment

For Railway-hosted PostgreSQL and a verified one-time import from Supabase, follow
[the Railway database migration guide](docs/railway-database-migration.md). The
backend Railway config runs database preparation automatically before deployment.
The Neon instructions below remain available for existing external databases.

For the persistent admin maintenance switch, customer announcement behavior, and project-specific credential recovery checklist, see [maintenance and secret rotation](docs/maintenance-and-secret-rotation.md).

Use Neon for `DATABASE_URL`. Set the API service start command to `alembic upgrade head && uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}`. Create separate Railway services from the backend image for the bot (`python -m app.bot.main`), payment worker (`python -m app.workers.payment_monitor`), and broadcast worker (`python -m app.workers.broadcast_worker`). Deploy `admin-web` from its own directory, set `API_INTERNAL_URL` to the API service's Railway hostname (for example, `http://nova-api.railway.internal` for a private host or `https://nova-api.up.railway.app` for a public domain; a bare `.up.railway.app` hostname is also accepted), and set the same `ADMIN_API_TOKEN` on the API and web service. `ADMIN_API_TOKEN` authenticates requests; `API_INTERNAL_URL` is the separate address the dashboard uses to reach the API. For local `npm run dev`, set `API_INTERNAL_URL=http://127.0.0.1:8000`. Give the web panel a public domain; expose only the API webhook route publicly if Alchemy needs to call it. Set the API health check to `/api/v1/health`.

All backend services share `DATABASE_URL`, `TELEGRAM_BOT_TOKEN`, `APP_SECRET`, and `INVENTORY_ENCRYPTION_KEY`; the payment worker also needs the payment, RPC, and wallet secrets described above. Configure secrets in Railway, never in source files. Run one instance each of the bot, payment worker, and broadcast worker to avoid duplicate polling and scans. The API applies migrations before accepting traffic. The bot's core workflows do not depend on Redis; without Redis, the health panel reports that optional service as unavailable.

## Commands

- Backend: `uvicorn app.main:app --reload` from `backend/`
- Telegram bot: `python -m app.bot.main` from `backend/`
- Payment worker: `python -m app.workers.payment_monitor` from `backend/`
- Migrations: `alembic upgrade head` from `backend/`
- Broadcast worker: `python -m app.workers.broadcast_worker` from `backend/`
- Seed: `python -m app.seed` from `backend/`
- Unit tests: `pytest -q tests` from `backend/`
- Web panel: `npm install; npm run dev` from `admin-web/`

## Security and backup

Prices and balances are read from the database, checkout locks wallet and inventory rows, and all monetary values use Decimal/NUMERIC. Inventory content and stored manual delivery text are Fernet-encrypted at rest. Blockchain event identity and wallet ledger idempotency keys are unique. Telegram callback IDs are parsed and state is revalidated at purchase. Back up PostgreSQL with encrypted, access-controlled snapshots, test restores, and back up the inventory encryption key separately. Keep secrets out of source control and monitor failed RPC scans and pending invoices.

Back up PostgreSQL with encrypted, access-controlled snapshots and regularly test restores. Back up the inventory encryption key separately from the database. Keep `.env` out of version control, rotate exposed credentials, restrict database/Redis network access, and monitor failed RPC scans and pending invoices.

## Current limitations

Litecoin deposit scanning and automated integration/concurrency coverage are not implemented. Coupon, replacement, tier, and report workflows still have gaps; review them before production use. Verify payment and sweep behavior with low-value BNB Smart Chain transactions before accepting customer deposits.

## BSC deposit consolidation

Verified per-user BEP20 USDT is consolidated into the mnemonic root account (derivation index 0). Index 0 is reserved for treasury use and excluded from customer address allocation and deposit scanning. Set BSC_SWEEP_ENABLED=true and BSC_SWEEP_MIN_USDT=10, then apply migrations and restart the payment worker. Verified balances at or above the threshold sweep automatically; an admin can confirm a manual sweep below it. The worker tops a source address up only to the current estimated transfer-gas requirement and returns meaningful unused BNB to the treasury after the USDT sweep confirms. Each source still requires its own USDT transfer and gas; Trust Wallet in-app sponsorship is not available to the backend signer. RPCs in BSC_RPC_URLS are tried first, followed by the public Blockmachine endpoint, with Alchemy as the last fallback.
