from decimal import Decimal, ROUND_HALF_UP
from secrets import choice
from string import ascii_uppercase, digits
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.entities import (
    CouponRedemption, DeliveryMode, InventoryItem, InventoryStatus, Order, OrderEvent, OrderItem,
    OrderStatus, Product, ProductBulkPrice, User, Wallet,
)
from app.services.wallet import post_wallet_transaction
from app.services.inventory import decrypt_inventory, encrypt_inventory
from app.services.tiers import refresh_customer_tier, tier_discount_percent
from app.services.coupons import validate_coupon


def _order_code() -> str:
    alphabet = ascii_uppercase + digits
    return "ORD-" + "".join(choice(alphabet) for _ in range(8))


async def quote_unit_price(session: AsyncSession, product: Product, quantity: int) -> Decimal:
    prices = (await session.scalars(select(ProductBulkPrice).where(
        ProductBulkPrice.product_id == product.id,
        ProductBulkPrice.min_quantity <= quantity,
    ).order_by(ProductBulkPrice.min_quantity.desc()))).all()
    return prices[0].unit_price if prices else product.price


async def quote_purchase(session: AsyncSession, user_id: UUID, product: Product, quantity: int,
                         coupon_code: str | None = None, *, claim_slot: bool = False) -> dict:
    if not 1 <= quantity <= 100 or not product.is_active:
        raise ValueError("The product or quantity is no longer available.")
    unit_price = await quote_unit_price(session, product, quantity)
    subtotal = unit_price * quantity
    tier_percent = await tier_discount_percent(session, user_id)
    discount = (subtotal * tier_percent / Decimal("100")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    total = max(Decimal("0.00"), subtotal - discount)
    coupon = None
    if coupon_code:
        coupon, total = await validate_coupon(session, code=coupon_code, user_id=user_id, product=product,
            quantity=quantity, subtotal=subtotal, tier_total=total, claim_slot=claim_slot)
    return {"unit_price": unit_price, "subtotal": subtotal, "discount": subtotal - total, "total": total, "coupon": coupon}


async def purchase_product(
    session: AsyncSession, user_id: UUID, product_id: UUID, quantity: int,
    coupon_code: str | None = None, *, expected_total: Decimal | None = None,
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
    quote = await quote_purchase(session, user.id, product, quantity, coupon_code, claim_slot=True)
    unit_price, subtotal, discount, total, coupon = (quote[key] for key in ("unit_price", "subtotal", "discount", "total", "coupon"))
    if expected_total is not None and total != expected_total:
        raise ValueError("The checkout price has changed. Open the product and review checkout again.")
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
        coupon.uses += 1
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
