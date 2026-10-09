from decimal import Decimal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.entities import CustomerTier, User


async def refresh_customer_tier(session: AsyncSession, user: User) -> CustomerTier | None:
    tier = await session.scalar(select(CustomerTier).where(
        CustomerTier.threshold <= user.lifetime_spend
    ).order_by(CustomerTier.threshold.desc()).limit(1))
    user.tier_id = tier.id if tier else None
    return tier


async def tier_discount_percent(session: AsyncSession, user_id: UUID) -> Decimal:
    user = await session.get(User, user_id)
    if not user:
        return Decimal("0")
    tier = await refresh_customer_tier(session, user)
    return tier.discount_percent if tier else Decimal("0")
