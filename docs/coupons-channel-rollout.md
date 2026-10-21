# Product coupons, credit lookup, and required channel membership

These changes are prepared locally. No production deployment or migration has been run, and no live customer balance or channel permission was changed.

## Coupon behavior

- A product coupon defines its final unit price. For a $2 product with a $1.25 coupon, quantity 1 costs $1.25; quantity 5 costs $6.25 when eligible. Existing lower bulk/tier prices are never increased. If a coupon cannot improve the current price, the bot explains that the customer should continue without it.
- Uses are completed orders per customer (1–100 by default), not item quantities. Customer slots are claimed on successful code entry for the correct product and quantity. Failed/invalid/ineligible entries do not reserve slots. A valid claim persists even if the customer abandons checkout.
- A customer limit of 1 means the first valid claimant reserves the code for their account. Exhausted or disabled claims cannot be reclaimed automatically.
- Bulk conditions require a minimum quantity; Single permits any quantity. A total completed-order cap and expiry are optional additional limits.
- Coupon checks and customer limits are revalidated under a coupon-row lock at purchase. Stock/payment failures roll back order and usage changes. Checkout rejects price changes after review, and payment buttons expire after a completed payment, including if Telegram cannot display the receipt.
- Admins can edit code settings, inspect claims and per-order history, override a customer's total allowance (0–100), disable claims, archive/remove coupons, and restore archived coupons. Completed usage records are preserved. Limits cannot be lowered below the count of active claimants until excess claims are disabled.
- Existing percentage coupons and their completed usage remain valid. Migration backfills customer claims from historical redemptions and replaces the old one-redemption-per-customer constraint with per-order history.

## Credit lookup

`/credit 123456789 5.00 Support correction` works for a registered customer without a username. `/credit @username 5.00` remains supported. The command verifies mutable usernames against Telegram before crediting, and incoming events refresh stored usernames, including removed/transferred handles. After changing a handle, the customer should send any message or `/start`; the numeric Telegram ID always remains usable.

## Channel setup

Required channel: [e_bundle_tools_Shopee](https://t.me/e_bundle_tools_Shopee).

1. The owner confirmed the live shop bot is **[@ebundle_toolsbot](https://t.me/ebundle_toolsbot)**. The local configuration points to a different test bot. A read-only check confirmed the channel exists; production bot permissions have not been verified with the live credentials.
2. Add **@ebundle_toolsbot** as an administrator of **@e_bundle_tools_Shopee** and keep the live bot's token in the deployment secret configuration. Do not replace it with the local test token. Telegram only guarantees checks for other users when the bot is an administrator: [getChatMember](https://core.telegram.org/bots/api#getchatmember).
3. Set `REQUIRED_CHANNEL_USERNAME=@e_bundle_tools_Shopee` for the bot/API services, or use the matching built-in default. Check **Admin → Health → required_channel** for `healthy`.
4. Existing and new customers must press Join and Verify before entering the shop. Every customer message/callback checks current Telegram membership and the bot's channel administrator status. There is no cached positive customer-membership result. Leaving clears verification and pending checkout; returning requires verification again. Telegram check failures deny the current action and offer retry.
5. Active shop administrators are exempt so operator tools remain accessible during channel configuration problems. Referral links presented at `/start` are retained through join/verification for new customers.

## Deployment

Apply migration `0018_product_coupons_membership` before starting the updated API and bot. The migration adds fields/tables and preserves prior coupon/redemption data; it does not rewrite wallet balances. The redemption history cannot be safely collapsed into the former single-redemption constraint, so the migration deliberately refuses destructive downgrade. Use a forward fix or a database backup if schema rollback is required.

Deploy API and bot, then admin-web. Confirm channel administrator access before releasing the membership gate to customers. Test a designated customer through no-coupon checkout, single and bulk codes, a second customer attempting a one-customer code, exhausted uses, per-customer allowance edits, numeric-ID credits, verification, and leaving/rejoining the channel.

All 99 automated tests pass. The tests use isolated SQLite databases and mocked Telegram responses, covering transactional rollback, pricing and usage, bot conversation state, stale/replayed payment buttons, and membership/identity paths. Type checking, lint, and the admin production build pass. Live PostgreSQL migration/concurrency is not verified: the local Docker daemon is unavailable. Browser layout has not been verified; the earlier browser-preview start was rejected by automatic approval review.
