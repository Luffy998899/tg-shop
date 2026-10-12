"""Store product and restock emoji preferences per product."""
from alembic import op
import sqlalchemy as sa


revision = "0014_product_custom_emojis"
down_revision = "0013_product_notices"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("products", sa.Column("emoji", sa.String(length=16), nullable=False, server_default="✨"))
    op.add_column("products", sa.Column("emoji_id", sa.String(length=32), nullable=False, server_default=""))
    op.add_column("products", sa.Column("restock_emoji", sa.String(length=16), nullable=False, server_default="✅"))
    op.add_column("products", sa.Column("restock_emoji_id", sa.String(length=32), nullable=False, server_default=""))


def downgrade():
    op.drop_column("products", "restock_emoji_id")
    op.drop_column("products", "restock_emoji")
    op.drop_column("products", "emoji_id")
    op.drop_column("products", "emoji")
