# Nova Keys admin panel gap analysis

Audit date: 2026-10-06. Scope reviewed: Next.js admin app and session proxy, FastAPI routes, SQLAlchemy entities and Alembic history, bot handlers, wallet/order/inventory/payment services, workers, and existing tests. No `AGENTS.md` files are present.

## Existing

- Premium dark admin screen with HTTP-only session cookie, overview aggregates, deposit list/search/pagination, product create/edit, category create, encrypted inventory import with duplicate skipping, Bot Studio and Telegram emoji picker.
- FastAPI bearer-token protection on current admin endpoints; health/readiness query; products, categories, stock, overview, deposits, and bot-ui APIs.
- Database domain tables exist for orders/events, users/wallets/ledger, tiers, coupons/redemptions, broadcasts/deliveries, replacements, roles/admins, and audit logs.
- Order purchase and exactly-once row-locked manual delivery services exist; Telegram bot admin delivery path exists.
- BSC payment worker, invoice matching/crediting, and payment history are implemented and tested. Preserve these paths.

## Partial

| Area | Current state |
|---|---|
| Overview | Only today's gross, today's orders, pending delivery, deposit counts, customers; no broad KPIs, trends, charts, recent commerce data, or time filters. |
| Deposits | Paged/searchable invoice and transaction list; no detail route, status filters, reconciliation, customer wallet context, or event timeline. |
| Products | Basic list/create/edit and stock count; no bulk price editor, status/category admin, duplication, archive, sales metrics, search/filter/pagination. |
| Inventory | Bulk encrypted add with duplicate skip; no inventory browser, states, stock history, or per-item controls. |
| Bot Studio | Functional UI settings and emoji pack; no role-scoped API permissions or audit entries. |
| Authentication/RBAC | Shared configured API token and signed cookie; no web-admin identity/profile/role resolution or permission-level enforcement. Telegram-side role checks exist. |
| Order delivery | Row-locked service and Telegram bot delivery are present; web endpoint/queue, atomic web claim+notify, and audit integration are absent. |
| Customer/tier/wallet | Data models/services exist, but no admin API or web operations pages. |
| Coupons/broadcasts/replacements | Models and parts of bot/worker domain exist; no complete admin CRUD/operations API or UI. Broadcast worker currently targets all unblocked users. |
| Settings/health | API/database health only; runtime has BSC/LTC settings, but no detailed admin health or safe settings interface. |
| Responsive UI | Dark visual system and some adaptive CSS exist; current single screen is not a complete responsive operations shell. |

## Missing

- Dedicated admin APIs and UI routes for orders, customers, wallet transactions/adjustments, coupons, broadcasts/audience preview, reports, tiers, replacements, admins/roles, audit logs, settings, and notification/global search.
- Web pending-delivery queue, assignment, customer private notes, delivery history and complete audited operator actions.
- Server-side list filtering/sorting and pagination for most commerce tables.
- Product/category deactivation/archive management and inventory browsing.
- Rich analytics/chart endpoints sourced from database facts.
- Notification center and health detail for Bot, worker, Redis, BSC RPC and LTC provider.

## Broken / risks identified

- Current header advertises only API health and the sidebar exposes four sections; most pre-existing domain tables are inaccessible from web admin.
- Backend `require_admin_token` authorizes a shared bearer token without resolving an Admin or checking permission codes. It is effectively a single shared owner credential, not RBAC.
- `deliver_manual_order` persists order state but the web panel has no endpoint to send the delivery message to Telegram.
- Existing Next.js route proxy allowlist only supports the current resources, so adding a UI page alone cannot operate the underlying data.
- Alembic revision `0001_initial` creates current metadata wholesale; subsequent revisions are data-preserving incremental changes. New schema must use an incremental revision.

## Implementation direction

Connect existing services/models first. Start with order queue/detail/manual delivery and audit trail, then add paged read APIs for operational entities and purpose-built pages. Use incremental Alembic migrations only where a real field is needed. Keep existing deposit matching/credit code intact.

## Follow-up implementation status (2026-10-06)

The first implementation pass added connected operator workflows after the initial audit:

- **Implemented in this pass:** orders list/search/status filter/pagination, order detail and pending-delivery queue; Telegram delivery through the existing row-locked order service with audit logging; customer list/detail and wallet ledger adjustments; deposit detail; products with bulk pricing, duplicate, enable/disable and encrypted stock import; category create/edit/enable/disable; coupons create/edit/activation; customer tier create/edit; audience-calculated broadcasts with tier targeting and delivery progress; replacement resolution; admins and roles management; audit log browsing; date-range revenue reports and charts; runtime settings view; API/database/Redis/bot/BSC health probes; global search; dashboard database aggregates/charts; notification summary; and deep-link rewrites for the requested page paths.
- **Existing checkout and payment credit logic:** unchanged. The broadcast worker was adjusted only to preserve recipients already snapshotted by the admin audience calculation; legacy broadcasts without delivery rows continue to default to all unblocked users.
- **Schema/migrations:** no new schema was needed. All added functions use existing tables and columns, so no migration was added.

## Still partial / not verified end to end

- Web admin authentication still uses the single shared `ADMIN_API_TOKEN`. Roles and permissions can be managed, but API authorization does not yet resolve per-admin web identities or enforce permission codes per action.
- The web delivery and wallet-adjustment flows have validation and audit records, but tests do not currently exercise database locking, Telegram delivery, rollback behavior, or wallet ledger updates end to end.
- Payment worker and broadcast worker liveness cannot be reported reliably because those processes do not publish heartbeats. Health returns `unknown` for those workers; LTC reports configured/unverified. BSC RPC and Telegram bot are probed live.
- No web admin route currently supports cancel/refund/dispute actions, assignment, private order notes, inventory-item state management, notification read state, or payment reconciliation.
- The overview includes real aggregate charts and KPIs but does not yet provide custom date ranges, customer-tier revenue, or every recent-activity list from the target specification.
- Product editing covers current persisted fields and bulk pricing; the requested sale price, featured flag, min/max purchase quantities, low-stock per-product threshold, and duration require new model fields and migrations and are not implemented.
- Direct detail links are implemented for orders, products, customers, deposits, coupons, broadcasts, and replacements to varying degrees; product detail opens the editor, while coupon/broadcast/replacement detail endpoints show their existing record data. The acceptance URLs resolve through rewrites to the shared operations screen; these are not separate Next.js page modules.
- Settings are read-only runtime values and non-secret stored settings. RPC editing/testing UI and secret management are not implemented.

The latest automated checks pass for TypeScript, ESLint, backend syntax, and the existing/new unit tests. No live database-backed or Telegram end-to-end run was performed.
