"""Add per-user BSC deposit addresses and precise deposit ledger amounts."""
from alembic import op
import sqlalchemy as sa


revision = "0009_per_user_bsc_deposits"
down_revision = "0008_referral_program"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("CREATE SEQUENCE bsc_deposit_address_index_seq START WITH 0 MINVALUE 0")
    op.create_table(
        "deposit_addresses",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column("user_id", sa.UUID(), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("network", sa.String(16), nullable=False),
        sa.Column("asset", sa.String(16), nullable=False),
        sa.Column("address", sa.String(128), nullable=False, unique=True),
        sa.Column("derivation_index", sa.Integer(), nullable=False, unique=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("user_id", "network", name="uq_deposit_address_user_network"),
    )
    op.create_index("ix_deposit_addresses_user_id", "deposit_addresses", ["user_id"])
    op.create_index("ix_deposit_addresses_address", "deposit_addresses", ["address"])
    op.add_column("blockchain_transactions", sa.Column(
        "deposit_address_id", sa.UUID(), sa.ForeignKey("deposit_addresses.id", ondelete="SET NULL"), nullable=True))
    op.add_column("blockchain_transactions", sa.Column(
        "user_id", sa.UUID(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True))
    op.add_column("blockchain_transactions", sa.Column("credited_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("blockchain_transactions", sa.Column("credit_notice_sent_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("blockchain_transactions", sa.Column("credit_status", sa.String(24), server_default="PENDING", nullable=False))
    op.create_index("ix_blockchain_transactions_deposit_address_id", "blockchain_transactions", ["deposit_address_id"])
    op.create_index("ix_blockchain_transactions_user_id", "blockchain_transactions", ["user_id"])
    op.alter_column("wallets", "balance", type_=sa.Numeric(30, 18), existing_type=sa.Numeric(18, 2), existing_nullable=False)
    op.alter_column("wallet_transactions", "amount", type_=sa.Numeric(30, 18), existing_type=sa.Numeric(18, 2), existing_nullable=False)
    op.alter_column("wallet_transactions", "balance_after", type_=sa.Numeric(30, 18), existing_type=sa.Numeric(18, 2), existing_nullable=False)
    op.alter_column("blockchain_transactions", "amount", type_=sa.Numeric(30, 18), existing_type=sa.Numeric(30, 12), existing_nullable=False)


def downgrade():
    op.alter_column("blockchain_transactions", "amount", type_=sa.Numeric(30, 12), existing_type=sa.Numeric(30, 18), existing_nullable=False)
    op.alter_column("wallet_transactions", "balance_after", type_=sa.Numeric(18, 2), existing_type=sa.Numeric(30, 18), existing_nullable=False)
    op.alter_column("wallet_transactions", "amount", type_=sa.Numeric(18, 2), existing_type=sa.Numeric(30, 18), existing_nullable=False)
    op.alter_column("wallets", "balance", type_=sa.Numeric(18, 2), existing_type=sa.Numeric(30, 18), existing_nullable=False)
    op.drop_index("ix_blockchain_transactions_user_id", table_name="blockchain_transactions")
    op.drop_index("ix_blockchain_transactions_deposit_address_id", table_name="blockchain_transactions")
    op.drop_column("blockchain_transactions", "credited_at")
    op.drop_column("blockchain_transactions", "credit_notice_sent_at")
    op.drop_column("blockchain_transactions", "credit_status")
    op.drop_column("blockchain_transactions", "user_id")
    op.drop_column("blockchain_transactions", "deposit_address_id")
    op.drop_index("ix_deposit_addresses_address", table_name="deposit_addresses")
    op.drop_index("ix_deposit_addresses_user_id", table_name="deposit_addresses")
    op.drop_table("deposit_addresses")
    op.drop_sequence("bsc_deposit_address_index_seq")
