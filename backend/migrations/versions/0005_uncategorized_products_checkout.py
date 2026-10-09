"""Allow uncategorized products and attach deposit invoices to checkout."""
from alembic import op
import sqlalchemy as sa

revision = "0005_product_checkout"
down_revision = "0004_deposit_credit_notice"
branch_labels = None
depends_on = None


def upgrade():
    op.alter_column("products", "category_id", existing_type=sa.Uuid(), nullable=True)
    op.add_column("deposit_invoices", sa.Column("checkout_product_id", sa.Uuid(), nullable=True))
    op.add_column("deposit_invoices", sa.Column("checkout_quantity", sa.Integer(), nullable=True))
    op.add_column("deposit_invoices", sa.Column("checkout_order_id", sa.Uuid(), nullable=True))
    op.create_foreign_key("fk_deposit_invoices_checkout_product_id_products", "deposit_invoices", "products",
                          ["checkout_product_id"], ["id"], ondelete="SET NULL")
    op.create_foreign_key("fk_deposit_invoices_checkout_order_id_orders", "deposit_invoices", "orders",
                          ["checkout_order_id"], ["id"], ondelete="SET NULL")


def downgrade():
    op.drop_constraint("fk_deposit_invoices_checkout_product_id_products", "deposit_invoices", type_="foreignkey")
    op.drop_constraint("fk_deposit_invoices_checkout_order_id_orders", "deposit_invoices", type_="foreignkey")
    op.drop_column("deposit_invoices", "checkout_order_id")
    op.drop_column("deposit_invoices", "checkout_quantity")
    op.drop_column("deposit_invoices", "checkout_product_id")
    op.alter_column("products", "category_id", existing_type=sa.Uuid(), nullable=False)
