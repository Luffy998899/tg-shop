"""Add customer-facing product redemption instructions."""
from alembic import op
import sqlalchemy as sa


revision = "0007_delivery_instructions"
down_revision = "0006_voided_invoice_status"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "products",
        sa.Column("delivery_instructions", sa.Text(), server_default="", nullable=False),
    )


def downgrade():
    op.drop_column("products", "delivery_instructions")
