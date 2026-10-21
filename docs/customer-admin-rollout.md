# Customer admin improvements

Prepared locally on 2026-10-21. Production deployment has not been performed or scheduled. Rollout planning uses India time (Asia/Kolkata, IST); an actual low-traffic period and the shop's deployment process still need to be established.

## Scope

- Server-side customer search including `@username`, customer identifiers, and purchased order codes/UUIDs.
- Rankings by wallet transactions, orders, spend, balance, registration date, and recent purchase/wallet activity. Transaction and order counts are aggregated separately to avoid inflated counts.
- Activity and blocked-status filters, stable pagination, and customer-scoped searchable histories for orders, wallet transactions, deposits, and admin actions. Personal-address deposits appear alongside invoice deposits without counting invoice-linked transfers twice.
- Product quantities and order detail links from customer history. Global search now finds a customer's orders and opens the selected customer account.
- Add, deduct, set, and reset-to-zero balance actions. Exact arithmetic preserves token precision; the form sends monetary values as strings. Server-side wallet locks, reviewed-balance checks, and request IDs protect balance changes. The ledger and audit record commit atomically, and records include reason, before/after balance, and transaction ID.

The existing shared web credential resolves actions to the configured owner. Individual web administrator attribution remains a separate authentication enhancement.

## Validation

All 58 backend tests passed, including isolated database tests for search, wildcard handling, ranking without duplicated counts, filtering/pagination, customer data scoping, both deposit paths, adjustment/reset audit records, duplicate submissions, overdrafts, stale balances, authorization, input validation, and 30-digit arithmetic. SQLite tests do not validate PostgreSQL row-lock concurrency.

Type checking, lint, and the optimized Next.js build are also checked. Automatic approval review rejected starting the local browser preview with only “blocked by policy” as its reason, so browser interaction and visual layout have not been verified.

## Deployment sequence

1. Establish the live deployment target and a period with fewer customer purchases, using IST. Check the platform's normal database backup and rollback procedures before rollout.
2. Deploy the API first. Its existing routes remain compatible with the previous web panel; new customer filters and history routes are additive. No migration is required.
3. Deploy admin-web after the API is healthy. The customer-facing bot and payment workers do not need a restart for this change.
4. Verify authenticated customer search with a known username, order history and detail links, ranking, and pagination. On a designated test account, verify a small balance change, its wallet/audit records, and reset/overdraft handling.
5. Monitor API errors and checkout/payment health. If needed, roll back the web app before the API. Preserve all ledger and audit rows; a software rollback must not undo customer balances or replay adjustments.

No real customer balances were changed during local testing.
