# Maintenance and incident recovery

## Using maintenance

Deploy the updated API, bot, admin web, and payment worker. No schema migration or new environment variable is needed: the switch uses the existing `settings` table. The broadcast worker must remain running to deliver announcements.

In the web panel, open **Settings → Bot maintenance**, edit the customer message if needed, then choose **Turn on maintenance & broadcast**. Choose **Turn off maintenance** after recovery. In Telegram, an active admin with `settings:manage` or `*` permission can use:

```
/maintenance
/maintenance on
/maintenance on The shop is under maintenance. Please do not send deposits to old addresses.
/maintenance off
```

The switch survives restarts and is read from the database on each customer message or callback. Customers cannot use commands, old buttons, membership verification, checkout, or new deposit flows while it is on. An intercepted customer interaction clears its pending conversation state. Active admins retain access to their tools. An off-to-on transition queues one announcement to all existing unblocked customers in the same transaction as the switch and audit record. Saving a different message while already on does not queue another announcement. Delivery status is available in Broadcasts; a queued announcement does not guarantee Telegram delivery to every user. No automatic reopening announcement is sent.

Existing incoming-payment scanning and credit notifications continue, so money already sent can still be accounted for. Automatic sweep processing pauses before starting and checks the switch between jobs. An action already executing may finish, and a transaction already broadcast to the blockchain cannot be canceled by this switch. Maintenance does not revoke credentials or prevent direct access using leaked credentials.

If this version cannot be deployed yet, revoke the existing Telegram token through the verified BotFather chat to stop its use, and stop existing bot/payment-worker processes through hosting controls where available. A local code change does not pause the deployed bot. Do not give the running deployment replacement wallet credentials until recovery is ready.

## Project-specific credentials

Treat secrets stored in Railway as exposed. Revoke or change them at the issuing provider; editing an environment variable alone leaves the old credential usable. Update every affected service and protected local copy after rotation. Never paste secret values into chat, source control, or logs.

| Variable | Recovery action |
| --- | --- |
| `TELEGRAM_BOT_TOKEN` | Revoke the old token in BotFather and issue a replacement for the same bot. Update the bot, API and broadcast worker, and any other service that uses it. |
| `ADMIN_API_TOKEN` | Generate a new long random token and replace it on both API and admin-web. The new web token invalidates existing admin session cookies when the service restarts. |
| `DATABASE_URL` | Rotate the actual database role password at the database provider, then update the URL on all backend services. Review access/activity and terminate old connections where appropriate. The README uses Neon, so rotate there if that is the deployed database. |
| `POSTGRES_PASSWORD` | Rotate if this credential is actually used by your deployed PostgreSQL instance. Update dependent connection URLs. Changing only a container environment variable does not necessarily change an already initialized database role password. |
| `REDIS_URL` | If it contains a password/token, rotate at the Redis provider and update clients. A public or local unauthenticated URL has no embedded secret to rotate. |
| `BSC_DEPOSIT_MNEMONIC` | Permanently retire the old seed and every account derived from it, including index 0 used to pay sweep gas. Moving funds is only complete if the receiving wallet has an independent, unexposed seed. Do not reuse the old seed. See the address caveat below. |
| `ALCHEMY_BSC_RPC_URL`, `BSC_RPC_URLS` | Revoke/reissue any private RPC API keys embedded in these URLs. Public RPC URLs do not contain credentials to rotate. Review provider usage. |
| `ALCHEMY_NOTIFY_AUTH_TOKEN` | Revoke/reissue the Alchemy Notify management credential. Review webhook addresses/configuration for unauthorized changes. |
| `ALCHEMY_BSC_WEBHOOK_SIGNING_KEY` | Replace through the provider's supported webhook credential rotation/recreation workflow and update the API. |
| `INVENTORY_ENCRYPTION_KEY` | Rotate through an offline data migration, not a direct variable replacement. Re-encrypt all inventory payloads and encrypted sweep raw-transaction fields, and recompute inventory HMAC fingerprints using the new key. Verify a backup and decryption before retiring the old key. Stock credentials that may themselves have been exposed need replacement at their issuers as well. |
| `APP_SECRET` | Replace with a fresh random value wherever configured. The current code does not use it for web login; rotating this alone does not invalidate admin sessions. |
| `LTC_RPC_USER`, `LTC_RPC_PASSWORD`, `LTC_RPC_URL` | Rotate node credentials if configured; replace embedded URL credentials too. Local configuration currently has empty user/password fields; deployed Railway values can differ. |
| `LTC_XPUB` | This cannot spend funds but exposes wallet address history. If privacy is affected, replace with an xpub from a new wallet and migrate address handling. Retire any associated private keys/seed if those were stored in Railway too. |

`TELEGRAM_OWNER_ID`, channel/support usernames, chain IDs, token contract address, webhook ID, confirmations, polling intervals, public URLs, `POSTGRES_USER`, and `POSTGRES_DB` are identifiers/settings rather than secret credentials. Check them for unauthorized edits. `BSC_TREASURY_ADDRESS` and `USDT_BEP20_RECEIVER_ADDRESS` must point to uncompromised wallets; change them if their controlling seed/private key was exposed. `BSC_SWEEP_ENABLED=false` is a useful additional recovery setting until addresses and sweep jobs have been reviewed.

Railway-only credentials may not be present in this repository: rotate registry passwords/tokens, storage bucket access keys, CI/CD credentials, and any other provider keys stored on any Railway service. Railway's incident updates state that Railway API tokens were invalidated; issue replacements for integrations that need them. Review database, Telegram, RPC/Alchemy, registry, storage, Railway and GitHub activity for unexpected use. Sources: [Railway incident and recovery guides](https://status.railway.com/incident/QH8L8B3E), [Railway PostgreSQL credential guidance](https://blog.railway.com/p/security-disclosure-recommendation-rotate-postgresql-database-credentials).

## Before reopening deposits

Changing `BSC_DEPOSIT_MNEMONIC` alone is unsafe for this version's existing customer addresses. `get_or_create_bsc_deposit_address` returns the saved `deposit_addresses` row before deriving a fresh address. Customers would still receive an address controlled by the old seed. Existing sweep jobs also refer to those addresses and may carry signed transactions associated with the old wallet.

Keep maintenance enabled and sweeps disabled while performing a reviewed wallet/address migration. Preserve historical address, invoice, transaction and credit records; do not delete them or reset customer balances. Retire old addresses from new-deposit use, assign fresh addresses from the new wallet, reconcile pending invoices and sweep jobs, and verify new signers match their saved addresses before enabling transfers. An address-versioning migration is separate work and is not included in the maintenance switch. Warn customers explicitly against paying old addresses or old invoice screenshots. Never delete or reset financial records as a shortcut.

Before reopening, verify old provider credentials are rejected, all services use the replacements, inventory decrypts successfully, customer deposit addresses belong to the new wallet, and balance/transaction history reconciles. Keep the mnemonic out of source control and chat. Re-encrypting data does not undo any earlier disclosure of its plaintext.
