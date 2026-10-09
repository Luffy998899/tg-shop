import asyncio
from decimal import Decimal

from sqlalchemy import select

from app.core.config import get_settings
from app.core.db import SessionLocal
from app.models.entities import Admin, AdminRole, Category, CustomerTier, DeliveryMode, Product, ProductBulkPrice, User, Wallet


async def seed() -> None:
    async with SessionLocal() as session, session.begin():
        categories: dict[str, Category] = {}
        for name, emoji in [("Streaming", "🎟"), ("Gaming", "🎮"), ("VPN & Security", "🛡"), ("AI Tools", "🤖")]:
            category = await session.scalar(select(Category).where(Category.name == name))
            if not category:
                category = Category(name=name, emoji=emoji)
                session.add(category)
                await session.flush()
            categories[name] = category
        products = [
            ("Netflix Premium — 1 Month", "Streaming", Decimal("3.50"), DeliveryMode.AUTO),
            ("Spotify Premium — 3 Months", "Streaming", Decimal("4.99"), DeliveryMode.AUTO),
            ("Disney+ Premium — 1 Month", "Streaming", Decimal("2.80"), DeliveryMode.AUTO),
            ("Valorant 1000 VP", "Gaming", Decimal("10.00"), DeliveryMode.MANUAL_ADMIN),
        ]
        for name, cat, price, delivery in products:
            product = await session.scalar(select(Product).where(Product.name == name))
            if not product:
                product = Product(name=name, category_id=categories[cat].id, price=price, delivery_mode=delivery,
                                  description="Digital product. Contact support for assistance.")
                session.add(product)
                await session.flush()
                session.add_all([ProductBulkPrice(product_id=product.id, min_quantity=5, unit_price=price * Decimal("0.92")),
                                 ProductBulkPrice(product_id=product.id, min_quantity=10, unit_price=price * Decimal("0.83"))])
        for name, threshold, discount in [("Silver", Decimal("100"), Decimal("2")), ("Gold", Decimal("500"), Decimal("5"))]:
            if not await session.scalar(select(CustomerTier).where(CustomerTier.name == name)):
                session.add(CustomerTier(name=name, threshold=threshold, discount_percent=discount))
        settings = get_settings()
        if settings.telegram_owner_id:
            owner_role = await session.scalar(select(AdminRole).where(AdminRole.name == "OWNER"))
            if not owner_role:
                owner_role = AdminRole(name="OWNER", permissions=["*"])
                session.add(owner_role)
                await session.flush()
            admin = await session.scalar(select(Admin).where(Admin.telegram_id == settings.telegram_owner_id))
            if not admin:
                session.add(Admin(telegram_id=settings.telegram_owner_id, role_id=owner_role.id))


if __name__ == "__main__":
    asyncio.run(seed())
