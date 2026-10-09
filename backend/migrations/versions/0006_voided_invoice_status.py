"""Add a terminal VOIDED state for expired, unpaid deposit invoices."""
from alembic import op


revision = "0006_voided_invoice_status"
down_revision = "0005_product_checkout"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TYPE invoicestatus ADD VALUE IF NOT EXISTS 'VOIDED'")


def downgrade():
    # PostgreSQL cannot remove an enum label safely; move rows back to the legacy state.
    op.execute("UPDATE deposit_invoices SET status = 'EXPIRED' WHERE status = 'VOIDED'")
