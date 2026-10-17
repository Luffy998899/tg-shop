from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
import pytest_asyncio
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.exc import IntegrityError, OperationalError

from app.api import routes
from app.models.entities import AuditLog, Category, InventoryItem, Product, ProductBulkPrice


@compiles(JSONB, "sqlite")
def compile_jsonb_for_test(type_, compiler, **kw):
    return "JSON"


@pytest_asyncio.fixture
async def catalog_session(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite://")
    async with engine.begin() as connection:
        for model in (Category, Product, ProductBulkPrice, InventoryItem, AuditLog):
            await connection.run_sync(model.__table__.create)
    async def identity(session):
        return SimpleNamespace(id=uuid4())
    monkeypatch.setattr(routes, "_admin_identity", identity)
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        yield session
    await engine.dispose()


def test_duplicate_bulk_quantities_are_validation_errors():
    with pytest.raises(ValidationError, match="unique minimum quantity"):
        routes.ProductWrite(name="Product", price="10", bulk_prices=[
            {"min_quantity": 5, "unit_price": "8"},
            {"min_quantity": 5, "unit_price": "7"},
        ])


@pytest.mark.asyncio
async def test_repeated_edits_reuse_bulk_rows_and_preserve_omitted_tiers(catalog_session):
    session = catalog_session
    product = Product(name="Product", price=Decimal("10"), bulk_prices=[
        ProductBulkPrice(min_quantity=5, unit_price=Decimal("8")),
        ProductBulkPrice(min_quantity=10, unit_price=Decimal("7")),
    ])
    session.add(product)
    await session.commit()
    original_id = product.bulk_prices[0].id
    for price in ("7.50", "7.00", "6.50"):
        result = await routes.update_admin_product(product.id, routes.ProductWrite(
            name="Edited", price="10", bulk_prices=[
                {"min_quantity": 5, "unit_price": price},
                {"min_quantity": 20, "unit_price": "6"},
            ]), session)
        assert result["bulk_prices"] == [
            {"min_quantity": 5, "unit_price": price},
            {"min_quantity": 20, "unit_price": "6.00"},
        ]
        row = await session.scalar(select(ProductBulkPrice).where(
            ProductBulkPrice.product_id == product.id, ProductBulkPrice.min_quantity == 5))
        assert row.id == original_id
    result = await routes.update_admin_product(product.id, routes.ProductWrite(name="Renamed", price="11"), session)
    assert len(result["bulk_prices"]) == 2
    result = await routes.update_admin_product(product.id, routes.ProductWrite(name="Renamed", price="11", bulk_prices=[]), session)
    assert result["bulk_prices"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("failure,status", [
    (RuntimeError("private payload"), 500),
    (IntegrityError("INSERT private payload", {}, ValueError("private payload")), 409),
    (OperationalError("SELECT private payload", {}, ValueError("private payload")), 503),
])
async def test_api_errors_are_json_and_do_not_expose_payloads(failure, status, caplog):
    import httpx
    from app.main import app
    async def broken_session():
        raise failure
        yield
    app.dependency_overrides[routes.get_session] = broken_session
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test") as client:
            response = await client.get("/api/v1/health")
        assert response.status_code == status
        assert response.headers["content-type"] == "application/json"
        assert response.json()["error_reference"]
        assert "private payload" not in response.text
        assert "private payload" not in caplog.text
    finally:
        app.dependency_overrides.clear()
