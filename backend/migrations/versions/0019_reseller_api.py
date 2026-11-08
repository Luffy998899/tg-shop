"""Add reseller API credentials."""
from alembic import op
import sqlalchemy as sa

revision = "0019_reseller_api"
down_revision = "0018_product_coupons_membership"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "reseller_credentials",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column("user_id", sa.UUID(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, unique=True),
        sa.Column("key_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_reseller_credentials_user_id", "reseller_credentials", ["user_id"])
    op.create_index("ix_reseller_credentials_key_hash", "reseller_credentials", ["key_hash"])


def downgrade():
    op.drop_table("reseller_credentials")
