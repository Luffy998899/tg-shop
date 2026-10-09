"""Telegram identifiers require 64-bit integer columns."""
from alembic import op
import sqlalchemy as sa

revision = "0002_telegram_ids_bigint"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade():
    op.alter_column("users", "telegram_id", existing_type=sa.Integer(), type_=sa.BigInteger(), existing_nullable=False)
    op.alter_column("admins", "telegram_id", existing_type=sa.Integer(), type_=sa.BigInteger(), existing_nullable=False)


def downgrade():
    op.alter_column("admins", "telegram_id", existing_type=sa.BigInteger(), type_=sa.Integer(), existing_nullable=False)
    op.alter_column("users", "telegram_id", existing_type=sa.BigInteger(), type_=sa.Integer(), existing_nullable=False)
