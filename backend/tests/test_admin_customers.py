from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4
from types import SimpleNamespace

import httpx
import pytest
import pytest_asyncio
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.ext.compiler import compiles

from app.api import routes
from app.models.entities import (
    Admin, AdminRole, AuditLog, Base, BlockchainTransaction, DeliveryMode, DepositInvoice,
    InvoiceStatus, Order, OrderEvent, OrderItem, OrderStatus, Product, User, Wallet, WalletTransaction,
)


@compiles(JSONB, "sqlite")
def compile_jsonb_for_test(type_, compiler, **kw):
    return "JSON"


@pytest_asyncio.fixture
async def session(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite://")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        role = AdminRole(name="OWNER", permissions=[])
        session.add(role)
        await session.flush()
        admin = Admin(telegram_id=99, role_id=role.id)
        session.add(admin)
        await session.commit()

        async def identity(_session):
            await _session.refresh(admin)
            return admin

        monkeypatch.setattr(routes, "_admin_identity", identity)
        yield session
    await engine.dispose()


async def add_customer(session, username="alice_shop", telegram_id=1, balance="25", spend="0", blocked=False):
    user = User(username=username, telegram_id=telegram_id, first_name=username, lifetime_spend=Decimal(spend), is_blocked=blocked)
    session.add(user)
    await session.flush()
    wallet = Wallet(user_id=user.id, balance=Decimal(balance))
    session.add(wallet)
    await session.commit()
    return user, wallet


async def customers(session, **kwargs):
    return await routes.admin_customers(**{"search": "", "limit": 20, "offset": 0, "session": session, **kwargs})


async def activity(session, customer_id, **kwargs):
    return await routes.admin_customer_activity(customer_id, **{"search": "", "limit": 20, "offset": 0, "session": session, **kwargs})


async def add_order(session, user, code="NK-TEST1", name="VPN Monthly", created_at=None):
    product = Product(name=name, price=Decimal("5"))
    session.add(product)
    await session.flush()
    order = Order(public_code=code, user_id=user.id, status=OrderStatus.FULFILLED,
                  subtotal=Decimal("5"), total=Decimal("5"), items=[],
                  created_at=created_at or datetime.now(UTC))
    session.add(order)
    await session.flush()
    session.add(OrderItem(order_id=order.id, product_id=product.id, product_name=name,
                          quantity=2, unit_price=Decimal("2.50"), delivery_mode=DeliveryMode.AUTO))
    await session.commit()
    return order


@pytest.mark.asyncio
async def test_customer_search_normalizes_username_and_treats_wildcards_literally(session):
    alice, _ = await add_customer(session)
    await add_customer(session, "aliceXshop", 2)
    for term in (" @ALICE_SHOP ", "1", str(alice.id)):
        result = await customers(session, search=term)
        assert result["total"] == 1
        assert result["items"][0]["id"] == str(alice.id)
    assert (await customers(session, search="%"))["total"] == 0
    order = await add_order(session, alice)
    assert (await customers(session, search=order.public_code))["items"][0]["id"] == str(alice.id)
    assert (await customers(session, search=str(order.id)))["items"][0]["id"] == str(alice.id)


@pytest.mark.asyncio
async def test_customer_rankings_filters_and_pagination_do_not_multiply_counts(session):
    alice, wallet = await add_customer(session, balance="10", spend="100")
    bob, _ = await add_customer(session, "bob", 2, balance="50", spend="5", blocked=True)
    await add_order(session, alice)
    await add_order(session, alice, code="NK-TEST2")
    for index in range(3):
        session.add(WalletTransaction(wallet_id=wallet.id, kind="PURCHASE", amount=Decimal("-1"),
            balance_after=Decimal("10"), reference="test", idempotency_key=str(index)))
    await session.commit()
    for sort in ("most_transactions", "most_orders", "highest_spend", "recent_activity"):
        result = await customers(session, sort=sort, limit=1)
        assert result["total"] == 2
        assert result["items"][0]["id"] == str(alice.id)
        assert result["items"][0]["order_count"] == 2
        assert result["items"][0]["transaction_count"] == 3
        second = await customers(session, sort=sort, limit=1, offset=1)
        assert second["items"][0]["id"] == str(bob.id)
    assert (await customers(session, sort="highest_balance"))["items"][0]["id"] == str(bob.id)
    for filters in ({"activity": "buyers"}, {"activity": "with_transactions"}, {"status": "active"}):
        assert (await customers(session, **filters))["items"][0]["id"] == str(alice.id)
    for filters in ({"activity": "no_orders"}, {"status": "blocked"}):
        assert (await customers(session, **filters))["items"][0]["id"] == str(bob.id)


@pytest.mark.asyncio
async def test_history_is_paginated_searchable_and_scoped_to_customer(session):
    alice, _ = await add_customer(session)
    bob, _ = await add_customer(session, "bob", 2)
    older = await add_order(session, alice, created_at=datetime.now(UTC) - timedelta(days=1))
    newer = await add_order(session, alice, code="NK-TEST2", name="Streaming")
    await add_order(session, bob, code="NK-OTHER")
    result = await activity(session, alice.id, kind="orders", limit=1)
    assert result["total"] == 2
    assert result["items"][0]["id"] == str(newer.id)
    assert result["items"][0]["items"][0]["name"] == "Streaming"
    assert (await activity(session, alice.id, kind="orders", limit=1, offset=1))["items"][0]["id"] == str(older.id)
    assert (await activity(session, alice.id, kind="orders", search="VPN"))["total"] == 1
    assert (await activity(session, alice.id, kind="orders", search="NK-OTHER"))["total"] == 0
    result = await routes.admin_orders(search="@ALICE_SHOP", limit=20, offset=0, session=session)
    assert result["total"] == 2
    assert (await routes.admin_global_search(q="@ALICE_SHOP", session=session))["orders"]
    summary = await routes.admin_customer_detail(alice.id, session, include_history=False)
    assert summary["order_count"] == 2
    assert summary["orders"] == []


@pytest.mark.asyncio
async def test_deposit_history_covers_invoice_and_personal_address_paths_once(session):
    alice, _ = await add_customer(session)
    bob, _ = await add_customer(session, "bob", 2)
    invoice = DepositInvoice(public_code="DEP-1", user_id=alice.id, network="BSC", asset="USDT", expected_amount=Decimal("5"),
        credit_amount=Decimal("5"), receiver="0xreceiver", status=InvoiceStatus.CREDITED, expires_at=datetime.now(UTC))
    session.add(invoice)
    await session.flush()
    for user, tx_hash, invoice_id in ((alice, "0xpersonal", None), (alice, "0xinvoice", invoice.id), (bob, "0xother", None)):
        session.add(BlockchainTransaction(user_id=user.id, network="BSC", tx_hash=tx_hash, receiver="0xreceiver", amount=Decimal("5.125"),
            confirmations=20, block_number=1, block_hash="hash", block_timestamp=datetime.now(UTC), credit_status="CREDITED", invoice_id=invoice_id))
    await session.commit()
    result = await activity(session, alice.id, kind="deposits")
    assert result["total"] == 2
    assert {row["reference"] for row in result["items"]} == {"DEP-1", "0xpersonal"}
    assert Decimal(next(row["amount"] for row in result["items"] if row["reference"] == "0xpersonal")) == Decimal("5.125")
    assert (await activity(session, alice.id, kind="deposits", search="0xpersonal"))["total"] == 1


@pytest.mark.asyncio
async def test_wallet_add_deduct_set_and_reset_are_audited_and_replay_safe(session):
    user, wallet = await add_customer(session)
    for mode, amount, target in (("adjust", "5", "30"), ("adjust", "-10", "20"), ("set", "7.25", "7.25"), ("set", "0", "0")):
        before = wallet.balance
        payload = routes.WalletAdjustment(amount=amount, mode=mode, reason="Support correction", request_id=uuid4(), expected_balance=before)
        result = await routes.admin_adjust_wallet(user.id, payload, session)
        assert Decimal(result["balance_after"]) == Decimal(target)
        replay = await routes.admin_adjust_wallet(user.id, payload, session)
        assert replay == result
        await session.refresh(wallet)
        assert wallet.balance == Decimal(target)
    assert await session.scalar(select(func.count()).select_from(WalletTransaction)) == 4
    assert await session.scalar(select(func.count()).select_from(AuditLog)) == 4
    result = await activity(session, user.id, kind="audit", search="Support correction")
    assert result["total"] == 4
    assert result["items"][0]["details"]["transaction_id"]
    assert all(row["admin_telegram_id"] == 99 for row in result["items"])
    ledger = await activity(session, user.id, kind="wallet", search="Support correction", limit=2)
    assert ledger["total"] == 4
    assert len(ledger["items"]) == 2
    assert "balance_after" in ledger["items"][0]


@pytest.mark.asyncio
async def test_wallet_rejects_overdraft_stale_balance_and_reused_request(session):
    user, wallet = await add_customer(session)
    user_id = user.id
    for amount, expected, message in (("-26", "25", "negative"), ("5", "24", "changed")):
        with pytest.raises(HTTPException, match=message) as error:
            await routes.admin_adjust_wallet(user_id, routes.WalletAdjustment(amount=amount, reason="Correction", expected_balance=expected), session)
        assert error.value.status_code == 409
    await session.refresh(wallet)
    assert wallet.balance == Decimal("25")
    assert await session.scalar(select(func.count()).select_from(WalletTransaction)) == 0
    payload = routes.WalletAdjustment(amount="5", reason="Correction", request_id=uuid4())
    await routes.admin_adjust_wallet(user_id, payload, session)
    with pytest.raises(HTTPException, match="different adjustment"):
        await routes.admin_adjust_wallet(user_id, payload.model_copy(update={"amount": Decimal("6")}), session)


@pytest.mark.asyncio
async def test_customer_audit_includes_order_actions_and_excludes_other_customers(session):
    user, _ = await add_customer(session)
    other, _ = await add_customer(session, "bob", 2)
    order = await add_order(session, user)
    session.add_all([
        AuditLog(action="order.manual_delivery", entity_type="order", entity_id=str(order.id), details={}),
        AuditLog(action="wallet.adjust", entity_type="customer", entity_id=str(other.id), details={}),
    ])
    await session.commit()
    result = await activity(session, user.id, kind="audit")
    assert result["total"] == 1
    assert result["items"][0]["action"] == "order.manual_delivery"


@pytest.mark.asyncio
async def test_activity_requires_admin_and_validates_filters(session):
    from app.main import app

    async def settings_session():
        yield session

    app.dependency_overrides[routes.get_session] = settings_session
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get(f"/api/v1/admin/customers/{uuid4()}/activity")
            assert response.status_code == 401
            app.dependency_overrides[routes.require_admin_token] = lambda: None
            for query in ("sort=bogus", "status=bogus", "activity=bogus", "offset=-1"):
                assert (await client.get(f"/api/v1/admin/customers?{query}")).status_code == 422
            assert (await client.get(f"/api/v1/admin/customers/{uuid4()}/activity?kind=bogus")).status_code == 422
            assert (await client.get(f"/api/v1/admin/customers/{uuid4()}/activity")).status_code == 404
    finally:
        app.dependency_overrides.clear()


def test_adjustment_validation_matches_wallet_and_reference_limits():
    assert routes.WalletAdjustment(mode="set", amount="0", reason="Reset balance").amount == 0
    for values in ({"mode": "set", "amount": "-1"}, {"amount": "1.001"}, {"amount": "1000000000000"},
                   {"amount": "1", "reason": "x" * 121}, {"amount": "1", "reason": "  x  "}):
        with pytest.raises(ValidationError):
            routes.WalletAdjustment(**{"reason": "Support correction", **values})


@pytest.mark.asyncio
async def test_wallet_arithmetic_retains_all_30_digits_for_adjustment_and_reset():
    from app.services.wallet import post_wallet_transaction

    wallet = SimpleNamespace(id=uuid4(), balance=Decimal("999999999999.123456789012345678"), version=1)

    class ExactSession:
        calls = 0

        async def scalar(self, query):
            self.calls += 1
            return wallet if self.calls == 2 else None

        def add(self, entry):
            pass

        async def flush(self):
            pass

    result = await post_wallet_transaction(ExactSession(), wallet.id, amount=Decimal("0.000000000000000001"),
        kind="ADMIN_ADJUSTMENT", reference="Precision check", idempotency_key="precision")
    assert result.balance_after == Decimal("999999999999.123456789012345679")
    # Decimal unary negation also uses the active precision; copy_negate is exact.
    result = await post_wallet_transaction(ExactSession(), wallet.id, amount=wallet.balance.copy_negate(),
        kind="ADMIN_ADJUSTMENT", reference="Reset check", idempotency_key="reset")
    assert result.balance_after == 0
