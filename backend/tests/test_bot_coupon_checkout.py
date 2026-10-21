from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.bot import main
from app.models.entities import CouponClaim, CouponRedemption, Order, Wallet
from test_admin_customers import session, add_customer  # noqa: F401
from test_membership_and_customer_identity import Message, Callback, context
from test_product_coupons import product_coupon


def setup_bot(monkeypatch, session):
    monkeypatch.setattr(main, "SessionLocal", async_sessionmaker(session.bind, expire_on_commit=False))
    bot = SimpleNamespace(send_message=AsyncMock())
    message = Message(SimpleNamespace(id=1, username="alice_shop", first_name="Alice"), bot=bot)
    return message, context()


@pytest.mark.asyncio
async def test_quantity_then_yes_code_and_discounted_payment(session, monkeypatch):
    _, wallet = await add_customer(session)
    product, coupon = await product_coupon(session)
    message, state = setup_bot(monkeypatch, session)
    query = Callback(message, f"buy:{product.id}:1")
    await main.buy_callback(query, state)
    assert await state.get_state() == main.ProductCheckout.coupon_choice.state
    assert "Do you have a coupon" in message.edit_text.await_args.args[0]
    token = (await state.get_data())["checkout_token"]
    await main.coupon_choice(Callback(message, f"coupon:yes:{token}"), state)
    assert await state.get_state() == main.ProductCheckout.coupon_code.state
    message.text = "save125"
    await main.coupon_code_input(message, state)
    assert await state.get_state() == main.ProductCheckout.review.state
    data = await state.get_data()
    assert data["coupon_code"] == "SAVE125"
    assert Decimal(data["quoted_total"]) == Decimal("1.25")
    assert "1.25" in message.answer.await_args.args[0]
    pay = Callback(message, f"checkout:pay:{data['checkout_token']}")
    await main.checkout_pay(pay, state)
    assert await state.get_state() is None
    await main.checkout_pay(pay, state)
    assert "expired" in pay.answer.await_args.args[0]
    await session.refresh(wallet)
    assert wallet.balance == Decimal("23.75")
    assert await session.scalar(select(func.count()).select_from(Order)) == 1
    assert await session.scalar(select(func.count()).select_from(CouponRedemption)) == 1


@pytest.mark.asyncio
async def test_no_coupon_keeps_regular_price_and_does_not_claim(session, monkeypatch):
    await add_customer(session)
    product, _ = await product_coupon(session)
    message, state = setup_bot(monkeypatch, session)
    await main._ask_coupon(message, state, str(product.id), 2)
    token = (await state.get_data())["checkout_token"]
    await main.coupon_choice(Callback(message, f"coupon:no:{token}"), state)
    assert Decimal((await state.get_data())["quoted_total"]) == Decimal("4")
    assert await session.scalar(select(func.count()).select_from(CouponClaim)) == 0


@pytest.mark.asyncio
async def test_custom_quantity_also_prompts_for_coupon_and_invalid_code_can_retry(session, monkeypatch):
    await add_customer(session)
    product, _ = await product_coupon(session, minimum=2)
    message, state = setup_bot(monkeypatch, session)
    await state.set_state(main.ProductQuantity.waiting_custom)
    await state.update_data(product_id=str(product.id))
    message.text = "2"
    await main.custom_quantity_input(message, state)
    assert await state.get_state() == main.ProductCheckout.coupon_choice.state
    token = (await state.get_data())["checkout_token"]
    await main.coupon_choice(Callback(message, f"coupon:yes:{token}"), state)
    message.text = "WRONG"
    await main.coupon_code_input(message, state)
    assert await state.get_state() == main.ProductCheckout.coupon_code.state
    assert await session.scalar(select(func.count()).select_from(CouponClaim)) == 0
    await session.commit()
    message.text = "SAVE125"
    await main.coupon_code_input(message, state)
    assert Decimal((await state.get_data())["quoted_total"]) == Decimal("2.50")


@pytest.mark.asyncio
async def test_stale_or_tampered_checkout_buttons_do_not_purchase(session, monkeypatch):
    await add_customer(session)
    product, _ = await product_coupon(session)
    message, state = setup_bot(monkeypatch, session)
    await main._ask_coupon(message, state, str(product.id), 1)
    await main.coupon_choice(Callback(message, "coupon:yes:old-token"), state)
    assert await state.get_state() == main.ProductCheckout.coupon_choice.state
    await main.checkout_pay(Callback(message, "checkout:pay:old-token"), state)
    await main.checkout_wallet(Callback(message, f"checkout:wallet:{product.id}:1"))
    assert await session.scalar(select(func.count()).select_from(Order)) == 0


@pytest.mark.asyncio
async def test_price_change_after_review_does_not_charge_customer(session, monkeypatch):
    _, wallet = await add_customer(session)
    product, coupon = await product_coupon(session)
    message, state = setup_bot(monkeypatch, session)
    await main._ask_coupon(message, state, str(product.id), 1)
    await main._show_checkout(message, 1, state, coupon_code="SAVE125")
    data = await state.get_data()
    coupon.discounted_price = Decimal("1.50")
    await session.commit()
    query = Callback(message, f"checkout:pay:{data['checkout_token']}")
    await main.checkout_pay(query, state)
    assert "price has changed" in query.answer.await_args.args[0]
    await session.refresh(wallet)
    assert wallet.balance == Decimal("25")
    assert await session.scalar(select(func.count()).select_from(Order)) == 0


@pytest.mark.asyncio
async def test_failed_telegram_receipt_cannot_replay_a_paid_checkout(session, monkeypatch):
    _, wallet = await add_customer(session)
    product, _ = await product_coupon(session)
    message, state = setup_bot(monkeypatch, session)
    await main._ask_coupon(message, state, str(product.id), 1)
    await main._show_checkout(message, 1, state)
    data = await state.get_data()
    message.edit_text.side_effect = RuntimeError("Telegram unavailable")
    query = Callback(message, f"checkout:pay:{data['checkout_token']}")
    with pytest.raises(RuntimeError, match="Telegram unavailable"):
        await main.checkout_pay(query, state)
    assert await state.get_state() is None
    await main.checkout_pay(query, state)
    await session.refresh(wallet)
    assert wallet.balance == Decimal("23")
    assert await session.scalar(select(func.count()).select_from(Order)) == 1
