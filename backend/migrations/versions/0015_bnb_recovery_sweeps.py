"""Add isolated native BNB recovery sweep jobs."""
from alembic import op
import sqlalchemy as sa


revision = "0015_bnb_recovery_sweeps"
down_revision = "0014_product_custom_emojis"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("deposit_sweeps", sa.Column(
        "asset", sa.String(length=16), nullable=False, server_default="USDT"))
    op.add_column("deposit_sweeps", sa.Column("source_tx_hash", sa.String(length=128), nullable=True))
    op.create_unique_constraint("uq_deposit_sweeps_source_tx_hash", "deposit_sweeps", ["source_tx_hash"])


def downgrade():
    op.drop_constraint("uq_deposit_sweeps_source_tx_hash", "deposit_sweeps", type_="unique")
    op.drop_column("deposit_sweeps", "source_tx_hash")
    op.drop_column("deposit_sweeps", "asset")
