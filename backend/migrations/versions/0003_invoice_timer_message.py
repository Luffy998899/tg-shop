"""Persist Telegram invoice message references so countdowns can resume."""
from alembic import op
import sqlalchemy as sa

revision = "0003_invoice_timer_message"
down_revision = "0002_telegram_ids_bigint"
branch_labels = None
depends_on = None


def upgrade():
    columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("deposit_invoices")}
    if "telegram_chat_id" not in columns:
        op.add_column("deposit_invoices", sa.Column("telegram_chat_id", sa.BigInteger(), nullable=True))
    if "telegram_message_id" not in columns:
        op.add_column("deposit_invoices", sa.Column("telegram_message_id", sa.Integer(), nullable=True))


def downgrade():
    columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("deposit_invoices")}
    if "telegram_message_id" in columns:
        op.drop_column("deposit_invoices", "telegram_message_id")
    if "telegram_chat_id" in columns:
        op.drop_column("deposit_invoices", "telegram_chat_id")
