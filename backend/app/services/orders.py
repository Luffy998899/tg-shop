from decimal import Decimal, ROUND_HALF_UP
from datetime import UTC, datetime
from secrets import choice
from string import ascii_uppercase, digits
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.entities import (
    Coupon, CouponRedemption, DeliveryMode, InventoryItem, InventoryStatus, Order, OrderEvent, OrderItem,
    OrderStatus, Product, ProductBulkPrice, User, Wallet,
)
from app.services.wallet import post_wallet_transaction
from app.services.inventory import decrypt_inventory, encrypt_inventory
from app.services.tiers import refresh_customer_tier, tier_discount_percent


def _order_code() -> str:
    alphabet = ascii_uppercase + digits
    return "ORD-" + "".join(choice(alphabet) for _ in range(8))


async def quote_unit_price(session: AsyncSession, product: Product, quantity: int) -> Decimal:
    prices = (await session.scalars(select(ProductBulkPrice).where(
        ProductBulkPrice.product_id == product.id,
        ProductBulkPrice.min_quantity <= quantity,
    ).order_by(ProductBulkPrice.min_quantity.desc()))).all()
    return prices[0].unit_price if prices else product.price


async def purchase_product(
    session: AsyncSession, user_id: UUID, product_id: UUID, quantity: int,
    coupon_code: str | None = None,
) -> tuple[Order, list[str]]:
    if quantity < 1 or quantity > 100:
        raise ValueError("quantity must be between 1 and 100")
    product = await session.scalar(select(Product).where(
        Product.id == product_id, Product.is_active.is_(True)
    ).with_for_update())
    user = await session.scalar(select(User).where(User.id == user_id).with_for_update())
    wallet = await session.scalar(select(Wallet).where(Wallet.user_id == user_id).with_for_update())
    if not product or not user or not wallet:
        raise ValueError("product, customer, or wallet not found")
    unit_price = await quote_unit_price(session, product, quantity)
    subtotal = unit_price * quantity
    discount_percent = await tier_discount_percent(session, user.id)
    discount = (subtotal * discount_percent / Decimal("100")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    coupon = None
    if coupon_code:
        coupon = await session.scalar(select(Coupon).where(Coupon.code == coupon_code.strip().upper()).with_for_update())
        if (not coupon or not coupon.is_active or
            (coupon.expires_at is not None and coupon.expires_at <= datetime.now(UTC)) or
            (coupon.max_uses is not None and coupon.uses >= coupon.max_uses)):
            raise ValueError("coupon is invalid, expired, or has reached its usage limit")
        redeemed = await session.scalar(select(CouponRedemption.id).where(
            CouponRedemption.coupon_id == coupon.id, CouponRedemption.user_id == user.id))
        if redeemed:
            raise ValueError("coupon has already been used")
        remaining = subtotal - discount
        coupon_discount = (remaining * coupon.discount_percent / Decimal("100")).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP)
        discount += coupon_discount
        coupon.uses += 1
    total = max(Decimal("0.00"), subtotal - discount)
    order = Order(public_code=_order_code(), user_id=user.id,
                  status=OrderStatus.PAID_AWAITING_ADMIN, subtotal=subtotal,
                  discount_total=discount, total=total, currency=product.currency, items=[])
    session.add(order)
    await session.flush()
    order.items.append(OrderItem(order_id=order.id, product_id=product.id,
                                 product_name=product.name, quantity=quantity,
                                 unit_price=unit_price, delivery_mode=product.delivery_mode))
    delivered: list[str] = []
    if product.delivery_mode == DeliveryMode.AUTO:
        inventory = (await session.scalars(select(InventoryItem).where(
            InventoryItem.product_id == product.id,
            InventoryItem.status == InventoryStatus.AVAILABLE,
        ).order_by(InventoryItem.created_at).limit(quantity).with_for_update(skip_locked=True))).all()
        if len(inventory) != quantity:
            raise ValueError("insufficient stock")
        for item in inventory:
            item.status = InventoryStatus.SOLD
            item.order_id = order.id
            delivered.append(decrypt_inventory(item.encrypted_payload))
        order.delivery_content = encrypt_inventory("\n".join(delivered))
        order.status = OrderStatus.FULFILLED
    if coupon:
        session.add(CouponRedemption(coupon_id=coupon.id, user_id=user.id, order_id=order.id))
    if total > 0:
        await post_wallet_transaction(
            session, wallet.id, amount=-total, kind="PURCHASE", reference=order.public_code,
            idempotency_key=f"order:{order.id}:debit",
        )
    user.lifetime_spend += total
    await refresh_customer_tier(session, user)
    session.add(OrderEvent(order_id=order.id, event_type="PURCHASE_PAID", actor=f"user:{user.id}",
                           details={"quantity": quantity, "subtotal": str(subtotal),
                                    "discount": str(discount), "coupon": coupon.code if coupon else None,
                                    "total": str(total)}))
    await session.flush()
    return order, delivered


async def deliver_manual_order(session: AsyncSession, order_id: UUID, admin_id: UUID, content: str) -> Order:
    if not content.strip() or len(content) > 20000:
        raise ValueError("delivery content must be between 1 and 20000 characters")
    order = await session.scalar(select(Order).where(Order.id == order_id).with_for_update())
    if not order or order.status != OrderStatus.PAID_AWAITING_ADMIN:
        raise ValueError("order is not awaiting delivery")
    order.status = OrderStatus.FULFILLED
    order.admin_id = admin_id
    order.delivery_content = encrypt_inventory(content.strip())
    order.delivered_at = func.now()
    session.add(OrderEvent(order_id=order.id, event_type="MANUAL_DELIVERED", actor=f"admin:{admin_id}",
                           details={"content_length": len(content.strip())}))
    await session.flush()
    return order
