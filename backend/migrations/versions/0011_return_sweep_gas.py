"""Return the unused BNB float from earlier deposit sweeps."""
from alembic import op
import sqlalchemy as sa


revision = "0011_return_sweep_gas"
down_revision = "0010_bsc_deposit_sweeps"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("deposit_sweeps", sa.Column("gas_return_tx_hash", sa.String(128), nullable=True))
    op.add_column("deposit_sweeps", sa.Column("gas_return_raw_transaction", sa.Text(), nullable=True))
    op.add_column("deposit_sweeps", sa.Column("gas_returned_amount", sa.Numeric(30, 18), nullable=False, server_default="0"))
    op.execute(sa.text(
        "UPDATE deposit_sweeps SET status='RETURNING_GAS' "
        "WHERE status='CONFIRMED' AND transfer_tx_hash IS NOT NULL"
    ))


def downgrade():
    op.drop_column("deposit_sweeps", "gas_returned_amount")
    op.drop_column("deposit_sweeps", "gas_return_raw_transaction")
    op.drop_column("deposit_sweeps", "gas_return_tx_hash")
