"""Track referrals and lifetime referral rewards."""
from alembic import op
import sqlalchemy as sa


revision = "0008_referral_program"
down_revision = "0007_delivery_instructions"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("users", sa.Column("referred_by_id", sa.UUID(), nullable=True))
    op.add_column("users", sa.Column("referral_count", sa.Integer(), server_default="0", nullable=False))
    op.add_column("users", sa.Column("referral_credits", sa.Numeric(18, 2), server_default="0", nullable=False))
    op.create_foreign_key("fk_users_referred_by_id_users", "users", "users", ["referred_by_id"], ["id"], ondelete="SET NULL")
    op.create_index("ix_users_referred_by_id", "users", ["referred_by_id"])


def downgrade():
    op.drop_index("ix_users_referred_by_id", table_name="users")
    op.drop_constraint("fk_users_referred_by_id_users", "users", type_="foreignkey")
    op.drop_column("users", "referral_credits")
    op.drop_column("users", "referral_count")
    op.drop_column("users", "referred_by_id")
