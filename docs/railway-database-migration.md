# Move the shop database to Railway

The pre-deploy step imports the existing public application schema once, verifies
table contents and sequence positions, records completion in Railway, then runs
Alembic migrations. Later deployments do not contact Supabase. This does not copy
Supabase Auth, Storage, Realtime, roles, extensions or other schemas. The shop
uses PostgreSQL directly.

## Initial setup (once)

1. Create Railway PostgreSQL with a persistent volume in the same environment
   and region as the backend. Use a PostgreSQL version at least as new as the
   source and no newer than the bundled PostgreSQL 18 client. Enable scheduled
   backups. Keep existing application secrets, especially the inventory
   encryption key, wallet mnemonic and bot token unchanged.
2. Take and verify a source backup. Stop ALL existing API, bot, payment-worker
   and broadcast-worker deployments. Pause customer deposits for the cutover.
   The maintenance switch alone does not stop background writes. No old replica,
   external writer or webhook handler may keep writing to the source.
3. Stage these shared variables on ALL four backend services before deploying
   any of them. Apply all variable changes together:

   | Variable | Value |
   | --- | --- |
   | `DATABASE_URL` | `${{Postgres.DATABASE_URL}}`, adjusting the service name; use the private URL |
   | `DATABASE_IMPORT_SOURCE_URL` | Existing Supabase PostgreSQL URL including password and `sslmode=require` |
   | `DATABASE_IMPORT_WRITERS_STOPPED` | `yes`, only after stopping old deployments |

   Use a direct or session-pooler source connection, not the transaction pooler.
   Store the URL as a Railway secret, never in Git.
4. Backend services should have Root Directory `/backend` and config file
   `/backend/railway.toml`. Confirm the pre-deploy command is
   `python -m app.prepare_database`, including services with custom configuration.
   Keep each service's own start command: API
   `uvicorn app.main:app --host 0.0.0.0 --port $PORT`, bot
   `python -m app.bot.main`, payment worker `python -m app.workers.payment_monitor`,
   broadcast worker `python -m app.workers.broadcast_worker`. Keep one replica
   per bot/worker. The web frontend does not need a database URL.
5. Deploy the API first. The pre-deploy step imports into the EMPTY destination
   and checks table contents and sequence positions. Failure blocks deployment;
   it never drops or overwrites destination tables. Database preparation commands
   are serialized with an advisory lock.
6. After `Import verified` and `Database ready`, deploy the bot and workers.
   Their pre-deploy step skips importing. Check products, inventory, balances,
   orders, deposit addresses, payment scanning and an end-to-end purchase before
   reopening the shop.
7. Remove the two `DATABASE_IMPORT_*` variables from every backend service after
   verification. Keep the pre-deploy step for future migrations. Retain the
   source backup until production and Railway backup/restore are verified, then
   retire Supabase.

## Failure handling

Restore runs in a single transaction: a restore error rolls back the restore.
The existing empty `public` schema is reused; only its schema-creation entry is
excluded from the archive's restore list. All table and sequence entries remain.
Verification runs afterwards; a mismatch leaves imported data unmarked and
blocks retries against that nonempty destination. Keep services stopped and
inspect it. Recreate only the failed new destination after confirming it has no
production writes. Do not remove the source variable to bypass a failed import.

Source changes during copying are checked, but the script cannot prevent a write
after its final check or stop old deployments. Stopping every source writer is
mandatory. Railway pre-deploy does not automatically stop old deployments.
After Railway accepts live writes, returning to Supabase requires reconciling
newer orders and payments; do not simply restart the old deployments.

Temporary dump files are removed when the command finishes. They are not a
durable backup. Persistent data and the completion marker live in PostgreSQL.
Credentials and raw subprocess output are suppressed from logs. On failure, a
redacted primary PostgreSQL error is shown without SQL statements or row details.

References: [Railway pre-deploy](https://docs.railway.com/deployments/pre-deploy-command),
[Railway PostgreSQL](https://docs.railway.com/databases/postgresql),
[PostgreSQL restore](https://www.postgresql.org/docs/current/app-pgrestore.html).
