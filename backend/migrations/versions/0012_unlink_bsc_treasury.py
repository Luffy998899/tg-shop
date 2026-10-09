"""Keep derivation index 0 private to the treasury, never a customer."""
from alembic import op
import sqlalchemy as sa


revision = "0012_unlink_bsc_treasury"
down_revision = "0011_return_sweep_gas"
branch_labels = None
depends_on = None


def upgrade():
    op.alter_column("deposit_addresses", "user_id", existing_type=sa.UUID(), nullable=True)
    op.execute("UPDATE deposit_addresses SET user_id=NULL WHERE derivation_index=0")
    op.execute(sa.text(
        "UPDATE blockchain_transactions SET user_id=NULL, credited_at=NULL, "
        "credit_notice_sent_at=NULL, credit_status='IGNORED_TREASURY' "
        "WHERE deposit_address_id IN (SELECT id FROM deposit_addresses WHERE derivation_index=0) "
        "AND tx_hash IN (SELECT transfer_tx_hash FROM deposit_sweeps WHERE transfer_tx_hash IS NOT NULL)"
    ))
    op.execute(sa.text(
        "SELECT setval('bsc_deposit_address_index_seq', "
        "GREATEST(COALESCE((SELECT MAX(derivation_index)+1 FROM deposit_addresses), 1), 1), false)"
    ))


def downgrade():
    raise RuntimeError("Treasury address unlinking is intentionally irreversible; restoring the user link would reintroduce false deposit credits.")
