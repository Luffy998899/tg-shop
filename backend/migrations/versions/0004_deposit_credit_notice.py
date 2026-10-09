"""Track successful wallet credit notifications for retry-safe delivery."""
from alembic import op
import sqlalchemy as sa

revision = "0004_deposit_credit_notice"
down_revision = "0003_invoice_timer_message"
branch_labels = None
depends_on = None


def upgrade():
    columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("deposit_invoices")}
    if "credit_notice_sent_at" not in columns:
        op.add_column("deposit_invoices", sa.Column("credit_notice_sent_at", sa.DateTime(timezone=True), nullable=True))
    op.execute("UPDATE deposit_invoices SET credit_notice_sent_at = now() WHERE status = 'CREDITED' AND credit_notice_sent_at IS NULL")


def downgrade():
    columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("deposit_invoices")}
    if "credit_notice_sent_at" in columns:
        op.drop_column("deposit_invoices", "credit_notice_sent_at")
