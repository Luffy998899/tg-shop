"""Add queued and auditable BSC deposit sweeps."""
from alembic import op
import sqlalchemy as sa


revision = "0010_bsc_deposit_sweeps"
down_revision = "0009_per_user_bsc_deposits"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "deposit_sweeps",
        sa.Column("deposit_address_id", sa.UUID(), sa.ForeignKey("deposit_addresses.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("status", sa.String(24), nullable=False, server_default="QUEUED"),
        sa.Column("force", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("amount", sa.Numeric(30, 18), nullable=False, server_default="0"),
        sa.Column("funding_tx_hash", sa.String(128), nullable=True),
        sa.Column("funding_raw_transaction", sa.Text(), nullable=True),
        sa.Column("transfer_tx_hash", sa.String(128), nullable=True),
        sa.Column("transfer_raw_transaction", sa.Text(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_deposit_sweeps_deposit_address_id", "deposit_sweeps", ["deposit_address_id"])
    op.create_index("ix_deposit_sweeps_status", "deposit_sweeps", ["status"])


def downgrade():
    op.drop_index("ix_deposit_sweeps_status", table_name="deposit_sweeps")
    op.drop_index("ix_deposit_sweeps_deposit_address_id", table_name="deposit_sweeps")
    op.drop_table("deposit_sweeps")
