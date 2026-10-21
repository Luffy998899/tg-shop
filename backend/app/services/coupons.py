from datetime import UTC, datetime
from decimal import Decimal, ROUND_HALF_UP
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.entities import Coupon, CouponClaim, CouponRedemption, Product


def coupon_expired(coupon: Coupon) -> bool:
    expires = coupon.expires_at
    if expires is not None and expires.tzinfo is None:
        expires = expires.replace(tzinfo=UTC)
    return expires is not None and expires <= datetime.now(UTC)


async def validate_coupon(session: AsyncSession, *, code: str, user_id: UUID,
                          product: Product, quantity: int, subtotal: Decimal,
                          tier_total: Decimal, claim_slot: bool = False) -> tuple[Coupon, Decimal]:
    """Lock the code before checking claims/usage. The caller owns the transaction."""
    coupon = await session.scalar(select(Coupon).where(Coupon.code == code.strip().upper()).with_for_update())
    if not coupon or not coupon.is_active or coupon.is_archived or coupon_expired(coupon):
        raise ValueError("This coupon is invalid, disabled, or expired.")
    if coupon.product_id and coupon.product_id != product.id:
        raise ValueError("This coupon is for a different product.")
    if quantity < coupon.min_quantity:
        raise ValueError(f"Buy at least {coupon.min_quantity} items to use this bulk coupon.")
    if coupon.max_uses is not None and coupon.uses >= coupon.max_uses:
        raise ValueError("This coupon has reached its total use limit.")
    claim = await session.scalar(select(CouponClaim).where(CouponClaim.coupon_id == coupon.id, CouponClaim.user_id == user_id))
    if claim and not claim.is_active:
        raise ValueError("This coupon is disabled for your account.")
    used = await session.scalar(select(func.count()).select_from(CouponRedemption).where(
        CouponRedemption.coupon_id == coupon.id, CouponRedemption.user_id == user_id)) or 0
    allowance = claim.uses_limit if claim and claim.uses_limit is not None else coupon.uses_per_user
    if used >= allowance:
        raise ValueError("You have used all your uses of this coupon.")
    if coupon.discounted_price is not None:
        # Fixed product prices are final unit prices; do not stack tier discounts.
        total = min(tier_total, coupon.discounted_price * quantity)
    else:
        total = tier_total - (tier_total * coupon.discount_percent / Decimal("100")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if total >= tier_total or total < 0 or total > subtotal:
        raise ValueError("This coupon does not reduce the current price.")
    if not claim:
        claimed = await session.scalar(select(func.count()).select_from(CouponClaim).where(
            CouponClaim.coupon_id == coupon.id, CouponClaim.is_active.is_(True))) or 0
        if coupon.max_users is not None and claimed >= coupon.max_users:
            raise ValueError("This coupon has already been claimed by the maximum number of customers.")
        if claim_slot:
            session.add(CouponClaim(coupon_id=coupon.id, user_id=user_id))
            await session.flush()
    return coupon, total
