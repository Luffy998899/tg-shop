"""Add per-product announcement and restock copy."""
from alembic import op
import sqlalchemy as sa


revision = "0016_product_notice_copy"
down_revision = "0015_bnb_recovery_sweeps"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("products", sa.Column("announcement_message", sa.Text(), nullable=False, server_default=""))
    op.add_column("products", sa.Column("restock_message", sa.Text(), nullable=False, server_default=""))


def downgrade() -> None:
    op.drop_column("products", "restock_message")
    op.drop_column("products", "announcement_message")
