"""Attach product action buttons to queued customer broadcasts."""
from alembic import op
import sqlalchemy as sa


revision = "0013_product_notices"
down_revision = "0012_unlink_bsc_treasury"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("broadcasts", sa.Column("product_id", sa.UUID(), nullable=True))
    op.add_column("broadcasts", sa.Column("product_action", sa.String(length=16), nullable=False, server_default="buy"))
    op.create_foreign_key("fk_broadcasts_product_id_products", "broadcasts", "products", ["product_id"], ["id"], ondelete="SET NULL")


def downgrade():
    op.drop_constraint("fk_broadcasts_product_id_products", "broadcasts", type_="foreignkey")
    op.drop_column("broadcasts", "product_action")
    op.drop_column("broadcasts", "product_id")
