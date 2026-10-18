"""Allow category icons to hold Telegram custom emoji shortcodes."""
from alembic import op
import sqlalchemy as sa

revision = "0017_category_emoji_length"
down_revision = "0016_product_notice_copy"
branch_labels = None
depends_on = None


def upgrade():
    op.alter_column("categories", "emoji", existing_type=sa.String(16), type_=sa.String(34))


def downgrade():
    op.alter_column("categories", "emoji", existing_type=sa.String(34), type_=sa.String(16))
