"""Add per-product reseller API visibility."""
from alembic import op
import sqlalchemy as sa

revision = "0020_reseller_product_visibility"
down_revision = "0019_reseller_api"
branch_labels = None
depends_on = None


def upgrade():
    inspector = sa.inspect(op.get_bind())
    columns = {column["name"] for column in inspector.get_columns("products")}
    if "reseller_enabled" not in columns:
        op.add_column("products", sa.Column("reseller_enabled", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade():
    inspector = sa.inspect(op.get_bind())
    columns = {column["name"] for column in inspector.get_columns("products")}
    if "reseller_enabled" in columns:
        op.drop_column("products", "reseller_enabled")
