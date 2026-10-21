from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import func, select

from app.api import routes
from app.models.entities import Coupon, CouponClaim, CouponRedemption, DeliveryMode, Order, Product, WalletTransaction
from app.services.orders import purchase_product, quote_purchase
from app.services.wallet import InsufficientBalance
from test_admin_customers import session, add_customer  # noqa: F401


async def product_coupon(session, *, minimum=1, users=1, uses=1):
    product = Product(name="Product", price=Decimal("2"), delivery_mode=DeliveryMode.MANUAL_ADMIN)
    session.add(product)
    await session.flush()
    coupon = Coupon(code="SAVE125", product_id=product.id, discounted_price=Decimal("1.25"),
                    uses_per_user=uses, max_users=users, min_quantity=minimum)
    session.add(coupon)
    await session.commit()
    return product, coupon


@pytest.mark.asyncio
async def test_valid_entry_claims_the_only_customer_slot_before_purchase(session):
    alice, _ = await add_customer(session)
    bob, _ = await add_customer(session, "bob", 2)
    product, coupon = await product_coupon(session)
    quote = await quote_purchase(session, alice.id, product, 1, " save125 ", claim_slot=True)
    assert quote["total"] == Decimal("1.25")
    await session.commit()
    assert coupon.uses == 0
    assert await session.scalar(select(func.count()).select_from(CouponClaim)) == 1
    with pytest.raises(ValueError, match="claimed"):
        await quote_purchase(session, bob.id, product, 1, coupon.code, claim_slot=True)
    # Re-entering a valid code does not claim another customer slot or use.
    assert (await quote_purchase(session, alice.id, product, 1, coupon.code, claim_slot=True))["total"] == Decimal("1.25")
    assert await session.scalar(select(func.count()).select_from(CouponClaim)) == 1


@pytest.mark.asyncio
async def test_bulk_coupon_requires_quantity_and_charges_discounted_unit_price(session):
    user, wallet = await add_customer(session)
    product, coupon = await product_coupon(session, minimum=3, uses=2)
    with pytest.raises(ValueError, match="at least 3"):
        await quote_purchase(session, user.id, product, 2, coupon.code, claim_slot=True)
    assert await session.scalar(select(func.count()).select_from(CouponClaim)) == 0
    quote = await quote_purchase(session, user.id, product, 3, coupon.code, claim_slot=True)
    assert quote["total"] == Decimal("3.75")
    assert quote["discount"] == Decimal("2.25")
    await session.commit()
    order, _ = await purchase_product(session, user.id, product.id, 3, coupon.code, expected_total=quote["total"])
    await session.commit()
    assert order.total == Decimal("3.75")
    assert wallet.balance == Decimal("21.25")
    assert coupon.uses == 1
    assert await session.scalar(select(func.count()).select_from(CouponRedemption)) == 1
    ledger = await session.scalar(select(WalletTransaction).where(WalletTransaction.reference == order.public_code))
    assert ledger.amount == Decimal("-3.75")


@pytest.mark.asyncio
async def test_per_customer_limit_and_admin_override_preserve_usage_history(session):
    user, _ = await add_customer(session)
    product, coupon = await product_coupon(session)
    user_id, product_id, coupon_id = user.id, product.id, coupon.id
    await purchase_product(session, user_id, product_id, 1, coupon.code)
    await session.commit()
    with pytest.raises(ValueError, match="all your uses"):
        await purchase_product(session, user_id, product_id, 1, coupon.code)
    await session.rollback()
    customers = await routes.admin_coupon_customers(coupon_id, limit=20, offset=0, session=session)
    assert customers["items"][0]["remaining"] == 0
    await routes.update_coupon_customer(coupon_id, UUID(customers["items"][0]["id"]), routes.CouponClaimWrite(uses_limit=2), session)


@pytest.mark.asyncio
async def test_admin_can_grant_more_uses_and_view_each_completed_order(session):
    user, _ = await add_customer(session)
    product, coupon = await product_coupon(session)
    await purchase_product(session, user.id, product.id, 1, coupon.code)
    await session.commit()
    claim = await session.scalar(select(CouponClaim))
    await routes.update_coupon_customer(coupon.id, claim.id, routes.CouponClaimWrite(uses_limit=3), session)
    await purchase_product(session, user.id, product.id, 1, coupon.code)
    await session.commit()
    result = await routes.admin_coupon_customers(coupon.id, limit=20, offset=0, session=session)
    assert result["items"][0]["uses"] == 2
    assert result["items"][0]["remaining"] == 1
    history = await routes.admin_coupon_redemptions(coupon.id, limit=1, offset=0, session=session)
    assert history["total"] == 2
    assert len(history["items"]) == 1
    assert Decimal(history["items"][0]["total"]) == Decimal("1.25")
    assert len((await session.scalars(select(Order))).all()) == 2


@pytest.mark.asyncio
async def test_disabled_customer_cannot_reclaim_freed_slot(session):
    alice, _ = await add_customer(session)
    bob, _ = await add_customer(session, "bob", 2)
    product, coupon = await product_coupon(session)
    await quote_purchase(session, alice.id, product, 1, coupon.code, claim_slot=True)
    await session.commit()
    claim = await session.scalar(select(CouponClaim))
    await routes.update_coupon_customer(coupon.id, claim.id, routes.CouponClaimWrite(is_active=False), session)
    await quote_purchase(session, bob.id, product, 1, coupon.code, claim_slot=True)
    await session.commit()
    with pytest.raises(ValueError, match="disabled for your account"):
        await quote_purchase(session, alice.id, product, 1, coupon.code, claim_slot=True)
    with pytest.raises(HTTPException, match="maximum"):
        await routes.update_coupon_customer(coupon.id, claim.id, routes.CouponClaimWrite(is_active=True), session)


@pytest.mark.asyncio
async def test_failed_payment_and_changed_price_do_not_consume_coupon_uses(session):
    user, wallet = await add_customer(session, balance="0")
    product, coupon = await product_coupon(session)
    user_id, product_id, coupon_id = user.id, product.id, coupon.id
    with pytest.raises(InsufficientBalance):
        await purchase_product(session, user_id, product_id, 1, "SAVE125")
    await session.rollback()
    assert await session.scalar(select(func.count()).select_from(CouponRedemption)) == 0
    assert await session.scalar(select(func.count()).select_from(CouponClaim)) == 0
    assert (await session.get(Coupon, coupon_id)).uses == 0
    with pytest.raises(ValueError, match="price has changed"):
        await purchase_product(session, user_id, product_id, 1, "SAVE125", expected_total=Decimal("1.00"))
    await session.rollback()
    assert await session.scalar(select(func.count()).select_from(CouponRedemption)) == 0


@pytest.mark.asyncio
async def test_coupon_is_scoped_to_product_and_current_status(session):
    user, _ = await add_customer(session)
    product, coupon = await product_coupon(session)
    other = Product(name="Other", price=Decimal("5"))
    session.add(other)
    await session.commit()
    with pytest.raises(ValueError, match="different product"):
        await quote_purchase(session, user.id, other, 1, coupon.code)
    for values in ({"is_active": False}, {"is_active": True, "is_archived": True},
                   {"is_archived": False, "expires_at": datetime.now(UTC) - timedelta(seconds=1)}):
        for key, value in values.items(): setattr(coupon, key, value)
        await session.flush()
        with pytest.raises(ValueError, match="invalid, disabled, or expired"):
            await quote_purchase(session, user.id, product, 1, coupon.code)


@pytest.mark.asyncio
async def test_legacy_percent_coupon_remains_supported(session):
    user, _ = await add_customer(session)
    product = Product(name="Legacy", price=Decimal("10"), delivery_mode=DeliveryMode.MANUAL_ADMIN)
    coupon = Coupon(code="PERCENT", discount_percent=Decimal("20"), max_uses=1)
    session.add_all([product, coupon]); await session.commit()
    assert (await quote_purchase(session, user.id, product, 1, coupon.code))["total"] == Decimal("8")
    await purchase_product(session, user.id, product.id, 1, coupon.code)
    await session.commit()
    with pytest.raises(ValueError, match="total use limit"):
        await quote_purchase(session, user.id, product, 1, coupon.code)


@pytest.mark.asyncio
async def test_admin_product_price_validation_archive_and_limits(session):
    user, _ = await add_customer(session)
    product, coupon = await product_coupon(session)
    payload = routes.CouponWrite(code="NEW", product_id=product.id, discounted_price="1.25", uses_per_user=100, max_users=1, min_quantity=5)
    new = await routes.create_admin_coupon(payload, session)
    assert new["product_price"] == "2"
    assert new["condition"] == "bulk"
    with pytest.raises(HTTPException, match="lower than"):
        await routes.create_admin_coupon(payload.model_copy(update={"code": "BAD", "discounted_price": Decimal("3")}), session)
    await routes.archive_admin_coupon(coupon.id, session)
    assert not (await session.get(Coupon, coupon.id)).is_active
    assert len(await routes.admin_coupons(search="SAVE125", session=session)) == 0
    assert len(await routes.admin_coupons(search="SAVE125", include_archived=True, session=session)) == 1


@pytest.mark.asyncio
async def test_admin_cannot_reduce_customer_limit_below_existing_active_claims(session):
    alice, _ = await add_customer(session)
    bob, _ = await add_customer(session, "bob", 2)
    product, coupon = await product_coupon(session, users=2)
    for user in (alice, bob):
        await quote_purchase(session, user.id, product, 1, coupon.code, claim_slot=True)
    await session.commit()
    payload = routes.CouponWrite(code=coupon.code, product_id=product.id, discounted_price="1.25", max_users=1)
    with pytest.raises(HTTPException, match="Disable extra"):
        await routes.update_admin_coupon(coupon.id, payload, session)
    claim = await session.scalar(select(CouponClaim).where(CouponClaim.user_id == bob.id))
    await routes.update_coupon_customer(coupon.id, claim.id, routes.CouponClaimWrite(is_active=False), session)
    result = await routes.update_admin_coupon(coupon.id, payload, session)
    assert result["claimed_users"] == 1
    assert result["max_users"] == 1


@pytest.mark.asyncio
async def test_out_of_stock_purchase_rolls_back_claim_order_and_usage(session):
    user, _ = await add_customer(session)
    product, coupon = await product_coupon(session)
    product.delivery_mode = DeliveryMode.AUTO
    user_id, product_id, coupon_id = user.id, product.id, coupon.id
    await session.commit()
    with pytest.raises(ValueError, match="insufficient stock"):
        await purchase_product(session, user_id, product_id, 1, "SAVE125")
    await session.rollback()
    assert await session.scalar(select(func.count()).select_from(Order)) == 0
    assert await session.scalar(select(func.count()).select_from(CouponClaim)) == 0
    assert await session.scalar(select(func.count()).select_from(CouponRedemption)) == 0
    assert (await session.get(Coupon, coupon_id)).uses == 0


@pytest.mark.asyncio
async def test_coupon_customer_and_archive_routes_require_admin_auth():
    import httpx
    from app.main import app
    coupon_id, claim_id = uuid4(), uuid4()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        for method, path in (("GET", f"/api/v1/admin/coupons/{coupon_id}/customers"),
                             ("GET", f"/api/v1/admin/coupons/{coupon_id}/redemptions"),
                             ("PATCH", f"/api/v1/admin/coupons/{coupon_id}/customers/{claim_id}"),
                             ("DELETE", f"/api/v1/admin/coupons/{coupon_id}")):
            response = await client.request(method, path, json={} if method == "PATCH" else None)
            assert response.status_code == 401


@pytest.mark.parametrize("values", [{"uses_per_user": 101}, {"uses_per_user": 0}, {"max_users": 0}, {"min_quantity": 101}, {"discounted_price": "1.001"}])
def test_coupon_input_limits(values):
    with pytest.raises(ValidationError):
        routes.CouponWrite(code="CODE", product_id=uuid4(), **{"discounted_price": "1.25", **values})
