from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.bot import main
from app.models.entities import DeliveryMode, Order, OrderItem, OrderStatus, Product
from test_admin_customers import session  # noqa: F401


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", [DeliveryMode.MANUAL_ADMIN, DeliveryMode.AUTO])
async def test_product_sold_counts_fulfilled_units_only(session, monkeypatch, mode):
    product = Product(name="Product", price=Decimal("5"), delivery_mode=mode)
    other = Product(name="Other", price=Decimal("5"))
    session.add_all([product, other])
    await session.flush()
    for index, (item_product, status, quantity) in enumerate([
        (product, OrderStatus.FULFILLED, 1),
        (product, OrderStatus.FULFILLED, 1),
        (product, OrderStatus.FULFILLED, 1),
        (product, OrderStatus.FULFILLED, 4),
        (product, OrderStatus.PAID_AWAITING_ADMIN, 5),
        (product, OrderStatus.CANCELLED, 6),
        (product, OrderStatus.REFUNDED, 7),
        (other, OrderStatus.FULFILLED, 8),
    ]):
        order = Order(public_code=f"ORD-TEST{index}", status=status, total=Decimal("5"), items=[])
        session.add(order)
        await session.flush()
        order.items.append(OrderItem(product_id=item_product.id, product_name=item_product.name,
                                     quantity=quantity, unit_price=Decimal("5"), delivery_mode=mode))
    await session.commit()
    monkeypatch.setattr(main, "SessionLocal", async_sessionmaker(session.bind, expire_on_commit=False))
    message = SimpleNamespace(edit_text=AsyncMock())
    query = SimpleNamespace(data=f"product:{product.id}", message=message, answer=AsyncMock())
    await main.product_callback(query)
    assert "<b>Sold:</b> 7 items" in message.edit_text.await_args.args[0]

    # Products without fulfilled orders show zero, rather than an empty total.
    empty = Product(name="Empty", price=Decimal("5"), delivery_mode=mode)
    session.add(empty)
    await session.commit()
    query.data = f"product:{empty.id}"
    await main.product_callback(query)
    assert "<b>Sold:</b> 0 items" in message.edit_text.await_args.args[0]
