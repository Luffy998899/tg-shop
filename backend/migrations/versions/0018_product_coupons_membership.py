"""Product coupon claims, repeated redemptions, and channel verification."""
from uuid import uuid4

from alembic import op
import sqlalchemy as sa

revision = "0018_product_coupons_membership"
down_revision = "0017_category_emoji_length"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    # The historical initial revision creates current metadata on new databases.
    # Check existence so this incremental revision also supports that path.
    coupon_columns = {column["name"] for column in inspector.get_columns("coupons")}
    additions = [
        sa.Column("product_id", sa.UUID(), sa.ForeignKey("products.id", ondelete="RESTRICT")),
        sa.Column("discounted_price", sa.Numeric(18, 2)),
        sa.Column("uses_per_user", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("max_users", sa.Integer()),
        sa.Column("min_quantity", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("is_archived", sa.Boolean(), nullable=False, server_default=sa.false()),
    ]
    for column in additions:
        if column.name not in coupon_columns:
            op.add_column("coupons", column)
    indexes = {index["name"] for index in inspector.get_indexes("coupons")}
    if "ix_coupons_product_id" not in indexes:
        op.create_index("ix_coupons_product_id", "coupons", ["product_id"])
    constraints = {constraint["name"] for constraint in inspector.get_check_constraints("coupons")}
    for name, condition in (
        ("ck_coupon_limits", "uses_per_user BETWEEN 1 AND 100 AND min_quantity BETWEEN 1 AND 100"),
        ("ck_coupon_users", "max_users IS NULL OR max_users > 0"),
        ("ck_coupon_price", "discounted_price IS NULL OR (discounted_price >= 0 AND product_id IS NOT NULL)"),
    ):
        if name not in constraints:
            op.create_check_constraint(name, "coupons", condition)

    from app.models.entities import CouponClaim
    CouponClaim.__table__.create(bind, checkfirst=True)
    redemption_columns = {column["name"] for column in inspector.get_columns("coupon_redemptions")}
    if "created_at" not in redemption_columns:
        op.add_column("coupon_redemptions", sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()))
        op.execute(sa.text("UPDATE coupon_redemptions SET created_at = orders.created_at FROM orders WHERE orders.id = coupon_redemptions.order_id"))
    uniques = inspector.get_unique_constraints("coupon_redemptions")
    for constraint in uniques:
        if set(constraint["column_names"]) == {"coupon_id", "user_id"}:
            op.drop_constraint(constraint["name"], "coupon_redemptions", type_="unique")
    if not any(set(item["column_names"]) == {"coupon_id", "order_id"} for item in uniques):
        op.create_unique_constraint("uq_coupon_redemption_order", "coupon_redemptions", ["coupon_id", "order_id"])
    if "ix_coupon_redemption_user" not in {item["name"] for item in inspector.get_indexes("coupon_redemptions")}:
        op.create_index("ix_coupon_redemption_user", "coupon_redemptions", ["coupon_id", "user_id"])
    pairs = bind.execute(sa.text("SELECT DISTINCT coupon_id, user_id FROM coupon_redemptions")).all()
    claims = CouponClaim.__table__
    for coupon_id, user_id in pairs:
        exists = bind.execute(sa.select(claims.c.id).where(claims.c.coupon_id == coupon_id, claims.c.user_id == user_id)).first()
        if not exists:
            bind.execute(claims.insert().values(id=uuid4(), coupon_id=coupon_id, user_id=user_id, is_active=True))
    user_columns = {column["name"] for column in inspector.get_columns("users")}
    for column in (sa.Column("channel_verified_at", sa.DateTime(timezone=True)), sa.Column("verified_channel", sa.String(128))):
        if column.name not in user_columns:
            op.add_column("users", column)


def downgrade():
    # Multiple redemptions cannot safely be collapsed back into one per customer.
    raise RuntimeError("This migration preserves coupon history and requires a forward fix instead of downgrade")
